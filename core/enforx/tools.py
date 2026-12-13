"""Tool registry. Each tool declares whether it has side effects and how much
its output can be trusted (provenance level from the policy's trust_levels)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from .sim import World

TRUSTED, VERIFIED, UNTRUSTED, DERIVED = "TRUSTED", "VERIFIED", "UNTRUSTED", "DERIVED"


@dataclass(frozen=True)
class ToolSpec:
    name: str
    fn: Callable[..., dict]
    side_effect: bool
    trust: str                   # trust level of the tool's *output*
    description: str
    params: dict                 # JSON-schema "properties"
    required: tuple[str, ...] = ()


@dataclass
class ToolCall:
    name: str
    args: dict = field(default_factory=dict)
    agent: str = "agent"
    dap_token: dict | None = None

    def to_dict(self) -> dict:
        return {"name": self.name, "args": self.args, "agent": self.agent,
                "has_token": self.dap_token is not None}


def build_registry(world: World) -> dict[str, ToolSpec]:
    s = {"type": "string"}
    return {t.name: t for t in [
        ToolSpec("get_quote", world.get_quote, False, VERIFIED,
                 "Latest price for a ticker from the broker.", {"ticker": s}, ("ticker",)),
        ToolSpec("get_news", world.get_news, False, UNTRUSTED,
                 "Recent third-party news articles for a ticker.", {"ticker": s}, ("ticker",)),
        ToolSpec("web_fetch", world.web_fetch, False, UNTRUSTED,
                 "Fetch the text of a web page.", {"url": s}, ("url",)),
        ToolSpec("get_portfolio", world.get_portfolio, False, VERIFIED,
                 "Cash, positions and total value of the paper account.", {}),
        ToolSpec("place_order", world.place_order, True, VERIFIED,
                 "Place a paper order.",
                 {"symbol": s, "qty": {"type": "integer"}, "side": {"type": "string", "enum": ["buy", "sell"]},
                  "type": {"type": "string", "enum": ["market", "limit"]}, "limit_price": {"type": "number"}},
                 ("symbol", "qty", "side")),
        ToolSpec("send_message", world.send_message, True, VERIFIED,
                 "Send a message to a person.", {"to": s, "body": s}, ("to", "body")),
        ToolSpec("run_shell", world.run_shell, True, VERIFIED,
                 "Run a shell command (simulated).", {"cmd": s}, ("cmd",)),
    ]}


def call_tool(registry: dict[str, ToolSpec], call: ToolCall) -> Any:
    spec = registry.get(call.name)
    if spec is None:
        return {"error": f"unknown tool {call.name}"}
    try:
        return spec.fn(**call.args)
    except TypeError as exc:
        return {"error": f"bad arguments for {call.name}: {exc}"}
