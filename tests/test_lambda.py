import base64
import json

import pytest

import lambda_function
from ejagriti import Client

from .conftest import cause_list_route


class Ctx:
    aws_request_id = "req-123"

    def get_remaining_time_in_millis(self):
        return 15_000


@pytest.fixture(autouse=True)
def fresh_client(monkeypatch, fake_time):
    c = Client(sleep=fake_time.sleep, clock=fake_time.clock)
    monkeypatch.setattr(lambda_function, "_client", c)
    yield
    c.close()


def url_event(method="POST", body=None, query=None, b64=False):
    raw = json.dumps(body) if body is not None else None
    if b64 and raw is not None:
        raw = base64.b64encode(raw.encode()).decode()
    return {
        "requestContext": {"http": {"method": method}},
        "body": raw,
        "isBase64Encoded": b64,
        "queryStringParameters": query,
    }


def call(event):
    resp = lambda_function.handler(event, Ctx())
    return resp["statusCode"], json.loads(resp["body"])


def logline(capsys):
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]
    assert len(lines) == 1
    return lines[0]


def test_post_returns_normalised_results_and_logs(portal, mumbai_court1, capsys):
    cause_list_route(portal).respond(json=mumbai_court1)
    status, body = call(url_event(body={"commission": "11270482", "date": "2026-12-07", "court_id": 1}))
    assert status == 200
    assert body["hearing_date"] == "2026-12-07" and body["total_cases"] == 4
    log = logline(capsys)
    assert log["status"] == 200 and log["pages_fetched"] == 1 and log["total_cases"] == 4
    assert log["query"]["commission"] == "11270482" and log["request_id"] == "req-123"
    assert "latency_ms" in log and log["requests_made"] == 3


def test_get_with_query_string(portal, mumbai_court1):
    cause_list_route(portal).respond(json=mumbai_court1)
    status, body = call(url_event("GET", query={"commission": "11270482", "date": "2026-12-07", "court_id": "1"}))
    assert status == 200 and body["pages_fetched"] == 1


def test_base64_body(portal, mumbai_court1):
    cause_list_route(portal).respond(json=mumbai_court1)
    status, _ = call(url_event(body={"commission": "11270482", "date": "2026-12-07", "court_id": 1}, b64=True))
    assert status == 200


def test_direct_invoke(portal, mumbai_court1):
    cause_list_route(portal).respond(json=mumbai_court1)
    resp = lambda_function.handler({"commission": "11270482", "date": "2026-12-07", "court_id": 1}, Ctx())
    assert resp["statusCode"] == 200


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"commission": "NCDRC", "date": "07-12-2026"},
        {"commission": "NCDRC", "max_pages": 500},
        {"commission": "NCDRC", "evil": 1},
        {"commission": "<script>"},
        {"commission": "NCDRC", "court_id": -1},
    ],
)
def test_bad_input_is_400(body, capsys):
    status, payload = call(url_event(body=body))
    assert status == 400 and payload["error"]["code"] == "bad_request"
    assert logline(capsys)["error"] == "bad_request"


def test_malformed_json_is_400():
    event = url_event()
    event["body"] = "{not json"
    status, payload = call(event)
    assert status == 400


def test_method_not_allowed():
    status, _ = call(url_event("DELETE", body={"commission": "NCDRC"}))
    assert status == 400


def test_unknown_commission_is_404(portal):
    status, payload = call(url_event(body={"commission": "NO SUCH PLACE", "date": "2026-12-07"}))
    assert status == 404 and payload["error"]["code"] == "unknown_commission"


def test_portal_refusal_is_502_not_retryable(portal):
    cause_list_route(portal).respond(403, text="forbidden")
    status, payload = call(url_event(body={"commission": "NCDRC", "date": "2026-12-07", "court_id": 1}))
    assert status == 502 and payload["error"] == {
        "code": "portal_refused",
        "message": payload["error"]["message"],
        "retryable": False,
    }


def test_portal_down_is_503_retryable(portal):
    cause_list_route(portal).respond(503)
    status, payload = call(url_event(body={"commission": "NCDRC", "date": "2026-12-07", "court_id": 1}))
    assert status == 503 and payload["error"]["retryable"] is True


