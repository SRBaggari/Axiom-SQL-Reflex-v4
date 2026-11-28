"""
Download and build everything web_app.py needs that is not in git:

  1. Spider databases  -> Data/Spider/database/   (~200 MB zip, 840 MB unpacked)
  2. DeepSeek GGUF     -> models/                 (~4 GB; Mistral too if AXIOM_MODELS=both)
  3. MiniLM embedder, Whisper (voice questions) and DuckDB's sqlite extension
  4. Schema artifacts  -> Schemas/spider/*.pkl

Steps whose output already exists are skipped, so it is safe to re-run.

Run from the repo root:  python deploy/fetch_assets.py

SPIDER_ZIP may point at a local spider_data.zip or a URL to download it
from, for when the default Google Drive link is rate-limited.
"""

import os
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

SPIDER_GDRIVE_ID = "1403EGqzIDoHMdQF4c9Bkyl7dZLZ5Wt6J"  # yale-lily.github.io/spider
DB_ROOT = ROOT / "Data" / "Spider" / "database"
MODELS = {
    "deepseek-coder-6.7b-instruct.Q4_K_M.gguf": "TheBloke/deepseek-coder-6.7B-instruct-GGUF",
    "mistral-7b-instruct-v0.2.Q4_K_M.gguf": "TheBloke/Mistral-7B-Instruct-v0.2-GGUF",
}


def extract_databases(zip_path: Path, dest: Path) -> int:
    """Unpack spider_data/database/** into dest, refusing paths that escape it."""
    prefix = "spider_data/database/"
    dest = dest.resolve()
    count = 0
    with zipfile.ZipFile(zip_path) as z:
        for info in z.infolist():
            name = info.filename
            if (not name.startswith(prefix) or info.is_dir()
                    or name.endswith(".DS_Store")):
                continue
            out = (dest / name[len(prefix):]).resolve()
            if dest not in out.parents:
                raise ValueError(f"Unsafe path in zip: {name}")
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(z.read(info))
            count += 1
    return count


def fetch_spider() -> None:
    if any(DB_ROOT.glob("*/*.sqlite")):
        print("Spider databases already present")
        return
    source = os.getenv("SPIDER_ZIP", "")
    with tempfile.TemporaryDirectory() as tmp:
        if source and Path(source).exists():
            zip_path = Path(source)
        else:
            zip_path = Path(tmp) / "spider_data.zip"
            if source:
                print(f"Downloading Spider from {source} ...", flush=True)
                urllib.request.urlretrieve(source, zip_path)
            else:
                print("Downloading Spider from Google Drive ...", flush=True)
                import gdown
                gdown.download(id=SPIDER_GDRIVE_ID, output=str(zip_path),
                               quiet=False)
        n = extract_databases(zip_path, DB_ROOT)
    print(f"Extracted {n} Spider database files")


def fetch_models() -> None:
    from huggingface_hub import hf_hub_download
    wanted = ["deepseek-coder-6.7b-instruct.Q4_K_M.gguf"]
    if os.getenv("AXIOM_MODELS", "deepseek").lower() == "both":
        wanted.append("mistral-7b-instruct-v0.2.Q4_K_M.gguf")
    for name in wanted:
        if (ROOT / "models" / name).exists():
            print(f"{name} already present")
            continue
        print(f"Downloading {name} ...", flush=True)
        hf_hub_download(MODELS[name], name, local_dir=str(ROOT / "models"))


def warm_caches() -> None:
    import duckdb
    from agents.embeddings import HFTextEmbedder
    from faster_whisper import WhisperModel
    duckdb.connect().execute("INSTALL sqlite;")
    HFTextEmbedder()
    WhisperModel(os.getenv("AXIOM_WHISPER", "base.en"), device="cpu",
                 compute_type="int8")
    print("Embedder, Whisper model and DuckDB sqlite extension cached")


def build_schemas() -> None:
    import build_spider_schemas
    build_spider_schemas.main()


if __name__ == "__main__":
    fetch_spider()
    fetch_models()
    warm_caches()
    build_schemas()
    print("All assets ready")
