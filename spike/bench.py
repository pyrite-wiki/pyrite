"""Index and query time over a synthetic KB, before and after protocol tables.

    python spike/bench.py make /tmp/b 20000                # the KB, twice: with and without slots
    <python of a checkout> spike/bench.py run /tmp/b/plain # what that checkout does with it
    <python of a checkout> spike/bench.py run /tmp/b/slots --pg postgresql://...

Runs on this branch and on `dev`: it uses only what both have, and asks a
protocol query where there is one. Prints one JSON object. Times are ms, the
median of `--times`; index times are seconds, the least of `--rebuilds`.
"""

from __future__ import annotations

import argparse
import copy
import datetime as dt
import json
import random
import statistics
import sys
import tempfile
import time
from pathlib import Path

DAY = dt.date(2025, 1, 1)
TYPES = """name: bench
kb_type: generic
types:
  job:
    {jobs}fields:
      status: {{type: select, options: [open, doing, done]}}
      assignee: {{type: text}}
      priority: {{type: select, options: [critical, high, medium, low]}}
      due_date: {{type: date}}
    settled_statuses: [done]
  payment:
    {payments}fields:
      amount: {{type: number}}
      currency: {{type: text}}
      purpose: {{type: text}}
      paid: {{type: date}}
      payer: {{type: text}}
      payee: {{type: text}}
  happening: {{}}
  person: {{}}
  note: {{}}
"""
SLOTS = {
    "jobs": """slots:
      temporal: {due: due_date}
      statusable: {status: status}
      assignable: {assignee: assignee}
      prioritizable: {priority: priority}
    """,
    "payments": """slots:
      temporal: {at: paid}
      quantifiable: {value: amount, unit: currency, kind: purpose}
      connective: {from: payer, to: payee}
    """,
}


def entry(i: int, n: int, rng: random.Random) -> tuple[str, str]:
    """One entry: 30% jobs, 15% payments, 10% dated, 5% people, the rest notes."""
    share, day = i % 20, DAY + dt.timedelta(days=rng.randrange(730))
    words = " ".join(rng.choices(["garden", "river", "ledger", "stone", "north", "bell"], k=60))
    if share < 6:
        head = (
            f"type: job\ntitle: Job {i}\nstatus: {rng.choice(['open', 'doing', 'done'])}\n"
            f"assignee: person-{rng.randrange(40)}\npriority: {rng.choice(['critical', 'high', 'medium', 'low'])}\n"
            f"due_date: {day}\n"
        )
    elif share < 9:
        head = (
            f"type: payment\ntitle: Payment {i}\namount: {rng.randrange(1, 10**6)}.{rng.randrange(100):02}\n"
            f"currency: {rng.choice(['USD', 'EUR', 'NOK'])}\npurpose: {rng.choice(['rent', 'fee', 'grant'])}\n"
            f"paid: {day}\npayer: e{rng.randrange(n)}\npayee: e{rng.randrange(n)}\n"
        )
    elif share < 11:
        head = f"type: happening\ntitle: Happening {i}\ndate: {day}\n"
    elif share < 12:
        head = f"type: person\ntitle: Person {i}\naliases: [P{i}, The {i}th]\n"
    else:
        head = f"type: note\ntitle: Note {i}\ntags: [t{rng.randrange(50)}]\n"
    links = " ".join(f"[[e{rng.randrange(n)}]]" for _ in range(3))
    return f"e{i}", f"---\nid: e{i}\n{head}---\n{words}\n\n{links}\n"


def make(folder: Path, n: int) -> None:
    for name, given in (("plain", {"jobs": "", "payments": ""}), ("slots", SLOTS)):
        rng = random.Random(7)
        kb = folder / name / "bench"
        kb.mkdir(parents=True)
        (kb / "kb.yaml").write_text(TYPES.format(**given))
        for i in range(n):
            entry_id, text = entry(i, n, rng)
            (kb / entry_id[:3]).mkdir(exist_ok=True)
            (kb / entry_id[:3] / f"{entry_id}.md").write_text(text)


