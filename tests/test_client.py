import json
from datetime import date

import httpx
import pytest

from ejagriti import (
    Client,
    ClientError,
    NetworkError,
    PortalRefused,
    SchemaError,
    ServerError,
    UnknownCommission,
)
from ejagriti.client import DEFAULT_USER_AGENT, NOT_FOUND_MESSAGE

from .conftest import cause_list_route

DAY = date(2026, 12, 7)


def per_court(ncdrc_all: dict):
    """Serve the NCDRC capture one court room at a time, like the real portal
    does when courtId is in the body. Rooms not in the capture are empty (400)."""
    by_court = {e["courtId"]: e for e in ncdrc_all["data"]}

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["clDate"] == "2026-12-07"
        entry = by_court.get(body.get("courtId"))
        if entry is None:
            return httpx.Response(
                400, json={"message": NOT_FOUND_MESSAGE, "status": 400, "data": None, "error": "true"}
            )
        return httpx.Response(200, json={**ncdrc_all, "data": [entry]})

    return handler


# -- happy path -------------------------------------------------------------


def test_happy_path_single_court(portal, client, mumbai_court1):
    route = cause_list_route(portal).respond(json=mumbai_court1)
    result = client.search(11270482, DAY, court_id=1)

    assert result.commission.name == "Central Mumbai" and result.commission.level == "district"
    assert result.hearing_date == DAY
    assert result.pages_fetched == 1 and not result.truncated
    assert result.total_cases == 4
    page = result.pages[0]
    assert page.hearing_date == DAY and page.court_id == 1
    first = page.cases[0]
    assert first.case_number.canonical == "DC/482/EA/53/2026"
    assert first.case_number.forum == "district"
    assert first.purpose == "FOR ADMISSION (FRESH MATTERS)"
    assert json.loads(route.calls.last.request.content) == {
        "commissionId": 11270482,
        "clDate": "2026-12-07",
        "courtId": 1,
    }
    # district lookup used state 27, derived from the id
    assert json.loads(portal["districts"].calls.last.request.content) == {"stateId": 27}


def test_sends_minimal_request_with_honest_user_agent(portal, client, mumbai_court1):
    route = cause_list_route(portal).respond(json=mumbai_court1)
    client.search(11270482, DAY, court_id=1)
    req = route.calls.last.request
    assert req.headers["content-type"] == "application/json"
    assert req.headers["user-agent"] == DEFAULT_USER_AGENT
    assert "python-httpx" not in req.headers["user-agent"]
    assert "cookie" not in req.headers and "authorization" not in req.headers


def test_commission_by_name(portal, client, mumbai_court1):
    cause_list_route(portal).respond(json=mumbai_court1)
    assert client.search("ncdrc", DAY, court_id=1).commission.id == 11000000


# -- pagination ------------------------------------------------------------


def test_pagination_walks_every_court_room(portal, client, ncdrc_all):
    route = cause_list_route(portal).mock(side_effect=per_court(ncdrc_all))
    result = client.search("NCDRC", DAY)

    sent = [json.loads(c.request.content)["courtId"] for c in route.calls]
    assert sent == [1, 2, 3, 4, 5, 6, 9]  # one request per room, in order
    assert result.pages_fetched == 7
    assert [p.court_id for p in result.pages] == [1, 3]  # rooms with a list
    assert result.total_cases == 6
    assert not result.truncated and result.next_cursor is None


def test_pagination_stops_at_max_pages_and_resumes_from_cursor(portal, client, ncdrc_all):
    cause_list_route(portal).mock(side_effect=per_court(ncdrc_all))

    first = client.search("NCDRC", DAY, max_pages=3)
    assert first.court_ids_requested == [1, 2, 3]
    assert first.truncated and first.next_cursor == 4
    assert [p.court_id for p in first.pages] == [1, 3]

    rest = client.search("NCDRC", DAY, cursor=first.next_cursor)
    assert rest.court_ids_requested == [4, 5, 6, 9]
    assert not rest.truncated and rest.pages == []


