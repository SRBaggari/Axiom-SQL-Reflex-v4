"""
Reflex Orchestrator Agent

Central brain of AXIOM SQL-REFLEX v4.

Responsibilities:
- Agent routing
- Retry budgeting
- Convergence detection
- Partial-success handling
- Enterprise-grade autonomy
"""

from typing import Dict, Any, List
from pathlib import Path
import hashlib
import time

from agents.cartographer import graphrag_cartographer
from agents.architect import iter_candidates
from agents.verifier import execution_verifier
from agents.critic import semantic_verifier


def _log(msg: str) -> None:
    print(f"[reflex] {msg}", flush=True)


def reflex_orchestrator(
    *,
    question: str,
    schema_text: str,
    db_path: Path,

    graph,
    schema_texts,
    schema_ids,
    embedder,
    faiss_index,
    doc_tokens,
    df_stats,

    llm_large,
    llm_medium,
    critic_llm_param,

    max_retries: int = 5,
    min_confidence: float = 0.6,
    allow_writes: bool = True
) -> Dict[str, Any]:
    """
    Enterprise-grade reflex loop.
    Never aborts early.
    Never lies.

    Candidates are generated one at a time and the loop returns at the
    first one that executes and passes the critic. SQL already judged in
    an earlier round is not executed or critiqued again.
    """

    sql_fingerprints: List[str] = []
    judged: Dict[str, str] = {}   # fingerprint -> why it was rejected
    best = None                   # executed but unverified, best confidence
    last_error = None             # (sql, reason) of the latest failure

    def fingerprint(sql: str) -> str:
        return hashlib.sha256(
            sql.lower().strip().encode()
        ).hexdigest()

    def failed(reason: str) -> Dict[str, Any]:
        out = {"status": "failed", "reason": reason, "iterations": retries}
        if best is not None:
            out.update(best_sql=best["sql"], best_reason=best["reason"])
        elif last_error is not None:
            out.update(best_sql=last_error[0], best_reason=last_error[1])
        return out

    retries = 0
    schema_context = None

    while retries < max_retries:
        retries += 1

        # =====================================================
        # 1️⃣ CARTOGRAPHER
        # =====================================================
        if schema_context is None:
            schema_context = graphrag_cartographer(
                question=question,
                graph=graph,
                schema_texts=schema_texts,
                schema_ids=schema_ids,
                embedder=embedder,
                faiss_index=faiss_index,
                doc_tokens=doc_tokens,
                df=df_stats
            )

        # =====================================================
        # 2️⃣ ARCHITECT (FOCUSED SCHEMA)
        # =====================================================
        focused_tables = schema_context["expanded_tables"]

        # Include each table's columns so the architect can't guess names.
        # Notebook-built artifacts say "table X with columns a, b";
        # schema_builder.py writes "X table with columns: a, b".
        def table_line(t: str) -> str:
            for s in schema_texts:
                if s.startswith(f"table {t} with columns"):
                    return s
                if s.startswith(f"{t} table with columns:"):
                    return f"table {t} with columns " + s.split(":", 1)[1].strip()
            return f"table {t}"

        table_lines = {t: table_line(t) for t in focused_tables}
        focused_schema_text = "\n".join(
            f"- {line}" for line in table_lines.values()
        )

        candidates = iter_candidates(
            question=question,
            schema=focused_schema_text,
            llm_large=llm_large,
            llm_medium=llm_medium
        )

        # =====================================================
        # 3️⃣ TRY EACH CANDIDATE AS SOON AS IT IS GENERATED
        # =====================================================
        generated = 0
        t_gen = time.time()
        for cand in candidates:
            generated += 1
            sql = cand["sql"]
            intent = cand["intent"]
            _log(f"round {retries} candidate {generated} "
                 f"({time.time() - t_gen:.1f}s): {sql}")

            fp = fingerprint(sql)
            sql_fingerprints.append(fp)

            # ---- REAL convergence detection ----
            if (
                len(sql_fingerprints) >= 3 and
                sql_fingerprints[-1] ==
                sql_fingerprints[-2] ==
                sql_fingerprints[-3]
            ):
                return failed("Convergence detected")

            if fp in judged:
                _log(f"  already rejected: {judged[fp]}")
                t_gen = time.time()
                continue

            if intent.upper() == "WRITE" and not allow_writes:
                judged[fp] = "Write queries are disabled here"
                last_error = (sql, judged[fp])
                _log(f"  {judged[fp]}")
                t_gen = time.time()
                continue

            # =================================================
            # 4️⃣ EXECUTION VERIFIER (SOFT)
            # =================================================
            exec_v = execution_verifier(
                sql=sql,
                intent=intent,
                db_path=db_path
            )

            # SQL that does not run is never an answer, whatever the
            # critic thinks of its logic, so skip straight to the next one.
            if intent.upper() == "WRITE":
                executed = exec_v.get("reason") == "WRITE dry-run successful"
            else:
                executed = exec_v.get("result_df") is not None
            if not executed:
                judged[fp] = exec_v.get("reason") or "did not execute"
                last_error = (sql, judged[fp])
                _log(f"  {judged[fp]}")
                t_gen = time.time()
                continue

            # =================================================
            # 5️⃣ SEMANTIC CRITIC
            # =================================================
            t_crit = time.time()
            sem_v = semantic_verifier(
                question=question,
                sql=sql,
                df=exec_v.get("result_df"),
                llm=critic_llm_param,
                min_confidence=min_confidence
            )
            _log(f"  critic ({time.time() - t_crit:.1f}s): ok={sem_v['ok']} "
                 f"confidence={sem_v['confidence']} {sem_v['reason']}")

            # =================================================
            # 6️⃣ ACCEPTANCE LOGIC
            # =================================================
            if sem_v["ok"]:
                return {
                    "status": "success",
                    "sql": sql,
                    "confidence": sem_v["confidence"],
                    "check": sem_v["reason"],
                    "rows": exec_v.get("rows"),
                    "latency": exec_v.get("latency"),
                    "iterations": retries
                }

            # ❌ Not good enough → remember why, try next SQL
            judged[fp] = sem_v["reason"] or "rejected by critic"
            if best is None or sem_v["confidence"] >= best["confidence"]:
                best = {"sql": sql, "confidence": sem_v["confidence"],
                        "reason": judged[fp]}
            t_gen = time.time()

        if generated == 0:
            return failed("No SQL generated")

        # =====================================================
        # 7️⃣ RESET CONTEXT & RETRY
        # =====================================================
        schema_context = None

    # =========================================================
    # ❌ RETRY BUDGET EXHAUSTED
    # =========================================================
    return failed("Retry budget exhausted")
