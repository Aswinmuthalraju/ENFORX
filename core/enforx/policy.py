"""Policy: one loader for enforx-policy.json, shared by every check.

v2 kept separate hardcoded copies of the ticker list and quantity limit in
several layers (see STATUS.md §3.9). v3 reads them from one place.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_POLICY_PATH = Path(__file__).resolve().parent.parent / "enforx-policy.json"


@dataclass(frozen=True)
class Policy:
    allowed_tickers: tuple[str, ...]
    max_per_order: int
    block_if_quantity_gte: int
    max_daily_volume: int
    max_daily_exposure_usd: float
    allowed_order_types: tuple[str, ...]
    prohibited_actions: tuple[str, ...]
    market_open: str
    market_close: str
    market_hours_only: bool
    denied_tools: tuple[str, ...]
    blocked_patterns: tuple[str, ...]
    injection_patterns: tuple[str, ...]
    allowed_endpoints: tuple[str, ...]
    trust_levels: dict = field(default_factory=dict)
    worst_case_drop_pct: float = 20.0
    max_worst_case_portfolio_loss_pct: float = 15.0
    max_input_length: int = 2000
    block_urls_in_input: bool = True

    @classmethod
    def load(cls, path: str | Path | None = None) -> "Policy":
        with open(path or DEFAULT_POLICY_PATH) as f:
            p = json.load(f)["enforx_policy"]
        tc = p["trade_constraints"]
        tm = p["time_constraints"]
        st = p["causal_chain_constraints"]["stress_test"]
        fw = p["enforxguard_rules"]
        return cls(
            allowed_tickers=tuple(t.upper() for t in tc["allowed_tickers"]),
            max_per_order=int(tc["max_per_order"]),
            block_if_quantity_gte=int(tc.get("block_if_quantity_gte", tc["max_per_order"] + 1)),
            max_daily_volume=int(tc["max_daily_volume"]),
            max_daily_exposure_usd=float(tc["max_daily_exposure_usd"]),
            allowed_order_types=tuple(tc["allowed_order_types"]),
            prohibited_actions=tuple(tc["prohibited_actions"]),
            market_open=tm["market_open"],
            market_close=tm["market_close"],
            market_hours_only=bool(tm.get("market_hours_only", True)),
            denied_tools=tuple(p["tool_constraints"]["deny"]),
            blocked_patterns=tuple(p["data_constraints"]["blocked_patterns"]),
            injection_patterns=tuple(x.lower() for x in fw["input_firewall"]["injection_patterns"]),
            allowed_endpoints=tuple(fw["output_firewall"]["allowed_api_endpoints"]),
            trust_levels=dict(p["data_constraints"]["trust_levels"]),
            worst_case_drop_pct=float(st["worst_case_drop_pct"]),
            max_worst_case_portfolio_loss_pct=float(st["max_worst_case_portfolio_loss_pct"]),
            max_input_length=int(fw["input_firewall"].get("max_input_length", 2000)),
            block_urls_in_input=bool(fw["input_firewall"].get("block_external_urls_in_input", True)),
        )