def test_pagination_respects_deadline(portal, client, fake_time, ncdrc_all):
    cause_list_route(portal).mock(side_effect=per_court(ncdrc_all))
    # Enough budget for about two rooms at 1 req/s plus the 10 s timeout margin.
    result = client.search("NCDRC", DAY, deadline=fake_time.now + 14)
    assert result.truncated and 1 <= result.pages_fetched < 7


def test_requests_are_spaced_at_least_one_second(portal, client, fake_time, ncdrc_all):
    cause_list_route(portal).mock(side_effect=per_court(ncdrc_all))
    client.search("NCDRC", DAY)
    # 1 directory + 1 rooms + 7 pages = 9 requests => 8 gaps, each topped up to 1 s
    assert client.requests_made == 9
    assert len(fake_time.sleeps) == 8 and all(s >= 1.0 for s in fake_time.sleeps)


# -- empty results ----------------------------------------------------------


def test_empty_result_is_not_an_error(portal, client, not_found):
    """No sitting: the portal answers HTTP 400 'CL Data not found'. That is 'empty', not a failure."""
    route = cause_list_route(portal).respond(400, json=not_found)
    result = client.search(11270482, date(2026, 12, 6), court_id=1)
    assert result.pages == [] and result.total_cases == 0 and result.pages_fetched == 1
    assert route.call_count == 1  # and it was not retried


def test_unknown_commission_is_an_error_not_empty(portal, client):
    """The portal gives the same 'not found' for a bad id; we catch that first."""
    portal["districts"].respond(404, json={"message": "No Commission details available", "status": 404})
    route = cause_list_route(portal)
    with pytest.raises(UnknownCommission):
        client.search(11990001, DAY, court_id=1)
    assert route.call_count == 0


def test_unknown_district_in_known_state(portal, client):
    with pytest.raises(UnknownCommission):
        client.search(11279999, DAY, court_id=1)


# -- response shape changes must fail loudly -----------------------------------


def test_outer_shape_change_fails_loudly(portal, client, mumbai_court1):
    entry = dict(mumbai_court1["data"][0])
    entry["causeListData"] = entry.pop("clData")  # renamed upstream
    cause_list_route(portal).respond(json={**mumbai_court1, "data": [entry]})
    with pytest.raises(SchemaError, match="changed shape"):
        client.search(11270482, DAY, court_id=1)


def test_inner_shape_change_fails_loudly(portal, client, mumbai_court1):
    entry = dict(mumbai_court1["data"][0])
    cases = json.loads(entry["clData"])
    for c in cases:
        c["caseNo"] = c.pop("caseNumber")
    entry["clData"] = json.dumps(cases)
    cause_list_route(portal).respond(json={**mumbai_court1, "data": [entry]})
    with pytest.raises(SchemaError):
        client.search(11270482, DAY, court_id=1)


def test_clData_no_longer_a_string_fails_loudly(portal, client, mumbai_court1):
    entry = dict(mumbai_court1["data"][0])
    entry["clData"] = json.loads(entry["clData"])  # upstream stops double-encoding
    cause_list_route(portal).respond(json={**mumbai_court1, "data": [entry]})
    with pytest.raises(SchemaError):
        client.search(11270482, DAY, court_id=1)


def test_200_with_error_true_fails_loudly(portal, client):
    cause_list_route(portal).respond(json={"message": "boom", "status": 200, "data": None, "error": "true"})
    with pytest.raises(SchemaError, match="error=true"):
        client.search(11270482, DAY, court_id=1)


def test_html_instead_of_json_fails_loudly(portal, client):
    cause_list_route(portal).respond(200, text="<html>maintenance</html>")
    with pytest.raises(SchemaError):
        client.search(11270482, DAY, court_id=1)


def test_date_mismatch_fails_loudly(portal, client, mumbai_court1):
    entry = {**mumbai_court1["data"][0], "clDate": "2026-12-07T18:30:00.000Z"}  # = 8 Dec in IST
    cause_list_route(portal).respond(json={**mumbai_court1, "data": [entry]})
    with pytest.raises(SchemaError, match="timezone"):
        client.search(11270482, DAY, court_id=1)


# -- retries ---------------------------------------------------------------


