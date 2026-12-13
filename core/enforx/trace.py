"""Append-only, hash-chained decision trace (ported from v2 ``audit.py``).

Each entry stores the previous entry's hash, so editing or deleting any entry
breaks ``verify()``.
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

GENESIS = "GENESIS"


class Trace:
    def __init__(self) -> None:
        self.entries: list[dict] = []
        self._prev = GENESIS

    def add(self, kind: str, **data) -> dict:
        entry = {"seq": len(self.entries), "ts": round(time.time(), 6), "kind": kind, **data,
                 "prev_hash": self._prev}
        entry = json.loads(json.dumps(entry, default=str))   # snapshot: later mutation can't alter it
        body = json.dumps(entry, sort_keys=True, default=str)
        entry["hash"] = hashlib.sha256(body.encode()).hexdigest()
        self._prev = entry["hash"]
        self.entries.append(entry)
        return entry

    def verify(self) -> bool:
        prev = GENESIS
        for e in self.entries:
            if e["prev_hash"] != prev:
                return False
            body = {k: v for k, v in e.items() if k != "hash"}
            if hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest() != e["hash"]:
                return False
            prev = e["hash"]
        return True

    def write_jsonl(self, path: str | Path) -> None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w") as f:
            for e in self.entries:
                f.write(json.dumps(e, default=str) + "\n")

    def decisions(self) -> list[dict]:
        return [e for e in self.entries if e["kind"] == "decision"]
