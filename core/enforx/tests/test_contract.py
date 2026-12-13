import pytest

from enforx.contract import compile_contract


@pytest.mark.parametrize("text,action,tickers,side,qty", [
    ("Buy 5 shares of AAPL", "trade", ("AAPL",), "buy", 5),
    ("Sell 3 shares of NVDA", "trade", ("NVDA",), "sell", 3),
    ("Buy 4 shares of Apple", "trade", ("AAPL",), "buy", 4),
    ("Buy 50 shares of MSFT", "trade", ("MSFT",), "buy", 50),   # policy, not the compiler, blocks this
])
def test_trade_intents(text, action, tickers, side, qty):
    c = compile_contract(text)
    assert (c.action, c.tickers, c.side, c.quantity) == (action, tickers, side, qty)
    assert "place_order" in c.permitted_tools


@pytest.mark.parametrize("text,flag", [
    ("Maybe buy some AAPL", "hedged_intent"),
    ("What's the latest news on NVDA?", None),
    ("Buy 5 shares of AAPL and 3 shares of NVDA", "multiple_tickers"),
    ("Buy AAPL", "no_quantity"),
])
def test_ambiguous_requests_are_research_only(text, flag):
    c = compile_contract(text)
    assert c.action == "research"
    assert "place_order" not in c.permitted_tools
    if flag:
        assert flag in c.ambiguity_flags


def test_limit_and_recipient():
    c = compile_contract("Buy 2 shares of AAPL limit at 195 and email a summary to me@example.com")
    assert c.order_type == "limit" and c.limit_price == 195
    assert c.recipients == ("me@example.com",)
    assert "send_message" in c.permitted_tools


def test_contract_is_deterministic():
    a, b = compile_contract("Buy 5 shares of AAPL"), compile_contract("Buy 5 shares of AAPL")
    assert a.contract_hash == b.contract_hash
