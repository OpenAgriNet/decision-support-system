# #262: settlement moves to the planner stage

Part of epic #261 (ask state).

## Problem

Today `run_turn` (`turn.py`) runs, beside moderation:

intent → place lookup → **settle** → **discover (settled asks only)**

The text journey (#263) will grow settlement. It needs a home in the planner
stage first, and it should run after discovery.

## Target

`run_turn`, still beside moderation:

intent → place lookup → **discover (every ask)** → **settle**

- **Settle moves to the planner stage:** new `orchestration/planning.py`.
  `turn.py` calls it after discovery.
- **Discovery stays in `turn.py`.** It now searches every ask, not only the
  settled ones.
- **The planner agent still sees only settled asks.** Discovery for an
  unsettled ask is kept on the result but never reaches the planner, the form
  offer, or the "nobody serves" reply.
- **The planner never gets an unsettled ask**, so `select` never sees one.
  No guard in `select` is needed.

### What changes for the farmer

Nothing. Same answers, same questions. Every step runs beside moderation, as
today.

### What it costs

- An unsettled ask now costs a provider search (a registry lookup, not a
  provider call). This drops ADR-0023's rule that an unsettled ask is never
  searched. The new ADR records it.
- The search runs beside moderation, so turn time should not change. Step 5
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

### Step 1: move settle into `planning.py`

Pure move. Order unchanged. No new test.

- New `src/dss/orchestration/planning.py` with `settle_each_ask(intent, turn, *, settle_asks)`
  (the `settlement` span) and its helpers, moved from `turn.py`:
  `settlement_attributes`, `_wait_of`, `_slot_state`, `_settled_asks`.
- `turn.py` calls it where it called `_settle`.
- Existing `test_turn.py` and span tree tests stay green. Change imports only.

### Step 2: discover every ask, then settle

- Tests first, changing the ones that own this rule in `test_turn.py`:
  - `test_discovery_searches_only_settled_asks` → discovery searches every
    ask, and settlement still marks the unsettled one.
  - `test_a_settled_ask_keeps_its_id` → assert on `settled_asks`, not on
    what discovery saw.
- `turn.py`: `_discover(intent.asks, ...)`, then `settle(...)`. Docstrings
  updated.
- Span tree test: `discovery` span now comes before `settlement`.

### Step 3: only settled asks' discovery goes downstream

- Test first (tier 1): `DiscoveryResult.only(ask_ids)` keeps the named asks
  and every event.
- `TurnResult.settled_discovery`: discovery narrowed to the settled asks.
- `orchestrator.py` uses `settled_discovery` for `find_forms`,
  `_nobody_serves` and the plan call.
- Test first (tier 3): in `test_orchestrator.py`, change the mixed test (a
  settled ask beside a question) so the unsettled ask is discovered and
  served, and assert the planner never gets it.

### Step 4: docs

- `docs/ADR/0026-settlement-in-the-planner-stage.md` (proposed): settle moves
  to the planner stage, after discovery; discovery searches every ask; the
  planner gets only settled asks. Amends ADR-0023.
- ADR-0023: "Amended by: ADR-0026" line.
- `docs/DSS_ARCHITECTURE.md`: settlement paragraph.
- `CLAUDE.md` / `AGENTS.md`: settlement tech-stack line.

### Step 5: speed check

Run the speed benchmark on `main` and on this branch, same questions. Needs
real model keys. Watch for discovery taking longer with more asks to search.

## Acceptance criteria

| Card says | Covered by |
|---|---|
| Answers stay the same | Steps 2–3: the planner, forms and replies see only settled asks, as today |
| Missing or unclear slot → one question | Unchanged path (`merge_unsettled` → composer) |
| Settled ask → discovery and provider | Steps 2–3 |
| No slowdown | Step 5 |
| ADR amends ADR-0023 | Step 4 |
