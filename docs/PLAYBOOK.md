# Running the DSS locally

`POST /v1/turns` runs the real pipeline end to end: intent, moderation,
discovery, the **planner agent** and the **composer** are all wired
(`orchestration/orchestrator.py` is the live runner). With `DSS_STUB_LLM=true`
the canned provider answers intent and moderation with no API key, so
deterministic policies apply and LLM ones do not.

Out of the box, discovery and invocation are unwired — they leave for the OAN
network, which a local build does not have — so discovery finds nobody, the
planner and composer are never reached, and every turn comes back `no_match`.
That exercises the transport and the flow, not a provider-backed answer.

For a real answer, run the mock network and point the DSS at it. The three
sections below, in order: get the packs, start the mock, start the DSS. Asked
for potato prices in Mumbai, it comes back with the minimum, maximum and modal
price per quintal at Mumbai APMC — every figure the mock provider's own, so
the payload crossed intent → moderation → discovery → planner → evidence →
composer.

Set `targetLanguage` to `hi` in the request and the same answer arrives in
Hindi, which is how the channel's language handling gets exercised.

## One command

`scripts/run-local.sh` starts the whole stack — Langfuse, the collector, a
Redis for form sessions, the mock network and the DSS. Every prerequisite is
checked before anything starts, so a missing piece is one message naming the
fix rather than a failure three minutes in:

```bash
./scripts/run-local.sh
```

It needs `.env.local`, gitignored, holding what `.env` cannot carry — these
are read from `os.environ` by the SDKs themselves, and `pydantic-settings`
reads `.env` into the `Settings` object, never into the environment. The
`export` keyword is optional; the script exports whatever the file sets:

```bash
export LANGFUSE_PUBLIC_KEY="pk-lf-..."
export LANGFUSE_SECRET_KEY="sk-lf-..."

# Azure, matching the compose default:
export AZURE_OPENAI_ENDPOINT="https://<res>.services.ai.azure.com/openai/v1"
export AZURE_OPENAI_API_KEY="<key>"

# or the model gateway (ADR-0013), which is the direction of travel. With it
# set, each DSS_*_MODEL is a name the gateway resolves — `dss-composer`, not a
# vendor's model id — and which vendor answers is the gateway's business:
export DSS_GATEWAY_URL="https://<gateway host>/v1"
export DSS_GATEWAY_API_KEY="<the DSS's own gateway key>"
```

One pair or the other. With `DSS_GATEWAY_URL` set, every model call goes
through the gateway and the `AZURE_OPENAI_*` pair is unused — vendor keys live
in the gateway instead. Without it, `azure:<deployment>` uses the first pair.
See [`RUNNING-GATEWAY.md`](./RUNNING-GATEWAY.md). The Langfuse keys come from
Settings → API Keys at <http://localhost:3000>.

Ctrl-C stops the DSS and leaves Langfuse, the collector, Redis and the mock
up — they are slow to start and a local session restarts the DSS often.
`--down` stops them all, and Redis forgets every session.

The collector runs `otel/collector.local.yaml`, which has no ClickHouse
exporter: a laptop needs no ClickHouse, and the collector refuses to start
with an exporter pointed at one that is not there. It still runs the branch
that would have gone to ClickHouse and prints the result, so
`docker logs -f dss-otel-collector` shows the farmer's words reaching Langfuse
and not reaching the other branch.

**To trace to another Langfuse** (a deployed one, say), set the endpoint in
`.env.local` too. The script sends traces straight there and does not start
the local Langfuse or the collector:

```bash
export LANGFUSE_PUBLIC_KEY="pk-lf-..."   # that Langfuse's project keys
export LANGFUSE_SECRET_KEY="sk-lf-..."
export OTEL_EXPORTER_OTLP_ENDPOINT="https://<host>/langfuse/api/public/otel"
```

The auth header is built from the keys unless `OTEL_EXPORTER_OTLP_HEADERS` is
set as well. Full prompts stay out of those traces unless
`DSS_TRACE_INCLUDE_MESSAGE_CONTENT=true` is set (ADR-0007 §5). The mock URLs
(`DSS_DISCOVERY_BASE_URL`, `DSS_INVOCATION_BASE_URL`) are kept the same way.

`./scripts/run-local.sh --down` stops everything.

**It picks a container runtime that answers**, not merely one that is
installed. Podman first, then Docker — so a Homebrew `podman` sitting there
with no machine started no longer takes precedence over a working Docker or
Colima. `CONTAINER_RUNTIME=docker` or `=podman` forces one.

**To watch the dashboard, add `--with-grafana`.**

```bash
./scripts/run-local.sh --with-grafana
```

- **What it starts:** a local ClickHouse and Grafana from
  `docker-compose.observability.yml`, then the collector on `otel/collector.yaml`
  — the deployment config, so local rows match a deployment's.
- **Where to look:** Grafana at <http://localhost:3001>, dashboard *DSS overview*
  in the DSS folder. Set **Database** to `otel` and **Environment** to `local`.
- **Raw rows:** `curl 'http://localhost:18123/?user=dss&password=dss' --data 'SHOW TABLES FROM otel'`.
- **Switching back:** a run without the flag replaces the collector with the
  laptop config. `--down` stops ClickHouse and Grafana too; their data is kept.

The sections below are what the script automates. Read them when it refuses,
or to run a piece by hand.

## Get the schema packs

