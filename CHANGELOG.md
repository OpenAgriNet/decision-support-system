# Changelog

## [Unreleased]

### Added
- An OTP a provider echoes back, in a reply or an error, becomes its tag, so it
  no longer reaches the composer, a span or a log line. It is matched only
  where it stands alone, so a date or an amount with the same digits is kept
  (#210, ADR-0028)
- Fields a pack marks `x-oan-pii` in a provider's reply become tags before the
  model or telemetry sees them; the farmer's answer shows the real values (#210)
- Spans, exported log records and stderr lines have the turn's personal values
  replaced by their tags before they leave, Langfuse included. The DSS builds
  its OTLP span and log exporters itself; `OTEL_TRACES_EXPORTER=none` still
  turns traces off (#210, ADR-0028)
- The debug line of an `init`, `support` or `status` reply now holds the
  reply's attributes, tagged, not the whole body (#210)
- A form field the pack types as a date (`format: date`) is sent with
  `kind: "date"`, so an app can show a date picker; its value is
  `YYYY-MM-DD`. A date field always carries a pattern, the ISO one when the
  pack gives none, and is not moderated. Other pack formats stay text
  (#198, ADR-0027)

### Changed
- A provider call's tries are now `dss.http.post` spans, one per try, under
  `dss.select`, `dss.init`, `dss.support` or `dss.status`. They were
  `dss.<action>.attempt`. Every try that got a reply now records its status
  code, so a successful try records 200. A timeout or a lost connection
  records no code; it used to record 0 (#207)
- The `attempts` attribute is gone from those outer spans and from the
  `provider_call_failed` log line. Count the `dss.http.post` spans instead.
  Each retry now logs one `http` `retry` line with the method, path, status
  and try number, never the body (#207)
- A provider call's request and response bodies are logged once per call, not
  once per try. A retry resends the same body: the same timestamp, and on
  `select` the same message id (#207)
- Schema packs are fetched from network-specs on GitHub Pages, which is
  built from `main`, not from `raw.githubusercontent.com` (#252)
- `--ref` is removed from the fetch script; passing it now fails as an
  unknown argument. `DSS_SCHEMA_PACK_REF` and `SCHEMA_PACK_REF` are removed
  and ignored if still set (#252)
- A failed provider call is read by its kind, not its HTTP status code: not
  sent, refused, outcome unknown, or our own credentials refused.
  The `provider_call_failed` log line, the auth warning and the planner's
  trace line name the kind. The provider-call span attribute `failure_class`
  is now `failure_kind`. Only the invocation adapter's own lines keep the
  status code (#207)
- The fixed texts no longer say "desk" or "grievance". A refused filing says
  "The provider did not accept your complaint. Check the details and send it
  again." instead of "try again later" (#207)
- When a provider says why a form failed, the farmer first hears that reason
  in a sentence or two, then the usual text. A wrong OTP on a status check
  still ends the check, but the farmer hears why. If writing the reason
  fails, what was already written stays and the usual text follows (#207)
- Only a provider's plain-text or JSON reply counts as its reason, cut to 300
  characters. An HTML page is not a reason. A refusal of our credentials
  carries no reason, so its reply reaches neither the farmer nor a trace (#207)
- The composer gives the latest figure for the place asked about, or says
  it had none and gives each other place's latest, naming the place and
  date of every figure. A mandi price reply covers a whole district over
  several days (#242)
- The planner is offered a capability tool, an Agent Skill, for each intent
  category the turn asks about, from `capability_tools/<lang>/` (set by
  `DSS_CAPABILITY_TOOLS_DIR`), and loads it with `load_capability` when it
  needs it. Market is the first.
  Adds `pydantic-ai-harness` 0.54.0, which pins `pydantic-ai-slim` 2.54.0
  (#242, ADR-0025)
- A mandi price is asked for over the past week, not today alone, so a
  market that has not reported today still has a recent price (#242)
- A mandi price follows the dates in the question. The planner sets the
  window from the Market skill: a named period as asked, the week up to a
  named day, and the week up to today when no day is named or it is after
  today. The planner's prompt now says today's date, in
  `DSS_LOCAL_TIMEZONE` (Asia/Kolkata by default) (#242)
- A mandi answer gives the asked market's latest price. When that market has
  none, it gives the latest price of the other markets in the same district.
  The answer names each market and the date of its price. This is Market
  guidance in the prompts, not code (#242)

### Fixed
- `init` and `status` now send an offer on their commitment, as `select`
  does. PM-KISAN refused `init` without one (#207)
- A complaint filing is sent again only when it surely never reached the
  provider. After a timeout or a server error it is not resent, so it cannot
  be filed twice (#207)
- A filing or status check the provider refuses with a 404, 409 or 422 now
  says it was rejected, not "try again later" (#207)
- When the network refuses the DSS's own credentials (401, 403) on a filing or
  status check, the farmer hears "something went wrong on our side", with no
  form back, not "rejected" (#207)
- A filing that timed out, got a server error, or got a reply the DSS cannot
  read hands no form back. It says "We could not confirm whether this went
  through. Check before sending it again.", so it cannot be filed twice (#207)
- A status check whose reply the DSS cannot read says "try again later", not
  "rejected" (#207)
- A refused connection is read as "not sent", not "outcome unknown". On the
  call with the OTP, the OTP form stays waiting instead of ending the flow
  (#207)
- The assistant no longer asks "Which scheme?" after the farmer named the
  scheme. A small intent model left the scheme out of its reply; it must now
  write every field. The reply uses shorter field names, so this step is not
  slower. The intent model must support strict tool calls (#257)

## [0.3.0] - 2026-11-17

### Changed
- Each ask is settled right after intent, before discovery: code checks it
  has the place, the scheme and the action it needs. An ask with a missing
  or unsure one gets one question, written by the composer (#243, ADR-0023)
- A `settlement` stage in traces and `dss.stage.duration`. Its span says how
  many asks settled and what each of the others waits on, by slot name and
  state, never a value (#243)
- The fixed place questions are gone from `clarification-text.yaml`:
  `needs_place`, `unknown_place`, `unknown_place_in`, `region_place`,
  `ambiguous_place_header` and `grouped_place_header`. No setting loads an
  override file today, so this only matters to code that calls
  `load_clarification_text(path)` with its own file: that file must drop
  them, or loading fails (#243)
- An ask with no schema pack, such as a scheme ask, is searched with no
  place filter. It used to carry one (#243)
- "How do I file a complaint" now finds the grievance provider and shows the
  form. An ask with a known action is searched as a service, however it is
  worded (#243)
- `context.sessionId` must not be blank: a request with an empty or
  whitespace-only one is refused with 422. Every turn is keyed by it, and a
  blank one would put every caller that sends it on one session (#207)
- `clarification-text.yaml` has a new required key, `session_busy`: the
  answer to a form turn that waited too long while another turn from the same
  farmer held its session. An adopter with their own copy must add it, or the
  DSS refuses to boot (#207)
- `clarification-text.yaml` has more required keys: `already_filed`,
  `no_init_pending`, `init_not_sent`, `init_rejected`, `init_response_needed`,
  `went_wrong`, `form_cannot_complete`, `saved_details_unusable`,
  `field_recheck`, `init_response_refused`, `init_response_not_sent`,
  `outcome_unknown` and `case_not_found` (#207, #208)
- A `status` call now sends a status on its commitment, as the Beckn
  protocol requires. `support` is unchanged (#205)
- Log lines carry their fields as attributes, not in the message text, so
  the request, message and session ids can be filtered on. Every `dss`
  log line carries the turn's ids. The console still prints `key=value`
  (#241)
- A form field the pack marks `x-oan-pii` is masked whole: logs, traces and
  the audit record see a tag, and the provider gets the real value. Only
  unmarked typed fields are moderated, so the grievance description, which
  the pack marks, is no longer moderated (#207)

### Added
- A farmer with a scheme problem is guided to the grievance form. When their
  words do not say, the DSS asks whether they want to raise a new complaint
  or check one they already raised, then which scheme, then shows the form.
  A scheme it is unsure of is confirmed first. A scheme with no form is
  turned away with the reason, and a plain question about complaints gets an
  answer with no form question (#243)
- The intent model returns each ask's `action` (`support`, `status`,
  `unclear` or nothing) and how sure it is of the scheme
  (`scheme_confidence`) (#243)
- A form sent again after the provider took it is answered `rejected`,
  `already_filed`, and nothing is called. Needs `DSS_REDIS_URL` (#207)
- A PM-KISAN details form calls the provider's `init` once, then sends the
  farmer the init form for the OTP the provider texted them. Without a kept
  session (no `DSS_REDIS_URL`, or Redis down) it calls nothing and ends
  `unavailable`, `internal` (#207)
- The init form sent back files the waiting PM-KISAN form with the provider
  init went to. A refused or unsent response hands the init form back as a
  `form_error` on the response field; one that may have gone through ends
  with `provider_outcome_unknown` (#207)
- A PM-KISAN status check the provider refuses ends the flow: no such case,
  and no init form back (#208)
- Form turns keep a little state between turns in Redis, when
  `DSS_REDIS_URL` is set, and every turn runs one at a time per session.
  Unset, nothing changes (#207, ADR-0022)
- Four new `cause` values for the form flow: `already_filed`,
  `no_init_pending`, `init_response_refused` and `provider_outcome_unknown`.
  `provider_outcome_unknown` is sent with `retryable: false` (#207)

## [0.2.0] - 2026-11-05

### Changed
- A select, support or status call is addressed to the catalog's BPP:
  `receiverId` is the catalog's `bppId` and the context carries its `bppUri`. A catalog
  that names neither is dropped from discovery, logged, and reported as a
  defect for each @type it offered
- The intent model now names the scheme an ask is about. It is shown the
  scheme catalog and returns each ask's scheme code; a code the catalog does
  not hold is dropped. The separate enrichment step after intent, its trace
  stage and `DSS_SCHEME_FUZZY_THRESHOLD` are removed. The model's category is
  no longer overridden by an alias match (#206, ADR-0021)
- A starting scheme catalog ships as `configs/schemes.csv`. Docker compose
  and `run-local.sh` load it unless `DSS_SCHEMES_CONFIG_PATH` says otherwise
  (#206)

### Added
- A farmer can check a PMFBY grievance's status. The status form they send
  back is read at the desk's `/status` through the planner's new `status`
  tool, and the reply says where the case stands, when it was filed and for
  which crop, never the phone or the ticket. A desk that is down, or knows
  no such case, keeps the form (#206)
- The mock network answers `/status` for a grievance it filed (#206)
- The DSS reads the forms a farmer will fill from the network's API schema
  packs, once at boot. Today that is the PMFBY grievance: filing one and
  checking its status. A scheme that needs an OTP step first (PM-KISAN) is
  left out until the DSS can run it. Offering the forms in a conversation
  comes next. A missing or broken API pack never stops the boot; the log says
  which forms were left out (#205)
- A grievance ask now finds the network's grievance desks: the Grievance pack
  is indexed under its own name, for asks to file a grievance or follow one
  up (#205)

### Changed
- Schema packs are fetched from `schema-packs-v0.1` by default, everywhere:
  the fetch script, the app's startup fetch, Docker compose and
  `run-local.sh`. That ref now carries the `Grievance` API pack beside the
  catalog packs. API and catalog packs share one folder; each pack's
  `profile.json` says which it is. A `var/schema-packs/` fetched earlier has
  no `Grievance`, so it offers no forms: delete it and fetch again (#205)
- A grievance finds its scheme in the farmer's words even when the classifier
  names no subject, so "I want to file a PMFBY grievance" is offered the PMFBY
  form (#205)

### Added
- Provider rankings live in the network registry, never in the DSS. Set
  `DSS_PROVIDER_PREFERENCES_BASE_URL` and the DSS asks the registry on every
  turn — two parallel searches, the request's `senderId` and the reserved id
  `default` — so an operator's edit applies on the next turn with no restart,
  and an unregistered sender still lands on the default ladder. A registry
  that fails or times out costs the ranking, never the turn; unset, no
  ranking applies anywhere. ADR-0020 (#191)

### Changed
- The calling application now names itself in the request body, as
  `context.senderId`, and is called the sender throughout — the `X-Client-Id`
  header is gone and a caller still sending it is served the default ranking.
  Absent, blank, or unregistered senders are answered normally, never refused.
  ADR-0020 (#191)

### Added
- A deployment can serve a language the models handle poorly through one
  they handle well. Languages listed in `configs/edge-translation.yaml` are
  translated in right after redaction, run through the normal pipeline in
  the chosen language, and their answer streams back translated. The
  translator only ever sees redaction tags, never a farmer's own details;
  the record and the trace keep the farmer's language. Off unless
  `DSS_EDGE_TRANSLATION_CONFIG_PATH` is set, and languages not listed are
  untouched. Gujarati into English ships as the first entry. A translated
  answer starts later than an untranslated one, because the whole answer is
  written before translation begins. New trace stages: `translation_in` and
  `translation_out`. (#174)
- An adopter can now say which providers answer their farmers, per
  capability, in order of preference: ranked provider ids per sender and
  capability (an ask's subject category), and the
  first-choice provider answers whenever it returns anything, falling to the
  next when it does not. A ranking is exclusive — a provider it does not name
  is never called. A caller that names no sender, or one nobody registered,
  is served the default ranking and answered normally. ADR-0019 (#191)
- Every provider consulted for an ask is recorded — including the ones whose
  answers were not used — so a ranking's order can be judged later. Ids,
  counts and the one that answered go to the turn's log at INFO; response
  bodies stay at DEBUG where the invocation adapter already puts them.
  ADR-0019 (#191)
- A farmer now reads refusals, clarification questions and the no-provider
  answers in their own language. The DSS keeps writing these as one reviewed
  English vocabulary and renders each in the turn's target language on the
  way out, using the composer's model. English turns are untouched and make
  no extra model call; if the rendering fails, the English text is sent — a
  language problem never costs an answer. Place names, scheme names, numbers
  and the "which place?" option lines stay exactly as written, so replying
  to a numbered question still works in every language. ADR-0018
- A deployment can give a language its own version of any prompt, through
  configuration alone. Every LLM component's system prompt (intent,
  moderation, planner, composer) now lives as a template under
  `prompts/<component>/<lang>/`, named by `configs/prompts.yaml`; a turn is
  served the prompt for its target language and falls back to English when
  that language has none, recording the gap as a trace event — a missing
  version never breaks an answer. A Hindi version of all four prompts ships
  as a marked demo of the mechanism, pending a Hindi speaker's review.
  ADR-0018

### Changed
- Languages now have one shared type across the turn and the prompt
  registry. A tag is stored in standard casing (`HI-in` becomes `hi-IN`), so
  the same language always finds the same prompt. A tag with a script tries
  the prompt for that script before the general one (`gu-Gujr-IN`, then
  `gu-Gujr`, then `gu`). A registry key that is not a language tag now stops
  the service at boot. The same tags are accepted as before, and on the
  wire a language is still a plain string. (#174)
- The planner's fixed template and the `provider-invocation` skill moved into
  the prompt registry (`prompts/planner/<lang>/`); the bundled
  `config/defaults/planner-prompt.md` and `config/defaults/skills/` are gone.
  Deployments that mount prompts set `DSS_PROMPT_CONFIG_PATH`. ADR-0018
- `DSS_DISTRICT_CSV_PATH` is now `DSS_AREA_CSV_PATH`: the index holds blocks
  as well as districts. The old name is ignored without a warning, so an
  adopter who set it gets the bundled `areas.csv` instead — rename it (#130)
- An answer to one question comes from one source. Where several documents
  answer the same question the composer picks the one that answers best and
  writes from it alone, rather than joining two documents' sentences into
  advice that neither of them gave. The rule is per question, so a turn
  asking two things may still name two sources. Evidence is laid out by
  question and then by source, so a document that returned four passages
  reads as one source and not as four agreeing ones. The reply lists only the
  sources the answer cited, not every source the turn read — a document the
  composer rejected is no longer offered to the farmer as provenance.
  ADR-0015

### Fixed
- A question that names no place, such as "आज मौसम कैसा है?", gets an
  answer again. The planner is now told which asks the turn has; without
  that, gemma 4 called no tool and replied that nothing was found (#99)
- Traces reach Langfuse through the collector. Its default address stopped
  at `/api/public/otel`, which Langfuse answers with a 404, so every trace
  was dropped. It now ends in `/v1/traces`, in `docker-compose.yml` and
  `scripts/run-local.sh`.
- `scripts/run-local.sh` exports what `.env.local` sets, so a line written
  without `export` still reaches the DSS. It used to make a shell variable
  only: the script reported it set and the app then died on a raw
  `KeyError: 'AZURE_OPENAI_ENDPOINT'` (#138)
- `scripts/run-local.sh` now picks a container runtime that answers, rather
  than the first one on the PATH — an installed but unstarted podman no longer
  beats a working Docker or Colima, and `CONTAINER_RUNTIME` forces either. The
  `oan-edge` check uses `network inspect`, which both runtimes have; `network
  exists` is podman-only, so the Docker path always reported the network
  missing (#138)

### Added
- `docker-compose.yml` passes `DSS_REDACTION_ENABLED` and
  `DSS_REDACTION_CONFIG_PATH` to the DSS container, so setting the flag in
  `.env` turns redaction on. Off by default; the path defaults to the example
  rules in the image (#133)
- Redaction runs first on every turn. Intent, moderation, the planner, the
  composer and the audit record see tags such as `«phone_1»`; a kept value
  reaches only the provider's `/select` call and the farmer's own answer.
  Counted per entity in `dss.redaction.found`, never by value (#133)
- A spaCy name identifier for redaction (`en_core_web_sm`), turned on by a
  `- type: spacy` entry in the rules file. English only, and off in the example
  file because it reads crop words as names. ADR-0016 (#136)
- Redaction rules for three farm identifiers: PM Kisan registration number
  (2 letters, 9 digits), AgriStack farmer ID (11 digits) and AgriStack farm ID
  (2-letter state code, 12 digits). All three are kept for the provider that
  needs them. Shape only — the farm ID's check digit is not verified (#133)
- Redaction of identity details in a farmer's text. PII identifiers — regex
  today, behind a `PiiIdentifier` port — find Aadhaar, PAN, GSTIN, IFSC, card,
  phone, email and announced names; core replaces them with tags such as
  `«phone_1»` and keeps or destroys each value by an `entities:` policy. The
  rules file lists the identifiers, which run side by side. Off unless
  `DSS_REDACTION_ENABLED=true`. ADR-0015 (#133).
  A phone with and without its country code gets one tag; an email is kept as
  written; a number starting with 0 is never a card; a declared name may follow
  a title or a colon. An identifier whose spans fall outside the text is
  dropped for the turn. A card or Aadhaar found by joining gaps must be written
  in its real groups (`groupings:`), so a phone followed by a quantity stays a
  phone. An identifier takes one text per call.
- The OpenTelemetry Collector as the export hub: one OTLP stream from the DSS,
  fanned out to Langfuse (traces, with message content) and ClickHouse (traces,
  metrics and logs, with it removed). Grafana reads ClickHouse. ADR-0014 (#141)
- Log signal over OTLP — `dss.trace` lines become log records carrying their
  span's `trace_id`, so a dashboard can put a turn's logs next to its trace.
  Exported at INFO and above, which keeps DEBUG-only provider request and
  response bodies inside the process (#141)
- `grafana/dashboards/dss.json` and datasource provisioning — turn health,
  stage breakdown, cost and tokens, HTTP and errors. Checked in and UI edits
  disabled, so renaming a `dss.*` metric or a stage breaks something visible
  (#141)
- `./scripts/run-local.sh --with-grafana` — a local ClickHouse and Grafana
  (`docker-compose.observability.yml`) with the collector on its deployment
  config, so the dashboard can be watched on a laptop (#141)
- `otel/collector.local.yaml` — a collector for a laptop, with no ClickHouse
  exporter but the same ClickHouse allowlist, printed rather than stored
  (#141)
- The ClickHouse branch keeps an allowlist of attributes instead of deleting
  six content keys, which missed each agent run's `final_result` and exception
  text (#141)
- Provider fields for dashboards: `offered_provider_ids` and
  `answered_provider_ids` on `dss.discover`; `capability`, `answered` and
  `failure_class` on `dss.select`. Ids and classes only, never bodies (#141)
- What farmers ask, without their words: `dss.ask.*` on the turn span and a
  `dss.ask.count` counter, plus a "What farmers ask" dashboard row (#141)
- `scripts/run-local.sh`: one command for a local stack — Langfuse, the mock
  network and the DSS. Prerequisites are checked before anything starts and
  refused with the fix, never repaired: a missing `oan-edge` network, an
  `ENCRYPTION_KEY` that is not 64 hex characters, a too-short
  `LANGFUSE_INIT_USER_PASSWORD`. Secrets live in a gitignored `.env.local`,
  because `pydantic-settings` reads `.env` into `Settings` and never into
  `os.environ`, where the SDKs look (#138)
- `OPENAI_BASE_URL` / `OPENAI_API_KEY` passed through in `docker-compose.yml`,
  so a non-`azure:` model string can reach an OpenAI-compatible proxy. Unset
  by default, which leaves the Azure path unchanged (#138)
- Turn and HTTP metrics over OTLP: `dss.turn.duration`, `dss.turn.count`,
  `dss.turn.first_delta.duration` (time to first word),
  `dss.turn.composed.duration` (end of composition), `dss.turn.cost`,
  `dss.stage.duration` and `dss.stage.tokens`, plus request duration/count/status from
  `opentelemetry-instrumentation-fastapi`. Off unless
  `OTEL_METRICS_EXPORTER=otlp`, since the default endpoint is Langfuse, which
  discards metrics (#139)
- Duration and cost histograms carry bucket edges in seconds and USD. The SDK
  default is sized for milliseconds, which put nearly every value in one
  bucket. Logfire's exponential-histogram view is dropped, since a view beats
  a bucket hint (#139)
- HTTP requests publish metrics only, no spans. The instrumentor's spans became
  the trace root, added a span per streamed frame, traced the healthcheck, and
  carried the query string and exception messages (#139)
- A caller's `baggage` header is no longer copied onto spans, so it cannot set
  the Langfuse user, session or trace name (#139)
- A turn closed after its terminal event keeps its status. An SSE client
  hanging up after the answer no longer counts it as an error (#139)
- A model run that fails still records its tokens and cost, so a failing turn
  does not look cheaper than it was (#139)
- `DSS_MODEL_PROFILE` — one name for the whole model configuration, labelling
  every turn-level metric so two deployments can be compared (#139)
- `observability/stages.py` — the six stage names as a `Stage` enum, shared by
  span names and metric labels. ADR-0012 recorded their absence as a cost (#139)
- Network wire types: `NetworkAction`, `NetworkVersion`, `NetworkContext` (with
  a discover and a select shape) and `NetworkSchemaContext`, replacing bare
  string literals and two hand-built context dicts. `NetworkSchemaType` (in
  `core/provider_discovery/`, its only user) and `NetworkTransactionID` (in
  `core/shared/`) name the two vocabulary aliases in `core/` (#139)
- Scheme catalog: a `SchemeCatalog` port over a tenant-mounted CSV
  (`scheme_code,scheme_name,scheme_aliases`), indexed by normalized alias at
  boot. Nothing ships in the image; unset is inert plus a warning (#34)
- `core/enrichment`: resolves a scheme ask's `agriculture_subjects` to the
  official scheme name by longest whole-token alias span, gated on the
  classifier having already said `Scheme`. Not wired yet (#34)
- ADR-0008: scheme names resolved deterministically at intent time, as a
  pre-discovery hint rather than a governed-code source (#34)
- Scheme enrichment wired into the turn, between intent and discovery, with a
  `trace_component("enrichment")` span and a `scheme_resolved` trace line per
  match; `Orchestrator` now requires a catalog (#35)
- `log_event` trace helper for a decision a component made, as distinct from
  the enter/exit span saying it ran (#35)
- A scheme ask is now discovered on its subject category alone when the
  capability index resolves no `@type` — no published schema pack declares
  `Scheme`, so `/discover` was never called for one. The request carries the
  jsonpath filter and omits `schemaContext`; ADR-0009 (#52)
- `core/stream_response`: the composer's answer yielded in the pieces the model
  writes it in. Pieces pass through untouched, so concatenating them gives the
  completed claim exactly. ADR-0011 (#72)
- A span per stage of a turn — `dss.stage.<component>` from `trace_component`,
  plus `dss.discover`, `dss.select` and `dss.select.attempt`. So "which stage
  was slow" is answerable without reading log files (#138)
- `dss.turn` now carries `status`, the four model names, `first_delta_ms` and
  `composed_ms` — when the farmer first heard anything and when the answer
  finished writing, absent rather than
  zero on turns that never reach the composer (#138)
- `dss.stage.discovery` carries `asks_total` and `asks_failed`. One provider
  down is not a failed turn, and span status has no value between OK and
  ERROR (#138)
- ADR-0012: tracing stays in the application boundary — no tracing port, no
  span code in `core/`, enforced by `test_core_isolation` (#138)
- `LLMProvider.stream_text` — prose is not a schema, so `structured()` could not
  carry the composer. No whole-answer twin, and so no retry once a piece is out:
  re-issuing would write a different answer over words already sent (#72)
- `ClaimDelta` turn event, and the `output_text_delta` wire content type. No
  annotations on either — a block mid-write has no end index to cite over (#72)


### Changed
- `OTEL_METRICS_EXPORTER` now defaults to `otlp` and
  `OTEL_EXPORTER_OTLP_ENDPOINT` to the collector. Metrics shipped off because
  the endpoint was Langfuse, which discards them; the endpoint is a collector
  that forwards them, so the reason is gone (#141)
- Metric temporality is now delta rather than OTLP's cumulative default —
  ClickHouse stores what it is given, and a cumulative counter makes every rate
  panel compute a windowed difference in SQL (#141)
- `OTEL_SERVICE_NAME=dss` and `deployment.environment.name` are now set. Spans
  and metrics arrived as `unknown_service`, which is not viable in a ClickHouse
  other services also write to (#141)
- Langfuse credentials moved from the DSS to the collector. The DSS no longer
  sets `OTEL_EXPORTER_OTLP_HEADERS` at all, which also retires the `%20`
  URL-encoding trap that 401'd every export batch when written as a space (#141)
- The `otel-collector` compose service is no longer behind the `tracing`
  profile, and joins the external `oan-edge` network — previously asserted in a
  comment rather than declared (#141)
- `POST /v1/turns` with `Accept: text/event-stream` now sends one `claim.delta`
  per piece of the answer before `claim.completed`. Additive: `claim.completed`
  still carries the whole block, so a consumer that ignores unknown event names
  is unaffected. A JSON caller's request and response are unchanged (#72)
- Response composition moved out of `orchestration/` into `core/`: it no longer
  imports Pydantic AI, because `LLMProvider.stream_text` is now the seam. The
  prompt moved with it to `core/channel/prompt.py` (#72)
- `/select` now sends the ask's own `subjectCategories` instead of echoing back
  the ones the discovered resource advertised, so both hops of an ask agree on
  what was asked — a scheme ask no longer reaches a provider labelled `Crop`,
  and the empty array an unlabelled resource used to produce is unreachable.
  ADR-0010 (#96)
- An alias hit now sets an ask's `subject_categories` to `Scheme`, overriding
  the classifier — `subject_categories` is the only thing discovery routes on,
  and the classifier does not know "PKVY" names a scheme. A non-scheme ask is
  matched on its own extracted subject only, never the shared query (#36)
- `difflib` similarity fallback for a misspelled scheme name, after every
  exact lookup misses and only against an ask's extracted subject.
  `DSS_SCHEME_FUZZY_THRESHOLD` (default 0.85, `None` to disable); a match now
  reports whether it was exact or fuzzy (#37)
- Python project scaffolding: `pyproject.toml`, package layout, ruff, pytest (#57)
- Framework-boundary enforcement — `core/` cannot import `pydantic_ai` or
  `pydantic_graph`, checked by ruff and by an AST test (#57)
- pre-commit hooks and CI workflow (#57)
- Intent contract (`Intent`, `ActionType`) and request envelope (`UserTurn`,
  `UserDetails`) with BCP-47 language validation (#57)
- Policy schema (focused): `WordCheckPolicy` / `LlmPolicy` discriminated union,
  `PolicyPack`, and a YAML loader with the shipped default pack (#57)
- Moderation service: deterministic-first evaluation with a single batched LLM
  call, `ModerationDecision` (with `sanitized_query`/`warnings`), and fail-closed
  handling behind the `LLMProvider` port + Pydantic AI adapter (#57)
- Two policies: `profanity-filter` (redact-and-warn, non-LLM) and `delete-command`
  (LLM, hard reject) (#57)
- ADR-0002: redact-and-warn modelled as a `PROCEED`-carried transform (#57)
- Dev-only harnesses under `examples/`: a FastAPI `POST /moderate` server for curl
  testing and Logfire→OpenTelemetry export to a self-hosted Langfuse (not the
  committed entrypoint; that needs an ADR) (#57)
- District index for the `/discover` spatial filter: a place the farmer names
  ("I am from Pune") is extracted by intent as `Intent.place_name` and resolved
  to a district centroid through the new `AreaLookup` port and a checked-in
  784-row CSV, so a turn that carries no coordinates still gets a spatial
  filter. A turn with no resolvable location asks the farmer which district
  they are in (`requires_input`) instead of answering from nowhere (#19)

### Fixed
- The session id now really reaches every span. The processor meant to stamp
  it was never added: logfire's tracer provider is not an SDK one, so the
  check before adding it always failed. With no `langfuse.session.id`,
  Langfuse fell back to each agent run's own `gen_ai.conversation.id` and
  showed one session per agent. The processor now goes in through
  `logfire.configure` (#138)
- Every span in a turn carries the turn's session id, not just `dss.turn`.
  Langfuse says an attribute it filters on has to be on each span, so the
  agent runs inside a turn were showing a different session (#138)
- `dss.discover` and the select spans now say what the call was. They carried a
  name and a duration only, so six of them in a turn were indistinguishable.
  `dss.discover` gains the capability it queried and how many capabilities and
  answers came back; `dss.select` gains the provider and how many attempts it
  took, and each failed attempt the status code that failed it — so a 503 and a
  429 are no longer identically shaped boxes. Shape only — the bodies hold the farmer's query and stay on the DEBUG
  log lines, per §6.1 (#138)
- Spans carry an exception's type, not its message. `SelectFailed` embeds the
  provider's response body, which echoes the farmer's query. §6.1 (#138)
- A cancelled turn leaves red spans, not green — OpenTelemetry ignores
  `BaseException`, which is what cancellation is (#138)
- A crashed turn carries `status=error` instead of no status (#138)
- `/discover` no longer raises when a capability is missing from the
  schema-context index; raising cancelled every sibling query (#138)
- A `/discover` call's request and response log lines share a `span_id` again
  (#138)
- The turn consumers close the turn generator with `aclosing`, so an abandoned
  stream no longer logs an OpenTelemetry error per held span (#138)
- Citations now carry `sourceName` and `url`. Both were declared in the
  contract — `Annotation.sourceName` even ships an example — and never
  populated, so every annotation reached a caller as a bare `sourceId`. On the
  SSE path that id resolved against nothing until `turn.completed` arrived, so
  `Claim` now carries the sources its citations resolve against (#59)
- `sources[]` now names who authored the data, from the response's own
  `resourceAttributes.source`, rather than the network participant that served
  it — a provider relaying IMD cites IMD, falling back to its own name when the
  block is absent. `sourceUri` becomes `Source.url` when it is http(s), which
  was previously always `null`. Sources key on `(provider, originator)`, so one
  provider relaying two originators is now two citable sources (#58)
- The planner prompt now marks a field by the `format` its pack declares, as it
  already did for a list. `arrivalDate` is a `string` like every free-text
  field and `format: date` is what separates them; the model wrote "this week"
  (#55)
- The turn's geometry reaches a `location` the pack *declares*, rather than one
  it lists as filterable. `AgricultureFacility` declares it and leaves it out
  of `filterable_paths` — the search origin is not a filter over advertised
  values — so "krishi kendra near me" reached the provider with no point to
  search around. MandiPrice still gets none: it names `market.location`, the
  market's own coordinates (#55)
- The planner prompt now marks a field that takes a list. The model wrote
  `"modal, minimum, maximum"` for `supportedPriceFields`, which the pack types
  `array<string>`; validation could only reject it, and the retry carried no
  more information than the first attempt, so the budget ran out and the turn
  ended `unavailable` (#55)
- A `select` narrowing an advertised *object* now merges into it instead of
  replacing it, with the advertised value winning a conflict. The model set the
  two `market` fields `profile.json` offers and the rest of the object went
  with them — including `marketName` — and it wrote the district from the
  question into `marketCode` (#55)
- Three more `select` defects, each behind the last. `_flatten` dropped the `[]`
  a pack writes for a path inside an array, so the *correct* nested shape was
  rejected (`'parameters.parameter' is not a filterable field`) — every weather
  select cost a wasted model round trip, and the model learned to send the path
  string itself as a key, which passed and reached the provider. The turn's
  geometry no longer overrides a `location` the provider advertised, since a
  pack's `location` is sometimes the resource's own identity rather than the
  query. And the model's list now selects from the advertised one rather than
  replacing it, so a narrowed item keeps the fields the model could not send
  (#55)
- `select` now sends the attributes `/discover` returned as the base of the
  request, with the model's values narrowing them, instead of rebuilding the
  object from scratch. MandiPrice requires `market.marketName` but does not
  list it as filterable, so the model could not supply it and every call was
  rejected `SCH_SCHEMA_VALIDATION_FAILED` (#55)
- `select` now carries the farmer's own subject as a free-text filter instead of
  a label copied out of the provider's catalog. `describe_capability` showed
  every advertised list under "this provider serves only these values", so
  KnowledgeAdvisory's `topics` — which the pack declares as free text the caller
  composes — read as a closed enum, and "can i grow potato" / "i want to grow in
  pune" went out as `topics: ["Crop establishment"]` rather than `["Potato in
  Pune"]`. A field advertised under a path the pack declares filterable is the
  provider describing its own content, and is no longer shown as a vocabulary;
  the `provider-invocation` skill now says a settable field with no listed
  values is free text to write from the conversation. See ADR-0007 (#96)
- `Settings()` no longer raises when `.env` carries non-DSS vars the LLM SDK and
  Langfuse read directly (`OPENAI_API_KEY`, `OTEL_*`) — `extra="ignore"` (#57)
- `/discover` now matches its spatial filter against
  `resources[*].resourceAttributes.coverageAreas[*]` — where a resource
  *applies* — instead of `provider.availableAt[*].geo`, the provider's own
  location, which wrongly excluded a provider serving a district it is not
  based in. The JSONPath filter matches `subjectCategories` rather than
  `@type`, since the envelope's `schemaContext` already names the resolved
  type (#19)
