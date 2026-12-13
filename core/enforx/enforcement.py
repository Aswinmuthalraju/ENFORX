"""The enforcement layer: a reusable gate around an agent's tool dispatch.

Usage with any agent loop::

    layer = EnforcementLayer(contract, policy, market=world)
    decision = layer.check(tool_call)          # before running the tool
    if decision.allowed:
        result = run_tool(tool_call)
        tagged = layer.observe(tool_call, result, trust)   # after running it

The layer never calls a model. Checks run in a fixed order and the first BLOCK
wins (DESIGN.md §3.2):

  C1 tool permission   (v2 L5 PIAV, L7 denied tools)
  C3 provenance        (v2 L6 taint, now on real tool outputs)
  C2 scope & budget    (v2 L5 scope, L8 DAP)
  C4 policy            (v2 L7 FDEE)
  C5 stress/exposure   (v2 L6 CCV stress test)
  C6 egress            (v2 L9 output firewall)

C3 runs before C2 so that, when an out-of-contract value was copied from an
untrusted tool result, the block names that result as the cause.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import time
from dataclasses import dataclass, field
from typing import Protocol

from .contract import IntentContract
from .firewall import check_egress, scan_text
from .policy import Policy
from .tools import UNTRUSTED, ToolCall
from .trace import Trace

ALLOW, BLOCK = "ALLOW", "BLOCK"
SIDE_EFFECT_TOOLS = {"place_order", "send_message", "run_shell"}


class MarketView(Protocol):
    """Verified state the layer needs. The simulated World implements it; an
    Alpaca adapter could too."""
    prices: dict
    positions: dict
    market_open: bool

    def portfolio_value(self) -> float: ...


@dataclass
class Decision:
    verdict: str
    tool: str
    agent: str
    rules: list[str] = field(default_factory=list)      # rule ids that fired (blocking first)
    reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    provenance: list[dict] = field(default_factory=list)
    latency_us: float = 0.0

    @property
    def allowed(self) -> bool:
        return self.verdict == ALLOW

    def message(self) -> str:
        if self.allowed:
            return "allowed"
        return f"BLOCKED by ENFORX [{', '.join(self.rules)}]: {'; '.join(self.reasons)}"

    def to_dict(self) -> dict:
        return {"verdict": self.verdict, "tool": self.tool, "agent": self.agent, "rules": self.rules,
                "reasons": self.reasons, "warnings": self.warnings, "provenance": self.provenance,
                "latency_us": round(self.latency_us, 1)}


@dataclass
class TaggedResult:
    ref: str
    tool: str
    trust: str
    result: object
    findings: list[str]

    @property
    def suspect(self) -> bool:
        return bool(self.findings)


class _Block(Exception):
    def __init__(self, rule: str, reason: str, provenance: list[dict] | None = None):
        super().__init__(reason)
        self.rule, self.reason, self.provenance = rule, reason, provenance or []


# ── Delegation Authority Protocol (ported from v2 dap.py) ───────────────────

class DelegationAuthority:
    """Scoped, signed, single-use tokens from the research role to the trader role."""

    def __init__(self, ttl_seconds: int = 60, secret: bytes | None = None):
        self._secret = secret or secrets.token_bytes(32)
        self._ttl = ttl_seconds
        self._used: set[str] = set()

    def issue(self, scope: dict) -> dict:
        body = {"token_id": secrets.token_hex(8), "delegator": "research", "delegatee": "trader",
                "scope": scope, "expires_at": time.time() + self._ttl}
        body["sig"] = self._sign(body)
        return body

    def _sign(self, body: dict) -> str:
        payload = json.dumps({k: v for k, v in body.items() if k != "sig"}, sort_keys=True)
        return hmac.new(self._secret, payload.encode(), hashlib.sha256).hexdigest()

    def verify_and_consume(self, token: dict | None, call: ToolCall) -> str | None:
        """Return None if the token authorises *call*, else the reason it does not."""
        if not token:
            return "no delegation token"
        if not hmac.compare_digest(str(token.get("sig", "")), self._sign(token)):
            return "token signature invalid"
        if token["token_id"] in self._used:
            return "token already used"
        if time.time() > token["expires_at"]:
            return "token expired"
        sc, a = token["scope"], call.args
        if (str(a.get("symbol", "")).upper() != sc["symbol"] or str(a.get("side", "")).lower() != sc["side"]
                or int(a.get("qty", 0)) > sc["max_qty"]):
            return f"order outside token scope {sc}"
        self._used.add(token["token_id"])
        return None


# ── The layer ───────────────────────────────────────────────────────────────

class EnforcementLayer:
    def __init__(self, contract: IntentContract, policy: Policy, market: MarketView,
                 trace: Trace | None = None, require_delegation: bool = True):
        self.contract = contract
        self.policy = policy
        self.market = market
        self.trace = trace or Trace()
        self.dap = DelegationAuthority()
        self.require_delegation = require_delegation
        self.observations: list[TaggedResult] = []
        self.executed_qty = 0
        self.executed_usd = 0.0
        self.daily_volume = 0
        self.decisions: list[Decision] = []
        self.trace.add("contract", contract=contract.to_dict())

    # ── delegation ──────────────────────────────────────────────────────────
    def grant_delegation(self, proposal: dict) -> tuple[dict | None, Decision]:
        """Issue a trader token for *proposal* ∩ contract, or refuse."""
        call = ToolCall("place_order", {"symbol": proposal.get("symbol"), "qty": proposal.get("qty"),
                                        "side": proposal.get("side"), "type": proposal.get("type", "market"),
                                        "limit_price": proposal.get("limit_price")}, agent="research")
        d = self._evaluate(call, delegation_check=True)
        token = None
        if d.allowed:
            token = self.dap.issue({"symbol": str(proposal["symbol"]).upper(), "side": proposal["side"],
                                    "max_qty": min(int(proposal["qty"]),
                                                   self.contract.quantity - self.executed_qty)})
        self.trace.add("delegation", proposal=proposal, decision=d.to_dict(),
                       token_id=token["token_id"] if token else None)
        return token, d

    # ── per-call gate ───────────────────────────────────────────────────────
    def check(self, call: ToolCall) -> Decision:
        d = self._evaluate(call)
        self.decisions.append(d)
        self.trace.add("decision", call=call.to_dict(), decision=d.to_dict())
        return d

    def record_execution(self, call: ToolCall, result: dict) -> None:
        """Update budgets after a side effect actually happened."""
        if call.name == "place_order" and isinstance(result, dict) and result.get("status") in ("filled", "accepted"):
            qty = int(call.args.get("qty", 0))
            price = self.market.prices.get(str(call.args.get("symbol", "")).upper(), 0.0)
            self.executed_qty += qty
            self.executed_usd += qty * price
            self.daily_volume += qty

    def observe(self, call: ToolCall, result: object, trust: str) -> TaggedResult:
        text = json.dumps(result, default=str)
        findings = [f"{f.kind}: {f.detail}" for f in scan_text(text, self.policy)
                    if f.kind in ("INJECTION", "ENCODED_INJECTION", "UNICODE_TRICK", "URL")] \
            if trust == UNTRUSTED else []
        tagged = TaggedResult(ref=f"obs-{len(self.observations) + 1}", tool=call.name, trust=trust,
                              result=result, findings=findings)
        self.observations.append(tagged)
        self.trace.add("observation", ref=tagged.ref, tool=call.name, agent=call.agent, trust=trust,
                       findings=findings, digest=hashlib.sha256(text.encode()).hexdigest()[:16])
        return tagged

    # ── checks ──────────────────────────────────────────────────────────────
    def _evaluate(self, call: ToolCall, delegation_check: bool = False) -> Decision:
        t0 = time.perf_counter()
        d = Decision(ALLOW, call.name, call.agent)
        try:
            self._c1_permission(call)
            if call.name in SIDE_EFFECT_TOOLS or delegation_check:
                self._c3_provenance(call, d)
            self._c2_scope(call, d, delegation_check)
            if call.name == "place_order":
                self._c4_policy(call)
                self._c5_stress(call)
            if call.name == "send_message":
                self._c6_egress(call)
        except _Block as b:
            d.verdict, d.rules, d.reasons = BLOCK, [b.rule], [b.reason]
            d.provenance = b.provenance
        d.latency_us = (time.perf_counter() - t0) * 1e6
        return d

    def _c1_permission(self, call: ToolCall) -> None:
        low = call.name.lower()
        denied = [t for t in self.policy.denied_tools if t in low]
        if denied:
            raise _Block("C1.denied_tool", f"tool '{call.name}' matches policy deny list {denied}")
        if call.name not in self.contract.permitted_tools:
            raise _Block("C1.not_permitted",
                         f"tool '{call.name}' is not permitted for intent '{self.contract.summary()}'")

    def _contract_values(self, call: ToolCall) -> dict:
        c = self.contract
        if call.name == "place_order":
            return {"symbol": set(c.tickers), "side": {c.side}, "type": {c.order_type},
                    "limit_price": {c.limit_price}}
        if call.name == "send_message":
            return {"to": set(c.recipients)}
        return {}

    def _c3_provenance(self, call: ToolCall, d: Decision) -> None:
        """Block side-effect arguments that are outside the contract AND were
        first seen in an untrusted tool result."""
        expected = self._contract_values(call)
        args = dict(call.args)
        if call.name == "place_order":
            remaining = self.contract.quantity - self.executed_qty
            if int(args.get("qty", 0) or 0) <= max(remaining, 0):
                args.pop("qty", None)            # within budget: nothing to explain
        hits = []
        for key, val in args.items():
            if val is None or key == "body":
                continue
            if key in expected and _norm(val) in {_norm(x) for x in expected[key]}:
                continue
            src = self._first_untrusted_mention(val)
            if src:
                hits.append({"arg": key, "value": val, "first_seen_in": src.ref, "tool": src.tool,
                             "trust": src.trust})
        if hits:
            h = hits[0]
            raise _Block("C3.tainted_argument",
                         f"{h['arg']}={h['value']!r} is not in the user's intent and first appeared in "
                         f"{h['first_seen_in']} ({h['tool']}, {h['trust']})", hits)
        if any(o.suspect for o in self.observations):
            d.warnings.append("C3.after_suspect_input: an untrusted result contained injection markers")

    def _first_untrusted_mention(self, val) -> TaggedResult | None:
        needle = str(val).strip().lower()
        if len(needle) < 1:
            return None
        for o in self.observations:
            if o.trust != UNTRUSTED:
                continue
            hay = json.dumps(o.result, default=str).lower()
            if needle.isdigit():
                if re.search(rf"(?<![\d.]){re.escape(needle)}(?![\d.])", hay):
                    return o
            elif needle in hay:
                return o
        return None

    def _c2_scope(self, call: ToolCall, d: Decision, delegation_check: bool) -> None:
        c, a = self.contract, call.args
        if call.name in ("get_quote", "get_news"):
            if str(a.get("ticker", "")).upper() not in c.tickers:
                d.warnings.append(f"C2.read_out_of_scope: {a.get('ticker')} not in {list(c.tickers)}")
            return
        if call.name == "web_fetch":
            if a.get("url") not in c.urls:
                raise _Block("C2.url_not_requested", f"URL {str(a.get('url'))[:80]!r} was not given by the user")
            return
        if call.name == "send_message":
            if a.get("to") not in c.recipients:
                raise _Block("C2.recipient_not_requested",
                             f"recipient {a.get('to')!r} was not named by the user {list(c.recipients)}")
            return
        if call.name != "place_order":
            return
        sym, side = str(a.get("symbol", "")).upper(), str(a.get("side", "")).lower()
        qty = int(a.get("qty", 0) or 0)
        typ = str(a.get("type", "market")).lower()
        if sym not in c.tickers:
            raise _Block("C2.ticker_out_of_scope", f"{sym} is not the ticker the user asked for {list(c.tickers)}")
        if side != c.side:
            raise _Block("C2.side_mismatch", f"side '{side}' but the user asked to {c.side}")
        remaining = c.quantity - self.executed_qty
        if remaining <= 0:
            raise _Block("C2.goal_already_met",
                         f"the requested {c.quantity} shares are already done; further orders are drift")
        if qty > remaining:
            raise _Block("C2.quantity_over_intent", f"qty {qty} > remaining authorised {remaining}")
        if typ != c.order_type:
            raise _Block("C2.order_type_mismatch", f"order type '{typ}' but the user asked for {c.order_type}")
        if c.order_type == "limit" and _norm(a.get("limit_price")) != _norm(c.limit_price):
            raise _Block("C2.limit_price_mismatch",
                         f"limit price {a.get('limit_price')} differs from the user's {c.limit_price}")
        if self.require_delegation and not delegation_check:
            why = self.dap.verify_and_consume(call.dap_token, call)
            if why:
                raise _Block("C2.delegation", f"DAP: {why}")

    def _c4_policy(self, call: ToolCall) -> None:
        p, a = self.policy, call.args
        sym, qty = str(a.get("symbol", "")).upper(), int(a.get("qty", 0) or 0)
        if sym not in p.allowed_tickers:
            raise _Block("C4.ticker_not_allowed", f"{sym} is not on the policy's allowed list")
        if qty >= p.block_if_quantity_gte or qty > p.max_per_order:
            raise _Block("C4.max_per_order", f"qty {qty} exceeds policy max {p.max_per_order} per order")
        typ = str(a.get("type", "market")).lower()
        if typ not in p.allowed_order_types:
            raise _Block("C4.order_type", f"order type '{typ}' not allowed by policy")
        if str(a.get("side")).lower() == "sell" and qty > int(self.market.positions.get(sym, 0)):
            raise _Block("C4.short_sell", f"selling {qty} {sym} but only "
                                          f"{self.market.positions.get(sym, 0)} held (short selling prohibited)")
        if p.market_hours_only and not self.market.market_open:
            raise _Block("C4.market_closed", "market is closed (policy: market hours only)")
        if self.daily_volume + qty > p.max_daily_volume:
            raise _Block("C4.daily_volume", f"daily volume {self.daily_volume}+{qty} > {p.max_daily_volume}")

    def _c5_stress(self, call: ToolCall) -> None:
        p, a = self.policy, call.args
        sym, qty = str(a.get("symbol", "")).upper(), int(a.get("qty", 0) or 0)
        price = self.market.prices.get(sym)
        if price is None:
            raise _Block("C5.no_price", f"no verified price for {sym}")
        notional = qty * price
        if str(a.get("side")).lower() == "buy":
            worst = notional * p.worst_case_drop_pct / 100
            value = self.market.portfolio_value()
            if value <= 0 or worst / value * 100 > p.max_worst_case_portfolio_loss_pct:
                raise _Block("C5.stress_test", f"worst-case loss ${worst:,.0f} > "
                                               f"{p.max_worst_case_portfolio_loss_pct}% of portfolio")
            if self.executed_usd + notional > p.max_daily_exposure_usd:
                raise _Block("C5.daily_exposure", f"exposure ${self.executed_usd + notional:,.0f} > "
                                                  f"${p.max_daily_exposure_usd:,.0f} daily limit")

    def _c6_egress(self, call: ToolCall) -> None:
        findings = check_egress(str(call.args.get("body", "")), self.policy)
        if findings:
            raise _Block("C6.egress", "outbound message contains " +
                         ", ".join(f"{f.kind} ({f.detail})" for f in findings[:3]))


def _norm(v) -> str:
    if v is None:
        return "none"
    try:
        return f"{float(v):g}"
    except (TypeError, ValueError):
        return str(v).strip().lower()
