r"""
Axiom SQL-Reflex v4 – local web UI

Run:  .\venv\Scripts\python web_app.py   then open http://127.0.0.1:8765
Loads the local models once, then answers questions against any
Spider database through the full reflex pipeline.
"""

import base64
import hmac
import io
import json
import os
import sqlite3
import sys
import time
from pathlib import Path
from threading import Lock

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, Response
from llama_cpp import Llama
from pydantic import BaseModel

import agents.schema_registry as schema_registry
from agents.orchestrator import reflex_orchestrator

MODELS_DIR = ROOT / "models"
DB_ROOT = ROOT / "Data" / "Spider" / "database"
schema_registry.SCHEMA_ROOT = ROOT / "Schemas"


MODEL_REPOS = {
    "deepseek-coder-6.7b-instruct.Q4_K_M.gguf": "TheBloke/deepseek-coder-6.7B-instruct-GGUF",
    "mistral-7b-instruct-v0.2.Q4_K_M.gguf": "TheBloke/Mistral-7B-Instruct-v0.2-GGUF",
}
# llama.cpp is fastest with one thread per physical core; servers often
# report vCPUs, so AXIOM_THREADS can override.
THREADS = int(os.getenv("AXIOM_THREADS", str(min(8, os.cpu_count() or 4))))


def load(name: str, n_ctx: int = 2048) -> Llama:
    path = MODELS_DIR / name
    if not path.exists() and name in MODEL_REPOS:
        print(f"Downloading {name} ...", flush=True)
        from huggingface_hub import hf_hub_download
        hf_hub_download(MODEL_REPOS[name], name, local_dir=str(MODELS_DIR))
    print(f"Loading {name} ({THREADS} threads) ...", flush=True)
    return Llama(model_path=str(path), n_ctx=n_ctx,
                 n_threads=THREADS, n_batch=256, verbose=False)


LLM_LARGE = load("deepseek-coder-6.7b-instruct.Q4_K_M.gguf")
# AXIOM_MODELS=both loads Mistral as well, for a second set of candidates and
# as the critic. The default runs DeepSeek alone: two 7B models need ~9 GB,
# which on a 16 GB machine pushes them into swap and makes every token slow.
if os.getenv("AXIOM_MODELS", "deepseek").lower() == "both":
    LLM_MEDIUM = load("mistral-7b-instruct-v0.2.Q4_K_M.gguf")
    # TinyLlama (the README's critic) cannot emit the JSON verdict the
    # critic parses, so every answer was rejected; Mistral does it reliably.
    LLM_CRITIC = LLM_MEDIUM
else:
    LLM_MEDIUM = LLM_LARGE  # sampled alternatives come from DeepSeek too
    # DeepSeek-Coder as critic rejected correct SQL with made-up reasons,
    # so fast mode checks the executed result with rules instead.
    LLM_CRITIC = None
RUN_LOCK = Lock()  # llama.cpp models are not safe to share across threads
ANSWERS = {}  # (db_id, normalized question) -> accepted result

# Voice questions are transcribed locally with Whisper (faster-whisper), so
# audio never leaves the machine. Loaded on the first voice request.
WHISPER_MODEL = os.getenv("AXIOM_WHISPER", "base.en")
MAX_AUDIO_BYTES = 5 * 1024 * 1024  # a 30 s browser recording is ~0.3 MB
WHISPER_LOCK = Lock()
_whisper = None


def get_whisper():
    global _whisper
    if _whisper is None:
        from faster_whisper import WhisperModel
        print(f"Loading Whisper {WHISPER_MODEL} ...", flush=True)
        _whisper = WhisperModel(WHISPER_MODEL, device="cpu",
                                compute_type="int8", cpu_threads=THREADS)
    return _whisper

DATABASES = sorted(
    p.stem for p in (ROOT / "Schemas" / "spider").glob("*.pkl")
    if (DB_ROOT / p.stem / f"{p.stem}.sqlite").exists()
)

