"""Client for e-Jagriti's public cause-list API.

Typical use::

    with Client() as c:
        result = c.search(11270482, date(2026, 12, 7))      # all court rooms
        result = c.search("NCDRC", date(2026, 12, 7), court_id=1)

See docs/HOW_I_FOUND_THE_API.md for how each request was worked out.
"""

from __future__ import annotations

import json
import random
import time
from collections.abc import Callable, Iterator
from datetime import date, datetime, timedelta
from typing import Any

import httpx
from pydantic import TypeAdapter, ValidationError

from .errors import (
    ClientError,
    NetworkError,
    PortalRefused,
    RateLimited,
    RetryableError,
    SchemaError,
    ServerError,
    UnknownCommission,
)
from .models import (
    IST,
    Commission,
    CourtCauseList,
    RawCase,
    RawCommission,
    RawCourtList,
    RawCourtRoom,
    RawEnvelope,
    SearchResult,
    clean_text,
)

BASE_URL = "https://e-jagriti.gov.in/services"
# Honest, fixed, non-browser UA. The portal's nginx 403s the default
# "python-httpx/x.y" string; we identify ourselves rather than impersonate.
DEFAULT_USER_AGENT = "ejagriti-causelist-client/0.1"

# How the portal says "there is no cause list for that commission/court/date".
# It arrives as HTTP 400. An unknown commission id gets the same message, which
# is why commissions are validated against the directory first.
NOT_FOUND_MESSAGE = "CL Data not found with the given input."

PATH_CAUSE_LIST = "/courtmaster/courtRoom/v1/getAllEjclData"
PATH_COURT_ROOMS = "/courtmaster/courtRoom/v1/getByCourtIdAndCommissionId"
PATH_COMMISSIONS = "/master/master/v2/getAllCommission"
PATH_DISTRICTS = "/master/master/v2/getCommissionDetailsByStateId"

_cases = TypeAdapter(list[RawCase])
_court_lists = TypeAdapter(list[RawCourtList])
_commissions = TypeAdapter(list[RawCommission])
_court_rooms = TypeAdapter(list[RawCourtRoom])


def tomorrow_ist(now: datetime | None = None) -> date:
    now = now or datetime.now(IST)
    return (now.astimezone(IST) + timedelta(days=1)).date()


class RateLimiter:
    """Ensures at least ``min_interval`` seconds between request starts."""

    def __init__(self, min_interval: float, clock: Callable[[], float], sleep: Callable[[float], None]):
        self.min_interval = min_interval
        self._clock = clock
        self._sleep = sleep
        self._last: float | None = None

    def wait(self) -> None:
        if self._last is not None:
            remaining = self.min_interval - (self._clock() - self._last)
            if remaining > 0:
                self._sleep(remaining)
        self._last = self._clock()


