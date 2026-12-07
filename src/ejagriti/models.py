"""Pydantic v2 models: what the portal sends (``Raw*``) and what we return.

The raw models are deliberately strict about the fields we depend on. If the
portal renames or retypes one of them, validation fails and the client raises
``SchemaError`` instead of quietly returning empty or half-filled results.
Fields we don't use are ignored, so harmless additions don't break us.

The public models are the normalised view:

* dates are real ``date`` objects in India time (the portal's are shifted to UTC),
* names are whitespace-collapsed and trimmed, and blank names are dropped,
* case numbers are parsed into forum / type / number / year with one canonical
  spelling,
* the portal's misspellings (``respondant``, ``comissionId``) stay on the raw
  side.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

# India has no DST, so a fixed offset is exact and avoids needing tzdata.
IST = timezone(timedelta(hours=5, minutes=30), "IST")

SOURCE = "e-Jagriti, Department of Consumer Affairs, Government of India (https://e-jagriti.gov.in)"


def clean_text(value: str | None) -> str | None:
    """Collapse runs of whitespace, trim, and turn blank strings into None."""
    if value is None:
        return None
    cleaned = " ".join(value.split())
    return cleaned or None


# --------------------------------------------------------------------------
# Raw portal shapes
# --------------------------------------------------------------------------


class _Raw(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)


class RawEnvelope(_Raw):
    """Every e-Jagriti response: ``{message, status, data, error}``."""

    message: str
    status: int
    error: str | bool  # the portal sends the *string* "false"/"true"
    data: object = None

    @property
    def is_error(self) -> bool:
        return str(self.error).lower() == "true"


class RawJudge(_Raw):
    judge_name: str | None = None


class RawComplainant(_Raw):
    complainant_name: str | None = None


class RawRespondent(_Raw):
    respondant_name: str | None = None  # sic


class RawAdvocate(_Raw):
    advocate_name: str | None = None


class RawApplication(_Raw):
    ia_case_number: str | None = None
    reason_of_ia: str | None = None


class RawCase(_Raw):
    """One element of the double-encoded ``clData`` array."""

    slno: int
    printableSlno: int | str | None = None
    filingReferenceNumber: int | str
    courtRoomName: str | int | None = None
    causelistTypeName: str | None
    comissionId: int  # sic: the inner payload misspells it
    caseNumber: str
    previousCaseNumber: str | None = None
    dateOfHearing: date
    caseTypeName: str | None = None
    judgeName: list[RawJudge] | None = None
    complainantList: list[RawComplainant] | None
    respondantList: list[RawRespondent] | None
    complainantAdvocateList: list[RawAdvocate] | None = None
    respondantAdvocateList: list[RawAdvocate] | None = None
    attachedIaCaseList: list[RawApplication] | None = None


class RawCourtList(_Raw):
    """One court room's cause list for one day."""

    slno: int
    clData: str  # JSON *string* holding a list of RawCase
    clDate: datetime  # IST midnight expressed in UTC, e.g. 2026-12-06T18:30:00Z
    courtId: int
    commissionId: int
    isFinal: bool
    updatedAt: str | None = None


class RawCommission(_Raw):
    commissionId: int
    commissionNameEn: str
    stateId: int | None = None


class RawCourtRoom(_Raw):
    courtId: int
    commissionId: int
    activeStatus: bool = True


# --------------------------------------------------------------------------
# Normalised output
# --------------------------------------------------------------------------

Forum = Literal["national", "state", "district"]
_FORUMS: dict[str, Forum] = {"NC": "national", "SC": "state", "DC": "district"}


class CaseNumber(BaseModel):
    """``NC/RP/673/2017``, ``SC/7/CC/1404/2017``, ``DC/482/CC/123/2026``."""

    raw: str
    canonical: str
    parsed: bool
    forum: Forum | None = None
    forum_code: str | None = None  # state or district code, e.g. "7" or "482"
    case_type: str | None = None  # CC, FA, RP, EA, …
    number: int | None = None
    year: int | None = None

    @classmethod
    def parse(cls, raw: str) -> CaseNumber:
        canonical = re.sub(r"\s+", "", raw).upper().strip("/")
        parts = canonical.split("/")
        ok = (
            len(parts) >= 4
            and parts[0] in _FORUMS
            and parts[-1].isdigit()
            and parts[-2].isdigit()
            and 1980 <= int(parts[-1]) <= 2100
            and parts[-3].isalpha()
        )
        if not ok:
            return cls(raw=raw, canonical=canonical, parsed=False)
        return cls(
            raw=raw,
            canonical=canonical,
            parsed=True,
            forum=_FORUMS[parts[0]],
            forum_code="/".join(parts[1:-3]) or None,
            case_type=parts[-3],
            number=int(parts[-2]),
            year=int(parts[-1]),
        )


