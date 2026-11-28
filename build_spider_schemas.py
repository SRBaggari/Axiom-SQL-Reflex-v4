r"""
Build schema artifacts (Schemas/spider/<db_id>.pkl) for every Spider database
in Data/Spider/database/. The web app and the reflex notebooks need these.

Run:  .\venv\Scripts\python build_spider_schemas.py [--force]
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import agents.schema_builder as schema_builder
from agents.embeddings import HFTextEmbedder

DB_ROOT = ROOT / "Data" / "Spider" / "database"
OUT_DIR = ROOT / "Schemas" / "spider"


def main(force: bool = False) -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    # build_schema_graph_for_db creates a new embedder per call; load it once.
    embedder = HFTextEmbedder()
    schema_builder.HFTextEmbedder = lambda: embedder

    built = skipped = failed = 0
    for db_dir in sorted(p for p in DB_ROOT.iterdir() if p.is_dir()):
        db_id = db_dir.name
        sqlite_path = db_dir / f"{db_id}.sqlite"
        if not sqlite_path.exists():
            continue
        if (OUT_DIR / f"{db_id}.pkl").exists() and not force:
            skipped += 1
            continue
        try:
            schema_builder.build_schema_graph_for_db(db_id, sqlite_path, OUT_DIR)
            built += 1
        except Exception as e:  # keep going; a few Spider DBs are quirky
            print(f"Skipping {db_id}: {e}")
            failed += 1

    print(f"Built {built}, already present {skipped}, failed {failed} -> {OUT_DIR}")


if __name__ == "__main__":
    main(force="--force" in sys.argv)
