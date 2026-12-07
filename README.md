# ejagriti-causelist

**The data layer behind a daily cause-list alert for India's consumer commissions.**
It reverse-engineers the private JSON API behind the government's e-Jagriti
portal (NCDRC, state and district commissions), rebuilds it as a typed Python
client that cleans up the portal's messy fields, and serves it from AWS Lambda
behind a Function URL.

Built as a portfolio sample for the Backend/Integrations role at
[Claw Legaltech](https://clawlaw.in), whose hearing alerts, cause lists and
ClawScore sweeps all need exactly this kind of feed (see
[why this portal](docs/WHY_THIS_PORTAL.md)).

![The e-Jagriti cause-list search form](capture/site.png)

## What it does

```bash
uv run python -m ejagriti search --commission 11270482 --date 2026-12-07 --court 1
```

The portal sends this (double-encoded, shifted a day by UTC, misspelt, padded):

```json
{"clDate": "2026-12-06T18:30:00.000Z",
 "clData": "[{\"caseNumber\":\"DC/482/CC/191/2026\",\"dateOfHearing\":\"2026-12-06\",\"comissionId\":11270482,\"respondantList\":[{\"respondant_name\":\"Respondent  14\"}, ...]}]"}
```

You get this (names below are synthetic; see [capture/README.md](capture/README.md)):

```json
{
  "commission": {"id": 11270482, "name": "Central Mumbai", "state_id": 27, "level": "district"},
  "hearing_date": "2026-12-07",
  "pages_fetched": 1, "truncated": false, "next_cursor": null, "total_cases": 44,
  "pages": [{
    "court_id": 1, "hearing_date": "2026-12-07", "is_final": true,
    "cases": [{
      "serial": 2,
      "case_number": {"canonical": "DC/482/CC/191/2026", "forum": "district", "forum_code": "482",
                      "case_type": "CC", "number": 191, "year": 2026, "parsed": true},
      "case_type": "Consumer Complaint",
      "purpose": "FOR ADMISSION (FRESH MATTERS)",
      "bench": ["HON'BLE MEMBER 1", "HON'BLE MEMBER 2"],
      "complainants": ["Complainant 7"],
      "respondents": ["Respondent 8", "...", "Respondent 14", "Respondent 15"],
      "applications": []
    }]
  }],
  "source": "e-Jagriti, Department of Consumer Affairs, Government of India (https://e-jagriti.gov.in)"
}
```

## How the API was found

In short: I opened the portal's cause-list page with DevTools' network panel
open, saw that it is a React app calling `POST /services/courtmaster/courtRoom/v1/getAllEjclData`,
and replayed that call from Python with one header or field removed at a time.
It needs **no cookie, no token and no captcha**: just a JSON body with
`commissionId` and `clDate`. Along the way I found five things that shape the
client:

1. The data is **JSON inside a JSON string**.
2. Every date is **one day early**, because IST midnight is stored as UTC.
3. "No hearings today" is an **HTTP 400** with the same message as an unknown
   commission id.
4. There is **no pagination**, so the client pages by court room.
5. nginx **blocks the default `python-httpx` User-Agent**. The client sends an
   honest, fixed UA instead, never a browser one, and stops on any 403.

The full story, in the order I discovered it, is in
[docs/HOW_I_FOUND_THE_API.md](docs/HOW_I_FOUND_THE_API.md). The proof table
comes from [`scripts/ablation.py`](scripts/ablation.py).

## Architecture

```mermaid
flowchart LR
    E["EventBridge rule<br/>daily 18:00 IST"] -->|"tomorrow's list"| H
    U["Client<br/>(curl / alert job / app)"] -->|"GET or POST JSON"| URL["Lambda Function URL<br/>(public, no API Gateway)"]
    URL --> H["lambda_function.handler<br/>validate input · map errors · JSON log"]
    H --> C["ejagriti.Client<br/>bootstrap directory · page by court room<br/>≤1 req/s · retry 429/5xx with jittered backoff"]
    C -->|"POST /getAllEjclData<br/>POST /getByCourtIdAndCommissionId<br/>GET /getAllCommission"| P[("e-Jagriti portal<br/>e-jagriti.gov.in/services")]
    H -.-> L[("CloudWatch Logs<br/>one JSON line per call")]
```

## Live API

**Live URL:** <https://lnhx3dvut6g5w7q2yabf4iw7rq0tnxrw.lambda-url.ap-south-1.on.aws/> (AWS Lambda, ap-south-1)

Verified on 7 Dec 2026: the national commission's full list for that day came
back across two paged calls (199 + 135 = 334 cases, matching the browser
capture). Each call took 2.6–4.5 s and used 71 MB of the 256 MB allowed, with a
0.4 s cold start. The URL may be torn down later to stay within the free tier;
`./scripts/deploy.sh` recreates it, with a new address.

Opening the bare URL in a browser returns a short usage page with clickable examples.

```bash
URL="https://lnhx3dvut6g5w7q2yabf4iw7rq0tnxrw.lambda-url.ap-south-1.on.aws/"

# one court room of the national commission, tomorrow (India time) by default
curl -s "$URL?commission=NCDRC&court_id=1" | jq '.total_cases, .pages[0].cases[0].case_number'

# a district commission on a given date, all court rooms, 3 at a time
curl -s -X POST "$URL" -H 'content-type: application/json' \
     -d '{"commission":"11270482","date":"2026-12-07","max_pages":3}' | jq '{pages_fetched,truncated,next_cursor}'

# continue where it stopped
curl -s -X POST "$URL" -H 'content-type: application/json' \
     -d '{"commission":"NCDRC","date":"2026-12-07","cursor":4}'
```

| Parameter | Type | Notes |
|---|---|---|
| `commission` | string, required | numeric id (`11270482`) or national/state name (`NCDRC`, `MAHARASHTRA`). List ids with `python -m ejagriti commissions [--state 27]` |
| `date` | `YYYY-MM-DD` | default: tomorrow in India time |
| `court_id` | int | one court room only |
| `max_pages` | 1–10, default 5 | court rooms per call |
| `cursor` | int | the `next_cursor` from the previous response |
| `single_request` | bool | fetch every court room in one portal request (~1 MB for NCDRC) instead of paging |

Errors are `{"error": {"code", "message", "retryable"}}`:

| Status | Code | Meaning |
|---|---|---|
| 400 | `bad_request` | invalid input |
| 404 | `unknown_commission` | not in the portal's directory |
| 502 | `portal_refused` / `portal_rejected_request` / `portal_schema_changed` | the portal said no, or changed shape: not retryable |
| 503 / 504 | `portal_unavailable` / `portal_rate_limited` / `portal_unreachable` | try again later (`retryable: true`) |

## Run it locally

Needs [uv](https://docs.astral.sh/uv/). Python 3.12 is pinned.

```bash
uv sync
uv run python -m ejagriti search --commission 11270482 --date 2026-12-07 --court 1
uv run python -m ejagriti rooms --commission NCDRC
uv run python -m ejagriti commissions --state 27
```

```python
from datetime import date
from ejagriti import Client

with Client() as c:
    result = c.search("NCDRC", date(2026, 12, 7), max_pages=2)
    for page in result.pages:
        for case in page.cases:
            print(page.court_id, case.case_number.canonical, case.purpose)
```

## Tests

```bash
uv run pytest                                  # 73 tests, HTTP fully mocked with respx
uv run ruff check . && uv run ruff format --check .
EJAGRITI_LIVE=1 uv run pytest tests/test_live.py  # one real request to the portal
```

The tests use the scrubbed captures in [`capture/`](capture) and cover the
happy path, pagination and resuming from a cursor, the deadline cut-off, the
1 request/s spacing, empty results (the portal's 400), six kinds of changed
response shape that must fail loudly, 429 then success (honouring
`Retry-After`), 5xx and network retries, and 4xx/403 that must **not** be
retried. They also cover the Lambda's input validation and error mapping.
GitHub Actions runs lint and tests on every push.

## Deploy and tear down (AWS)

Free-tier friendly: one Lambda (python3.12, arm64, 256 MB, 15 s timeout), a
Function URL instead of API Gateway, no VPC or NAT, and 7-day log retention.
The IAM role can only write this function's own logs. `deploy.sh` also tries to
reserve a concurrency of 1, so the whole deployment stays at about 1 request/s to
the portal. New AWS accounts often aren't allowed to reserve concurrency; the
script says so and carries on.

```bash
brew install awscli && aws configure          # region ap-south-1 recommended
./scripts/package.sh                          # dist/lambda.zip (Linux arm64 wheels)
./scripts/deploy.sh                           # prints the Function URL
./scripts/teardown.sh                         # deletes schedule, function, URL, role, logs
```

**Daily schedule.** `deploy.sh` also creates an EventBridge rule
(`cron(30 12 * * ? *)`, 18:00 IST) that invokes the function with
`{"commission": "NCDRC", "single_request": true}`. With no date given, the
handler fetches *tomorrow's* list in one portal request and logs the summary.
That's the trigger a hearing-alert pipeline would hang off. Test invocation on
7 Dec 2026: 337 cases across 5 court rooms for 8 Dec, 2.7 s, 79 MB. Use
`SCHEDULE=0` to skip it and `SCHEDULE_COMMISSION=11270482` to point it at a
different commission.

Each invocation writes one JSON log line to CloudWatch:

```json
{"event": "search", "request_id": "…", "query": {"commission": "NCDRC", "date": "2026-12-07", "court_id": null, "cursor": null, "max_pages": 2},
 "pages_fetched": 2, "total_cases": 86, "truncated": true, "status": 200, "requests_made": 3, "latency_ms": 3009}
```

## Design notes

- **Errors are typed by whose fault they are.** `NetworkError`, `ServerError`
  (5xx) and `RateLimited` (429) are retried, at most 3 attempts with full-jitter
  exponential backoff. `ClientError` (4xx) is raised at once, and
  `PortalRefused` (403) is final. `SchemaError` is raised whenever the
  portal's response stops matching the Pydantic models.
- **Session bootstrap = directory lookup.** There is no session to start.
  The client loads the commission directory once (cached across warm Lambda
  invocations), checks the id before asking for a cause list, and pages through
  the commission's court rooms.
- **Normalisation:** IST dates, whitespace-collapsed and de-duplicated names,
  case numbers parsed into forum / code / type / number / year (unparseable ones
  are kept raw with `parsed: false`), and none of the portal's misspellings
  leak into the output.

## Responsible use

Public data only: the cause-list flow has no login and no captcha, and the
captcha-protected case search is never touched. The client sends at most 1
request/s, uses a 10 s timeout (4 s on Lambda), backs off on 429/5xx, and sends
an honest User-Agent. Captures are trimmed, and every person's name and
video-conference link is replaced before commit
([how](capture/README.md)).

Data source: **e-Jagriti, Department of Consumer Affairs, Government of India**
(<https://e-jagriti.gov.in>), designed and maintained by NIC. Its terms ask that
material be reproduced accurately and the source acknowledged. This project is
not affiliated with the portal or the Government of India.

## Layout

```
src/ejagriti/        client.py · models.py · errors.py · cli.py
lambda_function.py   AWS Lambda handler
scripts/             ablation.py · scrub_capture.py · package.sh · deploy.sh · teardown.sh
capture/             scrubbed real requests/responses + screenshot
docs/                WHY_THIS_PORTAL.md · HOW_I_FOUND_THE_API.md
tests/               pytest + respx
```
