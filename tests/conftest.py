"""Shared fixtures. All HTTP is mocked with respx: CI never touches the portal.

Fixtures are the scrubbed captures in ``capture/`` (see capture/README.md).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import respx

from ejagriti import Client
from ejagriti.client import (
    BASE_URL,
    PATH_CAUSE_LIST,
    PATH_COMMISSIONS,
    PATH_COURT_ROOMS,
    PATH_DISTRICTS,
)

CAPTURE = Path(__file__).resolve().parent.parent / "capture"


def load(name: str) -> dict:
    return json.loads((CAPTURE / name).read_text())


@pytest.fixture
def ncdrc_all() -> dict:
    return load("01_ncdrc_all_courts_2026-12-07.response.json")


@pytest.fixture
def mumbai_court1() -> dict:
    return load("02_central_mumbai_court1_2026-12-07.response.json")


@pytest.fixture
def not_found() -> dict:
    return load("03_central_mumbai_court1_2026-12-06_empty.response.json")


class FakeTime:
    """A clock that only moves when something sleeps. Records every sleep."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, s: float) -> None:
        self.sleeps.append(s)
        self.now += s


@pytest.fixture
def fake_time() -> FakeTime:
    return FakeTime()


@pytest.fixture
def portal():
    """respx router for the portal, with the directory endpoints pre-wired."""
    with respx.mock(base_url=BASE_URL, assert_all_called=False) as router:
        router.get(PATH_COMMISSIONS, name="commissions").respond(json=load("06_all_commissions.response.json"))
        router.post(PATH_DISTRICTS, name="districts").respond(json=load("05_maharashtra_commissions.response.json"))
        router.post(PATH_COURT_ROOMS, name="rooms").respond(json=load("04_ncdrc_court_rooms.response.json"))
        yield router


@pytest.fixture
def client(fake_time: FakeTime):
    with Client(sleep=fake_time.sleep, clock=fake_time.clock) as c:
        yield c


def cause_list_route(portal):
    return portal.post(PATH_CAUSE_LIST, name="cause_list")
