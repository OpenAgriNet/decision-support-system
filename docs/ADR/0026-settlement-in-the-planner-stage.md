# ADR-0026: Settlement in the Planner Stage

- **Status:** PROPOSED
- **Date:** 2026-11-30
- **Deciders:** DSS implementation
- **Amends:** ADR-0023

---

## 1. Context and Problem Statement

ADR-0023 settles each ask right after intent, then searches providers only
for the settled asks. Settlement lives in the understand step (`turn.py`).

The text journey (#261) will grow settlement. A farmer answers a form's
questions one turn at a time, and settlement must check those answers. If it
grows inside the understand step, that step becomes a second planner.
Settlement needs its own home first.

## 2. Decision Drivers

1. Farmers see no change: same answers, same questions.
2. A turn is no slower.
3. The planner never works on an unsettled ask.
4. Settlement can use what discovery found.

## 3. Considered Options

1. **Keep settlement in the understand step**, before discovery.
2. **Move settlement to the planner stage, after discovery.** Discovery
   searches every ask; only the settled asks go on.
3. **Run settlement inside the planner agent**, after moderation.

## 4. Decision Outcome

Chosen option: **2.**

- Settlement moves to `orchestration/planning.py`, the planner stage's first
  step.
- A turn runs: intent, place lookup, discovery for every ask, then
  settlement. All of it runs beside moderation, as before.
- After settlement, only the settled asks' discovery is kept. The planner
  agent, the form offer and the "nobody serves" reply never see an unsettled
  ask, so `select` cannot be called for one.
- An unsettled ask still gets one question from the composer, as in
  ADR-0023.

Option 1 leaves settlement where it cannot grow, and settlement cannot use
what discovery found. Option 3 moves settlement after moderation, so a turn
waits longer.

## 5. Consequences

- Same answers, same questions.
- This drops ADR-0023's rule that an unsettled ask is never searched. An
  unsettled ask now costs one registry search, never a provider call. The
  search runs beside moderation, so the turn should be no slower. The speed
  benchmark checks this.
- Discovery's events still cover every ask searched, settled or not.
- Next (#263): settlement reads the farmer's form answers, and the planner may
  get a `settle` tool.
