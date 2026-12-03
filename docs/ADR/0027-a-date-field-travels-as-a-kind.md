# ADR-0027: A Date Field Travels as a Kind

- **Status:** ACCEPTED
- **Date:** 2026-12-01
- **Deciders:** DSS implementation

---

## 1. Context and Problem Statement

PM-KISAN's status form asks for the date the complaint was filed
(`case.filedOn`). The pack says it is a date (`format: date`, with an
ISO pattern). The DSS dropped `format`, so the farmer got a plain text
box and had to guess `YYYY-MM-DD` (OpenAgriNet/engineering-tracker#198).

## 2. Decision Drivers

1. A farmer picks a date, not types one.
2. The value reaching the provider is always `YYYY-MM-DD`.
3. An app that knows no date input still works.
4. experience-api, and any other app, can ship on its own schedule.
5. A pack format no app can draw safely never reaches one.

## 3. Considered Options

1. **A new kind, `date`.** `kind` already says which input to draw.
2. **A new key, `format: date`,** beside `kind: text`. It is JSON
   Schema's own word.
3. **Both keys.** `kind` to draw it, `format` for what the value means.

## 4. Decision Outcome

Chosen option: **1.**

- The DSS reads the pack's `format`. A table maps it to a kind: only
  `date` today. Any other format (`date-time`, `uri`, `duration`)
  stays text, checked by its pattern.
- Order: a credential is `secret`, a list of values is `select`, then
  a date, then by length `textarea` or `text`.
- A date field's pattern comes from the pack only. The DSS adds none
  of its own: the pack is the source of truth, and today's packs give
  one (`CalendarDate`).
- The DSS still checks only the pattern. A real-date check is the
  app's job.
- A date is not moderated: it is digits and dashes.

Option 2 needs experience-api to carry a new key. Its mappers rebuild
each field by name and drop what they don't know, so all three repos
would have to ship in order. Option 3 says one fact twice, and the two
could disagree. A `format` key can still come later, as a new optional
key, when a value has a meaning but no input of its own (such as
email).

## 5. Consequences

- `kind` gains `date`. `kind` is already an open set, so the change is
  additive and stays `/v1`. An app that draws an unknown kind as text
  shows a text box with the pack's pattern, if it gives one.
- experience-api changes no code: it passes `kind` on as a string.
- An app with a date picker sends `YYYY-MM-DD` whatever the farmer's
  locale shows.
- A drawable meaning beyond a date is a new kind, and a row in the DSS
  table.
- The app checks a real date; the DSS does not. An app with no picker
  can send `2026-02-30`, and the provider refuses it.
- With a date out of moderation, no PM-KISAN form field is moderated
  today: the enrolment number and complaint are marked personal, and
  the category is a list.
