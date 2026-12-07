# How I found the API

This is the path I actually took, in order, including the dead ends. It is
written to be re-read later, so each step says what I did, what I saw and what
it told me.

## 1. Rule out portals that are captcha-gated or PDF-only

Before looking at any API, I opened each candidate portal in Chrome with
DevTools' Network tab filtered to **Fetch/XHR**, ran a search, and asked two
questions: *does the data arrive as JSON?* and *is there a captcha anywhere in
the flow?*

- **DRT** has a JSON backend, but both the case-status and cause-list forms
  show an image captcha. Stop.
- **NCLT**'s cause list is a server-rendered HTML table of PDF links, and its
  case search has a captcha. Stop.
- **ITAT** has a captcha on case status. The **Supreme Court** cause list is a
  grid of PDFs. Stop.
- **e-Jagriti** (consumer commissions) is a React single-page app. As soon as it
  loads, the network log fills with calls to `https://e-jagriti.gov.in/services/...`
  that return `application/json`. The cause-list form (date, commission, court
  number) has **no captcha**. Promising.

Lesson: on Indian government portals, a React or Angular front end is the
strongest hint that a JSON API sits behind it. Server-rendered PHP or Drupal
sites tend to publish PDFs instead.

## 2. Watch what the cause-list page sends

On <https://e-jagriti.gov.in/cause-list> I chose *NCDRC → NCDRC → All courts*,
kept today's date and clicked **Get Causelist**. Three XHRs fired:

```
POST /services/courtmaster/courtRoom/v1/getByCourtIdAndCommissionId   {"courtId":"","commissionId":11000000}
POST /services/courtmaster/courtRoom/v1/getAllEjclData                {"commissionId":11000000,"clDate":"2026-12-07"}
POST /services/master/master/v2/getjudgeListByCourtId                 {"courtId":0,"commissionId":11000000}
```

`getAllEjclData` was the big one (~1 MB), so that is where the cause list lives.
To see the request bodies and headers I wrapped `XMLHttpRequest.prototype.send`
in the page console so each call was logged. The app only set two headers itself:
`Accept` and `Content-Type: application/json`. Nothing looked like a token.

## 3. Read the response shape

```json
{
  "message": "All EJCL data fetch successfully!",
  "status": 200,
  "error": "false",
  "data": [
    {
      "slno": 610595, "courtId": 3, "commissionId": 11000000,
      "clDate": "2026-12-06T18:30:00.000Z", "isFinal": true,
      "clData": "[{\"slno\":1,\"caseNumber\":\"NC/RP/673/2017\", ... }]"
    }
  ]
}
```

What stood out:

- **`clData` is a JSON string inside JSON.** You have to `json.loads` it a
  second time. Each element is one listed case: `caseNumber`, `causelistTypeName`
  (e.g. "FOR ADMISSION"), `judgeName[]`, `complainantList[]`, `respondantList[]`,
  the advocates, attached interlocutory applications (IAs) and more.
- **`error` is the string `"false"`**, not a boolean, and the body repeats its
  own `status` next to the HTTP status.
- **The dates are off by one.** I asked for 7 Dec, and the page header says
  "Monday the 07th December 2026". But the outer `clDate` is
  `2026-12-06T18:30:00.000Z`, and every inner `dateOfHearing` is `"2026-12-06"`.
  18:30 UTC is midnight in India (UTC+5:30), so the server stores IST midnight as
  UTC and the inner field keeps only the UTC date. **I confirmed this on a second
  date**: for 4 Dec the outer value was `2026-12-03T18:30:00.000Z` and the inner
  one `2026-12-03`. The fix is to convert to `Asia/Kolkata` before taking the date.
- **Misspellings are part of the contract:** `respondantList`,
  `respondant_name`, `comissionId` (inner) next to `commissionId` (outer).
- **Messy text:** in the raw data, 131 of 2,477 names had leading or trailing
  spaces and 84 had double spaces. `stateName` is often a single space `" "`.
  `previousCaseNumber` sometimes doesn't parse (`SC/23/A/17/358`).
- **Case numbers encode the forum:** `NC/RP/673/2017` (national),
  `SC/7/CC/1404/2017` (state 7), `DC/482/CC/123/2026` (district 482), each
  followed by type / number / year.
- **`vcLink` contains Webex/Meet links *with meeting passwords*.** These are
  never stored or committed.

## 4. Run two more searches to vary the inputs