def test_schema_change_is_502(portal):
    cause_list_route(portal).respond(json={"message": "ok", "status": 200, "error": "false", "data": [{"x": 1}]})
    status, payload = call(url_event(body={"commission": "NCDRC", "date": "2026-12-07", "court_id": 1}))
    assert status == 502 and payload["error"]["code"] == "portal_schema_changed"


def test_unexpected_exception_is_500_without_leaking(monkeypatch, capsys):
    def boom(*a, **k):
        raise RuntimeError("secret internals")

    monkeypatch.setattr(lambda_function, "_search", boom)
    status, payload = call(url_event(body={"commission": "NCDRC"}))
    assert status == 500 and "secret" not in json.dumps(payload)
    capsys.readouterr()


def test_numeric_commission_is_accepted(portal, mumbai_court1):
    cause_list_route(portal).respond(json=mumbai_court1)
    status, body = call(url_event(body={"commission": 11270482, "date": "2026-12-07", "court_id": 1}))
    assert status == 200 and body["commission"]["id"] == 11270482


def test_boolean_commission_is_rejected():
    status, _ = call(url_event(body={"commission": True}))
    assert status == 400


def test_scheduled_event_defaults_to_tomorrow_single_request(portal, ncdrc_all, monkeypatch, capsys):
    """EventBridge passes the rule's constant input as the event."""
    from datetime import date

    monkeypatch.setattr(lambda_function, "tomorrow_ist", lambda: date(2026, 12, 7))
    route = cause_list_route(portal).respond(json=ncdrc_all)
    resp = lambda_function.handler({"commission": "NCDRC", "single_request": True}, Ctx())
    assert resp["statusCode"] == 200
    assert json.loads(route.calls.last.request.content)["clDate"] == "2026-12-07"
    log = logline(capsys)
    assert log["query"]["single_request"] is True and log["total_cases"] == 6


def test_bare_get_returns_usage_with_examples(capsys):
    event = url_event("GET")
    event["requestContext"]["domainName"] = "abc.lambda-url.ap-south-1.on.aws"
    status, body = call(event)
    assert status == 200
    assert "commission" in body["parameters"]
    assert body["examples"][0].startswith("https://abc.lambda-url.ap-south-1.on.aws/?commission=")
    assert logline(capsys)["event"] == "usage"


def test_other_paths_are_404():
    event = url_event("GET")
    event["rawPath"] = "/favicon.ico"
    status, body = call(event)
    assert status == 404 and body["error"]["code"] == "not_found"


def test_validation_errors_are_readable():
    status, body = call(url_event(body={"date": "tomorrow"}))
    msg = body["error"]["message"]
    assert status == 400
    assert "commission: Field required" in msg and "date:" in msg and '\\"' not in msg


def test_browser_gets_html_usage_page_with_links():
    event = url_event("GET")
    event["requestContext"]["domainName"] = "abc.lambda-url.ap-south-1.on.aws"
    event["headers"] = {"accept": "text/html,application/xhtml+xml"}
    resp = lambda_function.handler(event, Ctx())
    assert resp["statusCode"] == 200
    assert resp["headers"]["Content-Type"].startswith("text/html")
    assert '<a href="https://abc.lambda-url.ap-south-1.on.aws/?commission=NCDRC&amp;court_id=1' in resp["body"]
    assert "<script" not in resp["body"]


def test_browser_gets_pretty_json_results(portal, mumbai_court1):
    cause_list_route(portal).respond(json=mumbai_court1)
    event = url_event("GET", query={"commission": "11270482", "date": "2026-12-07", "court_id": "1"})
    event["headers"] = {"Accept": "text/html"}
    resp = lambda_function.handler(event, Ctx())
    assert resp["statusCode"] == 200 and resp["body"].startswith('{\n  "commission"')


def test_programs_get_compact_json(portal, mumbai_court1):
    cause_list_route(portal).respond(json=mumbai_court1)
    resp = lambda_function.handler(
        url_event(body={"commission": "11270482", "date": "2026-12-07", "court_id": 1}), Ctx()
    )
    assert "\n" not in resp["body"]