def load_example_questions(limit: int = 8):
    """Spider's own questions per database, used as hints in the question box."""
    examples = {}
    for name in ("dev.json", "train_spider.json"):
        path = ROOT / "Data" / "Spider" / name
        if not path.exists():
            continue
        for item in json.loads(path.read_text(encoding="utf-8")):
            qs = examples.setdefault(item["db_id"], [])
            if len(qs) < limit and item["question"] not in qs:
                qs.append(item["question"])
    return examples


EXAMPLES = load_example_questions()

app = FastAPI(title="Axiom SQL-Reflex v4")

# Optional shared password for a public deployment (HTTP Basic auth, any
# user name). Unset means no login, which is fine on your own machine.
PASSWORD = os.getenv("AXIOM_PASSWORD", "")
MAX_QUESTION_CHARS = 500


@app.middleware("http")
async def require_password(request: Request, call_next):
    if PASSWORD:
        ok = False
        auth = request.headers.get("authorization", "")
        if auth.lower().startswith("basic "):
            try:
                given = base64.b64decode(auth[6:]).decode().split(":", 1)[-1]
                ok = hmac.compare_digest(given, PASSWORD)
            except Exception:
                ok = False
        if not ok:
            return Response("Password required", status_code=401,
                            headers={"WWW-Authenticate": 'Basic realm="Axiom"'})
    return await call_next(request)


class QueryRequest(BaseModel):
    question: str
    db_id: str


def preview_rows(db_path: Path, sql: str, limit: int = 50):
    """Re-run the accepted SQL read-only so the UI can show actual rows."""
    if not sql.lstrip().lower().startswith(("select", "with")):
        raise ValueError("Only SELECT queries are shown")
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        cur = con.execute(sql)
        cols = [d[0] for d in cur.description or []]
        return cols, [list(map(str, r)) for r in cur.fetchmany(limit)]
    finally:
        con.close()


