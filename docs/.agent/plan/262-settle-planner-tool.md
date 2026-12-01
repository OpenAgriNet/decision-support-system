# #262: settle each ask after discovery

Part of epic #261 (ask state). Merged as #192. Step 4 (speed check) not run yet.

## Problem

Today `run_turn` (`turn.py`) runs, beside moderation:

intent → place lookup → **settle** → **discover (settled asks only)**

The text journey (#263) will grow settlement. It needs a home in the planner
stage first, and it should run after discovery.

## Target

`run_turn`, still beside moderation:

intent → place lookup → **discover (every ask)** → **settle**

- **Settle runs after discovery**, still in `turn.py`, beside moderation.
  Its step lives in `orchestration/settlement.py`. It is not in the planner.
  #263 dropped the planner `settle` tool idea: intent reads the values.
- **Discovery stays in `turn.py`.** It now searches every ask, not only the
  settled ones.
- **The planner agent still sees only settled asks.** `run_turn` narrows
  discovery to the settled asks before it returns, so the planner, the form
  offer and the "nobody serves" reply never see an unsettled one.
- **The planner never gets an unsettled ask**, so `select` never sees one.
  No guard in `select` is needed.

### What changes for the farmer

Nothing. Same answers, same questions. Every step runs beside moderation, as
today.

### What it costs

- An unsettled ask now costs a provider search (a registry lookup, not a
  provider call). This drops ADR-0023's rule that an unsettled ask is never
  searched. The new ADR records it.
- The search runs beside moderation, so turn time should not change. Step 4
  checks it.

### Why discovery first

To confirm with the card owner. Likely: settlement in #263 can use what
discovery found (who serves the ask, which form), instead of reading the
packs a second time.

## Out of scope

- LLM settlement (reading a slot from the farmer's words). #263.
- A `settle` tool for the model. #263.
- Form inputs as slots. Stored session state.

## Steps

One step at a time. Each step: test first, then code, full suite green,
review, one commit.

### Step 1: move settle out of `turn.py`

Pure move. Order unchanged. No new test.

- `src/dss/orchestration/settlement.py` gets `settle_each_ask(intent, turn, *, settle_asks)`
  (the `settlement` span) and its helpers, moved from `turn.py`:
  `settlement_attributes` (now private), `_wait_of`, `_slot_state`, `_settled_asks` (now `settled_asks_of`).
- `turn.py` calls it where it called `_settle`.
- Existing `test_turn.py` and span tree tests stay green. Change imports only.

### Step 2: discover every ask, then settle; keep only settled asks' discovery

- Tests first, changing the ones that own this rule in `test_turn.py`:
  - `test_discovery_searches_only_settled_asks` →
    `test_discovery_searches_every_ask_before_settlement`.
  - `test_a_settled_ask_keeps_its_id` →
    `test_only_the_settled_asks_discovery_goes_on`.
  - `test_nothing_settled_skips_discovery` →
    `test_nothing_settled_leaves_no_discovery`.
- Test first (tier 1): `DiscoveryResult.narrowed_to(ask_ids)` keeps the named
  asks and every event.
- `turn.py`: `_discover(intent.asks)`, then `settle_each_ask`, then narrow
  discovery to the settled asks. `TurnResult.discovery` keeps its meaning
  (settled asks only), so the orchestrator does not change.

### Step 3: docs

- `docs/ADR/0027-settle-each-ask-after-discovery.md` (proposed): settle runs
  after discovery; discovery searches every ask; the
  planner gets only settled asks. Amends ADR-0023.
- ADR-0023: "Amended by: ADR-0027" line.
- `docs/DSS_ARCHITECTURE.md`: settlement paragraph.
- `CLAUDE.md` / `AGENTS.md`: settlement tech-stack line.

### Step 4: speed check

Run the speed benchmark on `main` and on this branch, same questions. Needs
real model keys. Watch for discovery taking longer with more asks to search.

## Acceptance criteria

| Card says | Covered by |
|---|---|
| Answers stay the same | Step 2: the planner, forms and replies see only settled asks, as today |
| Missing or unclear slot → one question | Unchanged path (`merge_unsettled` → composer) |
| Settled ask → discovery and provider | Step 2 |
| No slowdown | Step 4 |
| ADR amends ADR-0023 | Step 3 |
