"""Command line: ``uv run python -m ejagriti search ...`` prints JSON."""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date

from .client import DEFAULT_USER_AGENT, Client, tomorrow_ist
from .errors import EJagritiError


def _date(s: str) -> date:
    try:
        return date.fromisoformat(s)
    except ValueError as e:
        raise argparse.ArgumentTypeError(f"expected YYYY-MM-DD, got {s!r}") from e


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="ejagriti", description="Public cause lists from e-Jagriti (consumer commissions)."
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("search", help="cause list for a commission and date")
    s.add_argument("--commission", required=True, help="id (e.g. 11270482) or national/state name (e.g. NCDRC)")
    s.add_argument("--date", type=_date, default=None, help="YYYY-MM-DD (default: tomorrow, India time)")
    s.add_argument("--court", type=int, default=None, help="one court room only")
    s.add_argument("--max-pages", type=int, default=None, help="stop after N court rooms")
    s.add_argument("--cursor", type=int, default=None, help="resume from this court_id (next_cursor)")

    c = sub.add_parser("commissions", help="list commission ids")
    c.add_argument("--state", type=int, default=None, help="list district commissions in this state id")

    r = sub.add_parser("rooms", help="list court rooms of a commission")
    r.add_argument("--commission", required=True)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    ua = os.environ.get("EJAGRITI_USER_AGENT", DEFAULT_USER_AGENT)
    try:
        with Client(user_agent=ua) as client:
            if args.cmd == "search":
                result = client.search(
                    args.commission,
                    args.date or tomorrow_ist(),
                    court_id=args.court,
                    max_pages=args.max_pages,
                    cursor=args.cursor,
                )
                out = result.model_dump(mode="json")
            elif args.cmd == "commissions":
                rows = client.districts(args.state) if args.state else list(client.bootstrap().values())
                out = [c.model_dump(mode="json") for c in sorted(rows, key=lambda c: c.id)]
            else:
                comm = client.resolve_commission(args.commission)
                out = {"commission": comm.model_dump(mode="json"), "court_ids": client.court_rooms(comm.id)}
    except EJagritiError as e:
        print(json.dumps({"error": type(e).__name__, "message": str(e)}), file=sys.stderr)
        return 2
    json.dump(out, sys.stdout, indent=2, ensure_ascii=False)
    sys.stdout.write("\n")
    return 0
