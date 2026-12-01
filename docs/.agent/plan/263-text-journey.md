# #263: text journey — three stacked pieces

Part of epic #261. Design: the ask-state plan (shared artifact). Stacked on
#192 (settle each ask after discovery).

## The three pieces, in build order

| # | Piece | Plan | Stacks on |
|---|---|---|---|
| A | Form fields become slots | `263a-form-field-slots.md` | #192 |
| B | Ask state kept in Redis | `263b-ask-state.md` | A |
| C | ~~`settle` as a planner tool~~: replaced, intent reads the values (ADR-0028) | `263c-settle-tool.md` | B |

Then, not planned in detail yet:

- **D. Filing through `select`.** Init (OTP), support and status run from the
  planner, not the form path.
- **E. Outcome.** `answered`: fulfilled, unfulfilled, errored. Try limit.
  Stale asks dropped.

## Why this order

- **A first: it defines what a slot is.** Ask state stores slots, and the
  settle tool fills them. Form fields are most of the slots in this journey.
  Built first, B stores a known shape instead of a guess. A is pure code: no
  infrastructure, no ADR change, no model.
- **B second: the tool needs somewhere to keep what it settles.** Without
  state, every turn starts from the first field. B is infrastructure that
  mostly exists already (`SessionStore`, `SessionState`, the lock), plus an
  ADR-0022 change.
- **C last: it needs both.** It reads the slot asked last (B) and checks the
  value with the field's rules (A).

Each piece ships with no change for clients that can show forms, and A and B
with no change in answers at all.

## Decisions still open

1. ~~How a request says it can't show forms.~~ Decided: a request body
   field, `message.attributes.response.acceptsForms`, default `true`.
2. One time limit for the whole session, or 1 hour for asks only. Needed by B.
3. One open journey per session: a new request replaces the open one, or
   waits for it to time out. Needed by B.
