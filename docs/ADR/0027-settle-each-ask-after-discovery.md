# ADR-0027: Settle Each Ask After Discovery

- **Status:** PROPOSED
- **Date:** 2026-11-30
- **Deciders:** DSS implementation
- **Amends:** ADR-0023

---

## 1. Context and Problem Statement

ADR-0023 settles each ask right after intent, then searches providers only
for the settled asks.

The text journey (#261) will grow settlement. Form fields become slots, and
some of them (the provider's id and name) are filled from what discovery
found. So settlement needs discovery's result, and it needs its own module
before it grows.

## 2. Decision Drivers

1. Farmers see no change: same answers, same questions.
2. A turn is no slower.
3. The planner never works on an unsettled ask.
4. Settlement can use what discovery found.

## 3. Considered Options

1. **Keep settlement before discovery.**
2. **Settle after discovery, beside moderation.** Discovery searches every
   ask; only the settled asks go on.
3. **Settle inside the planner agent**, after moderation.

## 4. Decision Outcome

Chosen option: **2.**

- A turn runs: intent, place lookup, discovery for every ask, then
  settlement. All of it runs beside moderation, as before, in `turn.py`.
- Settlement's step lives in `orchestration/settlement.py`, beside its
  wiring.
- After settlement, only the settled asks' discovery is kept. The planner
  agent, the form offer and the "nobody serves" reply never see an unsettled
  ask, so `select` cannot be called for one.
- An unsettled ask still gets one question from the composer, as in
  ADR-0023.
- Settlement is **not** in the planner yet. A planner `settle` tool comes
  with the text journey (#263), when the farmer's replies need a model to
  read them.

Option 1 keeps settlement from using what discovery found. Option 3 moves
settlement after moderation, so a turn waits longer; it is the later step,
not this one.

## 5. Consequences

- Same answers, same questions.
- This drops ADR-0023's rule that an unsettled ask is never searched. An
  unsettled ask now costs one registry search, never a provider call. The
  search runs beside moderation, so the turn should be no slower. The speed
  benchmark checks this.
- Discovery's events still cover every ask searched, settled or not.
