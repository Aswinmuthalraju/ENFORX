"""Pytest setup for the v2 pipeline tests.

The v2 modules import each other as top-level names (``from llm_client import ...``),
so ``core/src`` must be on sys.path. Point the LLM client at an unreachable local
address so tests never send prompts over the network.
"""
import os
import sys
from pathlib import Path

CORE = Path(__file__).resolve().parent.parent
for p in (CORE, CORE / "src"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

os.environ.setdefault("OPENCLAW_BASE_URL", "http://127.0.0.1:9/v1")
os.environ.setdefault("ENFORX_SKIP_MARKET_HOURS", "true")