class Application(BaseModel):
    """An interlocutory application (IA) listed with the main case."""

    case_number: CaseNumber | None
    reason: str | None


class ListedCase(BaseModel):
    serial: int
    case_number: CaseNumber
    previous_case_number: CaseNumber | None = None
    case_type: str | None
    purpose: str | None = Field(description="Why it is listed, e.g. 'FOR ADMISSION (FRESH MATTERS)'")
    court_room: str | None
    filing_reference: str
    bench: list[str]
    complainants: list[str]
    respondents: list[str]
    complainant_advocates: list[str]
    respondent_advocates: list[str]
    applications: list[Application]

    @classmethod
    def from_raw(cls, r: RawCase) -> ListedCase:
        def names(items, attr):
            # cleaned, blanks dropped, and de-duplicated (the portal repeats parties)
            seen: dict[str, str] = {}
            for n in (clean_text(getattr(i, attr)) for i in items or []):
                if n and n.upper() not in seen:
                    seen[n.upper()] = n
            return list(seen.values())

        return cls(
            serial=int(r.printableSlno) if str(r.printableSlno or "").isdigit() else r.slno,
            case_number=CaseNumber.parse(r.caseNumber),
            previous_case_number=CaseNumber.parse(r.previousCaseNumber) if clean_text(r.previousCaseNumber) else None,
            case_type=clean_text(r.caseTypeName),
            purpose=clean_text(r.causelistTypeName),
            court_room=clean_text(str(r.courtRoomName)) if r.courtRoomName is not None else None,
            filing_reference=str(r.filingReferenceNumber),
            bench=names(r.judgeName, "judge_name"),
            complainants=names(r.complainantList, "complainant_name"),
            respondents=names(r.respondantList, "respondant_name"),
            complainant_advocates=names(r.complainantAdvocateList, "advocate_name"),
            respondent_advocates=names(r.respondantAdvocateList, "advocate_name"),
            applications=[
                Application(
                    case_number=CaseNumber.parse(a.ia_case_number) if clean_text(a.ia_case_number) else None,
                    reason=clean_text(a.reason_of_ia),
                )
                for a in r.attachedIaCaseList or []
            ],
        )


class CourtCauseList(BaseModel):
    """One page: one court room's list for one day."""

    commission_id: int
    court_id: int
    hearing_date: date
    is_final: bool
    last_updated: str | None = Field(None, description="As sent by the portal; its timezone is not stated")
    cases: list[ListedCase]

    @classmethod
    def from_raw(cls, r: RawCourtList, cases: list[RawCase]) -> CourtCauseList:
        return cls(
            commission_id=r.commissionId,
            court_id=r.courtId,
            # 2026-12-06T18:30Z is midnight on 7 Dec in India: convert before taking the date.
            hearing_date=r.clDate.astimezone(IST).date(),
            is_final=r.isFinal,
            last_updated=r.updatedAt,
            cases=[ListedCase.from_raw(c) for c in cases],
        )


class Commission(BaseModel):
    id: int
    name: str
    state_id: int | None = None
    level: Forum

    @field_validator("name")
    @classmethod
    def _clean(cls, v: str) -> str:
        return clean_text(v) or v

    @staticmethod
    def level_for(commission_id: int) -> Forum:
        if commission_id % 1_000_000 == 0:
            return "national"
        if commission_id % 10_000 == 0:
            return "state"
        return "district"


class SearchResult(BaseModel):
    commission: Commission
    hearing_date: date
    court_ids_requested: list[int]
    pages_fetched: int
    truncated: bool = Field(description="True if more court rooms remain; pass next_cursor to continue")
    next_cursor: int | None = Field(None, description="court_id to resume from")
    total_cases: int
    pages: list[CourtCauseList]
    source: str = SOURCE
