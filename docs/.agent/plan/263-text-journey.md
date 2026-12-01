# #263: text journey, in stacked pieces

Part of epic #261. Design: the ask-state plan (shared artifact). #192 (settle
each ask after discovery) is merged.

## The pieces, in build order

| # | Piece | Plan | PR | Stacks on |
|---|---|---|---|---|
| A | Form fields become slots | `263a-form-field-slots.md` | #193 | main |
| B | Ask state kept in Redis; intent reads the farmer's values | `263b-ask-state.md` | #194 | A |
| C | ~~`settle` as a planner tool~~: replaced by B, intent reads the values (ADR-0028) | `263c-settle-tool.md` | — | — |

Then, not planned in detail yet:

- **D. Filing through `select`.** Init (OTP), support and status run from the
  planner, not the form path.
- **E. Outcome.** A stored ask's `status` set to fulfilled, unfulfilled or
  errored. Try limit.

## Why this order

- **A first: it defines what a slot is.** Form fields are most of the slots
  in this journey. Built first, B stores a known shape instead of a guess. A
  is pure code: no infrastructure, no ADR change, no model.
- **B second: a journey needs somewhere to keep what it has.** Without
  state, every turn starts from the first field. B is infrastructure that
  mostly existed (`SessionStore`, `SessionState`, the lock), plus an ADR-0022
  change. B also reads the farmer's reply: intent, which already reads every
  message, is told the open journeys and returns the values. That made C's
  planner tool unneeded.

Each piece ships with no change for clients that can show forms.

## Decisions

1. How a request says it can't show forms: a request body field,
   `message.attributes.response.acceptsForms`, default `true`.
2. One time limit for the whole session: 1 hour, forms included.
3. Several journeys can be open at once. Intent says, for each, whether the
   message continues it, leaves it waiting or drops it.

## Known gaps

- A value that breaks its field's rules is asked again with no reason.
- Values in a journey's first message are not read; the farmer is asked.
- Dropping a journey gets the generic no-match reply.
- Closed asks stay in the session until its hour runs out.
- The Hindi intent prompt's open-requests section is in English.
