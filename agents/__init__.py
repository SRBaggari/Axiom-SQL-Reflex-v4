"""
Import shim: the notebooks and agent modules import `agents.*`, but the code
lives in Axiom_SQL_Reflex/Agents (with embeddings.py one level up).
Point this package's search path at both so those imports resolve.
"""
from pathlib import Path

_PKG = Path(__file__).resolve().parent.parent / "Axiom_SQL_Reflex"
__path__ = [str(_PKG / "Agents"), str(_PKG)]
