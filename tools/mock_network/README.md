# Mock network

A stand-in for the OAN network, for running the DSS locally and in tests. It
answers the same five calls the real network adapter offers: `/discover`,
`/select`, `/init`, `/support` and `/status`. There is no auth and no signing.

## Run it

`./scripts/run-local.sh` starts it for you, on port 8078, with Redis and the
DSS. To run it alone:

```bash
uv run python -m tools.mock_network --port 8078 --reload
```

Then point the DSS at it with `DSS_DISCOVERY_BASE_URL` and
`DSS_INVOCATION_BASE_URL` set to `http://127.0.0.1:8078`. Tests mount the same
app in process, so there is one mock, not two that can disagree.

## What it answers

| Question about | Answer |
|---|---|
| Mandi prices | potato prices at Mumbai APMC |
| Weather | a forecast for Nashik |
| Crop advice | the cotton answer on weed control |
| A complaint (grievance) | the PMFBY and PM-KISAN providers, and the form |

`/select` answers only the speed benchmark's questions
(`benchmarks/questions.toml`). Anything else is refused with a 400.

## Complaints

- **PMFBY:** every filing is accepted and gets a ticket number.
- **PM-KISAN:** needs an OTP. `/init` takes the enrolment id (letters and
  digits) and says an OTP was sent. No SMS is sent: the only OTP it accepts is
  `1234`. Any other OTP is refused with a 400.
- **Status:** send back a ticket this mock filed, with the same phone (PMFBY),
  or the same enrolment id and filing date with OTP `1234` (PM-KISAN). Anything
  else is a 400, which the DSS reads as "no complaint found".

The mock remembers its filings only while it runs. Restart it and it knows no
case.

## Failing on purpose

Each trigger makes the mock answer with a failure, so you can see how the DSS
handles it. A trigger matches anywhere inside a value, so `FAIL-404 claim not
paid` works.

### A filing: put it in the grievance description

| Trigger | The mock answers |
|---|---|
| `FAIL-404` | 404, with the reason "No record was found for these details." |
| `FAIL-500` | 500, with the reason "The provider's system failed." |
| `FAIL-429` | 429 with `Retry-After: 30`, no body |
| `FAIL-403` | 403, `{"message":"forbidden"}` |
| `SLOW` | waits 10 s, longer than the DSS waits, then answers as usual |

For PM-KISAN the description is only sent with the OTP, so the failure comes
after the OTP form.

### The first OTP: put `SLOW` in the PM-KISAN enrolment id

The enrolment id takes letters and digits only, so only `SLOW` fits, like
`SLOW123456`. The first `/init` times out, and the flow ends before the OTP
form.

### Resend OTP: put it in the PM-KISAN enrolment id

A resend sends `/init` only the enrolment id. The first `/init` for that id is
answered, so the OTP form arrives; every one after it (each press of Resend)
fails.

| Trigger | Example id | Each resend gets |
|---|---|---|
| `RESEND404` | `KISANRESEND404` | the `FAIL-404` reply |
| `RESEND500` | `KISANRESEND500` | the `FAIL-500` reply |
| `RESEND429` | `KISANRESEND429` | the `FAIL-429` reply |
| `RESEND403` | `KISANRESEND403` | the `FAIL-403` reply |
| `RESENDTIMEOUT` | `KISANRESENDTIMEOUT` | waits 10 s, longer than the DSS waits |

The OTP already sent still works after a failed resend: `1234` files the
complaint.

### A status check

Its fields take only digits, or letters and digits, so no trigger fits. Send a
ticket this mock never filed: it is refused as not found.

## What the DSS does when a filing fails

| Failure | The DSS reads it as | The farmer sees |
|---|---|---|
| 404 (any 4xx but 401, 403, 408, 429) | refused | the provider's reason in plain words, then the fixed text; the form comes back |
| 500, or a timeout | outcome unknown | the reason when there is one, then "We could not confirm whether this went through…"; no form, so nothing is filed twice |
| 429 | not sent | "try again" text; the form comes back |
| 403 | an internal error: the provider refused our credentials | "Something went wrong on our side."; no reason is ever shown |

A status check or the first `/init` reads the same kinds, with its own text;
for a status check, an unknown outcome hands the form back, since nothing is
filed. A resend never uses the composer, so a failed resend shows fixed text
only.
For the full picture, see `docs/PLAYBOOK.md` and `docs/DSS_ARCHITECTURE.md`.

## Code

- `app.py`: the routes, the complaint flows and the triggers.
- `catalog.py`: which catalog answers which `@type`.
- `matching.py`, `generators.py`: how `/select` matches a question and builds
  its answer.
- `responses/`: the recorded catalogs.
- Tests: `tests/integration/tools/test_mock_network.py`.
