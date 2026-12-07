"""AWS Lambda entry point: ``lambda_function.handler``.

Works behind a Lambda Function URL (GET with a query string, or POST with a
JSON body) and on direct invocation (the event *is* the params).

    POST {"commission": "NCDRC", "date": "2026-12-08", "court_id": 1}
    GET  ?commission=11270482&date=2026-12-07

Returns the normalised ``SearchResult`` as JSON, or ``{"error": {...}}`` with
an HTTP status that says whose fault it was. Writes one structured JSON log
line per invocation (query, pages fetched, latency, status).
"""

from __future__ import annotations

import base64
import contextvars
import datetime as dt
import html
import json
import logging
import os
import time
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from ejagriti import (
    Client,
    ClientError,
    NetworkError,
    PortalRefused,
    RateLimited,
    SchemaError,
    ServerError,
    UnknownCommission,
    tomorrow_ist,
)
from ejagriti.models import SOURCE

log = logging.getLogger("ejagriti.lambda")
log.setLevel(logging.INFO)

MAX_PAGES_CAP = 10
DEFAULT_MAX_PAGES = int(os.environ.get("DEFAULT_MAX_PAGES", "5"))
# Lambda timeout is 15 s: keep a single request well inside it.
REQUEST_TIMEOUT_S = float(os.environ.get("REQUEST_TIMEOUT_S", "4"))

# Module scope: reused across warm invocations, so the commission directory
# is fetched once per container, not once per request.
_client: Client | None = None


def _get_client() -> Client:
    global _client
    if _client is None:
        _client = Client(
            timeout=REQUEST_TIMEOUT_S,
            user_agent=os.environ.get("EJAGRITI_USER_AGENT", "ejagriti-causelist-client/0.1"),
        )
    return _client


class SearchParams(BaseModel):
    """Public input. Strict: the Function URL is open to the internet."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    commission: str = Field(min_length=1, max_length=80)
    date: dt.date | None = None
    court_id: int | None = Field(None, ge=0, le=999)
    cursor: int | None = Field(None, ge=0, le=999)
    max_pages: int = Field(DEFAULT_MAX_PAGES, ge=1, le=MAX_PAGES_CAP)
    single_request: bool = Field(False, description="all court rooms in one portal request")

    @field_validator("commission", mode="before")
    @classmethod
    def _commission_number_ok(cls, v: object) -> object:
        # {"commission": 11000000} is as natural as "11000000"
        return str(v) if isinstance(v, int) and not isinstance(v, bool) else v

    @field_validator("commission")
    @classmethod
    def _commission_chars(cls, v: str) -> str:
        if not all(ch.isalnum() or ch in " .-&()'" for ch in v):
            raise ValueError("commission must be an id or a plain name")
        return v


# True while handling a request from a browser (Accept: text/html).
_browser = contextvars.ContextVar("browser", default=False)


def _wants_html(event: dict[str, Any]) -> bool:
    headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
    return "text/html" in headers.get("accept", "")


def _response(status: int, payload: dict[str, Any]) -> dict[str, Any]:
    # Pretty-print for people reading in a browser; compact for programs.
    indent = 2 if _browser.get() else None
    return {
        "statusCode": status,
        "headers": {"Content-Type": "application/json; charset=utf-8"},
        "body": json.dumps(payload, ensure_ascii=False, indent=indent),
    }


def _error(status: int, code: str, message: str, *, retryable: bool = False) -> dict[str, Any]:
    return _response(status, {"error": {"code": code, "message": message, "retryable": retryable}})


def _params_from_event(event: dict[str, Any]) -> dict[str, Any]:
    if "requestContext" not in event:  # direct invoke / EventBridge
        return {k: v for k, v in event.items() if k in SearchParams.model_fields}
    method = event.get("requestContext", {}).get("http", {}).get("method", "GET")
    if method == "GET":
        return dict(event.get("queryStringParameters") or {})
    if method != "POST":
        raise ValueError(f"method {method} not allowed; use GET or POST")
    raw = event.get("body") or "{}"
    if event.get("isBase64Encoded"):
        raw = base64.b64decode(raw).decode()
    body = json.loads(raw)
    if not isinstance(body, dict):
        raise ValueError("body must be a JSON object")
    return body


REPO_URL = "https://github.com/jayden-crypto/ejagriti-causelist"


def _readable(e: ValidationError) -> str:
    """'commission: Field required; date: Input should be a valid date ...'"""
    return "; ".join(f"{'.'.join(map(str, err['loc'])) or 'body'}: {err['msg']}" for err in e.errors())


def _usage_payload(event: dict[str, Any]) -> dict[str, Any]:
    base = f"https://{event.get('requestContext', {}).get('domainName', '<function-url>')}/"
    return {
        "service": "ejagriti-causelist",
        "description": "Normalised daily cause lists of India's consumer commissions (NCDRC, state and "
        "district), from the public e-Jagriti portal.",
        "docs": REPO_URL,
        "parameters": {
            "commission": "required: numeric id (11270482) or national/state name (NCDRC, MAHARASHTRA)",
            "date": "YYYY-MM-DD, default tomorrow (India time)",
            "court_id": "one court room only",
            "max_pages": "court rooms per call, 1-10, default 5",
            "cursor": "next_cursor from the previous response",
            "single_request": "true = every court room in one portal request",
        },
        "examples": [
            f"{base}?commission=NCDRC&court_id=1&date=2026-12-07",
            f"{base}?commission=NCDRC&single_request=true",
            f"{base}?commission=11270482&max_pages=3",
        ],
        "source": SOURCE,
    }


_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>ejagriti-causelist API</title>
<style>
 :root {{ color-scheme: light dark; font-family: system-ui, -apple-system, sans-serif; }}
 body {{ max-width: 46rem; margin: 3rem auto; padding: 0 1.25rem; line-height: 1.55; }}
 h1 {{ font-size: 1.6rem; margin-bottom: .25rem; }}
 .lede {{ opacity: .8; margin-top: 0; }}
 table {{ border-collapse: collapse; width: 100%; }}
 td {{ padding: .4rem .6rem; border-bottom: 1px solid #8884; vertical-align: top; }}
 code {{ font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: .9em; }}
 li {{ margin: .35rem 0; word-break: break-all; }}
 footer {{ margin-top: 2.5rem; font-size: .85rem; opacity: .7; }}
</style></head><body>
<h1>ejagriti-causelist</h1>
<p class="lede">{description}</p>
<h2>Try it</h2>
<ul>{examples}</ul>
<h2>Parameters</h2>
<p>Send them as a query string (GET) or a JSON body (POST).</p>
<table>{params}</table>
<p>Responses are JSON. Programs that don't ask for HTML get this page as JSON too.</p>
<p>Code, tests and how the API was reverse-engineered: <a href="{docs}">{docs}</a></p>
<footer>Data: {source}. Not affiliated with the portal or the Government of India.</footer>
</body></html>
"""


