# Why this portal

## What Claw does, and which features need court data

[Claw Legaltech](https://clawlaw.in) (Ahmedabad, founded 2023) sells a "legal
operating system" for Indian litigators. From its public site (read 07 Dec 2026):

- **Claw Platform**: case management with "real-time court tracking" and
  **Smart WhatsApp alerts** for live hearings, **custom cause lists** with
  Excel export, and a calendar. The site claims 9,102 courts covered, 23,820
  cases tracked daily and 1,00,581 cause lists generated.
- **Claw Enterprise**: "automatic fetch from every forum" for the legal teams of
  banks, NBFCs and corporates, with notice management and collections tracking.
- **ClawScore**: a due-diligence sweep of a person or company "across every
  forum and code in the country: Supreme Court, High Courts, district courts,
  tribunals, **consumer** and police", followed by litigation tracking that
  reports every new filing, hearing and disposal.

Directory listings (Stanford CodeX TechIndex, SoftwareSuggest, Freedom251) say
the same: daily cause lists, alerts by WhatsApp and email, and coverage of
district courts, High Courts, the Supreme Court and tribunals.

Every one of these features needs a **machine-readable daily cause list**: which
case is listed, before which bench, on which date. Hearing alerts, the cause
list view, the calendar and "new hearing" monitoring all derive from it.

## Shortlist, and what I found in each portal

I checked each portal in Chrome (DevTools network log) on 07 Dec 2026.

| Portal | Relevance to Claw | Data over JSON? | Login? | Captcha? | robots.txt / terms | Verdict |
|---|---|---|---|---|---|---|
| **DRT / DRAT** (drt.gov.in) | High: bank and NBFC recovery suits, the "Recovery" bucket on ClawScore | Yes (React app, `/DRT_application/public/index.php/api/v1/...`) | No | **Yes**, on both case status and cause list | `Disallow:` (empty), so everything is allowed | ✗ Captcha |
| **NCLT** (nclt.gov.in) | High: insolvency and winding-up | No. Cause lists are Drupal HTML pages linking to PDFs | No | **Yes**, on every case search form | robots.txt answered **403** to a plain client | ✗ Captcha, and PDFs only |
| **ITAT** (itat.gov.in) | Medium: tax appeals | Not reached | No | **Yes**, on case status | robots.txt returns a 404 HTML page | ✗ Captcha |
| **Supreme Court** (sci.gov.in) | High | No. The cause list is a grid of links to PDFs | No | Yes on case status; none on cause-list PDFs | Only `/wp-admin/` disallowed | ✗ PDFs, not an API |
| **e-Jagriti / consumer commissions** (e-jagriti.gov.in) | High: "consumer" is one of ClawScore's forums, and it covers the NCDRC, every state commission and its circuit benches, and the district commissions (48 in Maharashtra alone) | **Yes**. A React SPA over a JSON REST backend at `/services/...` | **No** | **None in the cause-list flow.** (Case search *does* have a captcha, so I stay out of it.) | No robots.txt (the SPA serves `index.html` for it). Terms allow reproduction if it is accurate and the source is acknowledged. Nothing in them addresses automated access. | ✓ **Picked** |

## Why e-Jagriti

1. **Relevant.** Consumer commissions are a forum Claw names explicitly. The
   commission hierarchy (national → state → district) has the same shape as the
   rest of the Indian judiciary, so the code generalises.
2. **Captcha-free and login-free.** The cause-list page calls a public JSON
   endpoint (`POST /services/courtmaster/courtRoom/v1/getAllEjclData`). Nobody
   has to sign in, and no captcha appears anywhere in that flow. I do **not**
   touch the case-search flow, which is behind a captcha.
3. **Allowed.** There is no robots.txt restriction and no login wall. The terms
   ask for accurate reproduction with attribution, and this project attributes
   the source in the README and in every API response (`source` field).
4. **Technically interesting.** The data comes back as JSON inside a JSON
   string, the dates are shifted by the IST→UTC offset, the field names are
   misspelt (`respondant`, `comissionId`), names carry stray whitespace, and
   "no cause list" is an **HTTP 400** rather than an empty 200. That is exactly
   the kind of mess a production integration has to normalise.

### One caveat, disclosed

The portal's nginx returns **403 for the default `python-httpx/x.y`
User-Agent**. curl, requests with no User-Agent and requests with a descriptive
UA all get 200 (proven in `scripts/ablation.py`). I read this as a string
denylist on a library's default UA, not a gate on the data. The client
therefore sends one fixed, honest UA (`ejagriti-causelist-client/0.1`, which you
can override). It never pretends to be a browser and never rotates. It treats
any 403 as terminal: no retry, and a clear "portal refused this client" error.
If the portal ever blocks this UA too, the right response is to stop.

### Polite-use rules this project follows

- At most 1 request per second (enforced in the client, not left to the caller).
- 10 s timeout per request, at most 3 attempts, and retries only on network
  errors, 429 and 5xx, with exponential backoff and jitter.
- Only the public, captcha-free cause-list and directory endpoints are used.
- No personal data is committed. See `capture/README.md` for how captures were
  scrubbed.