def test_429_then_success_is_retried(portal, client, fake_time, mumbai_court1):
    route = cause_list_route(portal).mock(
        side_effect=[httpx.Response(429, headers={"Retry-After": "2"}), httpx.Response(200, json=mumbai_court1)]
    )
    result = client.search(11270482, DAY, court_id=1)
    assert route.call_count == 2 and result.total_cases == 4
    assert 2.0 in fake_time.sleeps  # honoured Retry-After


def test_5xx_then_success_is_retried(portal, client, mumbai_court1):
    route = cause_list_route(portal).mock(
        side_effect=[httpx.Response(502), httpx.Response(503), httpx.Response(200, json=mumbai_court1)]
    )
    assert client.search(11270482, DAY, court_id=1).total_cases == 4
    assert route.call_count == 3


def test_gives_up_after_three_attempts(portal, client):
    route = cause_list_route(portal).respond(503)
    with pytest.raises(ServerError):
        client.search(11270482, DAY, court_id=1)
    assert route.call_count == 3


def test_network_error_is_retried(portal, client, mumbai_court1):
    route = cause_list_route(portal).mock(
        side_effect=[httpx.ConnectTimeout("slow"), httpx.Response(200, json=mumbai_court1)]
    )
    assert client.search(11270482, DAY, court_id=1).total_cases == 4
    assert route.call_count == 2


def test_network_error_exhausted(portal, client):
    cause_list_route(portal).mock(side_effect=httpx.ConnectError("down"))
    with pytest.raises(NetworkError):
        client.search(11270482, DAY, court_id=1)


def test_backoff_is_exponential_with_jitter_and_capped(fake_time):
    c = Client(sleep=fake_time.sleep, clock=fake_time.clock, backoff_base=1.0, backoff_cap=3.0)
    for attempt, ceiling in [(1, 1.0), (2, 2.0), (3, 3.0), (6, 3.0)]:
        samples = [c._backoff(attempt) for _ in range(200)]
        assert all(0 <= s <= ceiling for s in samples)
        assert max(samples) > ceiling * 0.5  # jitter actually spreads
    c.close()


def test_4xx_is_not_retried(portal, client):
    route = cause_list_route(portal).respond(
        400, json={"message": "Malformed JSON request", "status": 400, "data": None, "error": "true"}
    )
    with pytest.raises(ClientError) as exc:
        client.search(11270482, DAY, court_id=1)
    assert exc.value.status == 400 and "Malformed" in exc.value.portal_message
    assert route.call_count == 1


def test_403_is_terminal_and_not_retried(portal, client):
    route = cause_list_route(portal).respond(403, text="<html><title>403 Forbidden</title></html>")
    with pytest.raises(PortalRefused):
        client.search(11270482, DAY, court_id=1)
    assert route.call_count == 1


def test_retries_stop_before_the_deadline(portal, client, fake_time):
    """Lambda case: with ~12 s left, don't start a retry that could overrun."""
    route = cause_list_route(portal).respond(503)
    client.bootstrap()  # directory already cached on a warm container
    client.resolve_commission(11270482)
    with pytest.raises(ServerError):
        client.search(11270482, DAY, court_id=1, deadline=fake_time.now + 12)
    # 10 s connect + 10 s read budget per request => no time for a retry
    assert route.call_count == 1


def test_retries_happen_when_there_is_time(portal, client, fake_time, mumbai_court1):
    route = cause_list_route(portal).mock(side_effect=[httpx.Response(503), httpx.Response(200, json=mumbai_court1)])
    assert client.search(11270482, DAY, court_id=1, deadline=fake_time.now + 120).total_cases == 4
    assert route.call_count == 2


def test_single_request_fetches_all_rooms_at_once(portal, client, ncdrc_all):
    route = cause_list_route(portal).respond(json=ncdrc_all)
    result = client.search("NCDRC", DAY, single_request=True)
    assert route.call_count == 1
    assert json.loads(route.calls.last.request.content) == {"commissionId": 11000000, "clDate": "2026-12-07"}
    assert portal["rooms"].call_count == 0
    assert result.court_ids_requested == [3, 1] and result.total_cases == 6 and not result.truncated
