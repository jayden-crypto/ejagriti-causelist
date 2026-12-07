import json
from functools import partial

import pytest

from ejagriti import Client
from ejagriti.cli import main

from .conftest import cause_list_route


@pytest.fixture(autouse=True)
def no_real_sleep(monkeypatch, fake_time):
    monkeypatch.setattr("ejagriti.cli.Client", partial(Client, sleep=fake_time.sleep, clock=fake_time.clock))


def test_cli_search_prints_json(portal, mumbai_court1, capsys):
    cause_list_route(portal).respond(json=mumbai_court1)
    rc = main(["search", "--commission", "11270482", "--date", "2026-12-07", "--court", "1"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert out["hearing_date"] == "2026-12-07"
    assert out["total_cases"] == 4
    assert out["source"].startswith("e-Jagriti")


def test_cli_error_is_json_on_stderr(portal, capsys):
    cause_list_route(portal).respond(403, text="nope")
    rc = main(["search", "--commission", "11270482", "--date", "2026-12-07", "--court", "1"])
    err = json.loads(capsys.readouterr().err)
    assert rc == 2 and err["error"] == "PortalRefused"


def test_cli_rejects_bad_date(capsys):
    try:
        main(["search", "--commission", "NCDRC", "--date", "07-12-2026"])
    except SystemExit as e:
        assert e.code == 2
    assert "YYYY-MM-DD" in capsys.readouterr().err
