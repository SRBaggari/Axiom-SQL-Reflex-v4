"""
Architect Agent

Generates multiple SQL hypotheses using an ensemble of LLMs,
and annotates intent + expected output shape.
"""

from typing import List, Dict, TypedDict
import re


# -----------------------------
# Types
# -----------------------------

class ArchitectCandidate(TypedDict):
    sql: str
    intent: str
    expected_shape: str


# -----------------------------
# Prompt
# -----------------------------

SQL_PROMPT = """You are an expert SQL engineer.

STRICT RULES:
- Use ONLY the provided schema
- Do NOT invent tables or columns
- Output ONLY ONE SQLite query
- No explanations
- Must start with SELECT

Schema:
{schema}

Question:
{question}"""


# -----------------------------
# Core Helpers
# -----------------------------

def extract_sql(text: str) -> str | None:
    """Pull the first SELECT statement out of a chat reply (fenced or not)."""
    fenced = re.search(r"```(?:sql)?\s*(.*?)(?:```|$)", text, re.S | re.I)
    if fenced:
        text = fenced.group(1)
    m = re.search(r"\bselect\b.*", text, re.S | re.I)
    if not m:
        return None
    sql = m.group(0).split(";")[0]
    sql = re.sub(r"--[^\n]*", " ", sql)           # drop SQL comments
    sql = re.sub(r"\s+", " ", sql).strip()
    if len(sql.split()) < 2:                      # a bare "SELECT"
        return None
    return sql + ";"


def generate_sql(llm, schema: str, question: str,
                 temperature: float = 0.8) -> str | None:
    """
    Ask through the chat API so each model gets its own prompt template
    (a raw completion prompt made DeepSeek reply with placeholder comments).
    """
    prompt = SQL_PROMPT.format(schema=schema, question=question)

    out = llm.create_chat_completion(
        messages=[{"role": "user", "content": prompt}],
        max_tokens=200,
        temperature=temperature,
        # Sampled replies sometimes run on into code or a new prompt.
        stop=[";", "\n```", "'''", '"""', "[INST]", "</s>"]
    )

    text = (out["choices"][0]["message"]["content"] or "").strip()
    return extract_sql(text) if text else None


def classify_intent(sql: str) -> str:
    sql_l = sql.lower()
    if any(k in sql_l for k in ["insert", "update", "delete", "create", "drop", "alter"]):
        return "WRITE"
    return "READ"


def infer_output_shape(sql: str) -> str:
    sql_l = sql.lower()

    if any(k in sql_l for k in ["count(", "max(", "min(", "avg(", "sum("]):
        return "single-row"

    if "group by" in sql_l:
        return "multi-row"

    return "multi-row"


def validate_sql(sql: str, schema: str) -> bool:
    schema_tables = set(re.findall(r"-\s*(\w+)\(", schema))
    used_tables = set(re.findall(r"from\s+(\w+)|join\s+(\w+)", sql.lower()))
    used_tables = {t for pair in used_tables for t in pair if t}
    return used_tables.issubset(schema_tables)


# -----------------------------
# MAIN AGENT
# -----------------------------

def iter_candidates(
    question: str,
    schema: str,
    llm_large,
    llm_medium,
    max_candidates: int = 5
):
    """
    Yield candidates one at a time so the caller can stop at the first one
    that works instead of waiting for every model to finish.

    The large model goes first and greedily (its single most likely SQL);
    the medium model then samples alternatives.
    """
    plan = []
    if llm_large is not None:
        plan.append((llm_large, 0.0))
    if llm_medium is not None:
        plan += [(llm_medium, 0.8)] * 2

    seen = set()
    for llm, temperature in plan:
        if len(seen) >= max_candidates:
            return
        sql = generate_sql(llm, schema, question, temperature=temperature)
        if not sql or sql in seen:
            continue
        seen.add(sql)

        candidate = {
            "sql": sql,
            "intent": classify_intent(sql),
            "expected_shape": infer_output_shape(sql),
        }
        # ---- Validate but DO NOT DROP ----
        if not validate_sql(sql, schema):
            candidate["weak"] = True
        yield candidate


def architect_ensemble(
    question: str,
    schema: str,
    llm_large,
    llm_medium,
    max_candidates: int = 5
) -> List[ArchitectCandidate]:
    return list(iter_candidates(
        question, schema, llm_large, llm_medium, max_candidates
    ))

