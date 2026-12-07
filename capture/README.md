# Captures

Real requests captured on 2026-12-07 from the public e-Jagriti cause-list page
(<https://e-jagriti.gov.in/cause-list>). Three different searches were run in the
browser and the same requests replayed once outside the browser to save the
responses (01 with curl's default UA, the rest from Python with the project UA).

| # | Search in the UI | Request body | HTTP | Result |
|---|---|---|---|---|
| 01 | NCDRC (national commission), all court rooms, 07 Dec 2026 | `{"commissionId":11000000,"clDate":"2026-12-07"}` | 200 | 5 court rooms, 334 cases (trimmed to 2 rooms × 3 cases) |
| 02 | Maharashtra → Central Mumbai district commission, court 1, 07 Dec 2026 | `{"commissionId":11270482,"courtId":1,"clDate":"2026-12-07"}` | 200 | 1 court room, 44 cases (trimmed to 4) |
| 03 | Same commission and court, Sunday 06 Dec 2026 | `{"commissionId":11270482,"courtId":1,"clDate":"2026-12-06"}` | **400** | `"CL Data not found with the given input."` — this is how the portal says "empty" |
| 04 | (discovery) court rooms of NCDRC | `{"courtId":"","commissionId":11000000}` to `getByCourtIdAndCommissionId` | 200 | 7 rooms |
| 05 | (discovery) commissions in Maharashtra | `{"stateId":27}` to `getCommissionDetailsByStateId` | 200 | 48 commissions (trimmed to 6, including Central Mumbai) |
| 06 | (discovery) national and state commission directory | `GET getAllCommission` | 200 | 55 commissions (institutional data only, kept whole) |

`site.png` is the search form just before search 02 was submitted.

## What was scrubbed

The portal sends no cookies and no tokens, so there were none to remove. The
responses do contain personal data and meeting credentials, so before anything
was saved here, `scripts/scrub_capture.py`:

- replaced every litigant, advocate, filer and judge name with a synthetic
  placeholder (`COMPLAINANT 4`, `ADVOCATE 12`, …) that keeps the original's
  whitespace and casing quirks;
- removed every `vcLink` / `vcText` (Webex/Meet links with meeting passwords);
- blanked `createdBy` (an internal user id);
- kept only a handful of cases per court room.

Case numbers, dates, case types and IA descriptions are left as they are. They
are the public, non-personal part of a cause list.
