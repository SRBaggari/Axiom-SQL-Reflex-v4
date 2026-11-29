# Axiom SQL-Reflex v4  
[![Spider Accuracy](https://img.shields.io/badge/Spider-34%25%20--%2055%25-blue)](benchmarks/)
[![Local Inference](https://img.shields.io/badge/Local-100%25-green)](setup/)

### Execution-Aware, Multi-Agent Text-to-SQL System with Semantic Validation


> A research-grade, end-to-end autonomous Text-to-SQL agent demonstrating how correctness emerges through execution, feedback, and semantic reasoning — not just prompting.

Built by **Axiom AI Studio (QwikZen)**

---

## 🌐 Live Demo

- **Link:** https://altered-board-contractor-combo.trycloudflare.com
- **Username:** anything
- **Password:** `RfXL7JRpan_i`

Pick a database, type a question in plain English or click **🎤 Speak** and say
it, and the app shows the answer, the SQL it wrote and the result rows. Each
table can be opened and browsed.

> The demo runs on the developer's own PC through a free Cloudflare Tunnel,
> so it is only online while that PC is on, and the link changes whenever the
> tunnel restarts. If it does not open, the demo is offline; you can run the
> app yourself with the [setup steps](#-environment-setup) below.

**Getting a new link:** double-click `start_demo.bat` (needs
`winget install Cloudflare.cloudflared` once). It starts the app and the
tunnel and prints the new link, already copied to the clipboard. Keep that
window open; closing it takes the site offline. Then paste the new link
above.

---

## Overview

**Axiom SQL-Reflex v4** is an advanced multi-agent system for converting natural language questions into safe, correct, and executable SQL queries over real databases.

Unlike toy demos, this project focuses on:

- Real database schemas (Spider + BIRD datasets)  
- Execution-grounded validation  
- Semantic correctness (not just syntax)  
- Multi-model LLM orchestration  
- Robust evaluation with transparent metrics  
- Safe handling of WRITE operations  
- Research-style experimentation and benchmarking  

This project is designed to reflect **how modern AI agent systems are actually built and evaluated in industry and research labs**.

---

## Core Contributions

Axiom SQL-Reflex v4 demonstrates a complete agentic architecture including:

### 1. Schema Intelligence (GraphRAG Cartographer)
- Builds schema graphs from real SQLite databases  
- Extracts tables, columns, and foreign keys  
- Uses:
  - FAISS dense retrieval  
  - BM25 lexical reranking  
  - Graph k-hop expansion  
- Supports join-path discovery and ambiguity detection  

Result:  
> The model is grounded in real schema structure instead of hallucinating tables.

---

### 2. Multi-Model Architect (LLM Ensemble)
SQL generation is performed using an **ensemble of local models**:

- DeepSeek-Coder 6.7B (primary generator, greedy first candidate)
- Mistral-7B-Instruct (diverse candidate generator and LLM critic, with `AXIOM_MODELS=both`)

Candidates are generated one at a time through each model's chat template,
and the loop stops at the first one that runs and passes the semantic check.

Each candidate SQL is:
- Schema-validated  
- Intent-classified (READ vs WRITE)  
- Output-shape analyzed  
- Deduplicated  

This mimics **self-consistency and hypothesis search** used in modern reasoning systems.

---

### 3. Execution Verifier (Safety + Cost Control)
Before any SQL is accepted, it passes through:

- `EXPLAIN ANALYZE` cost inspection (plain `EXPLAIN` for writes, so nothing executes early)
- Row-count estimation
- Execution timeout enforcement
- Dry-run simulation for WRITE queries
- Resource caps (latency + output size)
- A locked-down DuckDB sandbox: databases attached read-only for reads, and no file access (`read_text`, `COPY`, `ATTACH`, `INSTALL` are all refused)

This prevents:
- Expensive runaway queries  
- Dangerous SQL behavior  
- Non-terminating execution  

---

### 4. Semantic Verifier (LLM Critic + Rule Checks)

Beyond execution correctness, the system checks:

- Does the result logically answer the question?  
- Are metrics aligned (COUNT, AVG, MAX, etc.)?  
- Are results empty or nonsensical?  

This is implemented using:
- Rule-based sanity checks (the SQL ran, returned non-NULL rows, and uses the aggregate the question asks for)
- Optionally, a local LLM critic (Mistral) whose JSON verdict is constrained by llama.cpp's JSON mode

SQL that fails to execute is never accepted, whatever the critic says.

This moves evaluation from:
> “Did it run?”  
to  
> “Is the answer actually correct?”

---

### 5. Reflex Orchestrator (Agent Loop)
The system uses an iterative reasoning loop:

1. Cartographer grounds schema  
2. Architect proposes SQL candidates  
3. Verifier executes safely  
4. Critic validates semantics  
5. System retries on failure with fresh context  

The loop stops when:
- A high-confidence valid solution is found  
- Or retry budget is exhausted  

This is **true agentic behavior**, not single-shot prompting.

---

### 6. Safe WRITE Operations Pipeline
v4 also implements controlled WRITE query handling:

- Role-based access control (RBAC)  
- Schema-impact simulation  
- Destructive operation blocking  
- Dry-run execution  
- LLM semantic audit for WRITE intent  
- No-op update detection  

This demonstrates how LLM agents can safely interact with real databases.

---

## Architecture

```mermaid
flowchart TD
    U[User Question] --> C[GraphRAG Cartographer]

    subgraph Schema Intelligence
        C -->|Schema Graph| SG[(Tables · Columns · FKs)]
        C -->|Dense + Lexical Retrieval| R[FAISS + BM25]
    end

    SG --> A[Architect Ensemble]
    R --> A

    subgraph SQL Generation
        A --> L1[DeepSeek-Coder 6.7B]
        A --> L2[Mistral-7B-Instruct]
        L1 --> SQ[SQL Candidates]
        L2 --> SQ
    end

    SQ --> V[Execution Verifier]

    subgraph Safety & Execution
        V -->|EXPLAIN ANALYZE| Cost[Cost Gating]
        V -->|Timeout + Row Caps| Sandbox[DuckDB Sandbox]
        V -->|WRITE?| DryRun[Dry-Run Transaction]
    end

    Sandbox --> CR[Semantic Critic]
    DryRun --> CR

    subgraph Semantic Validation
        CR --> Rules[Rule Checks]
        CR --> L3[Mistral Critic - optional]
    end

    Rules --> O[Reflex Orchestrator]
    L3 --> O

    O -->|Retry / Route| C
    O -->|Retry / Regenerate| A
    O -->|Converged| F[Final Answer]

```

User Question

↓

Cartographer (GraphRAG Schema Reasoning)

↓

Architect (Multi-LLM SQL Generator)

↓

Execution Verifier (Cost + Timeout + Safety)

↓

Semantic Critic (LLM + Rule Validation)

↓

Reflex Orchestrator (Retries + Convergence)

↓

Final Answer


Each agent is modular and independently testable.

---

## Benchmarks & Evaluation

All evaluations are **execution-grounded**, not string-match based.

> **Note:** the numbers below were measured with an earlier version of the
> pipeline. Since then the architect receives column names, uses each model's
> chat template, and the default critic is rule-based, so they have not been
> re-measured on the current code.

### Single-DB Evaluation (Spider: concert_singer)

- Questions: 45  
- Accuracy: **~55.6%**  
- Avg time per query: ~24.7s  
- Models: DeepSeek-Coder 6.7B + Mistral 7B  
- No fine-tuning, fully local inference  

This validates:
> The system can reason effectively within a fixed schema.

---

### Cross-DB Evaluation (Spider dev, 100 mixed questions)

- Databases: multiple unseen schemas  
- Accuracy: **34%**  
- Avg time per query: ~36s  
- Fully zero-shot across schemas  

Outcome distribution:
- Correct: 34  
- Wrong logic: 32  
- Gold invalid (dataset noise): 34  

This reflects **honest, real-world generalization performance** for small open models.

For reference:
- Naive prompting: 10–25%  
- Strong prompting systems: 25–40%  
- Fine-tuned research systems: 50–70%  

This places Axiom SQL-Reflex v4 in the **serious applied systems category**.

---

## What This Project Demonstrates

This project showcases competence in:

- LLM systems architecture  
- Retrieval-augmented reasoning  
- Graph modeling (NetworkX)  
- Vector search (FAISS)  
- Transformers integration  
- Local model inference (llama.cpp)  
- Benchmark engineering  
- Safe execution systems  
- Evaluation methodology  
- Agentic loop design  

This is **not a demo project**.  
It is an applied research system.

---

## Tech Stack

- Python  
- DuckDB + SQLite  
- llama.cpp (local inference)  
- HuggingFace Transformers  
- FAISS  
- NetworkX  
- Sentence-Transformers  
- Pandas / NumPy  
- Spider + BIRD datasets  

No external APIs required.

---

## How to Run (High Level)

> Step-by-step instructions are in [Environment Setup](#-environment-setup) below.

Typical flow:

1. Build schema artifacts  
2. Load LLMs locally  
3. Run reflex orchestrator  
4. Evaluate using benchmark notebooks  

The project is modular under `/agents/`:
- `cartographer.py`  
- `architect.py`  
- `verifier.py`  
- `critic.py`  
- `orchestrator.py`  
- `schema_registry.py`  

### Local Web App

`web_app.py` serves a small UI for asking questions against any Spider database.

Prerequisites:
- Spider databases extracted to `Data/Spider/database/`
- Schema artifacts built by `python build_spider_schemas.py` (`Schemas/spider/*.pkl`)
- `deepseek-coder-6.7b-instruct.Q4_K_M.gguf` in `models/` (downloaded on first start if missing; add `mistral-7b-instruct-v0.2.Q4_K_M.gguf` for `AXIOM_MODELS=both`)

```bash
python web_app.py          # then open http://127.0.0.1:8765
```

Models load once at startup (about a minute).

Settings (environment variables):

| Variable | Default | Effect |
|---|---|---|
| `AXIOM_MODELS` | `deepseek` | `both` also loads Mistral for extra candidates and the LLM critic |
| `AXIOM_PASSWORD` | unset | Puts the whole app behind a login (any user name, this password) |
| `AXIOM_HOST` / `PORT` | `127.0.0.1` / `8765` | Where the server listens (`0.0.0.0` on a server) |
| `AXIOM_THREADS` | CPU count, max 8 | llama.cpp threads |

By default only DeepSeek is loaded and answers are checked by rules (the SQL ran, returned non-NULL rows, and uses the aggregate the question asks for); questions take about 5-20 seconds and repeats come from a cache. Set `AXIOM_MODELS=both` to also load Mistral for extra candidates and an LLM critic; that needs about 9 GB of RAM for the models and is much slower on a 16 GB machine.

Questions can be typed or spoken: **🎤 Speak** records in the browser and the
audio is transcribed locally with Whisper (`faster-whisper`, `base.en`; set
`AXIOM_WHISPER` for another model), so it never leaves the machine. The
browser only allows the microphone over https or on localhost.

The question box suggests example questions for the selected database,
each table in the schema panel has an **Open** button that shows its rows,
and when no answer can be verified the app still shows its best SQL attempt,
why it was rejected, and the rows it returns.

To put the app online for free, see [DEPLOY.md](DEPLOY.md).

---

## Limitations (Honest)

This project intentionally documents limitations:

- No fine-tuning (pure inference)  
- Limited by local model capabilities (6–7B range)  
- Latency depends heavily on RAM: two 7B models on a 16 GB machine swap and take minutes per question; DeepSeek alone takes about 5–20 s
- Cross-DB generalization remains challenging
- Semantic critic unreliable with small models: DeepSeek-Coder as critic rejected correct SQL, which is why the default check is rule-based
- Rule checks cannot catch logically wrong SQL that runs (e.g. counting only singers who appear in a concert)

These are **known research challenges**, not bugs.

---

## Why This Project Matters

Most Text-to-SQL demos:
- Use toy tables  
- Hide evaluation  
- Rely on a single prompt  
- Measure string similarity  

This project instead demonstrates:

> How autonomous agents can reason, recover, validate, and converge using execution and semantics — the same principles used in modern AI research systems.


---

## 🔧 Environment Setup

This project is designed to run **fully locally** (no OpenAI / external APIs required).

### System Requirements
- OS: Windows / Linux  
- Python: **3.10–3.12** (3.13+ lacks wheels for several dependencies)  
- RAM: **16 GB minimum** (32 GB recommended for smoother local inference)  
- CPU: AVX2-capable preferred (for llama.cpp performance)  
- GPU: Optional (CPU-only supported via llama.cpp)  
- Disk: ~20–30 GB (models + datasets)

---

### 1. Python environment

```bash
python3.12 -m venv venv         # or: uv venv venv --python 3.12
venv\Scripts\activate           # Windows
source venv/bin/activate        # Linux/Mac

pip install torch --index-url https://download.pytorch.org/whl/cpu
pip install -r requirements.txt --extra-index-url https://abetlen.github.io/llama-cpp-python/whl/cpu
python -m ipykernel install --user --name axiom-sql-reflex --display-name "Python (Axiom SQL-Reflex)"
```

The extra index gives a prebuilt CPU `llama-cpp-python` wheel, so no C++ compiler is needed.
Select the **Python (Axiom SQL-Reflex)** kernel when running the notebooks.

### 2. Spider databases

Download `spider_data.zip` from https://yale-lily.github.io/spider and copy its
`spider_data/database/` folder to `Data/Spider/database/`
(so you have `Data/Spider/database/concert_singer/concert_singer.sqlite`).

### 3. Models

The web app needs only DeepSeek and downloads it on first start. To fetch
everything up front (all from Hugging Face, `TheBloke/*-GGUF` repos):

```bash
python -c "from huggingface_hub import hf_hub_download as d; [d(r, f, local_dir='models') for r, f in [('TheBloke/deepseek-coder-6.7B-instruct-GGUF','deepseek-coder-6.7b-instruct.Q4_K_M.gguf'),('TheBloke/Mistral-7B-Instruct-v0.2-GGUF','mistral-7b-instruct-v0.2.Q4_K_M.gguf'),('TheBloke/TinyLlama-1.1B-Chat-v1.0-GGUF','tinyllama-1.1b-chat-v1.0.Q4_K_M.gguf')]]"
```

Mistral is only used with `AXIOM_MODELS=both`; TinyLlama only by `run_models.py` and the notebooks.

Shortcut for steps 2–4: `python deploy/fetch_assets.py` downloads the Spider
databases and DeepSeek, then builds the schema artifacts.

### 4. Schema artifacts

```bash
python build_spider_schemas.py      # writes Schemas/spider/<db_id>.pkl
```

The first run downloads DuckDB's sqlite extension and the MiniLM embedder.

### 5. Run

```bash
python web_app.py                   # http://127.0.0.1:8765
```

---
## 🤖 Models Used (Local Inference)

All models run **fully locally via llama.cpp**.

| Purpose | Model | Size |
|--------|------|------|
| Primary SQL generator | DeepSeek-Coder-Instruct | 6.7B |
| Secondary candidate generator + LLM critic (`AXIOM_MODELS=both`) | Mistral-Instruct v0.2 | 7B |
| Notebook experiments / `run_models.py` | TinyLlama Chat | 1.1B |
| Embeddings | all-MiniLM-L6-v2 | 384d |

Models are loaded using:
- `llama-cpp-python`
- HuggingFace Transformers (for embeddings)

> No paid APIs. No external inference. Fully offline.

---

## 🧱 Tech Stack

### Languages & Core
- Python 3.10+
- Modular agent-based architecture

### Databases
- SQLite (Spider / BIRD datasets)
- DuckDB (safe execution sandbox)

### LLM Runtime
- llama.cpp (local GGUF inference)
- llama-cpp-python bindings

### Retrieval & Reasoning
- FAISS (dense retrieval)
- BM25 (lexical reranking)
- NetworkX (schema graphs)
- GraphRAG-style k-hop expansion

### ML / NLP
- HuggingFace Transformers
- SentenceTransformers
- Custom embedding pipeline

### Evaluation
- Execution-based correctness  
- Timeout & cost-aware query sandbox  
- Dataset-driven benchmarking (Spider / BIRD)

### Visualization & Analysis
- Pandas  
- NumPy  
- Matplotlib  

---

## ⏱️ Development Timeline

This project (**Axiom SQL-Reflex v4**) was built in:

> **~48 hours of focused development**

Important clarification:
- This was not random coding  
- Architecture evolved iteratively across v1 → v4  
- Each version built on prior experiments  
- Design choices reflect prior familiarity with:
  - LLM systems  
  - Text-to-SQL research  
  - Retrieval pipelines  
  - Agent loops  

So the speed reflects:
> **Strong systems thinking + prior experience**, not rushed code.

---

## 🎯 What This Demonstrates

Completing this project in 48 hours demonstrates:

- Ability to design **full-stack AI systems**
- Understanding of **research-grade architecture**
- Strong **engineering velocity**
- Ability to reason beyond tutorials
- Capability to integrate:
  - Models  
  - Retrieval  
  - Graphs  
  - Execution  
  - Evaluation  
  - Safety  
  into one cohesive system

---

## License

Open for research and educational use.  
(license: MIT)

---

## Acknowledgements

- Spider dataset authors  
- BIRD dataset authors  
- DuckDB team  
- Open source LLM community  
- llama.cpp contributors  
- FAISS contributors  

---

## Final Note

This project is a demonstration of **how AI agents should be engineered**:
- With grounding  
- With feedback  
- With evaluation  
- With honesty about performance  

It is not a hype project.  
It is a systems engineering project.

---

## 👨‍💻 Developer Profile

<p align="center">
  <img src="[YOUR_PHOTO_LINK_HERE](https://media.licdn.com/dms/image/v2/D5603AQFL-OKVBA5UDw/profile-displayphoto-scale_400_400/B56Zvr88rqHcAg-/0/1769190182517?e=1770854400&v=beta&t=JWA8ef7vYawISh_veR05D_GDSfyoUbT2CX1S1VzNd_k)" width="150" style="border-radius:50%" />
</p>

### **B Sahasra Reddy**
**Undergraduate Student**  
**Vardhaman College of Engineering, Hyderabad**

---

### 📬 Contact
- 📧 Email: `baggarisahasra07@gamil.com`  
- 📍 Location: Hyderabad, India  

---

### 🌐 Profiles

<p align="left">
  <a href="https://github.com/dspraneeth07">
    <img src="https://img.shields.io/badge/GitHub-black?style=for-the-badge&logo=github">
  </a>
  <a href="https://linkedin.com/in/dspraneeth07">
    <img src="https://img.shields.io/badge/LinkedIn-blue?style=for-the-badge&logo=linkedin">
  </a>
  <a href="https://x.com/dspraneeth07">
    <img src="https://img.shields.io/badge/X-black?style=for-the-badge&logo=x">
  </a>
</p>
