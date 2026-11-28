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


PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Axiom SQL-Reflex</title>
<style>
:root{--bg:#f7f7f5;--card:#fff;--fg:#1d1d1b;--muted:#6b6b66;--line:#e2e2dc;--accent:#2f5bd3;--ok:#1e7a46;--bad:#b3261e}
@media (prefers-color-scheme:dark){:root{--bg:#161615;--card:#1f1f1d;--fg:#ececea;--muted:#9a9a94;--line:#33332f;--accent:#7c9cff;--ok:#5cc58b;--bad:#ff8a80}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.5 system-ui,sans-serif}
main{max-width:960px;margin:0 auto;padding:32px 16px}
h1{font-size:22px;margin:0 0 4px}p.sub{color:var(--muted);margin:0 0 24px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:18px;margin-bottom:16px}
label{font-size:13px;color:var(--muted);display:block;margin-bottom:6px}
select,textarea{width:100%;font:inherit;color:var(--fg);background:var(--bg);border:1px solid var(--line);border-radius:8px;padding:10px}
textarea{min-height:80px;resize:vertical}.row{display:grid;grid-template-columns:240px 1fr;gap:16px}
@media (max-width:640px){.row{grid-template-columns:1fr}}
button{margin-top:12px;background:var(--accent);color:#fff;border:0;border-radius:8px;padding:10px 18px;font:inherit;cursor:pointer}
button:disabled{opacity:.5;cursor:wait}
button.open{margin:0 6px 2px 0;padding:1px 8px;font-size:12px;border-radius:6px}
#mic{background:var(--card);color:var(--accent);border:1px solid var(--accent)}
#mic.rec{background:var(--bad);color:#fff;border-color:var(--bad)}
.tables div{margin-bottom:4px}
pre{background:var(--bg);border:1px solid var(--line);border-radius:8px;padding:12px;overflow:auto;white-space:pre-wrap;margin:8px 0 0}
.tables{font-size:13px;color:var(--muted);max-height:180px;overflow:auto}.tables b{color:var(--fg)}
.status{font-weight:600}.ok{color:var(--ok)}.bad{color:var(--bad)}.meta{color:var(--muted);font-size:13px}
.scroll{overflow:auto;max-height:420px;margin-top:10px}table{border-collapse:collapse;width:100%;font-size:13px}
th,td{border-bottom:1px solid var(--line);padding:6px 10px;text-align:left;white-space:nowrap}th{position:sticky;top:0;background:var(--card)}
</style></head><body><main>
<h1>Axiom SQL-Reflex v4</h1>
<p class="sub">Ask a question in plain English. Local models generate SQL, run it safely and check the answer. Runs on CPU, so each question can take a few minutes.</p>
<div class="card"><div class="row">
<div><label for="db">Database</label><select id="db"></select>
<div class="tables" id="tables" style="margin-top:10px"></div></div>
<div><label for="q">Question</label><textarea id="q" placeholder=""></textarea>
<button id="go">Generate SQL</button> <button id="mic" type="button" title="Ask your question by voice">🎤 Speak</button> <span class="meta" id="timer"></span></div>
</div></div>
<div class="card" id="tview" hidden></div>
<div class="card" id="out" hidden></div>
<script>
const $=id=>document.getElementById(id);
const esc=s=>String(s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
async function loadSchema(){const s=await (await fetch('/api/schema/'+$('db').value)).json();
 $('tables').innerHTML=Object.entries(s).map(([t,c])=>'<div><button class="open" data-t="'+esc(t)+'">Open</button><b>'+esc(t)+'</b>('+c.map(esc).join(', ')+')</div>').join('');
 $('tables').querySelectorAll('button.open').forEach(b=>b.onclick=()=>openTable(b.dataset.t));
 $('tview').hidden=true;
 const ex=await (await fetch('/api/examples/'+$('db').value)).json();
 $('q').placeholder=ex.length?'e.g. '+ex[Math.floor(Math.random()*ex.length)]:'Ask a question about this database';}
async function openTable(t){const v=$('tview');v.hidden=false;v.innerHTML='<span class="meta">Loading '+esc(t)+'…</span>';
 try{const r=await fetch('/api/table/'+encodeURIComponent($('db').value)+'/'+encodeURIComponent(t));const d=await r.json();
  if(!r.ok)throw d.detail||r.status;
  v.innerHTML='<div class="status">'+esc(d.table)+' <button class="open" id="tclose">Close</button></div><div class="meta">'+d.total+' row(s)'+(d.total>d.data.length?', showing the first '+d.data.length:'')+'</div>'
   +'<div class="scroll"><table><tr>'+d.columns.map(c=>'<th>'+esc(c)+'</th>').join('')+'</tr>'+d.data.map(r=>'<tr>'+r.map(x=>'<td>'+esc(x)+'</td>').join('')+'</tr>').join('')+'</table></div>';
  $('tclose').onclick=()=>v.hidden=true;v.scrollIntoView({behavior:'smooth',block:'nearest'});}
 catch(e){v.innerHTML='<div class="status bad">Could not open '+esc(t)+'</div><div class="meta">'+esc(e)+'</div>';}}
(async()=>{const dbs=await (await fetch('/api/databases')).json();
 $('db').innerHTML=dbs.map(d=>'<option'+(d==='concert_singer'?' selected':'')+'>'+esc(d)+'</option>').join('');
 $('db').onchange=loadSchema;loadSchema();})();
$('go').onclick=async()=>{const q=$('q').value.trim();if(!q)return;
 $('go').disabled=true;const t0=Date.now();const tick=setInterval(()=>$('timer').textContent='Working… '+Math.round((Date.now()-t0)/1000)+'s',1000);
 const out=$('out');out.hidden=false;out.innerHTML='<span class="meta">Running the agent pipeline…</span>';
 try{const r=await fetch('/api/query',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({question:q,db_id:$('db').value})});
  const d=await r.json();let h;
  const rows=()=>{let t='';
   if(d.columns&&d.columns.length)t+='<label style="margin-top:12px">Result · '+d.data.length+' row(s)</label><div class="scroll"><table><tr>'+d.columns.map(c=>'<th>'+esc(c)+'</th>').join('')+'</tr>'+d.data.map(r=>'<tr>'+r.map(v=>'<td>'+esc(v)+'</td>').join('')+'</tr>').join('')+'</table></div>';
   if(d.preview_error)t+='<div class="meta bad">Could not run this SQL: '+esc(d.preview_error)+'</div>';return t;};
  if(d.status==='success'){h='<div class="status ok">Answer found</div><div class="meta">confidence '+d.confidence+' · '+d.iterations+' iteration(s) · '+(d.cached?'cached':d.seconds+'s')+(d.check?'<br>'+esc(d.check):'')+'</div><label style="margin-top:12px">SQL</label><pre>'+esc(d.sql)+'</pre>'+rows();}
  else{h='<div class="status bad">No verified answer</div><div class="meta">'+esc(d.reason||d.detail||'unknown error')+(d.seconds?' · '+d.seconds+'s':'')+'</div>';
   if(d.best_sql)h+='<label style="margin-top:12px">Best attempt (not verified) · '+esc(d.best_reason||'')+'</label><pre>'+esc(d.best_sql)+'</pre>'+rows();}
  out.innerHTML=h;}catch(e){out.innerHTML='<div class="status bad">Request failed</div><div class="meta">'+esc(e)+'</div>';}
 clearInterval(tick);$('timer').textContent='';$('go').disabled=false;};
// Voice: record in the browser, transcribe on the server, then ask.
let rec=null,stopTimer=null;
$('mic').onclick=async()=>{
 if(rec&&rec.state==='recording'){rec.stop();return;}
 if(!navigator.mediaDevices||!window.MediaRecorder){$('timer').textContent='Voice needs a browser with microphone access over https or localhost.';return;}
 let stream;try{stream=await navigator.mediaDevices.getUserMedia({audio:true});}
 catch(e){$('timer').textContent='Microphone not available: '+e.message;return;}
 const chunks=[];rec=new MediaRecorder(stream);
 rec.ondataavailable=e=>{if(e.data.size)chunks.push(e.data);};
 rec.onstop=async()=>{stream.getTracks().forEach(t=>t.stop());clearTimeout(stopTimer);
  $('mic').textContent='🎤 Speak';$('mic').classList.remove('rec');$('mic').disabled=true;
  $('timer').textContent='Turning speech into text…';
  try{const blob=new Blob(chunks,{type:rec.mimeType||'audio/webm'});
   const r=await fetch('/api/transcribe?db_id='+encodeURIComponent($('db').value),{method:'POST',headers:{'Content-Type':blob.type||'application/octet-stream'},body:blob});
   const d=await r.json();if(!r.ok)throw d.detail||r.status;
   if(!d.text){$('timer').textContent="Didn't catch that, please try again.";}
   else{$('q').value=d.text;$('timer').textContent='';$('go').click();}}
  catch(e){$('timer').textContent='Voice failed: '+e;}
  $('mic').disabled=false;};
 rec.start();$('mic').textContent='■ Stop';$('mic').classList.add('rec');
 $('timer').textContent='Listening… click Stop when you are done.';
 stopTimer=setTimeout(()=>{if(rec.state==='recording')rec.stop();},30000);};
</script></main></body></html>"""


if __name__ == "__main__":
    # Hosts such as Hugging Face Spaces set PORT and need 0.0.0.0.
    port = int(os.getenv("PORT", os.getenv("AXIOM_PORT", "8765")))
    host = os.getenv("AXIOM_HOST", "127.0.0.1")
    print(f"{len(DATABASES)} databases ready -> http://{host}:{port}", flush=True)
    uvicorn.run(app, host=host, port=port)