def table_list(db_path: Path):
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        tables = [r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        return {t: [c[1] for c in con.execute(f'PRAGMA table_info("{t}")')]
                for t in tables}
    finally:
        con.close()


@app.get("/api/databases")
def databases():
    return DATABASES


@app.get("/api/schema/{db_id}")
def schema(db_id: str):
    if db_id not in DATABASES:
        raise HTTPException(404, "Unknown database")
    return table_list(DB_ROOT / db_id / f"{db_id}.sqlite")


@app.get("/api/table/{db_id}/{table}")
def table_rows(db_id: str, table: str, limit: int = 200):
    """First rows of one table, read-only, for the Open buttons."""
    if db_id not in DATABASES:
        raise HTTPException(404, "Unknown database")
    db_path = DB_ROOT / db_id / f"{db_id}.sqlite"
    if table not in table_list(db_path):  # only real table names reach SQL
        raise HTTPException(404, "Unknown table")
    limit = max(1, min(limit, 1000))
    quoted = '"' + table.replace('"', '""') + '"'
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        total = con.execute(f"SELECT COUNT(*) FROM {quoted}").fetchone()[0]
        cur = con.execute(f"SELECT * FROM {quoted} LIMIT ?", (limit,))
        cols = [d[0] for d in cur.description or []]
        rows = [["" if v is None else str(v) for v in r] for r in cur.fetchall()]
    finally:
        con.close()
    return {"table": table, "columns": cols, "data": rows, "total": total}


@app.post("/api/transcribe")
async def transcribe(request: Request, db_id: str = ""):
    """Turn a recorded voice question (webm/ogg/mp4/wav) into text."""
    audio = await request.body()
    if not audio:
        raise HTTPException(400, "No audio received")
    if len(audio) > MAX_AUDIO_BYTES:
        raise HTTPException(413, "Recording is too long")

    # Table names as a hint, so Whisper spells the database's own terms.
    prompt = None
    if db_id in DATABASES:
        tables = table_list(DB_ROOT / db_id / f"{db_id}.sqlite")
        prompt = ("A question about a database with tables "
                  + ", ".join(t.replace("_", " ") for t in tables) + ".")

    def run() -> str:
        with WHISPER_LOCK:
            segments, _ = get_whisper().transcribe(
                io.BytesIO(audio), beam_size=1, vad_filter=True,
                initial_prompt=prompt)
            return " ".join(s.text.strip() for s in segments).strip()

    try:
        text = await run_in_threadpool(run)
    except Exception as e:
        raise HTTPException(400, f"Could not read the recording: {e}")
    return {"text": text[:MAX_QUESTION_CHARS]}


@app.get("/api/examples/{db_id}")
def examples(db_id: str):
    if db_id not in DATABASES:
        raise HTTPException(404, "Unknown database")
    if db_id in EXAMPLES:
        return EXAMPLES[db_id]
    tables = list(table_list(DB_ROOT / db_id / f"{db_id}.sqlite"))
    return [f"How many records are in the {t} table?" for t in tables[:3]]


@app.post("/api/query")
def query(req: QueryRequest):
    if req.db_id not in DATABASES:
        raise HTTPException(404, "Unknown database")
    if not req.question.strip():
        raise HTTPException(400, "Question is empty")
    if len(req.question) > MAX_QUESTION_CHARS:
        raise HTTPException(400, f"Question is longer than {MAX_QUESTION_CHARS} characters")
    db_path = DB_ROOT / req.db_id / f"{req.db_id}.sqlite"
    key = (req.db_id, " ".join(req.question.lower().split()))
    if key in ANSWERS:
        return {**ANSWERS[key], "seconds": 0.0, "cached": True}

    s = schema_registry.load_schema_for_db(req.db_id, "spider")

    start = time.time()
    # One question at a time; others wait their turn, up to 10 minutes.
    if not RUN_LOCK.acquire(timeout=600):
        raise HTTPException(503, "Busy with other questions, try again shortly")
    try:
        result = reflex_orchestrator(
            question=req.question,
            schema_text=s["schema_text"],
            db_path=db_path,
            graph=s["graph"],
            schema_texts=s["schema_texts"],
            schema_ids=s["schema_ids"],
            embedder=s["embedder"],
            faiss_index=s["faiss_index"],
            doc_tokens=s["doc_tokens"],
            df_stats=s["df"],
            llm_large=LLM_LARGE,
            llm_medium=LLM_MEDIUM,
            critic_llm_param=LLM_CRITIC,
            max_retries=3,
            allow_writes=False,  # the web app never runs INSERT/UPDATE/...
        )
    finally:
        RUN_LOCK.release()
    result["seconds"] = round(time.time() - start, 1)

    # Show rows for the accepted SQL, or for the best unverified attempt.
    shown = result.get("sql") if result.get("status") == "success" else result.get("best_sql")
    if shown:
        try:
            result["columns"], result["data"] = preview_rows(db_path, shown)
        except Exception as e:
            result["preview_error"] = str(e)
    if result.get("status") == "success":
        ANSWERS[key] = result
    return result


@app.get("/", response_class=HTMLResponse)
def index():
    return PAGE


PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Axiom SQL-Reflex</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect width='32' height='32' rx='8' fill='%235b5bf0'/%3E%3Cpath d='M9 22l7-13 7 13M12 17h8' stroke='white' stroke-width='2.6' fill='none' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E">
<style>
:root{--bg:#f4f5fb;--card:#fff;--fg:#151826;--muted:#6b7080;--line:#e6e8f0;--soft:#f7f8fc;
 --accent:#5b5bf0;--accent2:#9b5cf6;--ring:rgba(91,91,240,.18);--chip:rgba(91,91,240,.08);
 --ok:#12805c;--okbg:#e5f6ee;--warn:#9a5b00;--warnbg:#fff3dc;--bad:#d1342f;
 --code:#11142a;--codefg:#e4e6f5;--k:#a5b4fc;--s:#86efac;--n:#fcd34d;
 --shadow:0 1px 2px rgba(16,24,40,.05),0 10px 30px rgba(16,24,40,.07)}
@media (prefers-color-scheme:dark){:root{--bg:#0d0f17;--card:#151824;--fg:#e8e9f2;--muted:#9aa0b5;--line:#252a3b;--soft:#1a1e2c;--accent:#8b8bff;--accent2:#b48cff;
 --ring:rgba(124,124,255,.28);--chip:rgba(124,124,255,.14);--okbg:#0f2a20;--ok:#4ade9b;--warnbg:#2c2110;--warn:#fbbf62;
 --code:#0a0c18;--shadow:0 1px 2px rgba(0,0,0,.4),0 10px 30px rgba(0,0,0,.35)}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.55 ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;-webkit-font-smoothing:antialiased}
.wrap{max-width:1180px;margin:0 auto;padding:0 20px}
.hero{background:radial-gradient(1200px 400px at 10% -20%,rgba(255,255,255,.18),transparent),linear-gradient(120deg,#4f46e5,#7c3aed 55%,#a855f7);color:#fff;padding:34px 0 84px}
.brand{display:flex;align-items:center;gap:16px}
.logo{width:52px;height:52px;border-radius:14px;background:rgba(255,255,255,.16);border:1px solid rgba(255,255,255,.3);display:grid;place-items:center;backdrop-filter:blur(6px)}
.hero h1{margin:0;font-size:28px;letter-spacing:-.02em}
.hero p{margin:2px 0 0;opacity:.88;font-size:16px}
.badges{display:flex;flex-wrap:wrap;gap:8px;margin-top:20px}
.badges span{font-size:13px;padding:5px 12px;border-radius:999px;background:rgba(255,255,255,.14);border:1px solid rgba(255,255,255,.25)}
.grid{display:grid;grid-template-columns:310px 1fr;gap:20px;margin-top:-56px;align-items:start}
@media (max-width:880px){.grid{grid-template-columns:1fr}}
.card{background:var(--card);border:1px solid var(--line);border-radius:18px;padding:20px;box-shadow:var(--shadow)}
.main{display:flex;flex-direction:column;gap:20px;min-width:0}
label,.label{display:block;font-size:12px;font-weight:600;letter-spacing:.06em;text-transform:uppercase;color:var(--muted);margin:0 0 8px}
select,textarea{width:100%;font:inherit;color:var(--fg);background:var(--soft);border:1px solid var(--line);border-radius:12px;padding:11px 13px;transition:border-color .15s,box-shadow .15s}
select:focus,textarea:focus{outline:none;border-color:var(--accent);box-shadow:0 0 0 4px var(--ring)}
textarea{font-size:17px;min-height:96px;resize:vertical}
.side-head{display:flex;justify-content:space-between;align-items:center;margin:20px 0 8px}
.side-head .label{margin:0}
.count{font-size:12px;color:var(--accent);background:var(--chip);padding:2px 9px;border-radius:999px;font-weight:600}
.tables{max-height:62vh;overflow:auto;margin:0 -6px;padding:0 6px}
.tbl{padding:10px 12px;border:1px solid var(--line);border-radius:12px;margin-bottom:8px;background:var(--soft)}
.tbl-head{display:flex;justify-content:space-between;align-items:center;gap:8px}
.tbl-head b{font-size:14px;word-break:break-all}
.cols{font-size:12.5px;color:var(--muted);margin-top:4px;line-height:1.5}
button{font:inherit;cursor:pointer;border-radius:12px;transition:transform .12s,box-shadow .15s,background .15s,opacity .15s}
button:disabled{opacity:.55;cursor:not-allowed;transform:none!important}
.primary{background:linear-gradient(120deg,var(--accent),var(--accent2));color:#fff;border:0;padding:12px 22px;font-weight:650;box-shadow:0 6px 18px rgba(91,91,240,.35)}
.primary:hover:not(:disabled){transform:translateY(-1px);box-shadow:0 10px 24px rgba(91,91,240,.42)}
.ghost{background:transparent;color:var(--accent);border:1px solid var(--line);padding:3px 10px;font-size:12.5px;font-weight:600;border-radius:9px;white-space:nowrap}
.ghost:hover{background:var(--chip);border-color:transparent}
.mic{background:var(--card);color:var(--fg);border:1px solid var(--line);padding:11px 18px;font-weight:600}
.mic:hover:not(:disabled){border-color:var(--accent);color:var(--accent)}
.mic.rec{background:var(--bad);border-color:var(--bad);color:#fff;animation:pulse 1.4s infinite}
@keyframes pulse{0%{box-shadow:0 0 0 0 rgba(209,52,47,.5)}70%{box-shadow:0 0 0 14px rgba(209,52,47,0)}100%{box-shadow:0 0 0 0 rgba(209,52,47,0)}}
.actions{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-top:14px}
.status{color:var(--muted);font-size:14px}
.chips{display:flex;flex-wrap:wrap;gap:8px;margin-top:12px}
.chip{background:var(--chip);color:var(--accent);border:0;padding:6px 12px;border-radius:999px;font-size:13px;text-align:left}
.chip:hover{transform:translateY(-1px)}
.hint{font-size:12.5px;color:var(--muted);margin-top:12px}
kbd{font:11px ui-monospace,monospace;border:1px solid var(--line);border-bottom-width:2px;border-radius:5px;padding:0 5px;background:var(--soft)}
.res-head{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.pill{font-weight:650;font-size:13.5px;padding:5px 12px;border-radius:999px}
.pill.ok{background:var(--okbg);color:var(--ok)}.pill.warn{background:var(--warnbg);color:var(--warn)}
.meta{color:var(--muted);font-size:13px}
.q-echo{font-size:17px;margin:14px 0 4px;font-weight:550}
.big{font-size:44px;font-weight:750;letter-spacing:-.02em;margin:12px 0 2px;background:linear-gradient(120deg,var(--accent),var(--accent2));-webkit-background-clip:text;background-clip:text;color:transparent}
.section{margin-top:18px}
.sql{position:relative}
.sql pre{margin:0;background:var(--code);color:var(--codefg);border-radius:12px;padding:16px 18px;overflow:auto;white-space:pre-wrap;font:14px/1.6 ui-monospace,"Cascadia Code",Consolas,monospace}
.sql .k{color:var(--k);font-weight:600}.sql .s{color:var(--s)}.sql .n{color:var(--n)}
.copy{position:absolute;top:8px;right:8px;background:rgba(255,255,255,.1);color:#e4e6f5;border:1px solid rgba(255,255,255,.18);padding:3px 10px;font-size:12px;border-radius:8px}
.copy:hover{background:rgba(255,255,255,.2)}
.tablewrap{overflow:auto;max-height:440px;border:1px solid var(--line);border-radius:12px}
table{border-collapse:collapse;width:100%;font-size:13.5px}
th,td{padding:8px 12px;text-align:left;white-space:nowrap;border-bottom:1px solid var(--line)}
th{position:sticky;top:0;background:var(--soft);font-weight:650;font-size:12.5px;color:var(--muted);text-transform:uppercase;letter-spacing:.04em}
tbody tr:nth-child(even){background:var(--soft)}
tbody tr:hover{background:var(--chip)}
.note{font-size:13.5px;color:var(--muted);margin-top:6px}
.err{color:var(--bad);font-size:13.5px;margin-top:8px}
.loading{display:flex;gap:14px;align-items:flex-start}
.spin{width:22px;height:22px;border-radius:50%;border:3px solid var(--chip);border-top-color:var(--accent);animation:spin .8s linear infinite;flex:none;margin-top:2px}
@keyframes spin{to{transform:rotate(360deg)}}
.modal{position:fixed;inset:0;background:rgba(8,10,20,.55);backdrop-filter:blur(4px);display:flex;align-items:center;justify-content:center;padding:20px;z-index:10}
.modal[hidden]{display:none}
.modal-box{width:min(1040px,96vw);max-height:88vh;overflow:auto}
.modal-head{display:flex;justify-content:space-between;align-items:flex-start;gap:12px;margin-bottom:14px}
.modal-head h3{margin:0;font-size:20px}
.foot{color:var(--muted);font-size:13px;padding:28px 20px 36px;text-align:center}
.foot a{color:var(--accent);text-decoration:none}
</style></head><body>
<header class="hero"><div class="wrap">
 <div class="brand"><div class="logo"><svg width="28" height="28" viewBox="0 0 32 32"><path d="M9 23l7-14 7 14M12 18h8" stroke="white" stroke-width="2.6" fill="none" stroke-linecap="round" stroke-linejoin="round"/></svg></div>
 <div><h1>Axiom SQL-Reflex</h1><p>Ask a database anything in plain English, typed or spoken.</p></div></div>
 <div class="badges"><span>🔒 Runs fully local</span><span>🧠 DeepSeek-Coder 6.7B</span><span>🎙️ Whisper voice input</span><span>🛡️ Read-only sandbox</span><span>🗂️ 166 Spider databases</span></div>
</div></header>
<main class="wrap grid">
 <aside class="card">
  <label for="db">Database</label><select id="db"></select>
  <div class="side-head"><span class="label">Tables</span><span class="count" id="tcount">…</span></div>
  <div class="tables" id="tables"></div>
 </aside>
 <section class="main">
  <div class="card">
   <label for="q">Your question</label>
   <textarea id="q" rows="3" maxlength="500"></textarea>
   <div class="chips" id="chips"></div>
   <div class="actions">
    <button id="go" class="primary">✨ Generate SQL</button>
    <button id="mic" class="mic" type="button" title="Ask your question by voice">🎤 Speak</button>
    <span class="status" id="timer"></span>
   </div>
   <div class="hint"><kbd>Ctrl</kbd> + <kbd>Enter</kbd> to ask · runs on a local CPU, usually 5–30 seconds per question</div>
  </div>
  <div class="card" id="out" hidden></div>
 </section>
</main>
<div class="modal" id="tview" hidden><div class="card modal-box" id="tview-body"></div></div>
<footer class="foot">Spider dataset (Yu et al., 2018) · Original project by Sai Praneeth Reddy Dhadi · <a href="https://github.com/SRBaggari/Axiom-SQL-Reflex-v4">Source on GitHub</a></footer>
<script>
const $=id=>document.getElementById(id);
const esc=s=>String(s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const KW=new Set('select from where join inner left right outer full cross on group by order having limit offset as and or not in is null like between union all distinct count avg sum min max case when then else end desc asc exists with intersect except'.split(' '));
function hl(sql){return String(sql).replace(/('(?:[^']|'')*'|"[^"]*"|[A-Za-z_][A-Za-z0-9_]*|\d+(?:\.\d+)?|[\s\S])/g,t=>{
 if(/^['"]/.test(t))return '<span class="s">'+esc(t)+'</span>';
 if(/^\d/.test(t))return '<span class="n">'+t+'</span>';
 if(/^[A-Za-z_]/.test(t)&&KW.has(t.toLowerCase()))return '<span class="k">'+esc(t)+'</span>';
 return esc(t);});}
const sqlBlock=sql=>'<div class="sql"><button class="copy" data-sql="'+esc(sql)+'">Copy</button><pre>'+hl(sql)+'</pre></div>';
const tableHtml=(cols,rows)=>'<div class="tablewrap"><table><thead><tr>'+cols.map(c=>'<th>'+esc(c)+'</th>').join('')+'</tr></thead><tbody>'
 +rows.map(r=>'<tr>'+r.map(v=>'<td>'+esc(v)+'</td>').join('')+'</tr>').join('')+'</tbody></table></div>';
document.addEventListener('click',e=>{const b=e.target.closest('.copy');if(!b)return;
 navigator.clipboard.writeText(b.dataset.sql).then(()=>{b.textContent='Copied ✓';setTimeout(()=>b.textContent='Copy',1500);});});

async function loadSchema(){const db=$('db').value;
 const s=await (await fetch('/api/schema/'+encodeURIComponent(db))).json();
 $('tcount').textContent=Object.keys(s).length;
 $('tables').innerHTML=Object.entries(s).map(([t,c])=>'<div class="tbl"><div class="tbl-head"><b>'+esc(t)+'</b><button class="ghost open" data-t="'+esc(t)+'">Open ↗</button></div><div class="cols">'+c.map(esc).join(' · ')+'</div></div>').join('');
 $('tables').querySelectorAll('button.open').forEach(b=>b.onclick=()=>openTable(b.dataset.t));
 const ex=await (await fetch('/api/examples/'+encodeURIComponent(db))).json();
 const pick=ex.slice().sort(()=>Math.random()-.5).slice(0,3);
 $('q').placeholder=pick.length?'e.g. '+pick[0]:'Ask a question about this database';
 $('chips').innerHTML=pick.map(q=>'<button class="chip" type="button">'+esc(q)+'</button>').join('');
 $('chips').querySelectorAll('.chip').forEach(c=>c.onclick=()=>{$('q').value=c.textContent;$('q').focus();});}

const closeTable=()=>{$('tview').hidden=true;};
$('tview').onclick=e=>{if(e.target===$('tview'))closeTable();};
document.addEventListener('keydown',e=>{if(e.key==='Escape')closeTable();});
async function openTable(t){const v=$('tview-body');$('tview').hidden=false;
 v.innerHTML='<div class="loading"><span class="spin"></span><div>Loading '+esc(t)+'…</div></div>';
 try{const r=await fetch('/api/table/'+encodeURIComponent($('db').value)+'/'+encodeURIComponent(t));const d=await r.json();
  if(!r.ok)throw d.detail||r.status;
  v.innerHTML='<div class="modal-head"><div><h3>'+esc(d.table)+'</h3><div class="meta">'+d.total+' row(s)'+(d.total>d.data.length?' · showing the first '+d.data.length:'')+' · '+d.columns.length+' column(s)</div></div><button class="ghost" id="tclose">Close ✕</button></div>'+tableHtml(d.columns,d.data);
  $('tclose').onclick=closeTable;}
 catch(e){v.innerHTML='<div class="modal-head"><h3>Could not open '+esc(t)+'</h3><button class="ghost" id="tclose">Close ✕</button></div><div class="err">'+esc(e)+'</div>';$('tclose').onclick=closeTable;}}

(async()=>{const dbs=await (await fetch('/api/databases')).json();
 $('db').innerHTML=dbs.map(d=>'<option'+(d==='concert_singer'?' selected':'')+'>'+esc(d)+'</option>').join('');
 $('db').onchange=loadSchema;loadSchema();})();

function rowsHtml(d){let h='';
 if(d.columns&&d.columns.length){
  if(d.data.length===1&&d.columns.length===1)h+='<div class="big">'+esc(d.data[0][0])+'</div>';
  h+='<div class="section"><span class="label">Result · '+d.data.length+' row(s)</span>'+tableHtml(d.columns,d.data)+'</div>';}
 if(d.preview_error)h+='<div class="err">Could not run this SQL: '+esc(d.preview_error)+'</div>';
 return h;}
let busy=false;
async function ask(){const q=$('q').value.trim();if(!q||busy)return;
 busy=true;$('go').disabled=true;$('mic').disabled=true;const t0=Date.now();
 const out=$('out');out.hidden=false;
 out.innerHTML='<div class="loading"><span class="spin"></span><div><b>Working on it…</b><div class="meta">Finding the right tables, writing SQL, running it and checking the result · <span id="elapsed">0s</span></div></div></div>';
 const tick=setInterval(()=>{const e=$('elapsed');if(e)e.textContent=Math.round((Date.now()-t0)/1000)+'s';},1000);
 try{const r=await fetch('/api/query',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({question:q,db_id:$('db').value})});
  const d=await r.json();let h;
  if(r.ok&&d.status==='success'){
   const meta=[d.cached?'⚡ cached':'⏱ '+d.seconds+'s','confidence '+d.confidence,d.iterations+' round(s)'].join(' · ');
   h='<div class="res-head"><span class="pill ok">✓ Answer found</span><span class="meta">'+meta+'</span></div><div class="q-echo">“'+esc(q)+'”</div>'
    +(d.check?'<div class="note">'+esc(d.check)+'</div>':'')+rowsHtml(d)
    +'<div class="section"><span class="label">SQL</span>'+sqlBlock(d.sql)+'</div>';}
  else{h='<div class="res-head"><span class="pill warn">⚠ No verified answer</span><span class="meta">'+esc(d.reason||d.detail||'unknown error')+(d.seconds?' · ⏱ '+d.seconds+'s':'')+'</span></div><div class="q-echo">“'+esc(q)+'”</div>';
   if(d.best_sql)h+='<div class="section"><span class="label">Best attempt (not verified)</span><div class="note">'+esc(d.best_reason||'')+'</div>'+sqlBlock(d.best_sql)+'</div>'+rowsHtml(d);}
  out.innerHTML=h;}
 catch(e){out.innerHTML='<div class="res-head"><span class="pill warn">Request failed</span></div><div class="err">'+esc(e)+'</div>';}
 clearInterval(tick);busy=false;$('go').disabled=false;$('mic').disabled=false;}
$('go').onclick=ask;
$('q').addEventListener('keydown',e=>{if(e.key==='Enter'&&(e.ctrlKey||e.metaKey)){e.preventDefault();ask();}});

// Voice: record in the browser, transcribe on the server, then ask.
let rec=null,stopTimer=null;
const setMic=on=>{$('mic').classList.toggle('rec',on);$('mic').textContent=on?'■ Stop':'🎤 Speak';};
$('mic').onclick=async()=>{
 if(rec&&rec.state==='recording'){rec.stop();return;}
 if(!navigator.mediaDevices||!window.MediaRecorder){$('timer').textContent='Voice needs a browser with microphone access over https or localhost.';return;}
 let stream;try{stream=await navigator.mediaDevices.getUserMedia({audio:true});}
 catch(e){$('timer').textContent='Microphone not available: '+e.message;return;}
 const chunks=[];rec=new MediaRecorder(stream);
 rec.ondataavailable=e=>{if(e.data.size)chunks.push(e.data);};
 rec.onstop=async()=>{stream.getTracks().forEach(t=>t.stop());clearTimeout(stopTimer);setMic(false);
  $('mic').disabled=true;$('timer').textContent='Turning speech into text…';
  try{const blob=new Blob(chunks,{type:rec.mimeType||'audio/webm'});
   const r=await fetch('/api/transcribe?db_id='+encodeURIComponent($('db').value),{method:'POST',headers:{'Content-Type':blob.type||'application/octet-stream'},body:blob});
   const d=await r.json();if(!r.ok)throw d.detail||r.status;
   if(!d.text){$('timer').textContent="Didn't catch that, please try again.";$('mic').disabled=false;}
   else{$('q').value=d.text;$('timer').textContent='';$('mic').disabled=false;ask();}}
  catch(e){$('timer').textContent='Voice failed: '+e;$('mic').disabled=false;}};
 rec.start();setMic(true);$('timer').textContent='Listening… click Stop when you are done.';
 stopTimer=setTimeout(()=>{if(rec.state==='recording')rec.stop();},30000);};
</script></body></html>"""


if __name__ == "__main__":
    # Hosts such as Hugging Face Spaces set PORT and need 0.0.0.0.
    port = int(os.getenv("PORT", os.getenv("AXIOM_PORT", "8765")))
    host = os.getenv("AXIOM_HOST", "127.0.0.1")
    print(f"{len(DATABASES)} databases ready -> http://{host}:{port}", flush=True)
    uvicorn.run(app, host=host, port=port)