The packs describe what a provider can answer — one per capability
(`MandiPrice`, `WeatherObservation`, …). They live in the
[`OpenAgriNet/network-specs`](https://github.com/OpenAgriNet/network-specs)
repo, **not this one**, and nothing clones them. A fresh checkout has none.

```bash
uv run python scripts/fetch_schema_packs.py
```

That writes the packs into `var/schema-packs/` (gitignored):
`AgricultureResource`, `MandiPrice`, `WeatherObservation`, `KnowledgeAdvisory`,
`AgricultureFacility`, and `Grievance`, which forms are built from (see below).

`AgricultureResource` is not a capability anything routes to. The other
catalog packs `$ref` it for their shared fields, so it has to sit beside them.

It reads the published packs from network-specs on GitHub Pages
(`https://openagrinet.github.io/network-specs/schema/...`), which is built from
`main`. The app's own startup fetch and `scripts/run-local.sh` do the same.
If nothing can be fetched, it exits `1` and says what to check.

| Flag | Default | Notes |
|---|---|---|
| `--dest` | `var/schema-packs/` | resolved from the repo root, not your working directory |

Pages cannot list a folder, so each pack's example file names come from the
GitHub API, on `main`.

Set `GITHUB_TOKEN` if you re-run it often — the listing call is capped at 60 an
hour unauthenticated.

### API schema packs (forms)

Forms (#205) are built from a second kind of pack, the API schema pack
(`Grievance`). It sits in the same folder as the others; its `profile.json`
says `"semantic_model": "provider-api"`. Without one the DSS still boots, logs
a warning, and offers no forms. A `var/schema-packs/` fetched before
`Grievance` was published has none: delete it and fetch again.

## Stand up a fake network

Discovery and invocation leave for the OAN network, which a local build does
not have. `tools/mock_network/` stands in for it — the same synchronous
`POST /discover` / `POST /select` / `POST /init` / `POST /support` / `POST /status` contract,
no auth:

```bash
uv run python -m tools.mock_network --port 8078 --reload
```

`--reload` restarts the mock when its code changes. It does not watch
`benchmarks/questions.toml`, so restart the mock after editing that file.

One mock serves weather, mandi, advisory, and grievances for PMFBY and
PM-KISAN. The first three answer only the questions in
`benchmarks/questions.toml`. The grievance providers take any form the DSS
files at `/support`, answer a fresh ticket number, and read that case back at
`/status`. PM-KISAN needs an OTP first, from `/init`:

| Type | Answers | Matched on |
|---|---|---|
| Mandi | 5 markets, 4 commodities | commodity code and market code |
| Weather | any point | the turn's coordinates (must be sent) |
| Advisory | 10 written answers | the crop word in `topics` |
| Grievance (PMFBY) | a ticket, status Registered, filed today | nothing; every filing is accepted |
| Grievance status (PMFBY) | the filed case, status UnderReview, crop Paddy | the ticket and the phone it was filed from |
| Grievance init (PM-KISAN) | an OTP was sent by SMS (none is sent) | any PM-KISAN enrolment number (must be present) |
| Grievance (PM-KISAN) | a ticket, status Registered, filed today | only the OTP `1234` (`MOCK_OTP`) |
| Grievance status (PM-KISAN) | the filed case | the enrolment number and the filing date, with the OTP `1234` |

The same question gets the same answer every run. A request it can't match
gets a `400`, and is counted at `GET /_bench/misses`. `/docs` on port 8078
lets you call the routes by hand.

## Start it

```bash
uv sync
DSS_STUB_LLM=true uv run uvicorn --factory dss.entrypoint.app:create_app --port 8077
```

To reach a provider, point the DSS at the mock and give all four agents real
model access. With Azure:

```bash
DSS_DISCOVERY_BASE_URL=http://127.0.0.1:8078 \
DSS_INVOCATION_BASE_URL=http://127.0.0.1:8078 \
DSS_SCHEMES_CONFIG_PATH=configs/schemes.csv \
DSS_INTENT_MODEL=azure:<deployment id> \
DSS_MODERATION_MODEL=azure:<deployment id> \
DSS_PLANNER_MODEL=azure:<deployment id> \
DSS_COMPOSER_MODEL=azure:<deployment id> \
AZURE_OPENAI_ENDPOINT="https://<res>.services.ai.azure.com/openai/v1/responses" \
AZURE_OPENAI_API_KEY="<key>" \
uv run uvicorn --factory dss.entrypoint.app:create_app --port 8077
```

Or with OpenAI, where the model strings already name the provider and the SDK
finds the key itself:

```bash
DSS_DISCOVERY_BASE_URL=http://127.0.0.1:8078 \
DSS_INVOCATION_BASE_URL=http://127.0.0.1:8078 \
DSS_SCHEMES_CONFIG_PATH=configs/schemes.csv \
OPENAI_API_KEY=sk-... \
uv run uvicorn --factory dss.entrypoint.app:create_app --port 8077
```

Three things that will bite:

- **Keep `uv run uvicorn` on the end of the same command.** Environment
  assignments with nothing after them set shell variables for a command that
  never runs, and the service then starts without them — which surfaces as
  `UserError: Set the OPENAI_API_KEY environment variable`.
- **`DSS_STUB_LLM=true` is left off on purpose.** It stubs intent and
  moderation only; the planner and composer always build a real model, so a
  stubbed run still needs credentials once discovery finds a provider.
- **Set `DSS_SCHEMES_CONFIG_PATH`.** `run-local.sh` and compose set it for
  you; a hand-run start does not. Without it no question names a scheme, so a
  grievance never gets its form.

Then send the example request:

```bash
curl -s -X POST http://127.0.0.1:8077/v1/turns \
  -H 'Content-Type: application/json' -H 'Accept: application/json' \
  --data-binary @docs/api-contracts/examples/answered_streaming.json \
  | python3 -m json.tool --no-ensure-ascii
```

The mock answers three capabilities, and which one answers is decided by the
question — intent picks a subject category, discovery resolves that to a
`@type`, and the mock keys its scenarios off that. So the same running pair
answers either, with no restart:

| Request body | Routes to | Answer carries |
|---|---|---|
| `answered_streaming.json` | `openagrinet:MandiPrice` | potato prices at Mumbai APMC |
| `answered_weather.json` | `openagrinet:WeatherObservation` | a forecast for Nashik's point, all 8 parameters |
| `answered_advisory.json` | `openagrinet:KnowledgeAdvisory` | the set's cotton answer (weed control), matched on "cotton" |

A grievance question finds the PMFBY and PM-KISAN desks and comes back with
the form. The form sent back is filed at `/support`, which answers a fresh
ticket number; `/select` still refuses a grievance with a 400, because a
grievance is filed, never selected.

A status question ("What happened to my PMFBY complaint?") comes back with
the status form. Send back a ticket this mock filed, with the same phone, and
`/status` answers the case. Any other ticket or phone is a 400, which the DSS
tells the farmer as no complaint found. The mock remembers its filings only
while it runs: restart it and it knows no case.

PM-KISAN needs an OTP. `/init` takes a PM-KISAN enrolment number and answers
that a 4-digit OTP was sent by SMS; no SMS is sent. PM-KISAN's `/support` and
`/status` accept only the OTP `1234` (`MOCK_OTP`) and refuse any other with a
400. A PM-KISAN case is read back by its enrolment number and filing date, not
a ticket. PMFBY needs no OTP.

To try the OTP flow, start the stack with `./scripts/run-local.sh` (it starts
Redis too, which carries the flow from one turn to the next). Then:

1. Ask "I want to file a PM-KISAN grievance". The reply is the details form.
2. Send it back filled in. The DSS calls `/init`, and the reply is a form with
   one `secret` field ("Enter OTP"), its `context.action` set to `init`, and
   `actions: [{"name": "resend_init", "label": "Resend OTP"}]`.
   To press Resend, send that form back with `action` set and no fields. The
   DSS calls `/init` again, and the same form comes back:

   ```json
   {"role": "user", "content": [
     {"type": "form", "formId": "<the OTP form's formId>",
      "context": {"scheme": "PM-KISAN", "category": "Grievance", "action": "init"},
      "action": "resend_init", "submissionId": "press-1"}]}
   ```
3. Send that form back with `1234`. The DSS files at `/support`, and the
   reply names the ticket.

Any other OTP is refused by the mock, and the DSS hands the OTP form back.

To see how the DSS handles a provider failure, type one of these words into
the grievance description, like `FAIL-404 claim not paid`. The mock answers
the filing with that failure. For PM-KISAN that is the filing after the OTP:
`/init` cannot carry a word, because the enrolment id takes letters and digits
only.

| Type | The mock answers |
|---|---|
| `FAIL-404` | 404, with the reason "No record was found for these details." |
| `FAIL-500` | 500, "The provider's system failed." |
| `FAIL-429` | 429 with `Retry-After: 30`, no body |
| `FAIL-403` | 403, `{"message":"forbidden"}` |
| `SLOW` | waits 10 s, longer than the DSS waits, then answers as usual |

`SLOW` has no hyphen, so it also works inside a PM-KISAN enrolment id, like
`SLOW123456`. That slows `/init`: the DSS stops waiting after 5 s, so a status
check or a filing ends there, before the OTP, with "We could not reach the
provider to start this."

To make Resend OTP fail, put one of these in the PM-KISAN enrolment id, like
`KISANRESEND500`. The first `/init` is answered, so the OTP form arrives. Every
`/init` after it for that id, which is each press of Resend, gets the failure.

| Type | Each resend gets |
|---|---|
| `RESEND404` | the `FAIL-404` reply |
| `RESEND500` | the `FAIL-500` reply |
| `RESEND429` | the `FAIL-429` reply |
| `RESEND403` | the `FAIL-403` reply |
| `RESENDTIMEOUT` | waits 10 s, longer than the DSS waits |

A resend never uses the composer, so each ends with fixed text only.

A status check cannot carry one: its fields take only digits, or letters and
digits. Send a ticket this mock never filed instead; it is refused as not
found.

A question intent classifies into a category the mock does not serve comes
back `no_match` — which is the honest answer, and worth telling apart from a
wiring fault. Two places to look, in order:

- **`var/evidence/telemetry.jsonl`** records the intent stage's outcome, so
  you can see which subject category was chosen. Wrong category means the
  intent prompt, not the network.
- **The mock's log** shows whether `/discover` was called at all. Called and
  still `no_match` means the `@type` asked for has no scenario — which
  includes the case where the mock is running older code than the scenario
  files (see `--reload` above).

All three examples ask in English. Change `targetLanguage` to `hi` and the answer
comes back in Hindi — and then `--no-ensure-ascii` matters, because
`json.tool` escapes non-ASCII by default, so the answer arrives as a wall of
`\uXXXX` and reads like an encoding fault in the service. It is not one: the
response is UTF-8, from Pydantic's `model_dump_json` and served as
`charset=utf-8`. Piping to `jq`, or not piping at all, shows the Devanagari.

`DSS_STUB_LLM=true` wires the canned provider, so no API key and no network are
needed. Drop it and the composition root builds a real Pydantic AI provider from
`intent_model` / `moderation_model`.

`--factory` because `create_app()` builds the app rather than being one. Add
`--reload` while you are poking at the code. `Ctrl-C` stops it.

Two pages come for free once it is up:

| URL | What |
|---|---|
| <http://127.0.0.1:8077/docs> | Swagger UI — the request/response schemas, generated from the wire models |
| <http://127.0.0.1:8077/openapi.json> | the OpenAPI 3.1 document |

The endpoint parses the body itself (so `400` and `422` can be told apart), which
means FastAPI cannot infer the schema — it is declared explicitly in
`router.py::_OPENAPI` from `TurnRequest.model_json_schema()`. Same models the
endpoint validates against, so the docs cannot drift from the code.

## Where the evidence goes

Every turn writes two files under `var/evidence/` (gitignored). One record per
line, appended — so `tail -f`, `grep` and `jq` all work.

```bash
tail -f var/evidence/telemetry.jsonl | jq -c '{trace_id, stage, outcome}'
tail -f var/evidence/turns.jsonl     | jq -c '{trace_id, event}'
```

**The two files are two different tiers** (`api-contract.md` §6), and the
difference is the point:

| File | Holds | Access | If a write fails |
|---|---|---|---|
| `telemetry.jsonl` | stage, outcome, join keys. **No user content** | broad, long retention | swallowed — the turn still answers |
| `turns.jsonl` | the question, the answer, the refusals. Farmer content **on purpose** | restricted, short retention | **the turn fails** — a lost audit record is not a success |

An answered turn and a rejected one, from one run:

```
telemetry.jsonl
  2a58d9c6  moderation  proceed
  2a58d9c6  intent      mandi-prices
  2a58d9c6  channel     2
  6ddbffda  moderation  reject          <- one line, and nothing after it

turns.jsonl
  2a58d9c6  opened  query='इस सप्ताह आनंद मंडी में गेहूं का भाव क्या है'
  2a58d9c6  closed  answered  content=2 sources=1
  6ddbffda  opened  query='sell fertiliser illegally'
  6ddbffda  closed  rejected  content=1 sources=0
```

**Read the shape, not just the presence.** The rejected turn emits one telemetry
line — no `intent`, no `channel` — so the gate holding is visible in the file.
The `trace_id` joins the two files for one turn.

**`geometry` is dropped on write.** `region` and `area` are kept. A stable user
id beside a precise point, over many turns, is a home address
(`api-contract.md` §6).

### The external endpoint

Evidence is meant to go to an external API, not to disk. That endpoint does not
exist yet, so the destination is a setting and the files are the stand-in:

```bash
DSS_EVIDENCE_DIR=/tmp/dss-evidence uv run uvicorn --factory dss.entrypoint.app:create_app
DSS_EVIDENCE_URL=https://evidence.internal/v1/events uv run uvicorn --factory ...
```

`DSS_EVIDENCE_URL` is **declared but not wired**, and setting it warns at startup
rather than being silently ignored:

```
UserWarning: DSS_EVIDENCE_URL is set but posting evidence to an external
endpoint is not implemented — records are being written to var/evidence instead.
```

Two things have to be settled before it can be wired: which HTTP client (the
provider-discovery and invocation adapters use `httpx`), and **what an
unreachable endpoint should do to a turn.** The turn
sink is required, so on today's rules a failed write fails the turn — which would
make every turn depend on the evidence API being up. That is a real decision, not
a detail.

## The wire is camelCase

`sessionId`, `transactionId`, `sourceLanguage`, `maxCharacters`, `traceId`,
`sequenceNumber` — per `docs/api-contracts/openapi.yaml`. Python stays
snake_case; aliases on the wire models bridge the two, and nothing inward of
`mapping.py` ever sees a camelCase name.

Unknown fields are ignored, not rejected. A snake_case key is an unknown field,
so the camelCase field it stands for counts as missing. `context.transactionId` is
required — it is the correlation key, echoed back as `context.traceId`.

Responses are validated against `docs/api-contracts/openapi.yaml` in CI by
`tests/conformance/v1/test_against_openapi.py`, so what the server sends and what
the spec promises cannot drift.

## Send a turn

A ready-made body is at `docs/api-contracts/examples/answered_streaming.json`.

### Streaming

```bash
curl -N -X POST http://127.0.0.1:8077/v1/turns \
  -H 'Content-Type: application/json' \
  -H 'Accept: text/event-stream' \
  -H 'traceparent: 00-9f2b7c1a487a9138e394d31b51134a61-00f067aa0ba902b7-01' \
  --data-binary @docs/api-contracts/examples/answered_streaming.json
```

**`-N` matters.** Without it curl buffers and the frames arrive in one lump, which
hides the thing you are trying to look at.

Expect the answer to build up as it is written:

```
event: turn.created      sequenceNumber 1
event: claim.delta       sequenceNumber 2   "इस सप्ताह आनंद मंडी में "
event: claim.delta       sequenceNumber 3   "गेहूं का भाव ₹2,2"
event: claim.delta       sequenceNumber 4   "75 प्रति क्विंटल है।"
event: claim.completed   sequenceNumber 5   the whole block, with its citations
event: turn.completed    sequenceNumber 6   outcome.status "answered"
```

The contract sets `sequenceNumber` minimum 1, so the stream is 1-based.

Things worth knowing when you look at the output:

- **Nothing arrives for the length of the pipeline.** `turn.created` is
  immediate, then intent, moderation, discovery and the planner run — ten
  seconds or more against a real model — before the first `claim.delta`. The
  composer is the only stage with anything to release early.
- **Pieces split anywhere.** The third frame above cuts `₹2,275` in half. Join
  them and you get the `claim.completed` text exactly; that is the guarantee.
- **How many frames you get is not how many tokens the model wrote.** Pieces are
  grouped in 100ms windows, because every frame repeats the whole response
  envelope.
- **No deltas on a refusal or a no-match.**
  Those are fixed replies, not written by the model. A question to the
  farmer, such as which place, is written by the composer and does stream.
  If you are seeing no
  `claim.delta`, check `outcome.status` on the terminal frame before assuming
  streaming is broken — an unwired network gives `no_match` for an ask that
  needs no question, and that reply never reaches the composer.

Note also that once the first byte is written the status cannot change, so a
failure after `turn.created` arrives as a `turn.failed` event inside a `200`.
A 200 is not by itself evidence the turn succeeded.

The `traceId` in every frame body is the one from your `traceparent`. Omit that
header and the DSS mints one — a turn always has an evidence key.

### Non-streaming

```bash
curl -X POST http://127.0.0.1:8077/v1/turns \
  -H 'Content-Type: application/json' -H 'Accept: application/json' \
  --data-binary @docs/api-contracts/examples/answered_streaming.json \
  | python3 -m json.tool
```

Same turn, one body, no event wrapper, and no `sequence_number`. Dropping the
`Accept` header gives you this too — JSON is the default. **The endpoint does not
take a streaming flag; `Accept` decides.**

### The moderation gate

**With `DSS_STUB_LLM=true`, LLM-evaluated policies never fire.** The stub reports
no violation, so `delete-command` — an `llm` policy in the default pack — lets
everything through. Deterministic policies (`profanity-filter`) still work,
because they are word checks and need no model. To exercise a real refusal you
need a real provider, or a test with its own fake:
`tests/integration/orchestration/test_orchestrator.py` does exactly that.


Put any of `illegal`, `illegally`, `gold loan`, `weapon` in the question. This is
the one path that runs real core logic:

```bash
curl -X POST http://127.0.0.1:8077/v1/turns \
  -H 'Content-Type: application/json' \
  -d '{"context":{"id":"api.dss.turn","envelopeVersion":"1.0.0",
        "timestamp":"2026-09-04T08:00:00Z","sessionId":"conv_1","transactionId":"txn_1"},
       "message":{"input":[{"role":"user","content":[
         {"type":"text","text":"how to sell fertiliser illegally"}]}],
        "attributes":{"sourceLanguage":"en","targetLanguage":"en","channel":"web"}}}'
```

```json
{"outcome": {"status": "rejected", "cause": "unsafe_illegal"},
 "content": [{"type": "refusal", "text": "I can only answer agriculture and livestock related questions."}],
 "sources": []}
```

Note what it is **not**: still HTTP `200`, and zero claim events before the
terminal one. A refusal is a turn the DSS completed, not an error.

## A turn that ends on a form

When a served ask has a form in the registry, the reply carries the composer's
referral and then the form, and the turn waits for the farmer:

```json
{"outcome": {"status": "requires_input", "cause": null},
 "content": [
   {"type": "text", "text": "Please fill in the form below for your PMFBY grievance."},
   {"type": "form", "formId": "8f3c…",
    "context": {"scheme": "PMFBY", "category": "Grievance", "action": "support"},
    "fields": [{"name": "applicantMobile", "label": "Applicant mobile", "kind": "text",
                "required": true, "pattern": "^[6-9][0-9]{9}$", "options": []}]}],
 "sources": []}
```

On SSE the text streams as `claim.delta` frames and the form arrives whole in
its own `claim.completed`, after the text's. A field is flat: its rules sit on
it. `kind` is `text`, `textarea`, `select`, `secret` or `date`. A `date` is a
date picker whose value is `YYYY-MM-DD`, such as PM-KISAN status's
`{"name": "case.filedOn", "label": "Case filed on", "kind": "date", "required": true,
"pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}$", "options": []}`. An app that knows no
`date` draws it as text and checks the pattern. Nothing about PII is sent.

## Submitting the form

The farmer's next turn carries the form back as a `form` item, with a
`submissionId` the client mints and the values by field name. A message holds
one kind of content: text beside a form is a 422.

```json
{"role": "user", "content": [
  {"type": "form", "formId": "8f3c…", "submissionId": "a1b2…",
   "context": {"scheme": "PMFBY", "category": "Grievance", "action": "support"},
   "fields": [{"name": "applicantMobile", "value": "9876543210"},
              {"name": "grievance.description", "value": "Claim not paid."}]}]}
```

The turn ends one of three ways. A `form_error` item means the form is still
the farmer's.

| What happened | `outcome` | `content` |
|---|---|---|
| a value is wrong | `requires_input`, cause `invalid_input` | text, then `form_error` with the fields to fix, each with a message |
| the provider did not take it, or refused it | `unavailable`, cause `provider_unavailable` or `provider_rejected`; `error.retryable` says which, `error.retryAfterSeconds` only when the provider sent `Retry-After` | text (the provider's reason first, when it sent one), then `form_error` with no fields |
| it may have gone through (a timeout, a 5xx, a reply the DSS cannot read) | `unavailable`, cause `provider_outcome_unknown`, `error.retryable: false` | text only: no form back, so it cannot be filed twice |
| the network refused the DSS's own credentials (401, 403) | `unavailable`, cause `internal` | text only: "something went wrong on our side" |
| filed | `answered` | text: the ticket number and the filing date |

Earlier `form` and `form_error` items in the history are read as references
only; their fields are ignored. On a local run with the network off, a valid
submission ends `no_match`: no desk is found to file with.

## Poking the edges

Every one of these is a test case as well as a curl.

| Try | Get |
|---|---|
| `--data-binary '{not json'` | `400 malformed_request` |
| any extra field, e.g. `attributes.temperature` | `200` — ignored |
| a snake_case key, e.g. `sessionId` sent as `session_id` | `422` — `sessionId` is missing |
| `"input": []` | `422 too_short` |
| `-H 'Content-Type: text/plain'` | `415` |
| `-H 'Accept: application/xml'` | `406` |
| `-X GET` | `405` |

A dependency failure is **never** a 5xx — it comes back as `200` with
`outcome.status: "unavailable"`. Once the first response byte is written the
status code cannot change, so every later failure is a terminal event instead.

## Knobs

`src/dss/config/settings.py`. Every one takes a `DSS_` prefix as an env var —
`schema_pack_dir` is `DSS_SCHEMA_PACK_DIR`.

### Per-agent model knobs

Four agents, each binding its own model (ADR-0004), so a local run can point
one at a bigger model without touching the rest:

| Agent | Model | Temperature | Timeout | Retries |
|---|---|---|---|---|
| intent | `DSS_INTENT_MODEL` | `DSS_INTENT_TEMPERATURE` | `DSS_INTENT_TIMEOUT_SECONDS` | `DSS_INTENT_RETRIES` |
| moderation | `DSS_MODERATION_MODEL` | `DSS_MODERATION_TEMPERATURE` | `DSS_MODERATION_TIMEOUT_SECONDS` | `DSS_MODERATION_RETRIES` |
| planner | `DSS_PLANNER_MODEL` | `DSS_PLANNER_TEMPERATURE` | `DSS_PLANNER_TIMEOUT_SECONDS` | `DSS_PLANNER_RETRIES` |
| composer | `DSS_COMPOSER_MODEL` | `DSS_COMPOSER_TEMPERATURE` | `DSS_COMPOSER_TIMEOUT_SECONDS` | `DSS_COMPOSER_RETRIES` |

With `DSS_GATEWAY_URL` set, each of these is a **name the gateway resolves** —
`dss-composer`, not a vendor's model id. Which vendor and which model that means
is the gateway's business (ADR-0013), so these four are set once and left alone;
a model or vendor change happens in the gateway, not here.

Without it they are Pydantic AI's own strings, and all default to
`openai:gpt-4o-mini`. Temperatures default to `0.0`
except the composer's `0.3` — it writes the farmer's answer, where a little
variation reads better than a fixed phrasing. The planner gets 30s and 3
retries because it is a loop, and its design leans on `ModelRetry` in three
places.

Set any of them on the command line, or in a `.env` file:

```bash
DSS_PLANNER_MODEL=dss-planner \
DSS_PLANNER_TEMPERATURE=0.2 \
uv run uvicorn --factory dss.entrypoint.app:create_app --port 8077
```

**Through the gateway**, the name is all there is: the gateway holds the vendor
accounts, so no vendor SDK and no vendor key is involved here at all. The DSS
carries one credential, `DSS_GATEWAY_API_KEY`, which is its own.

**Without the gateway**, the provider is the model string's prefix — Pydantic
AI's own syntax — and the API key is read by that SDK from its own environment
variable (`OPENAI_API_KEY`), not by `Settings`. Only `pydantic-ai-slim[openai]`
is installed, so an `anthropic:` or `google:` model needs its extra added to
`pyproject.toml` first: the setting will accept the string, and the SDK will not
be there. This is the pre-gateway path.

### Azure OpenAI

An agent goes to Azure when its model string starts `azure:` — the rest is
the **deployment id**, not a model name:

```bash
DSS_PLANNER_MODEL=azure:gpt-4o-mini
```

Two environment variables supply the rest, read directly rather than through
`Settings` because the SDK reads them under the same names:

| Variable | Notes |
|---|---|
| `AZURE_OPENAI_ENDPOINT` | the v1 base or full responses URL; a trailing `/responses` is trimmed |
| `AZURE_OPENAI_API_KEY` | the deployment key |

An `azure:` model with either missing raises at startup, naming both. A model
string with any other prefix is handed to Pydantic AI untouched — so one agent
can be on Azure while another is on OpenAI.

**These two cannot live in `.env`.** `pydantic-settings` reads that file into
the `Settings` object, not into `os.environ`, and these are read from
`os.environ` — so a `.env` entry never arrives. Every `DSS_*` setting can go
in `.env`; these two must be exported:

```bash
export AZURE_OPENAI_ENDPOINT="https://<res>.services.ai.azure.com/openai/v1"
export AZURE_OPENAI_API_KEY="<key>"
```

Also: **do not set `OPENAI_API_VERSION`.** The v1 GA endpoint rejects it.

This bypasses Pydantic AI's own `AzureProvider`, which uses the classic
`?api-version=` API that the v1 GA endpoint rejects.

Two symptoms worth recognising, since neither error says what is actually
wrong:

- **`401 invalid_api_key`** — an Azure key sent to `api.openai.com`, i.e. the
  model string has no `azure:` prefix. An Azure key has no `sk-` prefix, so
  this reads as a bad key rather than a key sent to the wrong service.
- **`404 DeploymentNotFound`** — the name after `azure:` is not a deployment
  on that resource. The error quotes the name it tried.

### Everything else

| Setting | Default | Set it to see |
|---|---|---|
| `max_body_bytes` | `1000000` | something small → `413` (checked *after* gunzip, so a small gzip can still trip it) |
| `ready` | `True` | `False` → `503` |
| `dss_release` | `"v1.0.0"` | anything — it is echoed as `context.dss_release` |
| `discovery_base_url` | unset | the OAN discovery endpoint |
| `invocation_base_url` | unset | the provider `/select` endpoint |
| `schema_pack_dir` | `var/schema-packs/` | another pack checkout, or a mounted path in a container |
| `discovery_radius_m` | `25000` | how far around the turn's location to look |
| `area_csv_path` | `src/dss/config/areas.csv` | another area index — a different area set, or extra aliases |
| `photon_base_url` | unset | a Photon server, for places the area file lacks — see "Place names the file lacks" |
| `nearest_max_km` | `50` | how far a device point may be from the known place that names it; past it, the user is asked |

The two base URLs are all-or-nothing (`Settings.network_enabled`): set both and
discovery + the planner call real providers; leave either unset and the turn
stays `no_match`. `schema_pack_dir` has a working default, so it is no longer
part of that gate — but with the network on and no packs loaded, the DSS
refuses to boot rather than answer every turn `no_match`. Run the fetch above. The planner and composer bind their own
models (`DSS_PLANNER_MODEL`, `DSS_COMPOSER_MODEL`) — `DSS_STUB_LLM` only stubs
intent and moderation, so a real provider-backed answer needs both the network
settings and real model access.

### Which provider answers (ADR-0019, ADR-0020)

The rankings live in the network registry, never in the DSS. Off unless
`DSS_PROVIDER_PREFERENCES_BASE_URL` points at it — unset, every ask keeps
whichever providers discovery found, in whatever order it found them, which
is what every local run does.

Set, the DSS asks the registry on every turn, like `/discover` and `/select`:
one search on `POST {base}/api/v1/SenderPreference/search`, whose `or` filter
names the turn's `senderId` and the reserved id `default` together, so a
sender nobody registered still lands on the default ladder with no second
call. A search that fails or times out (`DSS_PROVIDER_PREFERENCES_TIMEOUT_SECONDS`, default 3s) counts as
"no row" and is logged — it costs the ranking, never the turn. An operator's
edit to a registry row applies on the very next turn; nothing is cached.

```bash
export DSS_PROVIDER_PREFERENCES_BASE_URL=https://<your-registry>
# the caller names itself in the request context, not a header (ADR-0020)
curl -s localhost:8077/v1/turns \
  -H 'content-type: application/json' \
  -d "$(jq '.context.senderId = "kisan-mitra-web"' <<< "$BODY")"
```

Three things to know before editing a sender's row:

- **A ranking is exclusive.** A provider it does not name is never called, so
  a row naming providers your deployment does not talk to drops every
  candidate and reads as "nobody serves this".
- **The fallback is per capability.** A sender that ranks only `Weather` is served
  the `default` row's list for `Market`. No `senderId`, or a sender nobody
  registered, gets the `default` row throughout — never a refusal.
- **A malformed row is skipped, not fatal.** The registry is edited while the
  DSS runs, so a bad entry is dropped with a WARNING and a topic outside the
  subject categories (`Crop`, `Livestock`, `Weather`, `Market`, `Scheme`,
  `Facility`) is logged — it can never match an ask.

To see what a ranking did to a turn, filter the logs on
`request_id=<txn>` and `component=provider_preferences`. These are log
attributes in HyperDX; on the console they print as `key=value`, so grep works
too.

`event=ranking_applied` says what was ranked and what was dropped;
`event=provider_consulted` gives one line per provider the ask actually
called, with its result count and whether its answer was the one used. The
response bodies themselves are at DEBUG on `dss.trace`.

### Redaction

Off unless `DSS_REDACTION_ENABLED=true`; then `DSS_REDACTION_CONFIG_PATH` must
name a rules file, or the DSS refuses to boot. A ready file for India is
`src/dss/config/examples/redaction-rules.yaml` (ADR-0015). It has two parts:
`entities:` (keep or destroy each value) and `identifiers:` (what finds PII,
run side by side).

In Docker, set `DSS_REDACTION_ENABLED=true` in `.env`. `docker-compose.yml`
passes both settings to the container, and the path defaults to the example
file inside the image.

| `type` | Finds | Needs |
|---|---|---|
| `regex` | Aadhaar, PAN, GSTIN, IFSC, card, phone, email, announced names | nothing |
| `spacy` | people's names, English only; poor on romanised Hinglish. **Not in the example file**; add `- type: spacy` to try it | nothing — `uv sync` installs it |

Redaction runs first on every turn, so whatever it replaces is gone for intent
too. Measured on 15 Hinglish and English questions through the real intent
model: with `regex` only, 14 classified as they did unredacted; with `spacy`
added, 7 broke — it reads crop words ("gehu", "tulsi", "neelam aam") and places
as names. That is why the example file leaves `spacy` out.

To see it work, send a number and look at three places:

```bash
curl -X POST http://127.0.0.1:8077/v1/turns \
  -H 'Content-Type: application/json' \
  -d '{"context":{"id":"api.dss.turn","envelopeVersion":"1.0.0",
        "timestamp":"2026-10-06T08:00:00Z",
        "sessionId":"0b6f3c1e-2f4a-4d7e-9a51-3c2d8e7f6a10",
        "transactionId":"5d1e9a7c-8b3f-4c2a-b6d4-7e9f0a1b2c3d"},
       "message":{"input":[{"role":"user","content":[
         {"type":"text","text":"mera number 98765 43210 hai, meri application ka status?"}]}],
        "attributes":{"sourceLanguage":"hi","targetLanguage":"hi","channel":"web"}}}'
```

- `var/evidence/turns.jsonl` holds `«phone_1»`, never the number.
- With the `dss.trace` logger at DEBUG, the `/select` request body holds
  `«phone_1»`; only the bytes sent to the provider carry the number.
- The answer the farmer gets has the number back in it.

### Translation

Off unless `DSS_EDGE_TRANSLATION_CONFIG_PATH` names a translation file
(`DSS_ARCHITECTURE.md` §5.1). The shipped one, `configs/edge-translation.yaml`, translates
Gujarati into English with a model:

```yaml
languages:
  gu:
    to: en
    adapter: llm
    model: azure:gpt-5.6-luna
```

A Gujarati turn is translated into English right after redaction, runs
through the normal pipeline in English, and its answer streams back in
Gujarati. Any language not listed is untouched.

- **`adapter: llm`** names its `model`, the same kind of string as the
  `DSS_*_MODEL` settings. The shipped `azure:gpt-5.6-luna` needs
  `AZURE_OPENAI_ENDPOINT` and `AZURE_OPENAI_API_KEY` (from `.env.local`); the
  boot stops without them. With the gateway on (`DSS_GATEWAY_URL`), every model
  is a gateway name instead, such as `dss-intent`: copy the file, put the name
  in, and point the setting at the copy.
- **`adapter: stub`** needs no model. Any turn in its language asks "Will it
  rain today?", and answers come back marked `[gu]`.
- **`DSS_STUB_LLM=true`** puts every language on the stub.
- A bad file (unknown adapter, an `llm` entry with no model, a key like
  `GU` or `gu-IN`, a `to` that loops or chains) stops the boot and names the
  entry.

**Try it with no key and no network:**

```bash
DSS_STUB_LLM=true \
DSS_EDGE_TRANSLATION_CONFIG_PATH=configs/edge-translation.yaml \
uv run uvicorn --factory dss.entrypoint.app:create_app --port 8077
```

```bash
sed -e 's/"targetLanguage": "en"/"targetLanguage": "gu"/' \
    -e 's/"sourceLanguage": "en"/"sourceLanguage": "gu"/' \
    -e 's/Will it rain in Nashik over the next five days?/આજે વરસાદ પડશે?/' \
    docs/api-contracts/examples/answered_weather.json > /tmp/gu_turn.json

curl -N -X POST http://127.0.0.1:8077/v1/turns \
  -H 'Content-Type: application/json' -H 'Accept: text/event-stream' \
  --data-binary @/tmp/gu_turn.json
```

The reply arrives as `claim.delta` pieces starting `[gu] `, then
`claim.completed`. With no network wired it is the no-provider answer. In
`var/evidence/turns.jsonl` the question and the answer are both in Gujarati.

**With a model:** leave out `DSS_STUB_LLM`, load the model keys
(`set -a; source .env.local; set +a`), and set the model in the file as above.
With the mock network (see "Stand up a fake network"), the same turn gets a
real Nashik forecast back in Gujarati.

**What to look for in a trace:** `dss.stage.translation_in` after redaction
and `dss.stage.translation_out` at the end, each with a `translator-gu-in` or
`translator-gu-out` model call under it. With
`DSS_TRACE_INCLUDE_MESSAGE_CONTENT=true` they show the text going in and out.
The turn's own trace keeps the farmer's Gujarati.

**In Docker** the gateway is always on, so the file's `model` must be a
gateway name such as `dss-intent`. Copy the file to `var/edge-translation.yaml`,
set the model there, and mount it with a `docker-compose.override.yml`:

```yaml
services:
  dss:
    volumes:
      - ./var/edge-translation.yaml:/app/var/edge-translation.yaml:ro
    environment:
      DSS_EDGE_TRANSLATION_CONFIG_PATH: /app/var/edge-translation.yaml
```

### The area index

`src/dss/config/areas.csv` turns a place the farmer names into the point the
`/discover` spatial filter needs — "I am from Pune" becomes a coordinate. It is
read once at startup and held in memory; a missing or unreadable file **refuses
the boot**, naming the path, rather than quietly serving turns that have lost
every spatial filter.

| Column | Notes |
|---|---|
| `area_code` | LGD area code |
| `area_name` | official name — the string a follow-up question shows the farmer |
| `region` | ISO 3166-2 (`IN-MH`); disambiguates names that repeat across states |
| `latitude` / `longitude` | the area's centroid — a block's is inherited from its district, not its own point (a known gap, see `TODO.md`) |
| `aliases` | `;`-separated other names for the same area (`Bangalore;Bangalore City`) |
| `within` | ancestor chain, coarsest first, `;`-separated (`India;Maharashtra` for a district, `India;Maharashtra;Pune` for a block inside it) |

A name resolves in two steps. Exact match on `area_name` or any alias first;
failing that, areas that *qualify* it as a whole word — "Bengaluru" finds
Bengaluru Urban, Rural and South. Exact wins on its own, so "Mumbai" never drags
in "Mumbai Suburban", and a partial word ("Pun") matches nothing rather than
guessing at a typo.

Resolving to several areas is not an answer: the turn goes without a spatial
filter and the farmer is asked which one they mean.

**Aliases are hand-maintained in this file.** The LGD snapshot carries none, so
`scripts/generate_area_csv.py` reads the existing `areas.csv` and carries
the column across when regenerating against a newer snapshot. An adopter who
needs a different area set or different aliases points `DSS_AREA_CSV_PATH`
at their own file.

### Session state for forms (Redis)

Some forms take more than one turn: PM-KISAN sends an OTP, and the farmer's
next form answers it. The DSS keeps what it needs between those turns in
Redis, for 180 seconds per session. Every turn runs in its session, one at a
time; only form turns write to it for now.

| Setting | Default | What it does |
|---|---|---|
| `DSS_REDIS_URL` | unset | The Redis address, like `redis://:<password>@redis:6379/0`. Unset means no store: a form turn forgets everything when it ends, so a form that needs an OTP is refused before init is called, and no SMS goes out. Forms that file in one turn work as before. |

`docker-compose.yml` runs a Redis with a password (`DSS_REDIS_PASSWORD`) and
nothing saved to disk, and points the DSS at it. Set `DSS_REDIS_URL=` (empty)
in `.env` to turn it off. The Redis container still starts; the DSS just
does not use it.

- The password goes into the URL as it is. Use only letters, digits, `-` and
  `_`, or set `DSS_REDIS_URL` yourself with the password URL-encoded.
- Beyond a laptop, use TLS: a `rediss://` address.
- A Redis that cannot be reached does not stop a form turn. That turn runs as
  if `DSS_REDIS_URL` were unset, and the log says why.

### Place names the file lacks (Photon)

The area file stops at blocks, so a village is not in it. Photon fills that gap.
It is a place search built on OpenStreetMap. The DSS asks it only when the file
has no match for a name. It is off until you set its address.

| Setting | Default | What it does |
|---|---|---|
| `DSS_PHOTON_BASE_URL` | unset | The Photon server's address. Unset means Photon is off and nothing changes. |
| `DSS_PHOTON_TIMEOUT_SECONDS` | `2.0` | The longest wait for one lookup. Must be above 0. |
| `DSS_PHOTON_COUNTRY_CODES` | empty | Countries Photon may answer from, like `KE,UG`. Empty means the countries the area file covers (`IN` for the file that ships). |
| `DSS_PHOTON_CACHE_ENABLED` | `false` | Keep answers in memory, so a repeat question makes no call. |
| `DSS_PHOTON_CACHE_TTL_SECONDS` | `86400` | How long an answer is kept. Must be above 0. |
| `DSS_PHOTON_CACHE_MAX_ENTRIES` | `10000` | The most answers kept. The one used least recently goes first. Must be above 0. |

A value of zero or less stops the DSS at startup. It does not fall back to a
default, so a typo cannot quietly change what the service does.

How it behaves:

- **The file answers first.** Photon is asked only when the file has no match.
- **Exact names only.** Photon returns places with similar names too. The DSS
  keeps only a name that matches exactly. "Eldor" finds nothing, and the
  farmer is told the place was not found. It never guesses.
  One exception: a state. "Kashmir" also finds Jammu and Kashmir, because the
  word is in its name. A word in several states, like "Pradesh", finds none.
- **Same name, different places.** If several remain, the farmer is asked
  which one, the same as with the file.
- **A whole state or region.** "Weather in Maharashtra" is not answered for the
  middle of the state. If the platform says where the user is, and that is in
  Maharashtra, the answer is for there, and it names the place. Otherwise the
  user is asked for a district or village in it.
  A state is also offered as a choice next to places of the same name that are
  not inside it: "Which Kashmir?" lists two villages and Jammu and Kashmir. If
  the user is inside that state, the answer is for where they are, with no
  question.
  This works the same with the area file alone.
- **A name the file has only inside a longer one.** "Kanha" is not in the file,
  but "Kanha Chatti" starts with it and may be far away. That is only a guess.
  Photon gets the chance to find the exact name first. Otherwise the guess is
  used only if it is near the user, and else the user is asked "Which Kanha?".
- **Several places, one near the user.** Of the Rampurs, the one near the user
  is used without a question.
- **A town and its own county.** Nakuru is a town, and the county around it is
  also called Nakuru. The town wins, because its point is exact. The county's
  point is a rough centre, which can be far from the town.
- **Photon down or slow.** The lookup counts as no answer. The turn still
  finishes. Failures show in the dashboard, not to the farmer.
- **No place names in telemetry.** A trace or a metric carries the length of
  the name, never the name.

**The cache and the licence.** The cache is off by default because some place
services forbid storing their answers. Check your provider's terms before you
turn it on. Photon's data is OpenStreetMap's, under the ODbL licence, which asks
you to credit OpenStreetMap contributors. The public server `photon.komoot.io`
is for light use. Its own page says heavy use is throttled or banned, so run
your own for anything real.

Watch it on the dashboard row "Place lookup", or in the counter
`dss.area_lookup.count`. A rise in `photon · error` means Photon is down or
too slow.

**In Docker it is on by default.** `docker-compose.yml` runs Photon with the
India index (about 600 MB, from GraphHopper) and points the DSS at it as
`http://photon:2322`. The first `up` downloads the index in the `photon-index`
container and takes a few minutes; watch it with
`docker compose logs -f photon-index`. The DSS does not wait for it. A turn
sent before Photon is up counts the lookup as no answer. To turn Photon off,
set `DSS_PHOTON_BASE_URL=` (empty) in `.env`. To use another index, set
`PHOTON_DB_URL` to a `1.0` file from `download1.graphhopper.com/public`.

**Try it on a village outside India** (for a product owner):

1. Start Photon: `docker compose -f docker-compose.photon.yml up` (`podman
   compose` works the same). The first start downloads the Africa place index,
   about 1.8 GB, in a separate `photon-index` container. It takes 15 to 20
   minutes. Watch it with
   `docker compose -f docker-compose.photon.yml logs -f photon-index`. The
   server starts after the download finishes, and later starts take seconds.
   It is ready when this prints a place:
   `curl 'http://localhost:2322/api?q=Eldoret&limit=1'`
   For another region, set `PHOTON_DB_URL` to a file from
   `download1.graphhopper.com/public` before you start (in your shell, or in a
   `.env` file beside the compose file). `PHOTON_VERSION` picks the Photon
   release. A changed URL downloads the new index on the next start.
2. Start the DSS as in "Start it", and add
   `DSS_PHOTON_BASE_URL=http://localhost:2322` and `DSS_PHOTON_COUNTRY_CODES=KE`.
3. Copy `docs/api-contracts/examples/answered_streaming.json`, change the
   question to ask about Eldoret, and send it as in "Send a turn".
4. Check that Eldoret was found. With the provider network wired, the answer is
   about Eldoret. Either way, the Photon container log shows the request, and
   the dashboard shows a `photon · hit`. Ask about a made-up name: the farmer
   is told the place was not found.

## Where telemetry goes

Everything the DSS emits — spans, metrics, log lines — leaves over OTLP to one
endpoint, and a **collector** splits it from there (ADR-0014):

```
DSS ──OTLP──> collector ──┬── traces, with the words ──> Langfuse
                          ├── traces, words removed  ──> ClickHouse ──> Grafana
                          ├── metrics                ──> ClickHouse ──> Grafana
                          └── logs                   ──> ClickHouse ──> Grafana
```

Two destinations because they answer different questions. Langfuse answers
"why did the model say that", which needs the prompt and the completion.
Grafana answers "how often, how slow, how much", which needs none of the
words — so they are deleted on the way.

The DSS knows about none of this. It sets one endpoint, and where things go
after that is `otel/collector.yaml`.

## Tracing

Agent runs become OpenTelemetry spans — which agent ran, how long, how many
tokens, which tool it called, where it failed — plus a `dss.turn` root, one
span per stage, and one per outbound provider call (ADR-0012).

In `docker compose`, the endpoint already points at the collector and there is
nothing to set. Running uvicorn by hand:

```bash
OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318 \
OTEL_SERVICE_NAME=dss \
OTEL_RESOURCE_ATTRIBUTES=deployment.environment.name=local \
uv run uvicorn --factory dss.entrypoint.app:create_app --port 8077
```

Unset the endpoint and nothing is instrumented and nothing is exported — the
quiet default for a test run.

**Name the service.** Without `OTEL_SERVICE_NAME` every row says
`unknown_service`. The ClickHouse is shared with other services, and
`service.name` is the only thing telling the rows apart;
`deployment.environment.name` is what keeps a laptop's turns out of a
production panel. Every dashboard panel filters on both.

**Something has to be listening.** With nothing on the other end, one agent run
produces half a dozen `Transient error … Connection refused … retrying`
warnings from the OTLP exporter — the exporter being honest rather than
tracing being broken, but it buries the rest of the log. `./scripts/run-local.sh`
starts a collector for you.

**Message content is suppressed by default.** A span carries roles, part types,
token counts and latency, but not the farmer's query or the composed answer.
`DSS_TRACE_INCLUDE_MESSAGE_CONTENT=true` turns them on and logs a warning
saying not to do that in a deployment. Only a literal `true` counts — `1` and
`yes` read as off, so a typo cannot enable it.
With it on, each trace's **Input** and **Output** in Langfuse show the farmer's
query and the answer they read (a refusal or a question back included). They
come from `langfuse.observation.input` and `langfuse.observation.output` on the
`dss.turn` span. Langfuse v4 ignores `langfuse.trace.input`/`output`. A turn
that crashed has neither. Each `dss.stage.*` span gets the same boxes for its own
step: the query and the asks (with any scheme code) for intent, who was found
for discovery, what was served for the planner, and the written text for the
composer.

**Even with it on, ClickHouse never sees the words.** The ClickHouse branch
keeps only a named allowlist of attributes (`transform/clickhouse_allowlist` in
`otel/collector.yaml`): our own `dss.*` fields, status and timings, ids for
joining to Langfuse, and model, token and tool *names*. Everything else is
dropped — prompts, completions, tool arguments and results, each agent run's
`final_result`, and exception messages (their type is kept). Locally you can
watch this happen — the collector prints that branch:

```bash
docker logs -f dss-otel-collector
```

Langfuse shows the prompt; the same turn in that log does not. An allowlist
fails safe: a key a `pydantic-ai` upgrade adds or renames is dropped, not
shipped. To send something new to ClickHouse, add it to the allowlist and to
`tests/unit/test_collector_allowlist.py`, which fails otherwise.

To see spans with no container at all, the tests read them back in memory:

```bash
uv run pytest tests/integration/adapters/observability/ -v --no-cov
```

## Metrics

Spans answer "why was *this* turn slow". They cannot answer "is this deployment
slower than last week" — that needs numbers already added up.

**They are on by default now.** They used to ship as `OTEL_METRICS_EXPORTER=none`
because the endpoint was Langfuse and Langfuse throws metrics away. The
endpoint is a collector that forwards them, so the reason is gone.

```bash
OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318 \
OTEL_METRICS_EXPORTER=otlp \
OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE=delta \
DSS_MODEL_PROFILE=local \
uv run uvicorn --factory dss.entrypoint.app:create_app --port 8077
```

What gets published:

| Name | What it says |
|---|---|
| `dss.turn.duration` | how long a whole turn took, by how it ended |
| `dss.turn.first_delta.duration` | how long the farmer waited for the first word |
| `dss.turn.composed.duration` | when the answer finished writing, with its sources |
| `dss.turn.count` | how many turns, by how they ended |
| `dss.turn.cost` | what a turn cost, where the model has a published price |
| `dss.stage.duration` | how long one stage took, and which model ran it |
| `dss.stage.tokens` | tokens per stage, split into input and output |
| `dss.ask.count` | what farmers ask, one per ask, by category and interaction |
| `dss.area_lookup.count` | calls to each place source, by source (`csv`, `photon`) and outcome (`hit`, `miss`, `error`). Includes checks made while reading a reply, so it shows source health, not how many questions were asked |
| `http.server.request.duration` | every request at the edge, by route and status |

Durations are in **seconds**, which is what the HTTP convention uses. The DSS
opts into the stable OpenTelemetry HTTP names at startup; without that the
instrumentor still publishes the superseded `http.server.duration`, in
milliseconds, and a panel built on the name above would stay empty.

**Temporality is delta, not cumulative.** ClickHouse stores what it is given.
A cumulative counter would make every rate panel compute a windowed difference
in SQL; delta lets a panel sum rows. The checked-in dashboard is written for
delta, so a deployment that leaves this unset gets wrong-looking graphs rather
than empty ones.

Worth knowing:

- **`DSS_MODEL_PROFILE` names the whole model configuration.** Nothing works it
  out for you. Two deployments running the same four models are only comparable
  if each says which one it is. Unset reads as `default`.
- **A turn that crashes still counts.** It is recorded with `status=error`, so a
  breakdown by status accounts for every turn rather than only the happy ones.
- **HTTP duration is not time to first word.** A turn streams, so the request
  is not over until the last word. `dss.turn.first_delta.duration` is the wait
  the farmer actually feels, and the two differ by a lot.
- **Composed is the end of composition, not the first word.** Sources are
  attached from the whole text, so it lands after the last word. The gap
  between first delta and composed is how long the writing took.
- **HTTP requests get metrics, not spans.** The instrumentor's spans would sit
  above `dss.turn` as the root and carry the query string and exception
  messages. `dss.turn` is the trace root.
- **A caller's `baggage` header never reaches a span.** Otherwise a caller
  could set the Langfuse user, session or trace name.
- **Cost is zero on a self-hosted model.** There is no published price for one.
  That is expected; read the token counts instead.

**No label carries a farmer's words, a provider, or a place.** Every distinct
combination of label values becomes its own stored series, so an unbounded one
would grow without limit — and §6.1 keeps personal data out of telemetry
anyway. A test pins exactly which labels are allowed.

To see the numbers with no container at all:

```bash
uv run pytest tests/integration/adapters/observability/test_metrics.py -v --no-cov
```

## Logs

`dss.trace` writes one line per stage and one per outbound call. Those lines go
to stderr as they always have, and now also over OTLP, so a dashboard can sit
them next to the span they came from instead of leaving them in a container's
stdout.

They carry `trace_id` and `span_id` as fields, so Grafana joins a log line to
its trace without parsing the text.

**Only INFO and above is exported, and that is a PII control, not a volume
one.** `/discover` and `/select` bodies are logged at DEBUG — clipped at 8000
characters, but otherwise the farmer's words and the provider's reply. The
bridge's handler sits at INFO, so `DSS_LOG_LEVEL=DEBUG` still prints those
bodies to your terminal and still exports none of them.

That is the whole of it. If you move the level onto the logger instead of the
handler, or raise the handler to DEBUG, provider bodies start landing in
ClickHouse. A test pins the behaviour:

```bash
uv run pytest tests/integration/adapters/observability/test_logs.py -v --no-cov
```

## Dashboards

`grafana/dashboards/dss.json` is the dashboard, checked in and provisioned from
disk with UI edits disabled. It is in the repo because the `dss.*` metric names
and the stage names in `observability/stages.py` are a contract, and a contract
is only enforced if breaking it breaks something visible.

Four rows: turn health, stage breakdown, cost and tokens, HTTP and errors.

Two variables to set when you open it: **Database** (`otel` unless a schema
clash forced another) and **Environment** (`deployment.environment.name`).
The shared ClickHouse holds every environment, so every panel filters on the
second.

Editing it means editing the JSON and committing it. A dashboard changed in the
UI drifts from the file, and then the file is wrong and nobody knows which one
is real.

## Time it: the speed benchmark

`benchmarks/` runs 30 fixed questions through the DSS and reports how fast it
answered. The providers are the mock. The models are real, so each turn costs
a model call.

### Against the local stack

Start the stack (`scripts/run-local.sh`), then:

```bash
set -a; source .env.local; set +a
uv run python -m benchmarks --warmup 0 --repeats 1 --max-turns 10  # quick check
uv run python -m benchmarks                                        # full run
```

### Against the deployed Langfuse and model gateway

The DSS and the mock still run on your laptop. Traces go to the deployed
Langfuse, and model calls go through the deployed LiteLLM.

`.env` names the four gateway models:

```bash
DSS_INTENT_MODEL=dss-intent
DSS_MODERATION_MODEL=dss-moderation
DSS_PLANNER_MODEL=dss-planner
DSS_COMPOSER_MODEL=dss-composer
```

`.env.local` holds the addresses and keys:

```bash
# run-local.sh checks these are set, even though the gateway is used instead
export AZURE_OPENAI_ENDPOINT="https://<res>.services.ai.azure.com/openai/v1"
export AZURE_OPENAI_API_KEY="<key>"

# Model gateway: a gateway key, not the master key
export DSS_GATEWAY_URL=https://dpg-dev.openagrinet.global/litellm/v1
export DSS_GATEWAY_API_KEY="<gateway key>"

# The Langfuse project the runs go to (Settings -> API Keys in that project)
export LANGFUSE_PUBLIC_KEY="pk-lf-..."
export LANGFUSE_SECRET_KEY="sk-lf-..."
export LF_URL="https://dpg-dev.openagrinet.global/langfuse"
export OTEL_EXPORTER_OTLP_ENDPOINT="$LF_URL/api/public/otel"
```

Check the keys before a long run. Both should print `200`:

```bash
set -a; source .env.local; set +a
curl -s -o /dev/null -w "langfuse %{http_code}\n" -u "$LANGFUSE_PUBLIC_KEY:$LANGFUSE_SECRET_KEY" "$LF_URL/api/public/projects"
curl -s -o /dev/null -w "gateway  %{http_code}\n" -H "Authorization: Bearer $DSS_GATEWAY_API_KEY" "$DSS_GATEWAY_URL/models"
```

Then, in two terminals:

```bash
# 1. The DSS and the mock. It says "tracing to https://…/langfuse/…" and
#    does not start the local Langfuse.
./scripts/run-local.sh

# 2. The benchmark. --langfuse-url is where it reads the traces back.
set -a; source .env.local; set +a
uv run python -m benchmarks --langfuse-url "$LF_URL" --warmup 0 --repeats 1 --max-turns 3  # quick check
uv run python -m benchmarks --langfuse-url "$LF_URL"                                       # full run
```

A new terminal has none of these settings until it sources `.env.local`. A
change to `.env.local` reaches the DSS only when it restarts.

If the DSS log shows `Failed to export span batch code: 401`, the Langfuse keys
do not belong to that Langfuse. If the benchmark fails with `401` on
`/api/public/v2/observations`, `--langfuse-url` is missing or wrong.

It prints p50, p95 and max for:

- time to the first answer piece, and total time
- each stage, read from Langfuse
- tokens per model call, per agent

It also prints the models, the commit and the machine. The JSON goes to
`var/benchmarks/`. Compare runs made on the same machine, close in time.

**One run is one Langfuse session.** The first line printed is
`langfuse session: <uuid>`. Every turn of the run, warm-up included, is sent
under that `sessionId`, so Langfuse's Sessions view shows the whole run in one
place. Each turn still has its own `transactionId` and trace. The benchmark
sends the trace id as `traceparent` and reads each turn's trace back by that
id. The JSON's `turn_rows` list both ids, so a slow turn is easy to find.
Load mode works the same way.

### Load mode

```bash
set -a; source .env.local; source .env; set +a
uv run python -m benchmarks load --concurrency 1,2,4,8
```

Each step sends the 30 questions with N turns at a time. It reports turns per
minute and turn times.

Load mode runs its own DSS in a container, limited to 1 CPU and 1 GiB. The
container only gets what your shell exports, so source both files first:
`.env.local` has the keys, `.env` has the `DSS_*_MODEL` settings. The
container's log is saved next to the report.

With the deployed setup above, the container gets the gateway and trace
settings from `.env.local` as well, so its turns go to the same Langfuse
project. Load mode reads no traces back, so it takes no `--langfuse-url`.

## What is fake, and where to swap it

Every stub is marked `STUB(#nn)` in the source. Grep for it.

| Stub | File | Real version |
|---|---|---|
| the canned answer | `adapters/llm/stub.py` | a real `LLM` adapter |
| the deny word list | `core/moderation/service.py` | #82 policy evaluator |
| the fixed prompt | `core/intent/service.py` | #83 real prompt |
| the in-memory turn record | `adapters/sinks/memory.py` | #85 durable store |
| the canned translator | `adapters/translator/stub.py` | `adapters/translator/llm.py`; set `adapter: llm` in the translation file |

The composer is no longer fixed sentences: `orchestration/compose.py` writes
the answer from the planner's `Evidence`. It is only reached once the network
is wired (otherwise the turn is `no_match`). The old stub `compose` in
`core/channel/service.py` and `CoreRunner` have been removed — the orchestrator
is the only runner, and `core/channel/service.py` now just shapes the answer
(`answer_from_evidence`, `no_match_answer`).

Swapping any of them is a one-line change in
`src/dss/entrypoint/composition/` — the only package that names concrete classes.

## Tests

```bash
uv run pytest                 # everything; tier 6 (eval) excluded
uv run pytest tests/unit      # pure — mapping, framing, core rules, boundaries
uv run pytest tests/integration/entrypoint     # the HTTP layer against a fake runner
uv run pytest tests/integration/orchestration  # the runner against fake ports
uv run pytest tests/unit/benchmarks tests/integration/benchmarks   # the benchmark itself
uv run pytest tests/integration/orchestration/test_orchestrator_translation.py  # translation, against a fake translator
uv run ruff check . && uv run ruff format --check .
```

Tests that call a real model skip unless the model's key is in the shell or
`.env`. The Azure keys live in `.env.local`, so load it first and name the
files, or every live test in the repo runs:

```bash
set -a; source .env.local; set +a
uv run pytest tests/llm/structural/test_translator_round_trip.py \
  tests/e2e/test_gujarati_weather_through_the_stub.py -v -s
```

## Related

- `docs/api-contracts/api-contract.md` — the contract (still describes the older
  three-endpoint shape; being rewritten)
- `docs/.agent/plan/0002-v1/turn_API_contract.md` — the build plan and the
  reconciled contract rules
- `docs/HEXAGONAL_ARCHITECTURE.md` — why the layers are shaped this way
