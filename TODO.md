# TODO

## Planner Agent (#10) — deferred to separate PRs

- **`Skill` + `tool_names` duplicates Pydantic AI's `AgentCapability`. Needs
  an ADR; supersedes or amends ADR-0006.**

  `Agent(capabilities=[...])` exists in pydantic-ai 2.33.0, and
  `capabilities.Capability` bundles instructions, tools and toolsets with no
  subclassing required. It maps onto our `Skill` field for field:

  | our `Skill` | `Capability` |
  |---|---|
  | `id` | `id` |
  | `description` | `description` |
  | `guidance` | `instructions` |
  | `tool_names` + our gating in `build_planner_agent` | `tools` |
  | — | `defer_loading` |

  Verified against the installed package: an unselected capability's tools
  never reach the model, which is exactly what ADR-0006 added `tool_names`
  for. The framework's own `capabilities/AGENTS.md` says "prefer a capability
  over a new `Agent` constructor kwarg when behavior contributes
  instructions... tools" — which is what we added a kwarg for.

  **`defer_loading=True` is the deferred progressive-disclosure item, in one
  flag.** The framework gives the model a `load_capability` tool and keeps
  the guidance out of the prompt until it is called; the capability's own
  tools appear only after. The plan doc lists this as future work needing a
  `load_skill` tool we build ourselves. Verified: eager gives
  `tools=['select']` with guidance in the prompt, deferred gives
  `tools=['load_capability']` with none.

  Two things to settle first:
  - `Skill` is a `core/` type with no framework import (the hexagonal rule in
    `CLAUDE.md`), so the `Skill` → `Capability` conversion has to happen in
    `orchestration/`. Config-loaded markdown skills still work — build a
    `Capability` per loaded `Skill` at wiring time.
  - `Skill.domain` has no `Capability` equivalent. Unused today.

  Note this finding *supports* ADR-0005 (the loop belongs in
  `orchestration/`, the framework's vocabulary cannot hide behind a port)
  while undermining ADR-0006.

- **DONE — `plan()` and `compose()` are wired into the live runner.**
  `orchestration/orchestrator.py:Orchestrator` is now the `TurnRunner`
  `composition.build_runner` returns: intent, moderation and discovery
  (delegated to `run_turn`), then the planner agent → `Evidence` → the
  composer, streamed as events. `Verdict` is set from moderation's decision
  before the planner runs. Discovery + invocation are gated on the three
  network settings (`Settings.network_enabled`); unset, a turn is `no_match`
  and the planner/composer are never reached. **`CoreRunner` and the stub
  `core/channel` `compose` have now been removed** — the orchestrator is the
  only runner.
- **A tier 7 smoke test.** `UserTurn` → text, with the network and LLM
  stubbed. `tests/unit/entrypoint/test_app.py` covers the no-network
  (`no_match`) path today; a provider-backed variant needs a recorded
  discovery/select fixture end to end.
- **DONE — the select client is opened and closed with the process.** The
  wired branch of `composition._network` constructs the shared
  `httpx.AsyncClient` with `DSS_SELECT_TIMEOUT_SECONDS`, and
  `build_runner_with_lifecycle` hands `create_app` an `aclose` the FastAPI
  lifespan calls on shutdown, so the connection pool is released rather than
  leaked. The one-time schema-pack read runs on a worker thread because
  `uvicorn --factory` calls the app factory from inside its event loop, where
  `anyio.run` would raise "Already running asyncio in this thread".
- **The composer belongs in `core/`.** It lives in `orchestration/compose.py`
  because it calls Pydantic AI directly: `LLMProvider` only offers
  `structured()`, and prose is not a schema. Adding a `text()` method to that
  port would let it move, matching the design's Response Composer.
- **Query normalisation has no home.** `enriched_query` mirrors
  `original_query` — `envelope.py` never fills it. The planner's skill
  guidance tells the model to resolve a subject across the conversation
  instead ("advisory for potato" ... "I am from Pune"). Doing it in intent's
  existing LLM call is strictly better: same latency, and the normalised
  query becomes visible to discovery and the sinks rather than being
  re-derived inside the agent per capability. Designed as "intent recognition
  and enrichment" in `DSS_ARCHITECTURE.md` §3.
- **Markdown rendering is generic, not schema-derived.**
  `render_answer_as_markdown` and `render_candidates_as_markdown` use flat
  key:value bullets. Reading each pack's per-field `description` from
  `attributes.yaml` would give the model real labels instead of bare `modal:`,
  with no rendering code per capability.
- **`Source.url` is always `None`.** Discovery carries no provider URL, so
  citations are bare `[1]` with no link. Some packs carry a `source` block
  with a `sourceUri` inside `resourceAttributes`
  (`KnowledgeAdvisory`'s is `https://knowledge.example.org`). Mining that per
  pack needs its own decision.
- **The plan doc disagrees with the code on `provider_code`.** It says select
  sends `offer.provider.descriptor.code`; the real `select_request.json`
  sends only `id` and `descriptor.name`, so nothing sends the code. The field
  is kept on `ProviderCapability` for when the network wants it. That
  section of the plan needs amending.
- **`select_request.json` is not asserted against.** It is a reference
  fixture no test reads. Asserting our built request against it would have
  surfaced the `provider_code` mismatch above automatically.
- **The `<BEGIN ...>` markers are hardcoded in three places** —
  `core/planner/markdown.py`, `core/planner/prompt.py`, and
  `config/defaults/planner-prompt.md`. Change one and the prompt's instruction
  no longer matches what the code emits. Shared constants would fix it.
- **Required fields have no source.** Some `filterable` fields matter far
  more than others for a useful answer (`AgricultureFacility`'s
  `facilityType`), but neither `attributes.yaml` nor `profile.json` says
  which. Mitigated by advisory guidance in the `provider-invocation` skill,
  not by a validation gate. Matches design doc Open #3, unresolved
  network-wide.
- **One test file still uses `asyncio`.** `src/` is entirely on anyio now,
  but `tests/integration/orchestration/test_turn.py` still imports asyncio
  for its fake LLMs' `sleep(0)`. Cosmetic, but the mix invites copying the
  wrong one into a new test.

## Provider Discovery (#79) — deferred to separate PRs

- **Sink routing.** `TurnSink` and `TelemetrySink` ports don't exist yet —
  only named in `docs/.agent/plan/79-provider-discovery.md`. `discover_providers`
  already returns typed events (`DiscoveryEvent`); routing them to the two
  sinks per the plan's table, with redaction at that single write point, is
  its own design piece.

- **Per-ask fan-out inflates `CategoryMappingDiverged`.** Two related things,
  to be settled together:
  1. `Ask.agriculture_subjects` is a single `str | None`, so "potato price and
     onion price" becomes two `Ask`s differing only in that field. Open:
     whether it should hold a list, collapsing such turns to one ask. Changes
     `Ask` (spec 0002) — needs an ADR.
  2. `map_on_discover_response` keys one query's result under every ask index
     that shares it (`client.py`), and the divergence scan in
     `discover_providers` walks that fan-out — so one provider's mapping
     defect emits N identical events on an N-ask turn, inflating alert counts.
     Scanning `query_results` once instead would fix it.

  Fixing (1) alone does not fix (2): two asks in different categories can
  still resolve to the same `@type` set and dedupe to one query. Each
  `DiscoveredAsk` now keeps its query, so the scan can run once per query.

- **network-specs refresh.** `scripts/fetch_schema_packs.py` now pulls the
  packs onto disk, and the composition root fetches once when the directory is
  empty (#21). What is still missing is a way to *re-*fetch on a running
  service, together with `SchemaPackCache.refresh()` — likely a cron-driven
  endpoint. Tracked as assumption #8 in the plan doc.

- **`subjectCategories` is read unguarded.** `index.py:_extract_subject_categories`
  does `json.loads(example)["subjectCategories"]`. The field is *optional* in
  `AgricultureResource`, so a valid pack that omits it raises `KeyError`, which
  `PACK_DEFECTS` catches — the pack is silently skipped and never reaches the
  capability index. AgricultureFacility is exactly this case: none of its five
  examples declares the field, so facility queries can never route. The pack is
  valid; the extractor should use `.get(..., ())`.

- **`SubjectCategory` is narrower than the packs'.** The DSS enum has five
  values (`Crop, Livestock, Weather, Market, Scheme`); the packs' has seven,
  adding `Practice` and `Facility`. A pack advertising either can never be
  asked for, because intent cannot produce that category.

- **`_ACTION_TYPES` makes the Knowledge/Service axis inert.** `index.py` indexes
  every pack under *both* action types, so `interaction_type` narrows nothing
  and only `subject_categories` selects a capability. Explains why an OBSERVE
  ask can resolve an advisory pack.

- **`schemas.openagrinet.global` does not resolve.** DNS fails. It appears in
  test fixtures (`test_planner_select_tool.py`) and in `taxonomy.` form inside
  `subjectId` values; the real packs declare
  `openagrinet.github.io/network-specs/...`, which does resolve. Nothing
  dereferences either at runtime, so this is fixture/reality drift rather than
  a live fault.

- **Use `CapabilityIndex` everywhere.** The alias exists in
  `provider_discovery/models.py`, but `Mapping[tuple[str, str], tuple[str,
  ...]]` (and its `dict` form) is still written out by hand in several places. Swap them for the alias.
  Its key, `tuple[str, str]`, is (subject category, action type) with
  nothing to stop the two being swapped. Make it a frozen `CapabilityKey`
  with named fields in the same change.

- **One pack per category in the index.** The index lists a pack under every
  category its examples name, so Crop lists both the advisory pack and the
  facility pack. Crop should map to the advisory pack only, and Facility to
  the facility pack. Until then `is_place_needed`
  (`core/schema_packs/service.py`) says a place is needed only when *every*
  pack of the category needs one. So a Crop ask that only the facility pack
  can answer is never asked for its place. When the mapping is fixed, change
  the rule in the same change: with one pack per category it is just "the
  pack needs a place". Remove the place check in the planner's `select` tool
  then too: settlement will cover every case.

## Place resolution (#130) — deferred to separate PRs

- **A reply can bring back a place we already answered (#131).**
  - Example: "Weather in Pune and Aurangabad". We answer Pune and ask which
    Aurangabad. The farmer replies "2".
  - About 1 time in 8, the model asks for Pune again, so the farmer reads the
    Pune weather twice. The test
    `test_a_pick_on_a_partial_turn_asks_only_what_was_left` is marked `xfail`
    because of this: it still runs, but a failure does not break the run.
  - Tried, and why we stopped:
    - A prompt example fixed it, but broke other answers.
    - A code rule that drops Pune would also drop things the farmer wants: a
      retry when Pune failed last time, or a new question the model marks
      wrongly.
  - A repeat is better than silently dropping a question. A real fix needs us
    to remember what was answered, and ADR-0017 chose not to keep that.
- **A reply in Hindi numbers is not tested (#131).** A farmer may reply "२"
  or "दूसरा" ("second") to "Which Rampur?". The model probably reads it, but no
  tier 5 test checks it. Add both to the reply test.
- **A pick is forgotten after about 3 back-and-forths (#131).** The intent
  model sees the last 6 messages. After that, neither our list nor the
  farmer's pick is in view, and a follow-up like "and next week?" can lose the
  picked Rampur. Fix needs a longer window or the place carried another way.
- **A long message in the history is not indented (#131).** In the intent
  prompt, the second line of our "Which Rampur?" message starts at the left
  edge, with no "assistant:" in front. A weak model could read the list as
  part of the instructions. Fix: indent every line, or wrap the history as
  data like the planner does.
- **Direct replies skip the stream.** A no-match, a refusal, or "which
  place?" with nothing else answered arrives only in the final event, with no
  `claim.delta`. The composed answer streams. Sending every reply the same way
  would give the app one way to show it. Changes the API contract and touches
  ADR-0011, so it needs an ADR and the app team's agreement.
- **"Name, Part" can be split into two places when one was meant (#131).**
  When the part fits no match but is itself a place, the code treats it as
  two places, to undo a model joining "Pune and Mumbai" into "Pune, Mumbai".
  "Ashti, Nagpur" (the Ashti near Nagpur) then also answers Nagpur, and
  "Bihar" is both a state and a block. Fix needs a way to tell "near" from
  "and" that does not rely on the comma.
- **A block's coordinate is its district's, not its own.** Every one of the
  7,092 Block rows in the 2026-09-03 LGD snapshot has `point_method` starting
  `inherited:` — none has a real point of its own. A farmer naming their
  block now resolves by *name* correctly, but the geometry returned is the
  district centroid, same precision as before blocks existed. Fixing this
  needs the snapshot rebuilt with `join_geometry.py --source lgd` (per
  `network-adapter/tools/area-lookups/README.md`), which is a decision for
  whoever owns that pipeline, not something regenerating from the current
  snapshot can fix.

## Ask identity

- **Give `Evidence` its own package.** It lives in `core/planner/` because
  the planner was its first producer, but the form step and settlement add
  outcomes to it too. Move `Evidence`, `AskEvidence`, `AskOutcome`,
  `group_by_ask` and `merge_unsettled` to `core/evidence/`, so no stage
  looks like the owner.

- **Drop an ask that repeats another.** "Tell me the weather and tell me the
  weather" gives two asks that differ only by `id`, so the user can get the
  same answer twice. Drop the repeat in `resolve_places`, after places are
  resolved and before ids are given: two asks with different places are not
  repeats. Changes replies, so it is its own story.
  - "Weather today and tomorrow" also gives two same asks, because an ask
    has no field for time. Dropping one is safe: both search the same thing
    and the composer reads the user's words. The real gap is that an ask
    cannot say what makes it different.
  - Repeats are handled late today, piece by piece: discovery sends one
    query for asks that search the same thing, and the "no provider" reply
    names a place once. Check whether those can go once this is in.

- **The form step gives back a dict of ask id to form.** It is the last
  per-ask fact kept beside the asks. It can give back
  `AskEvidence(ask, AwaitingInput(form))`, which needs no new type.

- **`AskPriority.ask_id` repeats its ask.** The priority sits on a
  `DiscoveredAsk`, which holds the ask. Only the ranking log line reads the
  field.

## Settlement (#243)

- **`TurnResult` holds the asks twice.** They are in `intent` and in the
  `AskSettlement` pairs. One built with asks and no pairs passes
  `is_every_ask_settled`, and the farmer is told nobody serves asks that were
  never checked. No step after intent takes an `Intent` now, so only
  `TurnResult` still holds one. Its own PR:
  - `TurnResult` holds the pairs and the intent's confidence. Its `intent`
    field goes.
  - A type in `core/settlement`, `AskSettlements`, holds the pairs and
    answers `asks`, `settled_asks` and `is_every_ask_settled`. Those leave
    `TurnResult`.
  - Cost: a new turn-level field on `Intent` must be added to `TurnResult`
    by hand.
  - Left for later: a turn that moderation stopped as its own type, so three
    fields are not blanked by hand.
- **A type for scheme codes.** A scheme's code and its name are both plain
  strings, so one can be passed where the other is wanted. Add
  `SchemeCode = NewType("SchemeCode", str)` for `Scheme.code`,
  `FormContext.scheme`, `AskRequirements.scheme_codes_with_a_form` and the
  intent model's `scheme_code`. That last one changes the schema the intent
  model sees, so check it against a live model.
- **Intent examples as config.** Planned in #243, not built. Example
  phrasings per category in `configs/intent-examples.yaml`, in any language,
  with the action where it applies. At most 5 per category
  (`DSS_INTENT_EXAMPLES_MAX`). An unknown category, an unknown action or too
  many lines fails at boot. The template renders them; the wording stays in
  `prompts/intent/`.
- **One composer rule for every line our code writes.** The composer
  template has a rule for each kind of line: "Awaits a form", "Ask the
  farmer", "Cannot serve this". The words are typed in code and again in
  each language's template, so they can drift, and a new kind needs a
  template change in every language. Give every such line one lead, and the
  template one rule: a line with that lead is ours, not a provider's, so do
  what it says. Code then writes each line in full. It rewords rules that
  work today, so check it against a live model.
- **Two pick lists in one reply both start at 1.** With two asks that each
  wait on a place, the farmer gets two numbered lists. A reply of "2" does
  not say which list it means. Decide: one question per turn, or numbers
  that run on across the lists.
- **A named scheme with no form ends the ask.** Later, let the ask settle, so
  the planner answers what it can without a form.
- **A guess is only confirmed where a form exists.** In a category with no
  forms, a guessed scheme is never confirmed. The planner then gets the
  farmer's words, not the official scheme name. Decide: use the guess there,
  or confirm it.
- **`scheme_confidence` counts as low when left out.** A model that always
  leaves it out would confirm the same scheme forever. The live model fills
  it every time today. Make the field required, or stop after one confirm.
- **An ask can read "advise" and still want a form filed.** "How do I file a
  complaint" is advice by its words. The provider search treats any ask with
  an action as a service ask, but the ask keeps the model's label, so a trace
  shows "advise" beside "support". The tidier end state: once a form serves
  the ask, relabel it `act` or `observe` before the search, as the form path
  already does for a submitted form.
- **One kind of form and an unclear action gives no form.** A category with
  only a filing form does not ask "new or old", since there is nothing to
  choose. But the form step reads the action from the ask, finds none, and
  shows no form. No such category exists today. Fix: with one kind of form,
  that kind is the action.
- **An unanswered ask does not offer what else we can do.** "I want to
  check the status of PMFBY" fits an application or a complaint. Intent
  reads it as a Scheme ask, and forms are looked up by the ask's own
  category, so the farmer gets "not found" and never sees the complaint
  status form. Do this when the capabilities API replaces
  `subjectCategories`: the planner then knows everything the DSS can do.
  When an ask has no answer, it picks the next step that fits the farmer's
  words and the history, and the composer asks the farmer about it.

## Transport

- ~~**SSE streams the transport, not the content.**~~ Done: `/v1/turns` with
  `Accept: text/event-stream` yields a `claim.delta` per piece as the model
  writes it (ADR-0011, #72).
- **Consumers of `claim.delta` are unconfirmed.** The design assumes an adopter
  platform ignores SSE event names it does not recognise. Since the frames land
  on the existing `/v1/turns` stream, a consumer that errors on an unknown event
  makes this a versioned contract change rather than an additive one. Confirm
  with the Experience layer before release.
- **No end-to-end timing yet.** Nothing has measured how much sooner the first
  word actually reaches a farmer — the tests prove pieces leave early, not that
  the saving is worth the frames. Needs one before/after run against a real
  model.

## Testing

- **Tier 7 needs its own workflow.** `tests/e2e/test_onion_price.py` drives one
  turn through the assembled app against a real model — the only test that
  answers "does a real model actually drive this pipeline". `run-tests.yml`
  excludes it by path (`--ignore=tests/e2e`), so nothing runs it anywhere. If it
  is worth having, something has to run it on a cadence; a skip that nobody
  looks at lets the live path rot for weeks while CI stays green.

  Points that matter more than the YAML:

  - **`workflow_dispatch` + `schedule`, not `pull_request`.** A live model costs
    money and fails for reasons a contributor cannot fix (rate limits, an
    outage), so it must not block a merge — the stance the tier table already
    takes for tier 6.
  - **A GitHub `environment`** keeps the credentials out of the default secret
    scope and can require a reviewer before a run spends anything.
  - **`--no-cov`.** Coverage on a one-test run is noise, and
    `--cov-fail-under=85` would fail the job.
  - **Never add these secrets to `run-tests.yml`.** The path exclusion is the
    only thing standing between a repo secret and a billable call on every pull
    request.
  - Wire a notification for a scheduled failure, or the job fails into a tab
    nobody opens.
  - Still open: whether the fake network (`pytest-httpserver`) is enough for a
    scheduled run, or whether it should point at a staging network adapter.
    Those are different tests with different failure meanings.

- **The test's skip guard names a variable it does not use.** `MODEL` is
  `azure:gpt-5.6-luna`, which `composition._resolve_model` builds from
  `AZURE_OPENAI_ENDPOINT` / `AZURE_OPENAI_API_KEY`, but the `skipif` checks
  `OPENAI_API_KEY`. Only a local-run annoyance now that CI excludes the folder
  by path — set the one and the test runs, then fails asking for the others.
  Gate on what the chosen model actually needs.

- **`.env` cannot carry the model credentials, but `.env.example` implies it
  can.** `pydantic-settings` reads `.env` into the `Settings` object, never into
  `os.environ`, and the SDK reads only `os.environ` — so an `OPENAI_API_KEY`
  line in `.env` reaches neither the SDK nor the test's own `skipif`.
  `docs/PLAYBOOK.md` says this for the Azure pair; `.env.example` lists
  `OPENAI_API_KEY` / `OPENAI_ENDPOINT` under "For e2e tests" without the
  caveat, so anyone copying it gets a silently skipped test. Also
  `OPENAI_ENDPOINT` is not a name any SDK reads — the OpenAI SDK reads
  `OPENAI_BASE_URL`.

- **Run pyright in CI, then check every `match`.** CI runs no type check,
  and `src/` has about 53 pyright errors. Fix those, add pyright to CI, then
  set `reportMatchNotExhaustive = true` so a `match` on a union must cover
  every case, as a sealed type would. Turning it on flags 10 matches in 7
  files today; each needs an explicit `case _:`. Until then, a `match` on a
  `Settlement` ends with `assert_never`.

## Forms and init (#207) — deferred

- **`FormStatus.AWAITING_INIT` should go once forms run as a workflow.**
  Today the session marks a form as waiting for init by hand. A workflow
  that can pause and resume (an interrupt) would hold that wait itself, and
  the status could be removed.
- **More form states only when a story needs them.** Suggested: `PENDING`
  (a form was offered, not yet sent back) and `FAILED` (sent back with
  errors). Neither is written today: the DSS keeps no record of an offered
  form, nor of a submission that failed its checks.
- **An ADR for reading provider failures at the invocation adapter.** The
  adapter reads a failed call by its kind, not its status code, and reads no
  Beckn error codes. The ADR is still to be written. See
  [PR #187](https://github.com/OpenAgriNet/decision-support-system/pull/187).
- **The cut to 300 characters can split a mask tag.** A provider's reason is
  masked, then cut (`_reason_to_pass_on` in `adapters/invocation/client.py`).
  When the cut lands inside a tag, a stump such as `«phon` is left. It is not a
  whole tag, so it is never swapped back, and the farmer may see it. No value
  leaks. Fix: after the cut, drop a tag that was never closed.
- **The cut keeps the first 300 characters.** A long JSON reply that puts its
  `context` first would keep that and lose the error message. No known
  provider does this; the one prod sample is about 140 characters. If one
  does, take `message.error.message` from a JSON reply and cut that.
- **The mock's resend triggers remember an id until it restarts.** With
  `RESEND404` (and the other `RESEND…` triggers) in a PM-KISAN enrolment id,
  the mock fails every `/init` for that id after the first, not only a
  resend. So a second complaint with the same id fails at the details step,
  before the OTP form. Use a fresh id per test, like `KISANRESEND404A`, or
  restart the mock. Fix if it gets in the way: fail only while that
  complaint's OTP is still waiting.
- **Better names for the failure rules.** `FailureExit` (in
  `core/forms/models.py`) is one row of a table: for a failed call of one
  kind, the status, cause, fixed text and whether the form comes back. "Exit"
  does not say that. The names built on it need a rename too:
  `_FIRST_CALL_EXITS` (`core/forms/service.py`), `_INIT_RESPONSE_EXITS`
  (`core/forms/init_flow.py`), `exit_with_form_back`, `exit_with_text_only`,
  `INTERNAL_ERROR_EXIT`, `_end_from_exit`, and the `failure_exit` and
  `exit_for_failure` parameters. Ideas so far: `FailureHandling` (free, like
  `ValueHandling`), `FailureProfile`, `FailureRule`. Avoid `FailureMode` (that
  is what `ProviderFailureKind` is, and `FailMode` exists), `FailurePolicy`
  (clashes with tenant policies) and `FailureOutcome` (close to
  `TurnOutcome`).

## Stubs pending real implementations

- **STUB(#83) — `adapters/llm/stub_llm.py`.** Delete this module once a real
  provider is wired for every component. `adapters/llm/pydantic_ai_provider.py`
  already implements the port; the stub is selected only when
  `Settings.stub_llm` is set, and the whole file goes with that flag. It holds
  no business rules — it decides nothing about confidence, and a missing
  schema is a wiring mistake rather than a runtime path; it exists only to
  record what it was asked so a test can assert _that_ a stage ran, or that a
  stage was skipped.

- **DONE — STUB(#84) removed from `core/channel/service.py`.** The stub
  `compose()` and its hardcoded `_SOURCE`/wheat-price blocks are gone; the real
  composer is `orchestration/compose.py` (`Evidence` → prose), and
  `core/channel/service.py` now only does the deterministic shaping
  (`answer_from_evidence`, `no_match_answer`). Still open: per-ask claims and
  sub-sentence citation spans — `answer_from_evidence` emits one block today.
