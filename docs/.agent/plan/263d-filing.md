# #263 D: file a form asked in text

Part of #263. Stacks on B (#194). Index: `263-text-journey.md`. Built: steps 1–6 on `feat/263d-filing`.

## Problem

B collects a form's fields in text, but nothing files it. When every farmer
field is in, the ask is settled and the turn goes on as for a forms client:
`find_forms` offers the form block. A text-only client can't show it, so the
journey stops one step short.

What is missing:

1. Filing the details once every farmer field is in.
2. For a scheme that needs init (PM-KISAN): sending init, asking for the
   OTP in text, reading it, and sending the init response.
3. The provider's answer (the ticket) worded for the farmer, as on the form
   path.

## What exists already (the form path)

`orchestration/form_path.py` does all of this for a form sent back:

- `validate_submission`: the same rules as the form.
- `find_init_call` → `send_init` → `decide_after_sent_init`: init sent, a
  `FormAwaitingInit` entry saved in `SessionState.forms`, the OTP form
  offered.
- `find_waiting_flow` → the init response → `decide_after_failed_init_response`
  (a wrong OTP asks again; a refusal ends).
- `with_form_done`: a filed form is marked done.
- `build_action_attributes`: the call's body from every field's source.
- The answer streamed by the composer, with PII masked and revealed.

D reuses these. It does not build a second way to file.

## Decisions

1. **Settlement decides, code files.** Settlement already says whether an
   ask can be served: every slot, farmer fields included, filled. A settled
   text-only ask with a form is filed by code in the same turn. Not the
   planner's `select`: the form, provider and values are known, so there is
   nothing for a model to choose.
2. **No confirm step.** The last field given, the details are sent.
3. **The waiting OTP lives in `SessionState.forms`, as on the form path.** A
   `FormAwaitingInit` entry keyed by the ask (`ask:<session id>`), so the
   failed-init rules, the one-flow-at-a-time rule and the done check work
   unchanged. The stored ask holds the OTP field as `asked`, never its value.
4. **The OTP is read by intent**, as any field: the open ask's brief lists
   the OTP field as asked; intent returns its value. Code checks it against
   the field's rules and sends it in the same turn. It is never saved.
5. **No Resend OTP in text yet.** A follow-up.

## A text-only journey, end to end

```
turn n    last farmer field given  → settled
                                     no init: file, stream the answer
                                     init:    send init, save waiting entry,
                                              ask for the OTP
turn n+1  "4321"                   → send the init response with the saved
                                     details; done; stream the answer
          wrong OTP                → ask again (as the form path)
```

## Steps

Each step: test first, then code, full suite green, review, one commit.

1. **Share the filing steps** (refactor, no new test). Move the form path's
   "file these details" and "answer the init" steps out of `FormPath` so a
   text turn can call them. Form path tests stay green unchanged.
2. **Details from a stored ask** (tier 1). Build a `FormSubmission` from the
   ask's form and its stored values; `validate_submission` checks it. A value
   that no longer passes is asked again.
3. **File, no init** (tier 1 + 3). A text-only turn gets no form block: each
   settled ask with a form is filed in code before the planner runs, and
   the planner plans only the other asks. The provider's answer joins the
   evidence, cited after the planner's sources, and the composer words it.
   A failed call ends the turn with the form path's answer. A filed ask is
   closed, so it is never filed twice.
4. **Init and the OTP question** (tier 3). The scheme needs init: init sent,
   waiting entry saved, the OTP field marked asked, the composer asks for
   it. No session kept (no Redis) → the form path's "session not kept"
   answer.
5. **The OTP answer** (tier 3). Intent reads the OTP; the init response is
   sent with the saved details; done; the answer streamed. A wrong OTP asks
   again. The OTP is never in the saved session.
6. **Docs.** ADR-0028 (still proposed) amended: filing, OTP;
   `DSS_ARCHITECTURE.md`; tech-stack line; index.

## Not in D

- Setting the ask's `status` from the provider's answer (E).
- Resend OTP in text; a limit on OTP tries (E).
- The gaps in the index (refused value reason, drop confirmation).