def run(folder: Path, pg: str, times: int, rebuilds: int) -> dict:
    from pyrite.config import KBConfig, PyriteConfig, Settings
    from pyrite.services.kb_service import KBService
    from pyrite.services.search_service import SearchService
    from pyrite.storage.database import PyriteDB
    from pyrite.storage.index import IndexManager

    out: dict = {"seconds": {}, "ms": {}, "rows": {}}
    kb, seconds = folder / "bench", out["seconds"]
    with tempfile.TemporaryDirectory() as scratch:
        built, sent = [], []
        for number in range(1 if pg else rebuilds):
            settings = Settings(index_path=Path(scratch) / f"i{number}.db", auto_embed=False)
            known = [KBConfig(name="bench", path=kb, kb_type="generic")]
            config = PyriteConfig(knowledge_bases=known, settings=settings)
            db = PyriteDB(settings.index_path)
            if pg:  # what an index run hands the backend, to hand it to the other one
                _record(db.backend, sent)
            index = IndexManager(db, config)
            started = time.perf_counter()
            index.index_all()
            built.append(time.perf_counter() - started)
        if pg:
            return out | {"ms": _on_postgres(pg, sent, seconds, times)}
        seconds["rebuild"] = round(min(built), 2)
        out["index_mb"] = round(settings.index_path.stat().st_size / 1e6, 1)
        seconds["sync, nothing changed"] = _timed(lambda: index.sync_incremental("bench"))
        files = sorted(kb.rglob("*.md"))
        for name, share in (("sync, 1 file changed", 1), ("sync, 1% changed", len(files) // 100)):
            for path in files[:share]:
                path.write_text(path.read_text() + "more\n")
            seconds[name] = _timed(lambda: index.sync_incremental("bench"))

        svc, search = KBService(config, db), SearchService(db, settings=settings)
        every: dict = {"kb_name": "bench"}
        cases = {
            "listing, 50": lambda: svc.list_entries(limit=50, **every),
            "listing of a type, 50": lambda: svc.list_entries(entry_type="job", limit=50, **every),
            "count": lambda: svc.count_entries(**every),
            "text search, 20": lambda: search.search_response(
                "garden ledger", limit=20, mode="keyword", **every
            )["results"],
            "one entry with links": lambda: svc.get_entry("e1", "bench", readable_kbs=None),
            "backlinks": lambda: db.get_backlinks("e1", "bench", readable_kbs=None),
            "timeline of a year": lambda: svc.get_timeline(
                "2025-01-01", "2025-12-31", limit=100, **every
            ),
            "overdue (today's own query)": lambda: db.find_overdue("2026-01-01", **every),
        }
        cases |= _asked(svc, search) if hasattr(svc, "protocol_query") else _by_hand(svc)
        out["ms"] = _medians(cases, times, out["rows"])
        db.close()
    return out


def _record(backend, sent: list) -> None:
    write = backend.upsert_entry

    def both(row, *args, **named):
        sent.append((copy.deepcopy(row), args, named))
        return write(row, *args, **named)

    backend.upsert_entry = both


def _on_postgres(url: str, sent: list, seconds: dict, times: int) -> dict:
    """The same rows into Pyrite's Postgres backend. No command selects that
    backend yet, so this is the backend alone, not a whole index run."""
    import psycopg2
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from pyrite.storage.backends.postgres_backend import (
        PostgresBackend,
        ensure_schema,
        postgres_url,
    )
    from pyrite.storage.models import KB, Base

    with psycopg2.connect(url) as conn, conn.cursor() as cur:
        cur.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public; CREATE EXTENSION vector")
    engine = create_engine(postgres_url(url))
    Base.metadata.create_all(engine)
    ensure_schema(engine)
    session = sessionmaker(bind=engine)()
    session.add(KB(name="bench", kb_type="generic", path="/bench"))
    session.commit()
    backend = PostgresBackend(session, engine)

    def fill() -> None:
        for row, args, named in sent:
            backend.upsert_entry(row, *args, **named)
        session.commit()

    seconds["rows written to Postgres"] = _timed(fill)
    session.connection().connection.driver_connection.cursor().execute("ANALYZE")
    cases = {
        "listing, 50": lambda: backend.list_entries(kb_name="bench", limit=50),
        "count": lambda: backend.count_entries(kb_name="bench"),
        "text search, 20": lambda: backend.search("garden ledger", kb_name="bench", limit=20),
        "backlinks": lambda: backend.get_backlinks("e1", "bench", readable_kbs=None),
    }
    if hasattr(backend, "aggregate"):
        cases |= _asked(None, None, backend)
    return _medians(cases, times, {})


def _medians(cases: dict, times: int, rows: dict) -> dict:
    out = {}
    for name, case in cases.items():
        took = []
        for _ in range(times):
            started = time.perf_counter()
            answer = case()
            took.append((time.perf_counter() - started) * 1000)
        out[name] = round(statistics.median(took), 1)
        rows[name] = len(answer) if hasattr(answer, "__len__") else answer
    return out


def _asked(svc, search, backend=None) -> dict:
    """The questions as protocol clauses, of the services or of a backend alone."""

    def query(where: list[str] | None, agg: str | None = None):
        if backend is None:
            return svc.protocol_query(where, agg, kb_name="bench")
        from pyrite.protocols.query import ProtocolQuery

        return ProtocolQuery.parse(where, agg, now="2026-01-01T00:00:00")

    at = backend or svc

    def rows(where: str):
        return at.list_entries(kb_name="bench", limit=50, where=query([where]), sort_by="id")

    def groups(agg: str, where: str | None = None):
        return at.aggregate(query([where] if where else None, agg), kb_name="bench")["groups"]

    def among():
        more = {
            "kb_name": "bench",
            "limit": 20,
            "where": query(["temporal.due.before(2026-01-01)"]),
        }
        if backend is not None:
            return backend.search("garden ledger", **more)
        return search.search_response("garden ledger", mode="keyword", **more)["results"]

    return {
        "Q overdue and open, 50": lambda: rows(
            "temporal.due.before(2026-01-01) and statusable.open"
        ),
        "Q open jobs by assignee": lambda: groups(
            "count(*) by assignable.assignee", "type = job and statusable.open"
        ),
        "Q sum by unit and purpose": lambda: groups("sum(quantifiable.value) by quantifiable.kind"),
        "Q payments by payer": lambda: groups(
            "count(*) by connective.from", "connective.origin = relationship"
        ),
        "Q two hops from an entry, 50": lambda: rows(
            "connective.reachable(e1, relation=wikilink, hops=2)"
        ),
        "Q search among overdue, 20": among,
    }


def _by_hand(svc) -> dict:
    """The same questions where there is no protocol query: every row, in Python."""

    def rows(kind: str):
        got = svc.list_entries(kb_name="bench", entry_type=kind, limit=10**9)
        return [{**(r.get("metadata") or {}), **{k: v for k, v in r.items() if v}} for r in got]

    def overdue():
        late = (r for r in rows("job") if str(r.get("due_date") or "9") < "2026-01-01")
        return [r for r in late if r.get("status") != "done"][:50]

    def by_assignee():
        found: dict = {}
        for r in rows("job"):
            if r.get("status") != "done":
                found[r.get("assignee")] = found.get(r.get("assignee"), 0) + 1
        return found

    def total():
        found: dict = {}
        for r in rows("payment"):
            key = (r.get("purpose"), r.get("currency"))
            found[key] = found.get(key, 0) + float(r.get("amount") or 0)
        return found

    return {
        "Q overdue and open, 50": overdue,
        "Q open jobs by assignee": by_assignee,
        "Q sum by unit and purpose": total,
    }


def _timed(what) -> float:
    started = time.perf_counter()
    what()
    return round(time.perf_counter() - started, 2)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("what", choices=["make", "run"])
    parser.add_argument("folder", type=Path)
    parser.add_argument("entries", type=int, nargs="?", default=2000)
    parser.add_argument("--pg", default="", help="a database this may EMPTY")
    parser.add_argument("--times", type=int, default=7)
    parser.add_argument("--rebuilds", type=int, default=2)
    args = parser.parse_args()
    if args.what == "make":
        make(args.folder, args.entries)
    else:
        json.dump(run(args.folder, args.pg, args.times, args.rebuilds), sys.stdout, indent=1)


if __name__ == "__main__":
    main()
