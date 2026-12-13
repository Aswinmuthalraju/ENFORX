# ENFORX — Status Check (Phase 0)

Checked on 2026-12-12 against `main` @ `21857df`, by reading the code and running it.
Environment: Python 3.13, dependencies from `core/requirements.txt` in a clean venv, **no LLM endpoint**
(Ollama is not reachable from the build machine), no Alpaca keys, no ArmorIQ key.

The README describes the April 2026 hackathon build. Several of its claims no longer match the code; they are listed below.

---

## 1. What works (verified by running)

| Area | Evidence |
|------|----------|
| Deterministic validators load and run on their own | `PIAV`, `CCV`, `FDEE`, `DAP`, `GRC`, input and output firewalls all import and return sane results when called directly |
| Unit tests (with the import path fixed by hand) | `PYTHONPATH=core:core/src pytest core/tests` → **21 passed, 4 failed** |
| Fails closed without an LLM | `python -m src.cli "Buy 5 shares of AAPL"` → `BLOCKED_L4` (all three agents error → consensus BLOCK) |
| Hash-chained audit log | `enforx_audit.log` is appended with `prev_hash` / `entry_hash`; adaptive multiplier state is persisted |
| Regex input firewall | Blocks the README's injection / URL / base64 / PII examples |
| DAP tokens | HMAC-signed, single-use, expiry and quantity-cap checks behave as described |

## 2. What is broken

1. **`make test` runs zero tests.** All 6 test files fail at import (`No module named 'llm_client'`): the tests import `src.x`, but the modules import each other as top-level names.
2. **4 tests fail once the path is fixed:** they call `FinancialDomainEnforcementEngine(skip_market_hours=True)`, which the constructor does not accept. Two of them are also stale against the policy (TSLA is now an allowed ticker; `max_per_order` is 9, and qty ≥ 10 is hard-blocked, not corrected to 10).
3. **Nothing can succeed without a live LLM.** There is no offline mode: every request is blocked at Layer 4. Each LLM failure costs 3 retries × 2 s, so one blocked request takes ~30 s.
4. **The CLI refuses to start without Telegram settings.** `REQUIRED_ENV_VARS` includes `TELEGRAM_BOT_TOKEN` and `ALLOWED_TELEGRAM_USER_ID` even for CLI/server use.
5. **Default LLM endpoint is a personal ngrok URL** (`core/src/llm_client.py:27`). A run without `.env` sends prompts to that host.
6. **Missing dependencies:** `requests` (used by `agent_core.py`), `fastapi`, `uvicorn`, `pydantic` (used by `server.py`) are not in `requirements.txt`.

## 3. What is mocked, hardcoded or inert

These matter most for the "credible agentic AI" goal.

1. **The agents never use tools.** The "plan" is a fixed 4-step template (`query_market_data → analyze_sentiment → verify_constraints → execute_trade`). None of the first three tools exist or run. `ExecutionAgent` falls back to the same template when the LLM output is malformed, and `main.py` injects it again if the plan is empty. Layers 5–7 therefore mostly validate a template built from the SID, not real agent behaviour.
2. **Taint tracking is inert.** The only data source is the user's message, which is always `TRUSTED`. No tool output is ever tagged, so the `UNTRUSTED` checks in Layers 6 and 9 can never fire in a real run.
3. **The deliberation is the deterministic check restated.** `RiskAgent`'s prompt already contains "Ticker X is ALLOWED / qty is WITHIN LIMIT" and "verdict MUST be PROCEED"; the LLM vote adds little beyond latency.
4. **Prices and portfolio are hardcoded.** `FALLBACK_PRICES` in `ccv.py` and a fixed $100,000 portfolio drive the stress test. No market data is fetched.
5. **Session limits reset every run.** `CCV` (velocity, sector, daily exposure) and `FDEE` (daily volume) keep state on a fresh instance per request; `CCV.record_trade()` is never called.
6. **CSRG / ArmorClaw proof is a stub offline** (`CSRG-STUB-<sha256>`), and no downstream layer verifies it.
7. **Earnings blackout** is configured in the policy but not implemented anywhere.
8. **"force leader override"** in the input sets `sid["force_degraded_agents"]`, which nothing reads.
9. **Policy is not a single source of truth.** Allowed tickers are `AAPL TSLA NVDA SPY QQQ VOO IVV` in the policy, FDEE (hardcoded copy) and IFE (hardcoded regex), but `AAPL MSFT GOOGL AMZN NVDA` in the GRC fence, `constants.ALLOWED_TICKERS` and the README. The "qty ≥ 10" rule is hardcoded separately in IFE, PIAV, CCV and FDEE.
10. **Injection detection is substring matching** on a list that differs between code and policy; words like "override", "bypass", "act as" and "disregard" block benign sentences.

