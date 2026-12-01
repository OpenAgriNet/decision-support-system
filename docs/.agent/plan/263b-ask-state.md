# #263 B: ask state kept in Redis

Part of #263. PR #194, stacks on A (#193). Index: `263-text-journey.md`.
Replaces C: intent reads the farmer's values.

## Problem

Settlement kept no state: each turn rebuilt the asks from the history. A
journey across turns needs the session's asks, their fields' values, and
which fields were asked, kept for the session. And the farmer's reply has to
be read into those fields.

## What existed already (ADR-0022)

- `SessionStore` over the `KeyValueStore` port, Redis behind it, one key per
  session (`sender_id:session_id`).
- A lock per session: one turn at a time.
- `SessionState`, holding only `forms`. Each feature writes its own section.
- No Redis set, or Redis down: the session lasts the turn. Never fails the
  turn.

So B adds a section, not a store.

## Decisions

- **The whole session lives 1 hour** (was 180 seconds). One key, one time
  limit, forms included. ADR-0022 amended by ADR-0028.
- **An ask keeps one id for the whole session.** A new ask takes the next id
  no stored ask has, so intent can name it on any later turn.
- **Intent is told the open journeys by id**: category, scheme, action, and
  each farmer field's name, label, choices, given or missing, asked last.
  Never a value.
- **Intent decides, code applies.** For each open ask intent returns
  `continues`, `waits` or `dropped`, and the values this message gives for
  one that continues. Code looks each ask up by id and does what intent
  said: no matching of asks in code. One intent says nothing of waits.
- **Values are checked in code.** Redaction tags are swapped back; a value
  that can't be (a destroyed Aadhaar) is left out. A value that breaks its
  field's rules is asked again.
- **Open asks stay** until the session's hour runs out. Several can be open
  at once. A waiting one is not asked about, so it does not nag.
- **Closed asks are saved too**, with their `status`.
- **Every value is saved as soon as we have it**, except the OTP's: it is
  used and dropped.
- **A refused turn saves nothing.** Saved only after moderation lets it
  through.
- **PII:** values (enrolment ID, phone, description) kept raw for up to an
  hour. Redis has a password and TLS and saves nothing to disk. Encryption at
  rest left for later, written in the ADR.

## The section

```
SessionState.asks: [StoredAsk]

StoredAsk
  ask              # the Ask, with its session id
  fields: [StoredField]
  status: open | settled | fulfilled | unfulfilled | errored | dropped

StoredField
  name             # the field's path
  value            # None until we have one; never the OTP's
  input_state: pending | asked | not_needed
  choices          # the pack's allowed values

input_state
  pending     = needed, not asked yet
  asked       = the question went out; we wait for it
  not_needed  = not the farmer's to give (fixed, provider)
```

Intent's side (`core/intent/models.py`): `OpenAskBrief` in,
`OpenAskUpdate(ask_id, status, values)` out.

## A turn

1. Load the session's asks. `brief_open_asks` → intent's prompt.
2. Intent returns new asks and `open_ask_updates`. `reveal_values` swaps
   tags back.
3. `apply_open_ask_updates`: new asks get session ids; continuing ones join
   the turn with stored values plus this turn's; waiting ones are kept as
   they are; dropped ones are closed.
4. Discover every ask, then settle. Field slots take the values that pass
   their rules.
5. Save: closed asks, this turn's asks (`store_ask`, fields asked this turn
   marked `asked`), the waiting and dropped ones.

## Steps (as built)

1. The models (tier 1): `StoredAsk`, `StoredField`, `InputState`,
   `AskStatus`; `SessionState.asks`.
2. Save and load on a text turn (tier 3). A refused turn saves nothing.
3. One hour (tier 3).
4. Stored open asks join the turn with their values (tier 1 + 3).
5. Intent is told the open asks and returns continues, waits or dropped
   (tier 1 + 3; prompts en and hi).
6. One id per ask for the session.
7. Intent reads the values; tags swapped back, rules checked.
8. No matching in code: apply intent's word by id.
9. Docs: ADR-0028 (proposed, amends ADR-0022); `DSS_ARCHITECTURE.md`;
   tech-stack lines; playbook.

## Not in B

Filing and the OTP through `select` (D). Marking fulfilled, unfulfilled or
errored (E). The gaps listed in the index.
