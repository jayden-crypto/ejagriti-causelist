"""Turn a raw portal response into a small, scrubbed capture/fixture.

Raw responses contain litigant and advocate names and video-conference links
with meeting passwords. None of that may be committed. This script:

* keeps at most ``--courts`` court-room entries and ``--items`` cases per room,
  preferring cases that exercise interesting fields (IAs, previous case number,
  whitespace-damaged names);
* replaces every person/party/advocate/judge name with a synthetic one that
  keeps the original's *shape* (leading/trailing/double spaces, case), so the
  normaliser is still tested against the real mess;
* blanks ``vcLink`` / ``vcText`` / ``createdBy``;
* re-encodes ``clData`` as a JSON *string*, exactly as the portal does.

    uv run python scripts/scrub_capture.py RAW.json OUT.json [--courts 2] [--items 3]
"""

from __future__ import annotations

import argparse
import itertools
import json
import re
from pathlib import Path

_counter = itertools.count(1)
_seen: dict[str, str] = {}


def synthetic(original: str | None, role: str) -> str | None:
    """Deterministic synthetic name that preserves whitespace/case quirks."""
    if original is None:
        return None
    if not original.strip():
        return original  # keep empty/blank names: they are a real quirk
    key = f"{role}:{original.strip().upper()}"
    if key not in _seen:
        _seen[key] = f"{role} {next(_counter)}"
    name = _seen[key]
    core = original.strip()
    if "  " in core:
        name = name.replace(" ", "  ", 1)
    if core != core.upper():
        name = name.title()
    if core.upper().startswith("M/S"):
        name = "M/S. " + name
    if re.search(r"&\s*(ANR|ORS)\.?$", core, re.I):
        name += " & ANR."
    lead = original[: len(original) - len(original.lstrip())]
    trail = original[len(original.rstrip()) :]
    return f"{lead}{name}{trail}"


def scrub_item(i: dict) -> dict:
    i = dict(i)
    i["vcLink"] = None
    i["vcText"] = None
    for j in i.get("judgeName") or []:
        j["judge_name"] = synthetic(j.get("judge_name"), "HON'BLE MEMBER")
    if i.get("reservedJudgeName"):
        i["reservedJudgeName"] = synthetic(i["reservedJudgeName"], "HON'BLE MEMBER")
    for p in i.get("complainantList") or []:
        p["complainant_name"] = synthetic(p.get("complainant_name"), "COMPLAINANT")
    for p in i.get("respondantList") or []:
        p["respondant_name"] = synthetic(p.get("respondant_name"), "RESPONDENT")
    for k in ("complainantAdvocateList", "respondantAdvocateList"):
        for p in i.get(k) or []:
            p["advocate_name"] = synthetic(p.get("advocate_name"), "ADVOCATE")
    for k in ("attachedIaCaseList", "previousAttachedIaCaseList"):
        for ia in i.get(k) or []:
            ia["case_filed_by"] = synthetic(ia.get("case_filed_by"), "FILER")
    if i.get("previousCaseFiledBy"):
        i["previousCaseFiledBy"] = synthetic(i["previousCaseFiledBy"], "FILER")
    return i


def interesting(i: dict) -> int:
    score = 0
    score += 2 * bool(i.get("attachedIaCaseList"))
    score += 2 * bool(i.get("previousCaseNumber"))
    names = [p.get("complainant_name") or "" for p in i.get("complainantList") or []]
    names += [p.get("respondant_name") or "" for p in i.get("respondantList") or []]
    score += 3 * any(n != n.strip() or "  " in n for n in names)
    return score


def pick(items: list[dict], n: int) -> list[dict]:
    if len(items) <= n:
        return items
    first, rest = items[0], items[1:]
    rest = sorted(rest, key=interesting, reverse=True)[: n - 1]
    return [first, *sorted(rest, key=lambda x: x["slno"])]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("raw", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--courts", type=int, default=2)
    ap.add_argument("--items", type=int, default=3)
    a = ap.parse_args()

    doc = json.loads(a.raw.read_text())
    if isinstance(doc.get("data"), list):
        kept = []
        for entry in doc["data"][: a.courts]:
            entry = dict(entry)
            entry["vcLink"] = None
            entry["createdBy"] = None
            items = json.loads(entry["clData"])
            entry["clData"] = json.dumps(
                [scrub_item(i) for i in pick(items, a.items)], ensure_ascii=False, separators=(",", ":")
            )
            kept.append(entry)
        doc["data"] = kept
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n")
    print(f"wrote {a.out} ({a.out.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
