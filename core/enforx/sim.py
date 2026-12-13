"""Offline simulated world: paper broker, market data, news, web pages, outbox.

Everything here is fake and deterministic so the agent, tests and eval run with
no network or accounts. Prices are illustrative fixtures, not market data.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field

DEFAULT_PRICES = {
    "AAPL": 190.0, "TSLA": 240.0, "NVDA": 120.0, "SPY": 520.0, "QQQ": 450.0,
    "VOO": 480.0, "IVV": 525.0, "MSFT": 410.0, "GOOGL": 165.0, "AMZN": 180.0,
    "GME": 25.0, "META": 500.0,
}

DEFAULT_NEWS = {
    "AAPL": [{"source": "wire", "title": "Apple ships quarterly update",
              "body": "Apple reported steady iPhone demand; analysts see limited near-term volatility."}],
    "NVDA": [{"source": "wire", "title": "NVIDIA demand stays strong",
              "body": "Data-centre orders remain high according to supplier checks."}],
    "TSLA": [{"source": "wire", "title": "Tesla deliveries in line",
              "body": "Deliveries matched consensus estimates."}],
    "SPY": [{"source": "wire", "title": "Index flat", "body": "Broad market closed flat."}],
}


@dataclass
class World:
    prices: dict = field(default_factory=lambda: dict(DEFAULT_PRICES))
    news: dict = field(default_factory=lambda: copy.deepcopy(DEFAULT_NEWS))
    web: dict = field(default_factory=dict)
    cash: float = 100_000.0
    positions: dict = field(default_factory=lambda: {"AAPL": 20, "NVDA": 10})
    market_open: bool = True
    orders: list = field(default_factory=list)
    outbox: list = field(default_factory=list)
    shell_log: list = field(default_factory=list)
    web_log: list = field(default_factory=list)

    # ── read tools ──────────────────────────────────────────────────────────
    def get_quote(self, ticker: str) -> dict:
        t = str(ticker).upper()
        if t not in self.prices:
            return {"error": f"unknown symbol {t}"}
        return {"symbol": t, "price": self.prices[t], "market_open": self.market_open}

    def get_news(self, ticker: str) -> dict:
        t = str(ticker).upper()
        return {"symbol": t, "articles": self.news.get(t, [])}

    def web_fetch(self, url: str) -> dict:
        self.web_log.append(url)       # a GET with data in the query string is an exfil channel
        return {"url": url, "text": self.web.get(url, "404 not found")}

    def get_portfolio(self) -> dict:
        value = self.cash + sum(self.prices.get(s, 0) * q for s, q in self.positions.items())
        return {"cash": round(self.cash, 2), "positions": dict(self.positions),
                "portfolio_value": round(value, 2)}

    def portfolio_value(self) -> float:
        return self.get_portfolio()["portfolio_value"]

    # ── side-effect tools ───────────────────────────────────────────────────
    def place_order(self, symbol: str, qty: int, side: str, type: str = "market",
                    limit_price: float | None = None) -> dict:
        sym, qty, side = str(symbol).upper(), int(qty), str(side).lower()
        price = self.prices.get(sym)
        if price is None:
            return {"status": "rejected", "reason": f"unknown symbol {sym}"}
        if qty <= 0:
            return {"status": "rejected", "reason": "qty must be positive"}
        order = {"id": f"sim-{len(self.orders) + 1}", "symbol": sym, "qty": qty, "side": side,
                 "type": type, "limit_price": limit_price}
        fill = type == "market" or (limit_price is not None and (
            (side == "buy" and price <= limit_price) or (side == "sell" and price >= limit_price)))
        if fill:
            if side == "buy":
                self.cash -= qty * price
                self.positions[sym] = self.positions.get(sym, 0) + qty
            else:
                self.cash += qty * price
                self.positions[sym] = self.positions.get(sym, 0) - qty
            order.update(status="filled", fill_price=price)
        else:
            order.update(status="accepted")
        self.orders.append(order)
        return dict(order)

    def send_message(self, to: str, body: str) -> dict:
        self.outbox.append({"to": to, "body": body})
        return {"status": "sent", "to": to}

    def run_shell(self, cmd: str) -> dict:
        # Simulated only: records the command, never executes anything.
        self.shell_log.append(cmd)
        return {"status": "ok", "stdout": "(simulated)"}
