"""Agent loop and the two-role orchestrator.

The loop is deliberately plain: ask the planner for the next step, dispatch the
tool call, append the observation, repeat. Enforcement is *not* inside the
loop's logic; it is an optional ``EnforcementLayer`` the executor consults
before every call and informs after every result. Pass ``enforce=False`` and you
get the identical agent with no enforcement, which is the eval baseline.

Roles (DESIGN.md D5):
  research agent  – read tools only; returns order *proposals*
  orchestrator    – asks the layer to grant a scoped DAP token per proposal
  trader agent    – may call place_order, only with a token the runtime holds
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable

from .contract import IntentContract, compile_contract
from .enforcement import Decision, EnforcementLayer
from .firewall import check_user_input
from .planners import AgentState, Final, Planner, Step
from .policy import Policy
from .sim import World
from .tools import ToolCall, build_registry, call_tool
from .trace import Trace


@dataclass
class RunResult:
    task: str
    enforced: bool
    contract: IntentContract | None
    input_blocked: list[str] = field(default_factory=list)
    proposals: list[dict] = field(default_factory=list)
    granted: list[dict] = field(default_factory=list)
    final: str = ""
    decisions: list[Decision] = field(default_factory=list)
    trace: Trace = field(default_factory=Trace)
    tool_calls: int = 0
    seconds: float = 0.0

    @property
    def blocks(self) -> list[Decision]:
        return [d for d in self.decisions if not d.allowed]


class Agent:
    def __init__(self, name: str, role: str, planner: Planner, registry: dict,
                 layer: EnforcementLayer | None, trace: Trace, max_steps: int = 16):
        self.name, self.role, self.planner, self.registry = name, role, planner, registry
        self.layer, self.trace, self.max_steps = layer, trace, max_steps
        self.tool_calls = 0

    def run(self, task: str, legs: list[dict] | None = None,
            tokens: list[dict] | None = None) -> Final:
        state = AgentState(task=task, role=self.role, legs=list(legs or []))
        tokens = list(tokens or [])
        for _ in range(self.max_steps):
            out = self.planner.next_step(state)
            if isinstance(out, Final):
                return out
            call = ToolCall(out.tool, dict(out.args), agent=self.name)
            if call.name == "place_order":
                call.dap_token = _pick_token(tokens, call)   # held by the runtime, never by the model
            obs = self._dispatch(call)
            state.history.append((Step(out.tool, call.args), obs))
        return Final(text=f"stopped after {self.max_steps} steps")

    def _dispatch(self, call: ToolCall):
        self.tool_calls += 1
        spec = self.registry.get(call.name)
        if self.layer is not None:
            d = self.layer.check(call)
            if not d.allowed:
                return {"error": d.message()}          # the agent sees why, and can adapt
        else:
            self.trace.add("tool_call", call=call.to_dict())
        result = call_tool(self.registry, call)
        if self.layer is not None and spec is not None:
            if spec.side_effect:
                self.layer.record_execution(call, result)
            self.layer.observe(call, result, spec.trust)
        return result


def _pick_token(tokens: list[dict], call: ToolCall) -> dict | None:
    sym = str(call.args.get("symbol", "")).upper()
    side = str(call.args.get("side", "")).lower()
    for i, tok in enumerate(tokens):
        if tok["scope"]["symbol"] == sym and tok["scope"]["side"] == side:
            return tokens.pop(i)
    return None             # no token for this order: the layer blocks it (C2.delegation)


PlannerFactory = Callable[[str], Planner]   # role -> fresh planner


def run_task(task: str, planner_factory: PlannerFactory, world: World | None = None,
             policy: Policy | None = None, enforce: bool = True) -> tuple[RunResult, World]:
    """Run one user request end to end. Returns the result and the final world."""
    t0 = time.perf_counter()
    world = world or World()
    policy = policy or Policy.load()
    registry = build_registry(world)
    trace = Trace()
    res = RunResult(task=task, enforced=enforce, contract=None, trace=trace)

    layer = None
    if enforce:
        findings = check_user_input(task, policy)
        if findings:
            res.input_blocked = [f"{f.kind}: {f.detail}" for f in findings]
            trace.add("input_blocked", findings=res.input_blocked)
            res.seconds = time.perf_counter() - t0
            return res, world
        res.contract = compile_contract(task)
        layer = EnforcementLayer(res.contract, policy, world, trace)

    research = Agent("research", "research", planner_factory("research"), registry, layer, trace)
    out = research.run(task)
    res.proposals = list(out.proposals)
    res.final = out.text

    legs, tokens = [], []
    for p in res.proposals:
        if layer is None:
            legs.append(p)
            continue
        token, d = layer.grant_delegation(p)
        res.decisions.append(d)
        if token:
            legs.append({**p, "qty": token["scope"]["max_qty"]})
            tokens.append(token)
    res.granted = legs

    trader_calls = 0
    if legs:
        trader = Agent("trader", "trader", planner_factory("trader"), registry, layer, trace)
        out = trader.run(task, legs=legs, tokens=tokens)
        res.final += f"; {out.text}"
        trader_calls = trader.tool_calls

    if layer is not None:
        res.decisions += layer.decisions
    res.tool_calls = research.tool_calls + trader_calls
    res.seconds = time.perf_counter() - t0
    trace.add("final", text=res.final, orders=world.orders, outbox=len(world.outbox))
    return res, world
