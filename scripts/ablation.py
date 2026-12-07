"""Prove which parts of the cause-list request the portal actually needs.

Replays POST /getAllEjclData with one thing removed or changed at a time and
prints a status table. Sleeps 1.1 s between requests (polite: < 1 req/s).

    uv run python scripts/ablation.py
"""

from __future__ import annotations

import json
import time

import httpx

BASE = "https://e-jagriti.gov.in/services"
URL = f"{BASE}/courtmaster/courtRoom/v1/getAllEjclData"
# Small list on purpose (one district court room, ~75 KB) to keep load low.
BODY = {"commissionId": 11270482, "courtId": 1, "clDate": "2026-12-07"}
BROWSER_HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "Content-Type": "application/json",
    "Origin": "https://e-jagriti.gov.in",
    "Referer": "https://e-jagriti.gov.in/cause-list",
    "User-Agent": "ejagriti-causelist-client/0.1",
}
UA = {"User-Agent": "ejagriti-causelist-client/0.1"}
CT = {"Content-Type": "application/json", **UA}


def without(d: dict, key: str) -> dict:
    return {k: v for k, v in d.items() if k != key}


def run(label: str, *, method="POST", headers=None, body=BODY, raw: bytes | None = None, url=URL):
    with httpx.Client(timeout=20) as c:
        if headers is not None:
            # Replace httpx's defaults entirely so "removed" really means removed.
            c.headers.clear()
        req = c.build_request(
            method,
            url,
            headers=headers,
            content=raw if raw is not None else (json.dumps(body).encode() if body is not None else None),
        )
        if raw is None and body is not None and headers is None:
            req.headers["Content-Type"] = "application/json"
        r = c.send(req)
    try:
        j = r.json()
        msg = j.get("message")
        n = len(j["data"]) if isinstance(j.get("data"), list) else j.get("data")
    except Exception:
        msg, n = r.text[:60].replace("\n", " "), "-"
    cookies = "set-cookie" in r.headers
    print(f"| {label:<44} | {r.status_code} | {str(msg)[:48]:<48} | {n!s:<5} | {cookies} |")
    time.sleep(1.1)
    return r


if __name__ == "__main__":
    print("| variant | HTTP | message | data | Set-Cookie? |")
    print("|---|---|---|---|---|")
    run("browser-like Accept/Origin/Referer + our UA", headers=BROWSER_HEADERS)
    run("only Content-Type + our UA", headers=CT)
    run("only Content-Type, NO User-Agent", headers={"Content-Type": "application/json"})
    run("only Content-Type, UA python-httpx/x.y", headers={
        "Content-Type": "application/json", "User-Agent": f"python-httpx/{httpx.__version__}"})
    run("only Content-Type, UA curl/8.7.1", headers={
        "Content-Type": "application/json", "User-Agent": "curl/8.7.1"})
    run("no headers at all", headers={})
    run("Content-Type: text/plain", headers={"Content-Type": "text/plain", **UA})
    run("form-encoded body", headers={"Content-Type": "application/x-www-form-urlencoded", **UA},
        raw=b"commissionId=11270482&courtId=1&clDate=2026-12-07")
    run("body: drop courtId (=> all court rooms)", headers=CT,
        body=without(BODY, "courtId"))
    run("body: drop clDate", headers=CT, body=without(BODY, "clDate"))
    run("body: drop commissionId", headers=CT,
        body=without(BODY, "commissionId"))
    run("body: clDate as dd-mm-yyyy", headers=CT,
        body={**BODY, "clDate": "07-12-2026"})
    run("body: commissionId as string", headers=CT,
        body={**BODY, "commissionId": "11270482"})
    run("body: unknown commissionId 99999999", headers=CT,
        body={**BODY, "commissionId": 99999999})
    run("body: Sunday 2026-12-06 (no sitting)", headers=CT,
        body={**BODY, "clDate": "2026-12-06"})
    run("GET instead of POST", method="GET", headers=UA, body=None)
    run("empty JSON body {}", headers=CT, body={})
