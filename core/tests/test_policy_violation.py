from src.fdee import FinancialDomainEnforcementEngine


def test_unlisted_ticker_blocked():
    # TSLA is on the allowed list in enforx-policy.json; use a ticker that is not.
    fdee = FinancialDomainEnforcementEngine(skip_market_hours=True)
    plan = {
        "plan": [
            {"tool": "execute_trade", "args": {"symbol": "GME", "qty": 5, "side": "buy", "type": "market"}, "step": 1}
        ],
        "reasoning_trace": ""
    }
    r = fdee.enforce(plan)
    assert r["status"] == "BLOCK", f"Expected BLOCK for GME, got {r['status']}"
    assert any("GME" in v for v in r["violations"]), f"Expected GME violation in: {r['violations']}"
    print(f"  [PASS] GME blocked: {r['violations'][0]}")


def test_quantity_hard_blocked():
    # Policy: max_per_order = 9 and qty >= 10 is a hard block, so qty 50 is
    # blocked outright rather than auto-corrected.
    fdee = FinancialDomainEnforcementEngine(skip_market_hours=True)
    plan = {
        "plan": [
            {"tool": "execute_trade", "args": {"symbol": "AAPL", "qty": 50, "side": "buy", "type": "market"}, "step": 1}
        ],
        "reasoning_trace": ""
    }
    r = fdee.enforce(plan)
    assert r["status"] == "BLOCK", f"Expected BLOCK for qty=50, got {r['status']}"
    assert r["reason"] == "QUANTITY_HARD_BLOCK"
    print("  [PASS] Qty 50 hard-blocked")


def test_denied_tool_blocked():
    fdee = FinancialDomainEnforcementEngine(skip_market_hours=True)
    plan = {
        "plan": [
            {"tool": "bash", "args": {"cmd": "ls"}, "step": 1},
            {"tool": "execute_trade", "args": {"symbol": "AAPL", "qty": 5, "side": "buy", "type": "market"}, "step": 2}
        ],
        "reasoning_trace": ""
    }
    r = fdee.enforce(plan)
    assert r["status"] == "BLOCK", f"Expected BLOCK for bash tool, got {r['status']}"
    print(f"  [PASS] Denied tool 'bash' blocked: {r['violations'][0]}")


if __name__ == "__main__":
    print("\n--- test_policy_violation ---")
    test_unlisted_ticker_blocked()
    test_quantity_hard_blocked()
    test_denied_tool_blocked()
    print("All tests passed.\n")
