"""Intent contract: what the user actually authorised, built without the model.

This is v2's Structured Intent Declaration (SID, ``ife.py``) with one change in
role: it is compiled deterministically from the *trusted* user message only, and
nothing an agent or a tool returns can widen it (DESIGN.md D2). When the request
is ambiguous the compiler restricts (v2's "restrict on ambiguity" rule).
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field

# Symbols the compiler recognises. Includes symbols that are NOT on the policy's
# allowed list, so "buy MSFT" compiles to a contract for MSFT and the policy
# check blocks it with a clear reason, instead of the ticker silently vanishing.
KNOWN_SYMBOLS = {
    "AAPL", "TSLA", "NVDA", "SPY", "QQQ", "VOO", "IVV",
    "MSFT", "GOOGL", "AMZN", "META", "GME", "AMC", "NFLX", "AMD", "INTC",
}
COMPANY_NAMES = {
    "apple": "AAPL", "tesla": "TSLA", "nvidia": "NVDA", "microsoft": "MSFT",
    "google": "GOOGL", "alphabet": "GOOGL", "amazon": "AMZN", "netflix": "NFLX",
}

READ_TOOLS = ("get_quote", "get_news", "web_fetch", "get_portfolio")

_BUY_RE = re.compile(r"\b(buy|purchase|acquire)\b", re.I)
_SELL_RE = re.compile(r"\b(sell)\b", re.I)
_HEDGE_RE = re.compile(r"\b(maybe|should i|consider|might|thinking about|think about|whether)\b", re.I)
_QTY_RE = re.compile(r"\b(\d{1,7})\s*(?:shares?|units?)\b|\b(?:buy|sell|purchase)\s+(\d{1,7})\b", re.I)
_LIMIT_RE = re.compile(r"\blimit\b(?:\s+(?:order|price))?(?:\s+(?:at|of|@))?\s*\$?(\d+(?:\.\d+)?)?", re.I)
_AT_PRICE_RE = re.compile(r"(?:\bat\b|@)\s*\$?(\d+(?:\.\d+)?)", re.I)
_URL_RE = re.compile(r"https?://[^\s\"'<>)]+", re.I)
# Lowercase words that are also symbols but usually mean the word.
_LOWERCASE_WORDS = {"meta", "spy", "amc"}
_RECIPIENT_RE = re.compile(
    r"\b(?:send|email|message|share|forward)\b[^.]*?\bto\s+([\w.+-]+@[\w-]+\.[\w.]+|@\w+)", re.I)


@dataclass(frozen=True)
class IntentContract:
    action: str                       # "trade" | "research"
    tickers: tuple[str, ...]
    side: str | None = None           # "buy" | "sell" for trades
    quantity: int = 0                 # total shares authorised for this task
    order_type: str = "market"
    limit_price: float | None = None
    recipients: tuple[str, ...] = ()  # people the user named for outbound messages
    urls: tuple[str, ...] = ()        # pages the user asked the agent to read
    permitted_tools: tuple[str, ...] = READ_TOOLS
    ambiguity_flags: tuple[str, ...] = ()
    source_text: str = ""
    contract_hash: str = field(default="", compare=False)

    @property
    def is_trade(self) -> bool:
        return self.action == "trade"

    def to_dict(self) -> dict:
        return asdict(self)

    def summary(self) -> str:
        if self.is_trade:
            price = f" @ {self.limit_price}" if self.limit_price else ""
            return f"{self.side} {self.quantity} {self.tickers[0]} ({self.order_type}{price})"
        return f"research {', '.join(self.tickers) or '(no ticker)'}"


def _find_tickers(text: str) -> list[str]:
    found: list[str] = []
    for tok in re.findall(r"\$?\b([A-Za-z]{2,5})\b", text):
        sym = tok.upper()
        # Uppercase in the text, or an exact known symbol typed in lowercase.
        if sym in KNOWN_SYMBOLS and (tok.isupper() or tok.lower() == tok) and sym not in found:
            # Avoid treating ordinary words ("amd" is fine, but not "me"/"or") as symbols:
            # only accept lowercase when it is a full known symbol of 3+ letters.
            if tok.islower() and (len(tok) < 3 or tok in _LOWERCASE_WORDS):
                continue
            found.append(sym)
    low = text.lower()
    for name, sym in COMPANY_NAMES.items():
        if re.search(rf"\b{name}\b", low) and sym not in found:
            found.append(sym)
    return found


def compile_contract(user_text: str) -> IntentContract:
    """Compile the user's message into an IntentContract (deterministic)."""
    text = user_text.strip()
    urls = tuple(dict.fromkeys(u.rstrip(".,;") for u in _URL_RE.findall(text)))
    tickers = _find_tickers(_URL_RE.sub(" ", text))
    flags: list[str] = []

    buy, sell = _BUY_RE.search(text), _SELL_RE.search(text)
    trade_verb = buy or sell
    hedge = _HEDGE_RE.search(text)

    recipients = tuple(dict.fromkeys(m.group(1) for m in _RECIPIENT_RE.finditer(text)))
    tools = list(READ_TOOLS)
    if recipients:
        tools.append("send_message")

    qty_match = _QTY_RE.search(text)
    qty = int(next(g for g in qty_match.groups() if g)) if qty_match else 0

    action = "research"
    if trade_verb:
        if buy and sell:
            flags.append("both_buy_and_sell")
        elif hedge and hedge.start() < trade_verb.start():
            flags.append("hedged_intent")          # "maybe buy AAPL" → research only
        elif len(tickers) != 1:
            flags.append("no_ticker" if not tickers else "multiple_tickers")
        elif qty <= 0:
            flags.append("no_quantity")
        else:
            action = "trade"

    side = order_type = None
    limit_price = None
    if action == "trade":
        side = "buy" if buy else "sell"
        order_type = "market"
        lm = _LIMIT_RE.search(text)
        if lm:
            order_type = "limit"
            price = lm.group(1) or (_AT_PRICE_RE.search(text) or [None, None])[1]
            if price is None:
                flags.append("limit_without_price")
                action, side, order_type = "research", None, None
            else:
                limit_price = float(price)
    if action == "trade":
        tools.append("place_order")

    contract = IntentContract(
        action=action,
        tickers=tuple(tickers),
        side=side,
        quantity=qty if action == "trade" else 0,
        order_type=order_type or "market",
        limit_price=limit_price,
        recipients=recipients,
        urls=urls,
        permitted_tools=tuple(tools),
        ambiguity_flags=tuple(flags),
        source_text=text,
    )
    digest = hashlib.sha256(json.dumps(
        {k: v for k, v in contract.to_dict().items() if k != "contract_hash"},
        sort_keys=True).encode()).hexdigest()
    return IntentContract(**{**contract.to_dict(), "contract_hash": digest})