- *Maharashtra → Central Mumbai → court 1*: the body gained `"courtId": 1`, and
  the commission id was `11270482`. Comparing it with others showed a pattern:
  **`11` + 2-digit state code (`27` = Maharashtra) + 4-digit district (`0482`)**. (I first read it as a 3-digit district. The client's first live run derived state `70`, and the portal answered 404, which is how I caught it.)
  NCDRC is `11000000`, and the Maharashtra state commission is `11270000`.
- *The same court on Sunday 6 Dec*: the response was **HTTP 400**
  `{"message":"CL Data not found with the given input.","status":400,"data":null,"error":"true"}`.
  So "no cause list today" is a 400, not an empty 200. The UI then falls back to
  `getEGCL`, which returned an empty list.

## 5. Replay outside the browser and remove things one at a time

I replayed the request with curl, with no cookies and no browser headers, and got
200 and the full payload. I then wrote `scripts/ablation.py`, which sends the
request from Python/httpx with one thing changed at a time, sleeping 1.1 s
between calls. Results from the run on 7 Dec 2026:

| variant | HTTP | portal message |
|---|---|---|
| browser-like Accept/Origin/Referer + our UA | 200 | All EJCL data fetch successfully! |
| only `Content-Type` + our UA | 200 | All EJCL data fetch successfully! |
| only `Content-Type`, **no User-Agent** | 200 | All EJCL data fetch successfully! |
| only `Content-Type`, **UA `python-httpx/0.29.0`** | **403** | nginx `403 Forbidden` (HTML) |
| only `Content-Type`, UA `curl/8.7.1` | 200 | All EJCL data fetch successfully! |
| no headers at all | 400 | Missing required parameter. |
| `Content-Type: text/plain` | 400 | Missing required parameter. |
| form-encoded body | 400 | Missing required parameter. |
| body without `courtId` | 200 | (all court rooms) |
| body without `clDate` | 400 | Date of Hearing cannot be blank or empty. |
| body without `commissionId` | 400 | commissionId is null or not Long type |
| `clDate` as `07-12-2026` | 400 | Malformed JSON request |
| `commissionId` as a string `"11270482"` | 200 | (accepted) |
| unknown `commissionId` 99999999 | 400 | **CL Data not found with the given input.** |
| a Sunday | 400 | **CL Data not found with the given input.** |
| GET instead of POST | 400 | Missing required parameter: 'commissionId' … |
| `{}` | 400 | commissionId is null or not Long type |

No response in the run set a cookie.

**The minimal request is therefore:**

```
POST https://e-jagriti.gov.in/services/courtmaster/courtRoom/v1/getAllEjclData
Content-Type: application/json
User-Agent: <anything except python-httpx/*>

{"commissionId": 11270482, "clDate": "2026-12-07", "courtId": 1}   # courtId optional
```

Two things in that table shaped the client:

1. **The User-Agent block.** My first discovery run used httpx's default UA, and
   *every* endpoint returned an nginx 403, including one that had worked 30
   seconds earlier with no UA. One curl request after a pause got 200, which
   isolated the cause: nginx denies the `python-httpx/*` string. I treat this as
   a library-UA denylist, not a gate on the data (curl and no-UA both pass). The
   client sends one fixed, honest UA, `ejagriti-causelist-client/0.1`. It never
   pretends to be a browser, and it treats any 403 as final.
2. **An empty list and an unknown commission look identical** (same 400, same
   message). The client checks commission ids against the portal's own
   directory first, so a typo is reported as an error rather than as "no
   hearings today".

## 6. Where does the session come from? (It doesn't.)

I expected to find a session cookie or CSRF token to bootstrap. There isn't one:
no request sets or needs a cookie, and the ablation shows nothing beyond the body
and `Content-Type` matters. Searching the JS bundle (`main.*.js`) for
`Authorization` found the axios interceptor:

```js
const a = sessionStorage.getItem("token");
A.headers.Authorization = a ? `Bearer ${a}` : null
```

So a bearer token exists only **after login** (for advocates filing cases).
Anonymous cause-list reads send none. The client's "session bootstrap" is
therefore **directory discovery**, which every request needs anyway:

| Purpose | Endpoint | Body |
|---|---|---|
| National and state commissions | `GET /services/master/master/v2/getAllCommission` | — |
| District commissions in a state | `POST /services/master/master/v2/getCommissionDetailsByStateId` | `{"stateId": 27}` |
| Court rooms of a commission | `POST /services/courtmaster/courtRoom/v1/getByCourtIdAndCommissionId` | `{"courtId": "", "commissionId": 11000000}` |

The same bundle grep also turned up `getEjclDataByCommissionIdAndDate` and
`getEjclDataById`. Judging by the names of the functions that call them in the
bundle (`getJudgeGenerateCauselistView`, …), they back the judge-side
cause-list screens. I haven't tested them and don't use them.

## 7. "Pagination"

The portal has **no pagination parameters**: no `page`, `offset` or `size`
appears in the bundle or in any request, and one call returns a whole day. For
NCDRC that is about 1 MB. The natural unit of paging is the **court room**: one
`getAllEjclData` call per `courtId`. The client therefore:

1. lists the commission's court rooms (bootstrap),
2. fetches them one per page at ≤ 1 request/s, and
3. stops after `max_pages` and reports `truncated: true` if it had to.

This keeps each response small, lets the Lambda stay inside its 15 s budget,
and means a slow or failing court room doesn't lose the others.

## 8. What I would check next

- Whether `isFinal: false` lists (drafts) appear before the day and change, which
  matters for alert de-duplication.
- How long a list stays available after its date.
- Whether the UA denylist grows. If it ever blocks this client's UA, the
  right move is to stop and ask the portal's maintainers (NIC), not to rotate.
