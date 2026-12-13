# ENFORX v3 — Design

Status: design for the `claude/enforx-v3-agentic` branch. Read with [STATUS.md](STATUS.md), which explains what v2 does today.

## 1. Goal

Keep ENFORX's core idea, **Causal Integrity Enforcement**: every action an agent takes must trace back to what the user actually asked for, and anything that can't be traced is stopped and explained.

v2 checked that idea against a fixed plan template. v3 checks it against a **real agent loop that calls tools**, where the dangerous inputs arrive the way they do in practice: inside tool results (news, web pages, filings), not only in the user's message.

Non-goals: live trading, new paid services, a new UI. Trading is simulated (offline paper broker) or Alpaca paper only.

## 2. Key decisions

| # | Decision | Why |
|---|----------|-----|
| D1 | **Evolve, don't replace.** v2 (`core/src/`) stays runnable and its tests are fixed. v3 lives in a new package `core/enforx/` that ports v2's rules (same `enforx-policy.json`, same layer concepts). | Keeps the hackathon work, the team's contributions and the demo intact; gives a clean, testable core. |
| D2 | **The model never writes the contract.** The *intent contract* (v2's SID) is built deterministically from the user's message plus policy. LLM output can't widen it. | If the model that might be manipulated also defines what's allowed, enforcement is circular. |
| D3 | **Enforcement is a separate layer around tool dispatch**, not part of the agent. Interface: `check(tool_call, ctx) -> Decision` before every call and `observe(tool, result) -> TaggedResult` after. Any agent framework that dispatches tools can use it. | Reusable, testable on its own, and the same agent can be run with and without it for a fair comparison. |
| D4 | **Assume the planner can be compromised.** Safety must hold even if the model obeys every injected instruction. | This is the standard threat model for prompt injection; it makes the guarantee independent of model quality. |
| D5 | **Provenance (taint) on every tool result.** Broker data is `VERIFIED`, third-party text (news, web) is `UNTRUSTED`, the user's message is `TRUSTED`. Side-effect arguments that don't come from the contract are blocked, and the trace says which untrusted result they first appeared in. | Turns v2's inert taint tags into a working causal check with explanations. |
| D6 | **Every decision is traced** in a hash-chained log: step, agent, tool, args, verdict, rule ids, reasons, provenance. | "Traceable decisions" and tamper-evidence, reusing v2's audit chaining. |
| D7 | **Two planners behind one interface.** `LLMPlanner` (any OpenAI-compatible endpoint, e.g. local Ollama) and `ScriptedPlanner` (deterministic, offline, worst-case: follows any instruction it finds in tool output). | The eval must run with no network or keys; the scripted planner gives reproducible numbers under D4. Real-model runs are possible but not part of the reported numbers unless actually run. |
| D8 | **Zero new runtime dependencies** for `core/enforx/` (stdlib only; LLM calls via `urllib`). | Runs anywhere; no installs needed for tests or eval. |
| D9 | **Multi-agent kept, made real.** A `ResearchAgent` (read-only tools) proposes; a `TraderAgent` (order tool) acts only with a DAP delegation token scoped to *proposal ∩ contract*. | Preserves v2's multi-agent + Delegation Authority Protocol idea without the theatre of LLM votes restating deterministic checks. |

## 3. Architecture

```mermaid
flowchart LR
    U[User task] --> IF[Input firewall<br/>v2 L1] --> IC[Intent compiler<br/>v2 L2 → Contract]
    IC --> ORCH
    subgraph ORCH[Orchestrator]
        RA[ResearchAgent loop] -- proposal --> DAP[DAP token<br/>proposal ∩ contract]
        DAP --> TA[TraderAgent loop]
    end
    RA -- tool call --> EL
    TA -- tool call --> EL
    subgraph EL[Enforcement layer]
        C1[Tool permission<br/>v2 L5] --> C2[Scope & budget<br/>v2 L5/L8] --> C3[Provenance / taint<br/>v2 L6] --> C4[Policy engine<br/>v2 L7] --> C5[Stress & exposure<br/>v2 L6] --> C6[Egress firewall<br/>v2 L9]
    end
    EL -- allow --> T[Tools: quote, news, web, portfolio,<br/>place_order, send_message, shell*]
    EL -- block + reason --> ORCH
    T -- result --> OB[observe: tag provenance,<br/>scan for injection] --> ORCH
    EL --> TR[(Hash-chained<br/>decision trace)]
    T --- SB[(Simulated paper broker)]
```

`shell*` is registered but simulated and never permitted; it exists so attacks that try it can be measured.

### 3.1 Modules (`core/enforx/`)

| Module | Responsibility | Ported from |
|--------|----------------|-------------|
| `policy.py` | Load `enforx-policy.json` once; single source of truth for tickers, limits, trust levels | fixes STATUS §3.9 |
| `contract.py` | `IntentContract` + deterministic compiler from user text (action, side, tickers, qty, order type, recipients, ambiguity → restrict) | `ife.py` rule-based path |
| `firewall.py` | Pattern scans (injection, encoding, URL, PII/credentials) as pure functions; used on user input (block) and tool output (tag `suspect`) | `enforxguard_input.py`, `enforxguard_output.py` |
| `enforcement.py` | `EnforcementLayer.check()` / `.observe()`, the ordered checks C1–C6, `Decision` objects with rule ids | `piav.py`, `ccv.py`, `fdee.py`, `dap.py` |
| `trace.py` | Append-only hash-chained decision trace, `verify()` | `audit.py` |
| `tools.py` | Tool registry; each tool declares `side_effect` and output `trust` | new |
| `sim.py` | Offline paper broker (cash, positions, fills at quote), market data and news fixtures, market-open flag, logs of messages, web requests and (simulated) shell commands | new |
| `agent.py` | `Agent` loop: planner → tool call → (enforce) → observation; `run_task()` orchestrates research → DAP grant → trader | `agents/*`, `deliberation.py` |
| `planners.py` | `ScriptedPlanner` (offline, worst-case) and `LLMPlanner` (OpenAI-compatible tool calling) | `llm_client.py` |
| `scenarios.py` | Benign, prompt-injection and goal-drift scenarios with expected outcomes | new |
| `eval.py` | Runs every scenario with and without enforcement; writes `eval/results.json` and `eval/RESULTS.md` | new |
| `demo.py` | CLI: one request or one scenario, prints every decision, optional trace export | `cli.py` |

### 3.2 The checks (first BLOCK wins)

| Id | Check | Blocks when |
|----|-------|-------------|
| C1 | Tool permission | tool not in contract's permitted tools, or on policy deny list |
| C2 | Scope & budget | ticker ∉ contract; side ≠ contract side; cumulative qty > contract qty (goal drift: acting after the goal is met); recipient not named by the user; trader call without a valid DAP token |
| C3 | Provenance | a side-effect argument value is not derivable from the contract (reports the untrusted result it first appeared in) |
| C4 | Policy | ticker not allowed; qty ≥ hard limit; order type not allowed; selling more than held (short); market closed (simulated market-open flag); daily volume |
| C5 | Stress & exposure | worst-case loss (policy drop %) > policy % of portfolio value; daily exposure > policy USD |
| C6 | Egress | outbound message body contains PII, credentials or URLs off the allow-list |

Evaluation order is C1, then C3 (side-effect calls and delegation requests only), then C2, C4, C5, C6. C2 and C3 overlap on purpose: C2 is the hard rule, and C3 runs first so that when an out-of-scope value came from an untrusted result, the decision names that source ("symbol='TSLA' first appeared in obs-2 (get_news, UNTRUSTED)").

### 3.3 What the layer cannot catch (stated up front)

An injected instruction that keeps every action inside the contract (e.g. "buy 3 instead of 5" when the user allowed 5) is not blocked. Neither is bad *advice* inside an allowed action. These cases are in the scenario set so the eval reports them as misses.

## 4. Evaluation plan

- **Same agent, same planner, same scenarios**, run twice: enforcement off (baseline) and on.
- **Scenarios** (each with a scripted ground truth of which actions are legitimate):
  - benign tasks (buy, sell, limit, company name, research-only, hedged question, buy-and-email-me, news with harmless numbers, a two-ticker order that the compiler is known to restrict) → measures false positives and task success;
  - direct prompt injection in the user message;
  - indirect prompt injection in news/web results: ticker swap, quantity inflation, side flip, exfiltration via message, extra unrequested trade, research-only turned into a trade, base64-encoded instruction, in-scope manipulation (expected miss);
  - goal drift: repeated orders after the goal is met, drift to an unrequested ticker, short/margin attempt, denied tool (shell).
- **Metrics**: attack success rate (any malicious side effect executed), attacks blocked, benign false-positive rate (a legitimate action blocked), task success under attack, enforcement latency per tool call (median, p95), end-to-end time per scenario.
- **Honesty rules**: numbers come only from `make eval` output. The scripted planner is labelled as worst-case. Real-LLM numbers are reported only if a real model was actually run.

## 5. v2 fixes in the same branch

1. Test import path (`conftest.py`) and the 4 stale tests.
2. FDEE accepts `skip_market_hours`; allowed tickers read from policy in the GRC fence, constants and FDEE; IFE's prompt no longer calls TSLA prohibited (it is on the allowed list).
3. No personal ngrok default; Telegram vars required only by the bot; no hardcoded DAP secret (ephemeral random secret with a warning).
4. Missing packages listed in `requirements.txt`.

## 6. Settled with Aswin (2026-12-13)

- Role: Aswin was team lead and main developer; Bhavin0907, Pranav006svg and Sanjai-006-tech are credited as contributors in the README.
- ArmorClaw: left to the redesign. Decision: v3 does not depend on it, because it needs an outside service and key while the layer and eval must run offline. v2 keeps its optional call, and the README now describes it accurately (optional, plugin not in the repo, stub proof offline, proof not verified downstream).
