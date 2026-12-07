import json
from datetime import date

import pytest
from pydantic import TypeAdapter

from ejagriti.models import CaseNumber, Commission, CourtCauseList, RawCase, RawCourtList, clean_text


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("  M/S.  ACME   LTD ", "M/S. ACME LTD"),
        ("\tA\nB ", "A B"),
        (" ", None),
        ("", None),
        (None, None),
    ],
)
def test_clean_text(raw, expected):
    assert clean_text(raw) == expected


@pytest.mark.parametrize(
    "raw,forum,code,ctype,num,year",
    [
        ("NC/RP/673/2017", "national", None, "RP", 673, 2017),
        ("SC/7/CC/1404/2017", "state", "7", "CC", 1404, 2017),
        ("DC/482/CC/31/2020", "district", "482", "CC", 31, 2020),
        ("SC/CB2/27/FA/9/2025", "state", "CB2/27", "FA", 9, 2025),
        (" nc/cc/ 39/2026 ", "national", None, "CC", 39, 2026),
    ],
)
def test_case_number_parses(raw, forum, code, ctype, num, year):
    cn = CaseNumber.parse(raw)
    assert cn.parsed
    assert (cn.forum, cn.forum_code, cn.case_type, cn.number, cn.year) == (forum, code, ctype, num, year)
    assert " " not in cn.canonical and cn.canonical == cn.canonical.upper()


@pytest.mark.parametrize("raw", ["SC/23/A/17/358", "garbage", "XX/CC/1/2020", "NC/CC/abc/2020"])
def test_case_number_keeps_unparseable_raw(raw):
    cn = CaseNumber.parse(raw)
    assert not cn.parsed
    assert cn.raw == raw and cn.number is None


def test_hearing_date_is_converted_from_utc_to_ist(ncdrc_all):
    """Portal sends 2026-12-06T18:30Z (and inner dateOfHearing 2026-12-06) for a 7 Dec list."""
    entry = ncdrc_all["data"][0]
    assert entry["clDate"] == "2026-12-06T18:30:00.000Z"
    raw = RawCourtList.model_validate(entry)
    cases = TypeAdapter(list[RawCase]).validate_json(raw.clData)
    assert cases[0].dateOfHearing == date(2026, 12, 6)  # the raw off-by-one
    page = CourtCauseList.from_raw(raw, cases)
    assert page.hearing_date == date(2026, 12, 7)


def test_names_are_trimmed_and_blank_names_dropped(mumbai_court1, ncdrc_all):
    all_names = []
    for doc in (mumbai_court1, ncdrc_all):
        for entry in doc["data"]:
            raw = RawCourtList.model_validate(entry)
            cases = TypeAdapter(list[RawCase]).validate_json(raw.clData)
            raw_names = [p.respondant_name for c in cases for p in c.respondantList or []]
            assert any(n != n.strip() or "  " in n for n in raw_names if n), "fixture should contain messy names"
            for lc in CourtCauseList.from_raw(raw, cases).cases:
                all_names += lc.complainants + lc.respondents + lc.complainant_advocates + lc.respondent_advocates
    assert all_names
    for n in all_names:
        assert n == n.strip() and "  " not in n and n


def test_misspelt_portal_fields_are_not_in_output(mumbai_court1):
    raw = RawCourtList.model_validate(mumbai_court1["data"][0])
    page = CourtCauseList.from_raw(raw, TypeAdapter(list[RawCase]).validate_json(raw.clData))
    dumped = json.dumps(page.model_dump(mode="json"))
    assert "respondant" not in dumped and "comission" not in dumped


@pytest.mark.parametrize(
    "cid,level", [(11000000, "national"), (11270000, "state"), (33270000, "state"), (11270482, "district")]
)
def test_commission_level(cid, level):
    assert Commission.level_for(cid) == level


def test_commission_name_whitespace_collapsed():
    c = Commission(id=11380000, name="DADRA AND  NAGAR HAVELI ", level="state")
    assert c.name == "DADRA AND NAGAR HAVELI"


def test_repeated_parties_are_deduplicated_in_order():
    raw = RawCase.model_validate(
        {
            "slno": 1,
            "filingReferenceNumber": 1,
            "causelistTypeName": "X",
            "comissionId": 11000000,
            "caseNumber": "NC/CC/1/2026",
            "dateOfHearing": "2026-12-06",
            "complainantList": [
                {"complainant_name": "ACME  LTD"},
                {"complainant_name": " acme ltd"},
                {"complainant_name": "BETA"},
            ],
            "respondantList": [],
        }
    )
    from ejagriti.models import ListedCase

    assert ListedCase.from_raw(raw).complainants == ["ACME LTD", "BETA"]
