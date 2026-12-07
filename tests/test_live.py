"""One real request to the portal. Skipped unless EJAGRITI_LIVE=1.

EJAGRITI_LIVE=1 uv run pytest tests/test_live.py -v
"""

import os
from datetime import date, timedelta

import pytest

from ejagriti import Client

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(os.environ.get("EJAGRITI_LIVE") != "1", reason="set EJAGRITI_LIVE=1 to hit the real portal"),
]


def last_weekday(today: date) -> date:
    d = today - timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def test_live_ncdrc_court_1():
    with Client() as c:
        day = last_weekday(date.today())
        result = c.search("NCDRC", day, court_id=1)
    assert result.commission.id == 11000000
    assert result.pages_fetched == 1
    for page in result.pages:  # may be empty on a holiday; shape must still hold
        assert page.hearing_date == day
        assert all(case.case_number.raw for case in page.cases)