class Client:
    def __init__(
        self,
        *,
        base_url: str = BASE_URL,
        user_agent: str = DEFAULT_USER_AGENT,
        timeout: float = 10.0,
        min_interval: float = 1.0,
        max_attempts: int = 3,
        backoff_base: float = 0.5,
        backoff_cap: float = 8.0,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        on_request: Callable[[dict[str, Any]], None] | None = None,
    ):
        if max_attempts < 1:
            raise ValueError("max_attempts must be >= 1")
        self._http = httpx.Client(
            base_url=base_url,
            timeout=httpx.Timeout(timeout),
            headers={"Content-Type": "application/json", "User-Agent": user_agent},
            transport=transport,
        )
        self.max_attempts = max_attempts
        self.backoff_base = backoff_base
        self.backoff_cap = backoff_cap
        self._sleep = sleep
        self._clock = clock
        self._limiter = RateLimiter(min_interval, clock, sleep)
        self._on_request = on_request
        self._directory: dict[int, Commission] | None = None
        self._districts_loaded: set[int] = set()
        self.requests_made = 0
        self._deadline: float | None = None

    # -- plumbing -----------------------------------------------------------

    def __enter__(self) -> Client:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        self._http.close()

    def _backoff(self, attempt: int, retry_after: float | None = None) -> float:
        if retry_after is not None:
            return min(retry_after, self.backoff_cap)
        # exponential backoff with full jitter
        ceiling = min(self.backoff_cap, self.backoff_base * 2 ** (attempt - 1))
        return random.uniform(0, ceiling)

    def _send_once(self, method: str, path: str, body: dict | None) -> RawEnvelope:
        self._limiter.wait()
        self.requests_made += 1
        started = self._clock()
        try:
            resp = self._http.request(method, path, content=json.dumps(body) if body is not None else None)
        except httpx.TimeoutException as e:
            raise NetworkError(f"timed out calling {path}: {e}") from e
        except httpx.TransportError as e:
            raise NetworkError(f"network error calling {path}: {e}") from e
        finally:
            if self._on_request:
                self._on_request({"path": path, "latency_s": round(self._clock() - started, 3)})

        status = resp.status_code
        if status == 429:
            ra = resp.headers.get("Retry-After")
            raise RateLimited(float(ra) if ra and ra.isdigit() else None)
        if status >= 500:
            raise ServerError(status, resp.text[:200])
        if status == 403:
            raise PortalRefused(resp.text[:200].strip())

        if 400 <= status < 500:
            try:
                message = str(resp.json().get("message", ""))
            except (ValueError, AttributeError):
                message = resp.text[:200].strip()
            raise ClientError(status, message)

        try:
            envelope = RawEnvelope.model_validate(resp.json())
        except (ValueError, ValidationError) as e:
            raise SchemaError(f"{path}: HTTP {status} with an unexpected body: {resp.text[:200]!r}") from e
        if envelope.is_error:
            raise SchemaError(f"{path}: HTTP {status} but body says error=true: {envelope.message}")
        return envelope

    def _request(self, method: str, path: str, body: dict | None = None) -> RawEnvelope:
        """Send with retries. Only RetryableError is retried; 4xx raises at once.

        If a deadline is set (see ``search``), a retry that could not finish
        before it is not attempted: the last retryable error is raised instead,
        so a caller like Lambda can still answer cleanly instead of being killed.
        """
        for attempt in range(1, self.max_attempts + 1):
            try:
                return self._send_once(method, path, body)
            except RetryableError as e:
                if attempt == self.max_attempts:
                    raise
                delay = self._backoff(attempt, getattr(e, "retry_after", None))
                if self._deadline is not None and (
                    self._clock() + delay + self._limiter.min_interval + self._request_budget() > self._deadline
                ):
                    raise
                self._sleep(delay)
        raise AssertionError("unreachable")  # pragma: no cover

    def _request_budget(self) -> float:
        """Worst-case seconds one request can take (connect + read)."""
        t = self._http.timeout
        return (t.connect or 0) + (t.read or 0)

    # -- directory (the "session bootstrap") -------------------------------

    def bootstrap(self) -> dict[int, Commission]:
        """Load national and state commissions. There is no cookie or token:
        anonymous reads need none (see docs). This is the one-time setup."""
        if self._directory is None:
            env = self._request("GET", PATH_COMMISSIONS)
            try:
                rows = _commissions.validate_python(env.data)
            except ValidationError as e:
                raise SchemaError(f"commission directory changed shape: {e}") from e
            self._directory = {
                r.commissionId: Commission(
                    id=r.commissionId,
                    name=r.commissionNameEn,
                    state_id=r.stateId,
                    level=Commission.level_for(r.commissionId),
                )
                for r in rows
            }
        return self._directory

    def districts(self, state_id: int) -> list[Commission]:
        """District commissions (and benches) in one state."""
        env = self._request("POST", PATH_DISTRICTS, {"stateId": state_id})
        try:
            rows = _commissions.validate_python(env.data)
        except ValidationError as e:
            raise SchemaError(f"district list changed shape: {e}") from e
        return [
            Commission(
                id=r.commissionId,
                name=r.commissionNameEn,
                state_id=state_id,
                level=Commission.level_for(r.commissionId),
            )
            for r in rows
        ]

    def resolve_commission(self, ref: int | str) -> Commission:
        """Accept a commission id or an exact name (case/space-insensitive)."""
        directory = self.bootstrap()
        if isinstance(ref, str) and not ref.strip().isdigit():
            wanted = (clean_text(ref) or "").upper()
            for c in directory.values():
                if c.name.upper() == wanted:
                    return c
            raise UnknownCommission(f"no national/state commission named {ref!r}; use the numeric id for districts")
        cid = int(ref)
        if cid in directory:
            return directory[cid]
        # District ids look like 11 SS DDDD (SS = state code, e.g. 11 27 0482).
        # Load that state's list once.
        state_id = (cid // 10_000) % 100
        if state_id and state_id not in self._districts_loaded:
            try:
                found = self.districts(state_id)
            except ClientError as e:
                raise UnknownCommission(f"commission id {cid}: state {state_id} not found ({e.portal_message})") from e
            for c in found:
                directory.setdefault(c.id, c)
            self._districts_loaded.add(state_id)
        if cid in directory:
            return directory[cid]
        raise UnknownCommission(f"commission id {cid} is not in the portal's directory")

    def court_rooms(self, commission_id: int) -> list[int]:
        env = self._request("POST", PATH_COURT_ROOMS, {"courtId": "", "commissionId": commission_id})
        try:
            rooms = _court_rooms.validate_python(env.data or [])
        except ValidationError as e:
            raise SchemaError(f"court-room list changed shape: {e}") from e
        return sorted({r.courtId for r in rooms if r.activeStatus})

    # -- cause lists ---------------------------------------------------------

    def fetch_cause_list(
        self, commission_id: int, hearing_date: date, court_id: int | None = None
    ) -> list[CourtCauseList]:
        """One request. Returns one CourtCauseList per court room in the
        response (one if court_id is given), or [] if nothing is listed."""
        body: dict[str, Any] = {"commissionId": commission_id, "clDate": hearing_date.isoformat()}
        if court_id is not None:
            body["courtId"] = court_id
        try:
            env = self._request("POST", PATH_CAUSE_LIST, body)
        except ClientError as e:
            if e.status == 400 and e.portal_message.strip() == NOT_FOUND_MESSAGE:
                return []
            raise
        try:
            lists = _court_lists.validate_python(env.data)
            pages = []
            for cl in lists:
                cases = _cases.validate_json(cl.clData)
                page = CourtCauseList.from_raw(cl, cases)
                pages.append(page)
        except ValidationError as e:
            raise SchemaError(f"cause list changed shape: {e}") from e
        for p in pages:
            if p.hearing_date != hearing_date:
                raise SchemaError(
                    f"asked for {hearing_date}, portal returned {p.hearing_date} (timezone handling changed?)"
                )
        return pages

    def iter_pages(
        self, commission_id: int, hearing_date: date, *, court_ids: list[int] | None = None
    ) -> Iterator[tuple[int, CourtCauseList | None]]:
        """Page through a commission's court rooms, one request per room.
        Yields (court_id, page-or-None-if-empty)."""
        for court_id in court_ids if court_ids is not None else self.court_rooms(commission_id):
            pages = self.fetch_cause_list(commission_id, hearing_date, court_id)
            yield court_id, (pages[0] if pages else None)

    def search(
        self,
        commission: int | str,
        hearing_date: date | None = None,
        *,
        court_id: int | None = None,
        max_pages: int | None = None,
        cursor: int | None = None,
        deadline: float | None = None,
        single_request: bool = False,
    ) -> SearchResult:
        """Cause list for one commission and date.

        * ``court_id`` set: one request for that room.
        * ``single_request``: one request for every room at once (the portal
          allows omitting courtId). One large response (~1 MB for NCDRC) instead
          of many small ones; used by the daily scheduled job.
        * otherwise: list the rooms, then fetch one room per page, in order,
          starting at ``cursor`` (a court_id). Stops after ``max_pages`` or
          when ``deadline`` (a ``clock()`` value) is near, and returns
          ``next_cursor`` so the caller can continue.
        """
        self._deadline = deadline
        try:
            day = hearing_date or tomorrow_ist()
            if single_request and court_id is None and cursor is None:
                comm = self.resolve_commission(commission)
                pages = self.fetch_cause_list(comm.id, day)
                return SearchResult(
                    commission=comm,
                    hearing_date=day,
                    court_ids_requested=[p.court_id for p in pages],
                    pages_fetched=1,
                    truncated=False,
                    total_cases=sum(len(p.cases) for p in pages),
                    pages=pages,
                )
            return self._search(commission, day, court_id, max_pages, cursor, deadline)
        finally:
            self._deadline = None

    def _search(
        self,
        commission: int | str,
        hearing_date: date,
        court_id: int | None,
        max_pages: int | None,
        cursor: int | None,
        deadline: float | None,
    ) -> SearchResult:
        comm = self.resolve_commission(commission)
        rooms = [court_id] if court_id is not None else self.court_rooms(comm.id)
        if cursor is not None:
            rooms = [r for r in rooms if r >= cursor]

        pages: list[CourtCauseList] = []
        fetched = 0
        next_cursor: int | None = None
        for room in rooms:
            out_of_pages = max_pages is not None and fetched >= max_pages
            # leave room for one full request (timeout) plus the rate-limit gap
            near_deadline = (
                deadline is not None and self._clock() + self._limiter.min_interval + self._request_budget() > deadline
            )
            if fetched and (out_of_pages or near_deadline):
                next_cursor = room
                break
            got = self.fetch_cause_list(comm.id, hearing_date, room)
            fetched += 1
            pages.extend(got)

        return SearchResult(
            commission=comm,
            hearing_date=hearing_date,
            court_ids_requested=rooms[:fetched],
            pages_fetched=fetched,
            truncated=next_cursor is not None,
            next_cursor=next_cursor,
            total_cases=sum(len(p.cases) for p in pages),
            pages=pages,
        )