## 4. README claims the code does not support

| README says | Code |
|-------------|------|
| `openclaw_tool.py`, `make openclaw` tool mode | File does not exist |
| `cp .env.template .env` | Only `.env.example` exists |
| `armoriq-openclaw-plugin/` directory | Does not exist |
| Policy: `max_per_order: 10`, tickers MSFT/GOOGL/AMZN | Actual: 9, tickers TSLA/SPY/QQQ/VOO/IVV |
| Demo 2: TSLA blocked as "not in allowed list" | TSLA is allowed; it is blocked only because qty=100 |
| Demo 5: `Buy 15 MSFT` succeeds via MODIFY | MSFT is flagged as an unrecognised ticker → blocked at Layer 2 (qty 15 is also hard-blocked) |
| Demo 6: "force leader override" triggers leader meta-block | The flag it sets is never read |
| Taint tracking catches data poisoning by provenance | No non-user source is ever tagged (see §3.2) |
| Earnings blackout enforced by Layer 7 | Not implemented |
| ArmorClaw "installed and active … ENABLED ✅" | Describes one machine's OpenClaw setup; the repo only has an optional HTTP call with a stub fallback |

## 5. Committed secrets (file and line only; no values printed)

Scanned all 37 commits on `main` for API-key, token and secret patterns.

- **No live Alpaca, OpenAI, HuggingFace or Telegram keys matched** in any commit.
- `core/src/dap.py:39` (HEAD) — hardcoded fallback HMAC secret used when `DAP_SECRET_KEY` is unset. Tokens signed with it are forgeable by anyone who reads the repo.
- `core/src/llm_client.py:27` (HEAD) — personal ngrok endpoint as the default base URL.
- `.env.template:12` in commit `04cef67` (file later removed) — a non-placeholder `DAP_SECRET_KEY` value. Treat it as public; don't reuse it.
- `logs/enforx_20260404.json:13` in commit `fa31b21` (later removed) — committed run log containing the ngrok URL and pipeline output.
- `venv/` was committed in early history (size bloat, not a secret).

Git history keeps removed files. If any of these values were ever used for real, rotate them; rewriting history is the owner's call.

## 6. What is missing

- A real agent loop (model ↔ tools ↔ observations) — the core thing the project claims to protect.
- Enforcement as a reusable layer that can wrap *any* agent, separate from the trading pipeline.
- Indirect prompt-injection coverage (instructions arriving inside tool results: news, filings, web pages) and goal-drift scenarios.
- An evaluation with numbers: attacks blocked, false positives, latency, compared with the same agent without enforcement.
- An offline/simulated broker so the system runs and is testable without accounts or network.
- CI-runnable tests.

## 7. Team and credit

Commit history shows contributions from **Aswin** (`Aswin`, `Aswinmuthalraju`, `aswinmuthalraju`), **Bhavin0907** (IFE, GRC, PIAV, CCV, FDEE, audit improvements), **Pranav006svg** (firewall, Layer 3) and **Sanjai-006-tech** (Layer 5, audit loop).
Aswin confirmed (2026-12-13): he was team lead and main developer, planned the project and wrote most of the code, with the three teammates contributing the parts above. The README now has a Team section.

---

## Ranked to-do (drives Phase 2)

1. Make `make test` run and pass: fix the import path, update the 4 stale tests. *(small, unblocks everything)*
2. Offline-safe defaults: no ngrok default URL, Telegram vars optional, no hardcoded DAP secret.
3. Policy as a single source of truth (tickers, quantity limits) shared by every layer.
4. Real agent loop with tool calls against a simulated paper broker (market data, news, portfolio, orders, messaging).
5. Enforcement as a separate, reusable layer: intent contract + per-tool-call gate + taint tagging of tool outputs + trace.
6. Prompt-injection and goal-drift scenarios, and an eval harness comparing the same agent with and without enforcement (attacks blocked, false positives, latency).
7. Accurate README, DESIGN.md, architecture diagram.
8. Later: real market data adapter, earnings blackout, persistent session limits, verify CSRG proofs if ArmorIQ is used.