def _usage(event: dict[str, Any]) -> dict[str, Any]:
    """What a bare GET of the Function URL returns: an HTML page for browsers, JSON otherwise."""
    info = _usage_payload(event)
    if not _wants_html(event):
        return _response(200, info)
    e = html.escape
    page = _PAGE.format(
        description=e(info["description"]),
        examples="".join(
            f'<li><a href="{e(u)}"><code>{e(u.split("/?", 1)[1])}</code></a></li>' for u in info["examples"]
        ),
        params="".join(f"<tr><td><code>{e(k)}</code></td><td>{e(v)}</td></tr>" for k, v in info["parameters"].items()),
        docs=e(info["docs"]),
        source=e(info["source"]),
    )
    return {"statusCode": 200, "headers": {"Content-Type": "text/html; charset=utf-8"}, "body": page}


def _search(event: dict[str, Any], context: Any, client: Client, record: dict[str, Any]) -> dict[str, Any]:
    if "requestContext" in event:
        http = event["requestContext"].get("http", {})
        path = event.get("rawPath") or http.get("path") or "/"
        if path != "/":
            return _error(404, "not_found", f"no such path {path!r}; use / with query parameters")
        if http.get("method", "GET") == "GET" and not event.get("queryStringParameters"):
            record["event"] = "usage"
            return _usage(event)
    try:
        params = SearchParams.model_validate(_params_from_event(event))
    except ValidationError as e:
        return _error(400, "bad_request", _readable(e) + f" (see {REPO_URL})")
    except ValueError as e:
        return _error(400, "bad_request", str(e))

    hearing_date = params.date or tomorrow_ist()
    record["query"] = {
        "commission": params.commission,
        "date": hearing_date.isoformat(),
        "court_id": params.court_id,
        "cursor": params.cursor,
        "max_pages": params.max_pages,
        "single_request": params.single_request,
    }
    remaining_ms = context.get_remaining_time_in_millis() if context else 15_000
    deadline = time.monotonic() + remaining_ms / 1000 - 1.0

    try:
        result = client.search(
            params.commission,
            hearing_date,
            court_id=params.court_id,
            cursor=params.cursor,
            max_pages=params.max_pages,
            single_request=params.single_request,
            deadline=deadline,
        )
    except UnknownCommission as e:
        return _error(404, "unknown_commission", str(e))
    except PortalRefused as e:
        return _error(502, "portal_refused", f"the portal refused this client: {e}")
    except ClientError as e:
        return _error(502, "portal_rejected_request", str(e))
    except RateLimited as e:
        return _error(503, "portal_rate_limited", str(e), retryable=True)
    except ServerError as e:
        return _error(503, "portal_unavailable", str(e), retryable=True)
    except NetworkError as e:
        return _error(504, "portal_unreachable", str(e), retryable=True)
    except SchemaError as e:
        return _error(502, "portal_schema_changed", str(e))

    record.update(pages_fetched=result.pages_fetched, total_cases=result.total_cases, truncated=result.truncated)
    return _response(200, result.model_dump(mode="json"))


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    started = time.monotonic()
    record: dict[str, Any] = {"event": "search", "request_id": getattr(context, "aws_request_id", None)}
    client = _get_client()
    requests_before = client.requests_made
    token = _browser.set(_wants_html(event))
    try:
        resp = _search(event, context, client, record)
    except Exception as e:  # last resort: never leak a stack trace to the caller
        log.exception("unhandled error")
        record["exception"] = repr(e)
        resp = _error(500, "internal_error", "unexpected error; see logs")
    finally:
        _browser.reset(token)
    record["status"] = resp["statusCode"]
    if resp["statusCode"] >= 400:
        record["error"] = json.loads(resp["body"])["error"]["code"]
    record["requests_made"] = client.requests_made - requests_before
    record["latency_ms"] = round((time.monotonic() - started) * 1000)
    print(json.dumps(record, default=str))  # one structured line per invocation -> CloudWatch Logs
    return resp
