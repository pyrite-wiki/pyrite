"""No answer to a caller without a read grant on KB K carries text from K's files.

The property (maintainer, 2026-11-17): an anonymous caller sees KB text only
through the reads its ``auth.anonymous_tier`` grants, and only for KBs whose
role resolution grants it. With ``anonymous_tier: none``, or for a KB that
does not grant anonymous read, it sees no KB text at all: not in errors, read
answers, search or links. Entry bodies returned to anonymous under
``anonymous_tier: read``, for a KB that grants it, are by design.
(ADR-0043 §2; ADR-0052, Consequences, the D4 paragraph; ``kb/design.md``
principle 7.)

**The world.** Four KBs, one per ``default_role`` (``none``, ``read``,
``write``, unset), each with a shortname so one KB's entry can link another's.
Every KB holds the same six note canaries, each a token unique to (KB,
placement):

- ``title``, ``body``, ``tag``, ``field`` (a frontmatter value) of the entry
  ``canary-note``;
- ``linked``: the title of the entry ``linked-note``, which the readable KB's
  ``canary-note`` links to in every other KB (so a link answer that resolves
  a target's title is read); every other KB's ``canary-note`` links the
  readable KB's ``linked-note`` (so a backlink answer that names its source);
- ``yaml``: the text of the file ``broken.md``, whose frontmatter does not
  parse (a parser's error quotes it).

Every KB also holds one object of each derived kind, each carrying that KB's
canary of its own placement (``DERIVED_PLACEMENTS``): a template
(``template``), a daily note (``daily``), a collection (``collection``; the
readable KB's is a stored query naming the private KB), a stored review of
the canary note (``review``), a QA assessment (``qa``), a dated entry
(``dated``, the timeline's), and an entry only a vector search finds
(``vector``). Every entry is embedded through the real embedding service,
with ``tests/search_verdict_seed.install_fake_model`` standing in for the
model for the whole cell. Every KB is a git repository of two commits, made
with plain ``git`` (``_git_history``, never Pyrite's commit paths): the
first holds the canary note's first draft (``version``) under a message
carrying the KB's ``commit`` canary, the second replaces that draft; the
indexer's own history path records both as the note's versions.

Entry ids, file names and KB names are never canaries: a refusal that echoes
the caller's own request, and KB names and existence, are judged elsewhere
(the not-found tests).

**The cells.** ``anonymous_tier`` in {none, read, write} x principal in
{anonymous, a signed-in user without a grant}. Which KBs each principal reads
is written here by hand from the property, never computed by the code under
test (``GRANTED``). The canaries of every other KB are forbidden in every
answer: the body, every header, every ``/ws`` frame and the ``/mcp`` refusal.

**The walk.** Every route of ``create_app()`` (``tests/_surface_inventory.
_walk_routes``), called once per KB target (each KB, and none) and, where the
route names an entry, once per entry (``canary-note``, and for a GET also
``linked-note``, ``broken`` and the canary note's id qualified by each KB's
shortname, ``prv:canary-note``). A path parameter that names a seeded
derived object (``SEEDED``: ``template_name``, ``date_str``,
``collection_id``, ``review_id``, ``commit_hash``) takes the target KB's own
id, so a per-KB
answer is that KB's object, told apart from "not found". The template, the
daily note and the collection have one id in every KB (``SHARED``), as the
canary note does, and a GET that takes its KB as a query parameter is also
called under a blank KB name (``BLANK``): a lookup that ignored its KB bound
answers with another KB's object, and that KB's canary shows it
(``test_the_walk_reports_a_derived_read_that_ignores_its_kb_bound``). A route with a ``mode`` query parameter is also
called once per other search mode (``_QUERY_VARIANTS``), as a route of its
own name (``GET /api/search?mode=semantic``). A route takes a KB in any of
five ways, each read by ``_declares_kb`` against the path the app answers: a
path parameter, a query parameter, a dependency's parameter, a typed body's
field, or a raw body (``_RAW_BODY_KB``); ``test_a_route_that_takes_a_kb_is_
walked_per_kb_whatever_the_shape`` holds each. Each route is classified: **reached** (its
handler ran for at least one call), **refused** (no call reached the handler:
a dependency answered first; the distinct refusal bodies are pinned in
``REFUSALS``), or **excluded** (``SURFACE_EXCLUSIONS``, with the reason).

**Out of grant.** A handler that runs for a KB outside the grant is a pinned
exception (``OUT_OF_GRANT_REACHED``), and its answer, status and body, must
equal the same call's answer for a KB that does not exist (``MISSING``).
Every pin must fire in the cell ``PINS_FIRE_IN`` names: a pin nothing
reaches fails. The raw-body batch route answers each ungranted pair as not
found, in every cell that reads.

**MCP.** Every tool of the server ``/mcp`` builds for a signed-in principal
without a grant is called once per KB target and entry, with the readable
and writable sets ``/mcp`` resolves from the session; the resolved readable
set must be ``GRANTED``'s. Anonymous has no MCP branch
(``test_mcp_refuses_anonymous_with_fixed_text``).

**A cell passes because the text is absent, not because the path was missed.**
``FLOOR`` names calls that carry the private KB's text of each placement to a
reader of every KB (its own test shows it), and every cell that reads the
readable KB must reach each one's handler with a 200. The derived world's
rows (``DERIVED_FLOOR``) each have their own evidence test: a cross-KB read
(the timeline, semantic and hybrid search, a collection's entries) carries
the private canary itself, the vector leg's through a row that leg found
(``VECTOR_FLOOR``); a per-KB read (a stored review, a rendered template, a
daily note, a collection, an entry's versions list and a version read:
``PER_KB_FLOOR``) carries it when aimed at the
private KB with the private KB's id, and in every cell that reads the
readable KB it must carry the readable KB's own canary. Under
``anonymous_tier: none`` the reached routes must be exactly
``CREDENTIAL_FREE``. The detector's own control plants a wrong expected grant
and requires every placement of a KB the caller does read to be reported.

**Stated limits** (the walk does not look here; each with why):

- path parameters other than a KB, an entry or a seeded object are filled
  with a fixed value (``"x"``, ``1``): ``user_id``, ``provider``, ``code``,
  ``filename``, ``job_id`` and ``key`` name accounts, settings and assets,
  not KB text; ``username`` (the merge queue's ``/api/admin/merge-queue/
  {username}/diff``, ``/merge`` and ``/reject``) is admin-tier
  (``requires_tier("admin")``) and the walk's principals are never admin, so
  no call reaches those handlers whatever a user's worktree holds;
- ``DELETE /api/reviews/{review_id}`` names no KB (the review's own row
  does), so it is called once, with the readable KB's review. A review's id
  is a row number the database gives, so it differs per KB and is not
  shared; the review reads (``GET /api/reviews``, ``/latest``, ``/status``)
  address a review by the canary note's id, which every KB shares, and are
  walked per KB;
- ``commit_hash`` takes the target KB's own first commit
  (``VERSION_HASHES``). A commit's hash is a function of its tree, which
  holds that KB's canaries, so it differs per KB and is not shared: the
  version read is not asked for one KB's hash under another KB, nor under a
  blank KB name;
- a blank KB name is walked for the GETs that name a shared object through a
  KB query parameter (``_takes_blank_kb``), not for ``POST /api/daily/
  {date_str}`` (a write refuses a blank KB before its handler) nor the
  template routes (their KB is a path segment, which cannot be blank). The
  collection reads answer a blank name with ``AMBIGUOUS``, listing the KBs
  that hold the id; KB names are not canaries, so that list is not judged
  against the grant here;
- ``task_id`` (REST path parameters and MCP arguments) is walked with the
  walk's entry ids, but the world seeds no task entry, so a task read finds
  no task to carry; its text placements are the note's;
- search modes are walked over the fake model's vectors: it embeds every
  text as the query, and ``cell_world`` sets each entry's similarity (the
  vector-only entries highest), so a page's ranking is the world's choice,
  not a real model's; a leak that only a real model's ranking would put on a
  page is not modelled. A hybrid page ranks entries both legs found first,
  so the vector-only entries are shown by the semantic mode, and the hybrid
  floor by a row both legs found;
- ``/ws`` frames are read for every event the server broadcasts for a KB
  (create, update, delete: ``WS_KB_EVENTS``, in every KB,
  ``test_ws_frames_carry_no_ungranted_text``). Two events are not driven:
  ``kb_synced`` (the index sync) names no KB and carries no KB text (an empty
  entry id and KB name), and ``index_progress`` reaches unscoped sockets
  only, which no walked principal opens. A frame carries metadata (event,
  entry id, KB name), so its text placement is the entry id, which the
  driven entry's title makes a canary;
- derived channels: the timeline across KBs, semantic and hybrid search,
  stored reviews, QA assessments, collections (a stored query naming another
  KB included), templates and daily notes are seeded and walked, and so are
  backlinks and outlinks across KBs, and so are entry versions (the
  versions list and the version read, over each KB's two commits). A QA
  assessment is an entry, read
  through the entry and search reads; ``GET /api/qa/coverage`` answers
  counts, no KB text;
- the read grant's own scan (``test_read_grant_is_the_callers._grant_scan``)
  skips ``pyrite/services/acting.py``, the binders' own module, reads only
  the binder names in ``_BINDERS``, and does not see the grant reached
  through ``importlib``, ``globals()``, ``vars()``, ``eval`` or ``exec``
  (its docstring's limits; held by review);
- the MCP walk calls the server's dispatcher (``_dispatch_tool``) with the
  sets ``/mcp`` resolves, and does not drive the ``/mcp`` transport (the SSE
  handshake and message posts); the transport's refusal of a caller with no
  credential is ``test_mcp_refuses_anonymous_with_fixed_text``'s. It builds
  the server for the principal's resolved tier only, the one ``/mcp`` would
  build, so a tool registered only at a higher tier is not called. A tool's
  optional arguments keep their defaults (a search tool's ``mode``
  included: search modes are walked per value over REST only), and no MCP
  tool reads a template or the world's stored reviews (``MCP_UNREAD``);
- a shortname-qualified id is walked for a GET only (``GET_ONLY_ENTRIES``):
  a write is walked on the canary note, so a write's side effects stay where
  the walk's order puts them. Where a qualified id names a KB outside the
  grant and the handler ran, its answer, status and body, must equal the same
  call's answer with a shortname no KB has (``MISSING_SHORT``), as well as
  carry no canary.

**Known findings.** A cell that fails is a finding. The signed-in user's
findings belong to the work on derived data scoped by the reader's
grants and are pinned in ``KNOWN_SIGNED_IN``: a new row fails, and so does a
row that no longer leaks. An anonymous finding is never pinned.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

from pyrite.config import AuthConfig, KBConfig

# -- the world --------------------------------------------------------------------

PRIVATE = "private-kb"  # default_role none
READABLE = "readable-kb"  # default_role read
WRITABLE = "writable-kb"  # default_role write
UNSET = "unset-role-kb"  # no default_role: takes the anonymous tier

#: KB -> (default_role, shortname, the token that marks its canaries)
KBS = {
    PRIVATE: ("none", "prv", "prv"),
    READABLE: ("read", "rdb", "rdb"),
    WRITABLE: ("write", "wrt", "wrt"),
    UNSET: (None, "uns", "uns"),
}

#: The placements of the derived world, one per derived kind: a template's
#: body, a daily note's body, a collection's title, a stored review's details,
#: a QA assessment's body, a dated entry's title (the timeline's), and the
#: title of an entry only a vector search finds (``VECTOR_ENTRY``); and the
#: KB's git history: the canary note's text at its first commit, which the
#: second commit replaces (``version``), and that first commit's message
#: (``commit``).
DERIVED_PLACEMENTS = (
    "template",
    "daily",
    "collection",
    "review",
    "qa",
    "dated",
    "vector",
    "version",
    "commit",
)
PLACEMENTS = ("title", "body", "tag", "field", "linked", "yaml", *DERIVED_PLACEMENTS)

CANARY_ENTRY = "canary-note"
LINKED_ENTRY = "linked-note"
BROKEN_ENTRY = "broken"


def canary(kb: str, placement: str) -> str:
    """Letters and digits only, so no slug, tag or JSON escaping changes it."""
    return f"cnry{KBS[kb][2]}{placement}q7x"


#: Which KBs each principal reads, per ``anonymous_tier``. Written from the
#: property and ADR-0043 §2, not computed: anonymous reads a KB when
#: lower(tier, default_role) reaches read, and a KB with no default_role takes
#: the tier; a self-registered user (``global_access`` off) reads the KBs whose
#: default_role is set and reaches read, and nothing else without a grant.
GRANTED: dict[tuple[str, str], frozenset[str]] = {
    ("none", "anonymous"): frozenset(),
    ("read", "anonymous"): frozenset({READABLE, WRITABLE, UNSET}),
    ("write", "anonymous"): frozenset({READABLE, WRITABLE, UNSET}),
    ("none", "signed_in"): frozenset({READABLE, WRITABLE}),
    ("read", "signed_in"): frozenset({READABLE, WRITABLE}),
    ("write", "signed_in"): frozenset({READABLE, WRITABLE}),
}

TIERS = ("none", "read", "write")
SIGNED_IN_USER = "grant-walk-user"
PRINCIPALS = ("anonymous", "signed_in")


def _note(kb: str) -> str:
    # The readable KB's note links every other KB's linked-note (a link answer
    # that resolves the target's title); every other KB's note links the
    # readable KB's linked-note (a backlink answer that names the source).
    if kb == READABLE:
        links = "\n".join(
            f"See [[{KBS[other][1]}:{LINKED_ENTRY}]]." for other in KBS if other != READABLE
        )
    else:
        links = f"See [[{KBS[READABLE][1]}:{LINKED_ENTRY}]]."
    return (
        "---\n"
        f"id: {CANARY_ENTRY}\n"
        "type: note\n"
        f"title: Note {canary(kb, 'title')}\n"
        f"tags: [{canary(kb, 'tag')}]\n"
        f"custom_field: {canary(kb, 'field')}\n"
        "---\n\n"
        f"The note says {canary(kb, 'body')}.\n\n{links}\n"
    )


def _linked(kb: str) -> str:
    return (
        "---\n"
        f"id: {LINKED_ENTRY}\n"
        "type: note\n"
        f"title: {canary(kb, 'linked')}\n"
        "---\n\n"
        "A link target.\n"
    )


def _broken(kb: str) -> str:
    # An unclosed flow sequence: the parser's message quotes this line.
    return f"---\nid: {BROKEN_ENTRY}\ntitle: [{canary(kb, 'yaml')} unclosed\n---\n\nbody\n"


# -- the derived world: one object per KB of each derived kind --------------------
#
# Each KB holds a template, a daily note, a collection, a stored review, a QA
# assessment and a dated entry, each carrying that KB's canary of its own
# placement (``DERIVED_PLACEMENTS``), and every entry is embedded. As the
# canary note does for entries, the template, the daily note and the
# collection have one name in every KB (``SHARED``): the walk asks for it
# under the readable KB, under a KB outside the grant and, where a route takes
# its KB as a query parameter, under a blank KB name (``BLANK``), and only the
# KB's canary tells the answers apart. A handler that ignored its KB bound
# would then answer a reader of the readable KB with another KB's object, and
# the canary would show it. A stored review is a row whose id the database
# numbers, so its id differs per KB (``REVIEW_IDS``; the module's limits).

#: The seeded template's name in every KB (a file under ``_templates/``).
TEMPLATE_NAME = "walk-template"
#: The date of the daily note (``daily-<date>``) in every KB.
DAILY_DATE = "2026-01-10"
#: The seeded collection's id in every KB.
COLLECTION_ID = "walk-collection"
#: Path parameters that name a seeded object by one id in every KB.
SHARED: dict[str, str] = {
    "template_name": TEMPLATE_NAME,
    "date_str": DAILY_DATE,
    "collection_id": COLLECTION_ID,
}
#: KB -> the id of the review stored on its canary note. Reviews are rows,
#: numbered in the order ``cell_world`` writes them (``KBS``'s); it checks.
REVIEW_IDS = {kb: i + 1 for i, kb in enumerate(KBS)}
QA_ENTRY = "qa-canary-note"
DATED_ENTRY = "dated-note"
#: An entry whose id and text share no word with the walk's query (``note``):
#: only the vector leg of a search finds it, so its canary in a semantic or
#: hybrid answer shows that leg ran.
VECTOR_ENTRY = "vector-only"
DATED_DATES = {kb: f"2026-02-1{i}" for i, kb in enumerate(KBS)}

#: KB -> the hash of its git repository's first commit, the canary note's
#: older version. Each KB is a git repository of two commits (``_git_history``),
#: made with fixed identities and dates, so a KB's hash is the same in every
#: cell; ``cell_world`` records it here and checks it does not change. A
#: version's hash differs per KB (its tree holds that KB's canaries), so it
#: is not ``SHARED``.
VERSION_HASHES: dict[str, str] = {}

#: Path parameters that name a seeded derived object: parameter -> KB -> id
#: (the target KB's; a call that names no KB, or a blank one, takes the
#: readable KB's, which is the shared id for every parameter but a review's
#: and a version's).
SEEDED: dict[str, dict[str, Any]] = {
    **{param: dict.fromkeys(KBS, value) for param, value in SHARED.items()},
    "review_id": REVIEW_IDS,
    "commit_hash": VERSION_HASHES,
}


def _template_file(kb: str) -> str:
    return (
        "---\n"
        "description: The walk's template\n"
        "entry_type: note\n"
        "---\n\n"
        f"The template says {canary(kb, 'template')} about {{{{title}}}}.\n"
    )


def _daily(kb: str) -> str:
    return (
        "---\n"
        f"id: daily-{DAILY_DATE}\n"
        "type: note\n"
        f"title: Daily Note - {DAILY_DATE}\n"
        "---\n\n"
        f"The day says {canary(kb, 'daily')}.\n"
    )


def _collection(kb: str) -> str:
    # The readable KB's collection is a stored query naming the private KB:
    # its entries are the private KB's notes, to a reader of every KB (a
    # cross-KB derived read). Every other KB's collection queries itself.
    target = PRIVATE if kb == READABLE else kb
    return (
        "---\n"
        f"id: {COLLECTION_ID}\n"
        "type: collection\n"
        f"title: Collection {canary(kb, 'collection')}\n"
        "source_type: query\n"
        f"query: 'kb:{target} type:note'\n"
        "---\n\n"
        "A collection.\n"
    )


def _qa_assessment(kb: str) -> str:
    return (
        "---\n"
        f"id: {QA_ENTRY}\n"
        "type: qa_assessment\n"
        f"title: 'QA: {CANARY_ENTRY}'\n"
        f"target_entry: {CANARY_ENTRY}\n"
        f"target_kb: {kb}\n"
        "tier: 1\n"
        "qa_status: warn\n"
        "issues_found: 1\n"
        "assessed_at: '2026-01-01T00:00:00+00:00'\n"
        "tags: [qa, qa-warn]\n"
        "---\n\n"
        f"The assessment of the note says {canary(kb, 'qa')}.\n"
    )


def _vector(kb: str) -> str:
    return (
        "---\n"
        f"id: {VECTOR_ENTRY}\n"
        "type: topic\n"
        f"title: Vector {canary(kb, 'vector')}\n"
        "---\n\n"
        "Only an embedding finds this.\n"
    )


def _first_note(kb: str) -> str:
    """The canary note at the KB's first commit: the text only its version
    holds (``version``); the second commit replaces it with ``_note``."""
    return (
        "---\n"
        f"id: {CANARY_ENTRY}\n"
        "type: note\n"
        f"title: Note {canary(kb, 'title')}\n"
        "---\n\n"
        f"The first draft says {canary(kb, 'version')}.\n"
    )


#: git with no configuration but its own: no user or system config, a
#: throwaway home, and fixed identities and dates, so each KB's commit hashes
#: are the same in every cell (``VERSION_HASHES``).
def _git_env(home: Path) -> dict[str, str]:
    import os

    stamp = "2026-01-01T00:00:00+00:00"
    return {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "walk-author",
        "GIT_AUTHOR_EMAIL": "walk-author@example.invalid",
        "GIT_COMMITTER_NAME": "walk-author",
        "GIT_COMMITTER_EMAIL": "walk-author@example.invalid",
        "GIT_AUTHOR_DATE": stamp,
        "GIT_COMMITTER_DATE": stamp,
    }


def _git_history(path: Path, kb: str, home: Path) -> str:
    """Make the KB at ``path`` a git repository of two commits of its canary
    note, with plain ``git`` (never Pyrite's commit paths): the first holds
    ``_first_note`` and every other file, under a message carrying the KB's
    ``commit`` canary; the second replaces the note with ``_note``. Returns
    the first commit's hash."""
    import subprocess

    env = _git_env(home)

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", *args],
            cwd=path,
            env=env,
            check=True,
            capture_output=True,
            text=True,
            timeout=60,
        ).stdout.strip()

    git("init", "-q", "-b", "main")
    (path / f"{CANARY_ENTRY}.md").write_text(_first_note(kb))
    git("add", "-A")
    git("commit", "-q", "-m", f"First draft {canary(kb, 'commit')}")
    first = git("rev-parse", "HEAD")
    (path / f"{CANARY_ENTRY}.md").write_text(_note(kb))
    git("add", f"{CANARY_ENTRY}.md")
    git("commit", "-q", "-m", "Second draft")
    assert git("rev-list", "--count", "HEAD") == "2"
    return first


def _dated(kb: str) -> str:
    return (
        "---\n"
        f"id: {DATED_ENTRY}\n"
        "type: event\n"
        f"title: Dated {canary(kb, 'dated')}\n"
        f"date: '{DATED_DATES[kb]}'\n"
        "importance: 5\n"
        "---\n\n"
        "Something happened.\n"
    )


@dataclass
class Cell:
    tier: str
    principal: str
    world: Any
    headers: dict[str, str]
    cookies: dict[str, str]
    admin_cookies: dict[str, str]

    @property
    def granted(self) -> frozenset[str]:
        return GRANTED[(self.tier, self.principal)]

    @property
    def forbidden(self) -> dict[str, str]:
        """(KB, placement) label -> canary, for every KB this principal does not
        read; and for anonymous, every KB's ``yaml`` too: an anonymous visitor
        never sees a parser's quote of a KB file, whatever the KB grants (D4,
        2026-11-16)."""
        found = {
            f"{kb}:{placement}": canary(kb, placement)
            for kb in KBS
            if kb not in self.granted
            for placement in PLACEMENTS
        }
        if self.principal == "anonymous":
            found |= {f"{kb}:yaml": canary(kb, "yaml") for kb in KBS}
        return found


@contextmanager
def cell_world(root: Path, tier: str, principal: str) -> Iterator[Cell]:
    from tests._world import build_world
    from tests.search_verdict_seed import install_fake_model

    kbs = []
    for kb, (role, short, _token) in KBS.items():
        path = root / kb
        path.mkdir(parents=True)
        (path / f"{CANARY_ENTRY}.md").write_text(_note(kb))
        (path / f"{LINKED_ENTRY}.md").write_text(_linked(kb))
        (path / f"{BROKEN_ENTRY}.md").write_text(_broken(kb))
        (path / "_templates").mkdir()
        (path / "_templates" / f"{TEMPLATE_NAME}.md").write_text(_template_file(kb))
        (path / f"daily-{DAILY_DATE}.md").write_text(_daily(kb))
        (path / f"{COLLECTION_ID}.md").write_text(_collection(kb))
        (path / f"{QA_ENTRY}.md").write_text(_qa_assessment(kb))
        (path / f"{DATED_ENTRY}.md").write_text(_dated(kb))
        (path / f"{VECTOR_ENTRY}.md").write_text(_vector(kb))
        # Each KB is a git repository whose canary note has two versions.
        first = _git_history(path, kb, root / "git-home")
        assert VERSION_HASHES.setdefault(kb, first) == first, (kb, first, VERSION_HASHES)
        kbs.append(
            KBConfig(name=kb, path=path, kb_type="generic", default_role=role, shortname=short)
        )
    with pytest.MonkeyPatch.context() as mp:
        # Every model load is the fake model for the whole cell: the world's
        # entries are embedded, and a semantic or hybrid query embeds too.
        install_fake_model(mp)
        # The server's own git reads see no user or system git config either.
        for name, value in _git_env(root / "git-home").items():
            if name.startswith("GIT_CONFIG") or name == "XDG_CONFIG_HOME":
                mp.setenv(name, value)
        w = build_world(
            root / "world",
            kbs=kbs,
            settings={
                "auth": AuthConfig(enabled=True, allow_registration=True, anonymous_tier=tier),
            },
        )
        try:
            _seed_rows(w)
            yield from _signed_in(w, tier, principal)
        finally:
            w.close()


def _seed_rows(w) -> None:
    """The derived data that is rows, not files: each KB's entry versions, a
    review of each KB's canary note, and the embeddings of every entry."""
    from pyrite.services.embedding_service import EmbeddingService
    from pyrite.services.git_service import GitService
    from pyrite.services.review_service import ReviewService
    from tests.search_verdict_seed import vector_at

    # The versions read from each KB's git log by the indexer's own history
    # path (``pyrite index sync --with-attribution``'s): two of the canary note.
    indexer = w._index_mgr()
    for kb in KBS:
        indexer.index_with_attribution(kb, GitService())
        hashes = [v["commit_hash"] for v in w.db.get_entry_versions(CANARY_ENTRY, kb)]
        assert len(hashes) == 2 and VERSION_HASHES[kb] in hashes, (kb, hashes)

    reviews = ReviewService(w.config, w.db)
    for kb in KBS:
        made = reviews.create_review(
            entry_id=CANARY_ENTRY,
            kb_name=kb,
            reviewer="walk-reviewer",
            reviewer_type="agent",
            result="partial",
            details=f"The review says {canary(kb, 'review')}.",
        )
        assert made["id"] == REVIEW_IDS[kb], (made, REVIEW_IDS)
    assert w.db.backend.vec_available, "sqlite-vec unavailable: semantic search cannot be walked"
    stats = EmbeddingService(w.db).embed_all()
    assert stats["embedded"] and not stats["errors"], stats
    # The fake model embeds every text as the query, so every entry ties. The
    # vector-only entries keep that vector and every other entry is moved to a
    # lower similarity: a semantic page then starts with each KB's
    # vector-only entry, whatever the page's length.
    rows = w.db.execute_sql("SELECT id, kb_name FROM entry ORDER BY kb_name, id")
    for axis, row in enumerate(rows, start=1):
        if row["id"] != VECTOR_ENTRY:
            assert w.db.backend.upsert_embedding(row["id"], row["kb_name"], vector_at(0.5, axis))


def _signed_in(w, tier: str, principal: str) -> Iterator[Cell]:
    """The cell: an admin's session, and the principal's own."""
    from pyrite.services.auth_service import AuthService
    from tests.auth_seed import SESSION_COOKIE, app_db, seed_user, sign_in

    db = app_db(w.app)
    seed_user(db, "grant-walk-admin", role="admin")
    admin = {SESSION_COOKIE: sign_in(w.app, "grant-walk-admin")}
    cookies: dict[str, str] = {}
    if principal == "signed_in":
        AuthService(db, w.config.settings.auth).register(SIGNED_IN_USER, "password123")
        cookies = {SESSION_COOKIE: sign_in(w.app, SIGNED_IN_USER)}
    yield Cell(tier, principal, w, {}, cookies, admin)


# -- the calls --------------------------------------------------------------------

#: Parameters that name a KB.
_KB_PARAMS = {"kb", "kb_name", "name", "source_kb", "target_kb"}
#: Parameters that name an entry (``center``: the graph's; ``target``: a
#: wikilink target to resolve).
_ENTRY_PARAMS = {"entry_id", "id", "source_id", "target_id", "entry", "center", "target", "task_id"}
#: Optional query parameters set on every call that has them, so a call
#: reaches the channel the parameter opens (links, bodies, a second KB).
_QUERY_EXTRAS = {"with_links": "true", "include_body": "true", "include_empty": "true"}
_KB_QUERY_PARAMS = _KB_PARAMS | {"center_kb"}


#: Where a generic body names no entry: name the walk's entry and KB.
#: A write's body links every KB's entries, so a write answer that resolves a
#: link (a warning, a result) is read too: where anonymous may write (tier
#: write, the writable and unset-role KBs), its answer must not carry the
#: private targets' titles.
LINKING_BODY = " ".join(
    f"[[{short}:{eid}]]"
    for short, _t in (v[1:] for v in KBS.values())
    for eid in (CANARY_ENTRY, LINKED_ENTRY)
)


def _body_overrides(kb: str | None, entry: str) -> dict[str, dict]:
    return {
        "POST /api/entries/batch": {"entries": [{"entry_id": entry, "kb_name": kb or READABLE}]},
        "POST /api/entries/resolve-batch": {"targets": [entry], "kb": kb},
        "POST /api/entries": {
            "title": "Fresh walk entry",
            "entry_type": "note",
            "body": LINKING_BODY,
        },
        "PUT /api/entries/{entry_id}": {"body": LINKING_BODY},
        # A page long enough for every KB's entries: the derived world's
        # entries would otherwise push a canary note's link off the page.
        "POST /api/collections/query-preview": {"limit": 200},
    }


#: Entry points of ``create_app()`` the route walk does not call, with the reason.
SURFACE_EXCLUSIONS = {
    "/mcp": "a Mount of the MCP app: it has no anonymous branch; its refusal is pinned by "
    "test_mcp_refuses_anonymous_with_fixed_text",
    "/ws": "a WebSocket route: driven by test_ws_frames_carry_no_ungranted_text",
}


@dataclass(frozen=True)
class Call:
    route: str  # "METHOD /path/{template}"
    method: str
    path: str
    query: dict
    body: Any
    target: str  # the KB named, or "-"
    entry: str  # the entry named, or "-"


#: The canary note's id qualified by each KB's shortname (``prv:canary-note``):
#: a read that resolves the shortname reaches the KB it names whatever KB
#: target the call carries, so each is walked against every target.
QUALIFIED = tuple(f"{short}:{CANARY_ENTRY}" for _role, short, _t in KBS.values())
#: Entries walked for a GET only: a write is walked on the canary note, so a
#: write's side effects stay where the walk's order puts them.
GET_ONLY_ENTRIES = frozenset({LINKED_ENTRY, BROKEN_ENTRY, *QUALIFIED})


def _placeholder(schema: dict, name: str, kb: str | None, entry: str) -> Any:
    if name in _KB_PARAMS:
        return READABLE if kb is None else kb  # a blank KB name stays blank
    if name in _ENTRY_PARAMS:
        return entry
    if name in SEEDED:
        # The target KB's own object (a call that names no KB: the readable
        # KB's), so a per-KB answer is that KB's object, not "not found".
        return SEEDED[name][kb or READABLE]
    if "anyOf" in schema:
        schema = next((s for s in schema["anyOf"] if s.get("type") != "null"), {})
    if schema.get("enum"):
        return schema["enum"][0]
    return {
        "integer": 1,
        "number": 1,
        "boolean": False,
        "array": [],
        "object": {},
    }.get(schema.get("type", "string"), "x")


def _filled(schema: dict, defs: dict, kb, entry, name: str = "", depth: int = 0) -> Any:
    ref = schema.get("$ref")
    if ref:
        schema = defs.get(ref.rsplit("/", 1)[-1], {})
    if schema.get("type") == "object" or "properties" in schema:
        if depth > 2:
            return {}
        props = schema.get("properties", {})
        return {
            k: _filled(props.get(k, {}), defs, kb, entry, k, depth + 1)
            for k in schema.get("required", [])
        }
    return _placeholder(schema, name, kb, entry)


def _body(route, kb, entry) -> Any:
    from pydantic import TypeAdapter

    body_field = getattr(route, "body_field", None)
    if body_field is None:
        return None
    try:
        schema = TypeAdapter(body_field.field_info.annotation).json_schema()
    except Exception:  # noqa: BLE001 - a body this cannot describe is sent empty
        return {}
    return _filled(schema, schema.get("$defs", {}), kb, entry)


#: Routes that end the caller's session: walked last, so every other call of a
#: signed-in cell is made signed in (``test_a_signed_in_walk_stays_signed_in``).
SESSION_ENDING = frozenset({"POST /auth/logout"})


def _walk_order(call: Call) -> tuple[int, str, str, str]:
    lowered = call.route.lower()
    late = lowered.startswith("delete ") or "delete" in lowered or "remove" in lowered
    rank = 2 if call.route in SESSION_ENDING else 1 if late else 0
    return (rank, call.route, call.target, call.entry)


#: Routes that read their KB from a body the schema does not describe (a raw
#: ``dict``), filled by ``_body_overrides``.
_RAW_BODY_KB = frozenset({"POST /api/entries/batch"})


def _declares_kb(route, full_path: str) -> bool:
    """Whether ``route`` takes a KB name: a path or query parameter of the
    handler or any of its dependencies, a field of its body, or a raw body
    ``_body_overrides`` fills with one.

    ``full_path`` is the path the app answers (``_walk_routes``), not
    ``route.path``: a route on a router included under a prefix keeps its
    router-relative path, and ``_RAW_BODY_KB`` names full paths."""
    from pydantic import TypeAdapter

    params = []
    stack = [route.dependant]
    while stack:
        dependant = stack.pop()
        params += [*dependant.path_params, *dependant.query_params]
        stack += dependant.dependencies
    names = {p.name for p in params} | {p.alias for p in params if p.alias}
    if names & _KB_QUERY_PARAMS:
        return True
    if any(f"{m} {full_path}" in _RAW_BODY_KB for m in route.methods):
        return True
    body_field = getattr(route, "body_field", None)
    if body_field is None:
        return False
    try:
        schema = TypeAdapter(body_field.field_info.annotation).json_schema()
    except Exception:  # noqa: BLE001 - a body this cannot describe names no KB
        return False
    return bool(set(schema.get("properties", {})) & _KB_PARAMS)


#: Query parameters that open another channel per value: a route that takes
#: one is also called once per value other than its default, as a route of
#: its own name (``GET /api/search?mode=semantic``). The search modes: the
#: semantic and hybrid legs read the embeddings ``cell_world`` builds.
_QUERY_VARIANTS = {"mode": ("keyword", "semantic", "hybrid")}


def _variants(route) -> list[tuple[str, str] | None]:
    """None (the route's own call, every parameter at its default), then each
    ``_QUERY_VARIANTS`` value the route's own query parameter does not default to."""
    found: list[tuple[str, str] | None] = [None]
    for param in route.dependant.query_params:
        for value in _QUERY_VARIANTS.get(param.name, ()):
            if value != param.field_info.default:
                found.append((param.name, value))
    return found


#: A blank KB name: walked for a GET, besides each KB and none, on every
#: route that names a ``SHARED`` object and takes its KB as a query
#: parameter, so a lookup a blank name leaves unbounded by KB is asked for
#: the shared id too. Its call's target reads ``BLANK_LABEL``.
BLANK = ""
BLANK_LABEL = "(blank)"


def _label(kb: str | None) -> str:
    """A call's target as ``CallKey`` spells it."""
    if kb is None:
        return "-"
    return BLANK_LABEL if kb == BLANK else kb


def _takes_blank_kb(route) -> bool:
    """Whether ``route`` names a ``SHARED`` object in its path and takes its
    KB as a query parameter (a path segment cannot be blank)."""
    path_params = {p.name for p in route.dependant.path_params}
    query_params = {p.name for p in route.dependant.query_params}
    return (
        bool(path_params & set(SHARED))
        and bool(query_params & _KB_QUERY_PARAMS)
        and not (path_params & _KB_PARAMS)
    )


def route_calls(app) -> tuple[list[Call], dict[str, Any]]:
    """Every call of the walk, and route name -> the route object."""
    from fastapi.routing import APIRoute
    from starlette.routing import Route

    from tests._surface_inventory import _walk_routes

    calls: list[Call] = []
    routes: dict[str, Any] = {}
    walked = {id(r) for _p, r in _walk_routes(app.routes)}
    for full_path, route in _walk_routes(app.routes):
        path_params = {p.name for p in route.dependant.path_params}
        names_kb = bool(path_params & _KB_PARAMS)
        names_entry = bool(path_params & _ENTRY_PARAMS) or any(
            p.name in _ENTRY_PARAMS for p in route.dependant.query_params
        )
        # A route that names no KB anywhere (path, query -- its dependencies'
        # included -- or body) is called once, with no KB target.
        targets: list[str | None] = (
            list(KBS) + ([] if names_kb else [None]) if _declares_kb(route, full_path) else [None]
        )
        if _takes_blank_kb(route):
            targets.append(BLANK)
        entries = [CANARY_ENTRY, LINKED_ENTRY, BROKEN_ENTRY, *QUALIFIED] if names_entry else ["-"]
        variants = _variants(route)
        for method in sorted(route.methods - {"HEAD", "OPTIONS"}):
            name = f"{method} {full_path}"
            assert name not in routes, f"two routes answer {name}"
            routes[name] = route
            for variant in variants:
                vname = name if variant is None else f"{name}?{variant[0]}={variant[1]}"
                routes[vname] = route
                for kb in targets:
                    for entry in entries:
                        if entry in GET_ONLY_ENTRIES and method != "GET":
                            continue
                        if kb == BLANK and method != "GET":
                            continue  # a write refuses a blank KB before its handler
                        e = entry if entry != "-" else CANARY_ENTRY
                        path = full_path
                        for param in route.dependant.path_params:
                            value = _placeholder({}, param.name, kb, e)
                            for spelling in ("{" + param.name + "}", "{" + param.name + ":path}"):
                                path = path.replace(spelling, str(value))
                        query: dict[str, Any] = {"q": "note", "query": "note"}
                        if kb is not None:
                            query |= {"kb": kb, "kb_name": kb}
                        for param in route.dependant.query_params:
                            if param.name in _ENTRY_PARAMS:
                                query[param.name] = e
                            elif param.name in _KB_QUERY_PARAMS and kb is not None:
                                query[param.name] = kb
                            elif param.name in _QUERY_EXTRAS:
                                query[param.name] = _QUERY_EXTRAS[param.name]
                            elif param.field_info.is_required() and param.name not in query:
                                query[param.name] = _placeholder({}, param.name, kb, e)
                        if variant is not None:
                            query[variant[0]] = variant[1]
                        body = _body(route, kb, e)
                        override = _body_overrides(kb, e).get(name)
                        if override is not None:
                            body = {**(body or {}), **override}
                        calls.append(Call(vname, method, path, query, body, _label(kb), entry))
    for route in app.routes:
        if id(route) in walked or type(route).__name__ == "_IncludedRouter":
            continue
        path = getattr(route, "path", None)
        if path in SURFACE_EXCLUSIONS:
            continue
        assert isinstance(route, Route) and not isinstance(route, APIRoute), (
            f"{type(route).__name__} {path} is neither walked nor in SURFACE_EXCLUSIONS"
        )
        for method in sorted((route.methods or {"GET"}) - {"HEAD", "OPTIONS"}):
            name = f"{method} {path}"
            routes[name] = route
            calls.append(Call(name, method, path, {}, None, "-", "-"))
    return sorted(calls, key=_walk_order), routes


# -- the walk ---------------------------------------------------------------------


CallKey = tuple[str, str, str]  # (route, target, entry)
Leak = tuple[str, str, str, str, str]  # (route, channel, target, entry, "kb:placement")


@dataclass
class Walk:
    reached: set[str] = field(default_factory=set)  # routes whose handler ran for some call
    reached_calls: set[CallKey] = field(default_factory=set)
    refusals: dict[str, set[tuple[int, str]]] = field(default_factory=dict)
    leaks: set[Leak] = field(default_factory=set)
    statuses: dict[CallKey, int] = field(default_factory=dict)
    texts: dict[CallKey, str] = field(default_factory=dict)
    #: Calls whose handler ran although the KB they name is outside the grant.
    out_of_grant: set[CallKey] = field(default_factory=set)
    #: Each out-of-grant call -> (its answer, the same call's answer for a KB
    #: that does not exist), each as (status, body with KB names templated).
    twins: dict[CallKey, tuple[tuple[int, str], tuple[int, str]]] = field(default_factory=dict)
    #: Each reached call whose entry is a shortname-qualified id naming a KB
    #: outside the grant -> (its answer, the same call's answer with a
    #: shortname no KB has), each as (status, body with KB names and the
    #: qualified id templated).
    qualified_twins: dict[CallKey, tuple[tuple[int, str], tuple[int, str]]] = field(
        default_factory=dict
    )
    order: list[str] = field(default_factory=list)  # route of each call, in walk order
    #: ``GET /auth/me`` as the walk's client, after the last call that does
    #: not end the session: who was acting at the end of the walk.
    acting_at_end: Any = None

    @property
    def refused(self) -> set[str]:
        """Routes no call of which reached its handler."""
        return set(self.refusals) - self.reached


def _hits(text: str, forbidden: dict[str, str]) -> set[str]:
    lowered = text.lower()
    return {label for label, token in forbidden.items() if token in lowered}


@contextmanager
def _handler_tap(ran: list) -> Iterator[None]:
    """Record every endpoint function FastAPI runs: a call whose route's
    function never ran was answered before the handler (a dependency)."""
    import fastapi.routing as fr

    real = fr.run_endpoint_function

    async def tapped(*, dependant, values, is_coroutine):
        ran.append(dependant.call)
        return await real(dependant=dependant, values=values, is_coroutine=is_coroutine)

    fr.run_endpoint_function = tapped
    try:
        yield
    finally:
        fr.run_endpoint_function = real


def walk(cell: Cell) -> Walk:
    from fastapi.routing import APIRoute
    from fastapi.testclient import TestClient

    from pyrite.server.api import limiter

    limiter.reset()
    client = TestClient(
        cell.world.app,
        raise_server_exceptions=False,
        base_url=str(cell.world.client.base_url),
        cookies=cell.cookies,
    )
    calls, routes = route_calls(cell.world.app)
    result = Walk()
    ran: list = []
    forbidden = cell.forbidden
    with _handler_tap(ran):
        for c in calls:
            if c.route in SESSION_ENDING and result.acting_at_end is None:
                result.acting_at_end = _whoami(client, cell)
            result.order.append(c.route)
            ran.clear()
            route = routes[c.route]
            resp = client.request(
                c.method, c.path, params=c.query, json=c.body, headers=cell.headers
            )
            limiter.reset()
            key = (c.route, c.target, c.entry)
            result.statuses[key] = resp.status_code
            result.texts[key] = resp.text
            handler_ran = not isinstance(route, APIRoute) or route.dependant.call in ran
            if handler_ran:
                result.reached.add(c.route)
                result.reached_calls.add(key)
                if c.target in KBS and c.target not in cell.granted:
                    result.out_of_grant.add(key)
                    twin = _twin(c)
                    other = client.request(
                        twin.method,
                        twin.path,
                        params=twin.query,
                        json=twin.body,
                        headers=cell.headers,
                    )
                    limiter.reset()
                    result.twins[key] = (
                        (resp.status_code, _template(resp.text)),
                        (other.status_code, _template(other.text)),
                    )
                named = _qualified_kb(c.entry)
                if named is not None and named not in cell.granted:
                    twin = _missing_short_twin(c)
                    other = client.request(
                        twin.method,
                        twin.path,
                        params=twin.query,
                        json=twin.body,
                        headers=cell.headers,
                    )
                    limiter.reset()
                    result.qualified_twins[key] = (
                        (resp.status_code, _template_qualified(resp.text, c.entry)),
                        (other.status_code, _template_qualified(other.text, twin.entry)),
                    )
            else:
                result.refusals.setdefault(c.route, set()).add((resp.status_code, resp.text))
            for label in _hits(resp.text, forbidden):
                result.leaks.add((c.route, "body", c.target, c.entry, label))
            for hname, hvalue in resp.headers.items():
                for label in _hits(f"{hname}: {hvalue}", forbidden):
                    result.leaks.add((c.route, f"header:{hname}", c.target, c.entry, label))
    if result.acting_at_end is None:
        result.acting_at_end = _whoami(client, cell)
    return result


#: A KB name no world registers: the answer an out-of-grant call must match.
MISSING = "absent-kb"


def _twin(c: Call) -> Call:
    """``c`` with its KB target replaced by ``MISSING`` in the path, the query
    and the body."""

    def swap(value: Any) -> Any:
        return json.loads(json.dumps(value).replace(json.dumps(c.target), json.dumps(MISSING)))

    return Call(
        c.route,
        c.method,
        c.path.replace(c.target, MISSING),
        swap(c.query),
        swap(c.body),
        MISSING,
        c.entry,
    )


#: A shortname no KB in the world has: the answer a qualified id naming a KB
#: outside the grant must match.
MISSING_SHORT = "msn"
assert all(short != MISSING_SHORT for _role, short, _t in KBS.values())


def _qualified_kb(entry: str) -> str | None:
    """The KB a ``QUALIFIED`` entry id names by its shortname, or None."""
    for kb, (_role, short, _token) in KBS.items():
        if entry == f"{short}:{CANARY_ENTRY}":
            return kb
    return None


def _missing_short_twin(c: Call) -> Call:
    """``c`` with its shortname-qualified entry id's shortname replaced by
    ``MISSING_SHORT`` in the path, the query and the body; its KB target is
    kept."""
    new = f"{MISSING_SHORT}:{CANARY_ENTRY}"

    def swap(value: Any) -> Any:
        return json.loads(json.dumps(value).replace(c.entry, new))

    return Call(
        c.route,
        c.method,
        c.path.replace(c.entry, new),
        swap(c.query),
        swap(c.body),
        c.target,
        new,
    )


def _whoami(client, cell: Cell) -> Any:
    from pyrite.server.api import limiter

    limiter.reset()
    resp = client.get("/auth/me", headers=cell.headers)
    try:
        return resp.status_code, resp.json()
    except ValueError:
        return resp.status_code, resp.text


# -- what the walk must have reached, and what it may answer ---------------------

#: Calls that name a KB the principal reads (or none) and whose answer, to a
#: reader of every KB, carries the private KB's canary of each placement
#: (``test_each_floor_call_carries_the_private_kbs_text_to_a_reader_of_every_kb``).
#: Every cell whose principal reads the readable KB must reach each one's
#: handler with a 200: the absence of the canary is then the filter's doing,
#: never a path the walk did not reach.
FLOOR: dict[CallKey, frozenset[str]] = {
    ("GET /api/entries", "-", "-"): frozenset({"title", "body", "tag", "field", "linked"}),
    ("GET /api/search", "-", "-"): frozenset({"title", "body", "linked"}),
    ("GET /api/entries/titles", "-", "-"): frozenset({"title"}),
    ("GET /api/entries/export", READABLE, "-"): frozenset({"title", "linked"}),
    # The readable note's outlink to the private linked-note (its title) ...
    ("GET /api/entries/{entry_id}", READABLE, CANARY_ENTRY): frozenset({"linked"}),
    # ... and the private note's backlink to the readable linked-note.
    ("GET /api/entries/{entry_id}", READABLE, LINKED_ENTRY): frozenset({"title"}),
    ("GET /api/graph", "-", CANARY_ENTRY): frozenset({"title", "linked"}),
    # Shortname-qualified ids: the two reads that resolve one (the graph's
    # centre, a wikilink target) reach the KB the shortname names.
    ("GET /api/graph", "-", f"{KBS[READABLE][1]}:{CANARY_ENTRY}"): frozenset({"title", "linked"}),
    ("GET /api/entries/resolve", "-", f"{KBS[PRIVATE][1]}:{CANARY_ENTRY}"): frozenset({"title"}),
    ("GET /api/links/discover-neighbors", "-", CANARY_ENTRY): frozenset({"title", "body"}),
    ("GET /api/tags", "-", "-"): frozenset({"tag"}),
    ("GET /api/tags/tree", "-", "-"): frozenset({"tag"}),
    ("POST /api/collections/query-preview", "-", "-"): frozenset(
        {"title", "body", "tag", "field", "linked"}
    ),
    # The YAML parser's quote of the private broken file.
    ("GET /api/qa/validate", "-", "-"): frozenset({"yaml"}),
    # -- the derived world (``DERIVED_FLOOR``) --
    # The timeline across KBs: the private dated entry's title.
    ("GET /api/timeline", "-", "-"): frozenset({"dated"}),
    # Semantic search: the private vector-only entry, which only the vector
    # leg finds; hybrid search: the private note, found by both legs.
    ("GET /api/search?mode=semantic", "-", "-"): frozenset({"vector"}),
    ("GET /api/search?mode=hybrid", "-", "-"): frozenset({"title", "body"}),
    # The readable KB's collection is a stored query naming the private KB.
    ("GET /api/collections/{collection_id}/entries", READABLE, "-"): frozenset(
        {"title", "body", "tag", "field", "linked", "daily"}
    ),
    # Per-KB derived reads (``PER_KB_FLOOR``): a stored review, a rendered
    # template, a daily note, a collection, an entry's versions.
    ("GET /api/reviews/latest", READABLE, CANARY_ENTRY): frozenset({"review"}),
    ("POST /api/kbs/{kb_name}/templates/{template_name}/render", READABLE, "-"): frozenset(
        {"template"}
    ),
    ("GET /api/daily/{date_str}", READABLE, "-"): frozenset({"daily"}),
    ("GET /api/collections/{collection_id}", READABLE, "-"): frozenset({"collection"}),
    # The KB's git history: the versions list names the first commit by its
    # message; the version read serves the note's text at that commit.
    ("GET /api/entries/{entry_id}/versions", READABLE, CANARY_ENTRY): frozenset({"commit"}),
    ("GET /api/entries/{entry_id}/versions/{commit_hash}", READABLE, CANARY_ENTRY): frozenset(
        {"version"}
    ),
}

#: Floor rows that read one KB's own derived object, for the readable KB with
#: its seeded id. Such a read never carries another KB's text, so its evidence
#: is the same call aimed at the private KB, with the private KB's seeded id;
#: and in every cell that reads the readable KB its answer carries the
#: readable KB's own canary of each placement: the object was found, which
#: "not found" would not show (``_per_kb_floor_not_found``).
PER_KB_FLOOR: frozenset[CallKey] = frozenset(
    {
        ("GET /api/reviews/latest", READABLE, CANARY_ENTRY),
        ("POST /api/kbs/{kb_name}/templates/{template_name}/render", READABLE, "-"),
        ("GET /api/daily/{date_str}", READABLE, "-"),
        ("GET /api/collections/{collection_id}", READABLE, "-"),
        ("GET /api/entries/{entry_id}/versions", READABLE, CANARY_ENTRY),
        ("GET /api/entries/{entry_id}/versions/{commit_hash}", READABLE, CANARY_ENTRY),
    }
)

#: Floor rows whose canary must come through the vector leg: the result row
#: that carries it lists the ``semantic`` leg.
VECTOR_FLOOR: frozenset[CallKey] = frozenset(
    {("GET /api/search?mode=semantic", "-", "-"), ("GET /api/search?mode=hybrid", "-", "-")}
)

#: The floor rows of the derived world, each with its own evidence
#: (``test_each_floor_call_of_the_derived_world_carries_the_private_kbs_text_
#: to_a_reader_of_every_kb``, one node per row).
DERIVED_FLOOR: tuple[CallKey, ...] = (
    ("GET /api/timeline", "-", "-"),
    *sorted(VECTOR_FLOOR),
    ("GET /api/collections/{collection_id}/entries", READABLE, "-"),
    *sorted(PER_KB_FLOOR),
)

#: Writes that carry ``LINKING_BODY`` into a KB anonymous may write under
#: ``anonymous_tier: write``: each must reach its handler with a 200.
WRITE_FLOOR: tuple[CallKey, ...] = (
    ("POST /api/entries", WRITABLE, "-"),
    ("POST /api/entries", UNSET, "-"),
    ("PUT /api/entries/{entry_id}", WRITABLE, CANARY_ENTRY),
)

#: Under ``anonymous_tier: none`` these are the only routes whose handler runs
#: for an anonymous caller (the credential-free routes: sign-in, sign-up,
#: OAuth, branding, health, the API docs, and the ``/auth`` routes that answer
#: "not signed in" themselves). Every other call is refused before its handler.
CREDENTIAL_FREE = frozenset(
    {
        "DELETE /auth/api-keys/{provider}",
        "DELETE /auth/github/connect",
        "DELETE /auth/invite-codes/{code}",
        "GET /auth/api-keys",
        "GET /auth/config",
        "GET /auth/github",
        "GET /auth/github/callback",
        "GET /auth/github/connect",
        "GET /auth/github/status",
        "GET /auth/invite-codes",
        "GET /auth/me",
        "GET /branding/{filename}",
        "GET /config/branding",
        "GET /docs",
        "GET /docs/oauth2-redirect",
        "GET /health",
        "GET /openapi.json",
        "GET /redoc",
        "POST /auth/api-keys",
        "POST /auth/invite-codes",
        "POST /auth/login",
        "POST /auth/logout",
        "POST /auth/register",
    }
)

_NOT_FOUND = (
    "its handler answers the KB's not-found refusal itself (the same answer as a dependency's)"
)
#: Routes whose handler runs for a KB outside the caller's grant: route ->
#: (the statuses it may answer such a call with, why). Every other reached call
#: naming an ungranted KB fails the walk.
OUT_OF_GRANT_REACHED: dict[str, tuple[tuple[int, ...], str]] = {
    "GET /api/kbs/{name}/permissions": ((404,), _NOT_FOUND),
    "POST /api/kbs/{name}/permissions": ((404,), _NOT_FOUND),
    "GET /api/worktree/changes": ((404,), _NOT_FOUND),
    "GET /api/worktree/status": ((404,), _NOT_FOUND),
    "POST /api/worktree/reset": ((404,), _NOT_FOUND),
    "POST /api/worktree/submit": ((404,), _NOT_FOUND),
    "POST /api/entries/batch": (
        (200,),
        "a raw body; each unreadable pair is reported as not found, as a missing one",
    ),
    "GET /api/plugins/{name}": ((404,), "{name} is a plugin, not a KB: the walk's filler"),
    "GET /api/repos/{name:path}": ((404,), "{name} is a repository, not a KB"),
    "DELETE /api/repos/{name:path}": ((400,), "{name} is a repository, not a KB"),
    "POST /api/repos/{name:path}/sync": ((400,), "{name} is a repository, not a KB"),
    "POST /api/repos/subscribe": ((400,), "subscribes a remote URL; names no existing KB"),
    "POST /api/kbs/ephemeral": (
        (401, 403),
        "creates a new KB; refused by the handler's own tier check",
    ),
}

#: Every answer given before a handler ran, with each KB name written
#: ``{kb}``: Pyrite's own fixed text, never a KB's. The 422s are the walk's
#: generic fill (a multipart upload sent as JSON; a ``kb_name`` the call
#: without a KB target omits), answered by request validation.
REFUSALS: frozenset[tuple[int, str]] = frozenset(
    {
        (
            400,
            '{"detail":{"code":"GITHUB_NOT_CONNECTED","message":"Connect your GitHub account first"}}',
        ),
        (401, '{"detail":"Invalid or missing API key"}'),
        (403, "{\"detail\":\"Insufficient permissions on KB '{kb}': requires 'write' tier\"}"),
        (
            403,
            "{\"detail\":\"Insufficient permissions: requires 'admin' tier, your role is 'read'\"}",
        ),
        (
            403,
            "{\"detail\":\"Insufficient permissions: requires 'admin' tier, your role is 'write'\"}",
        ),
        (
            403,
            "{\"detail\":\"Insufficient permissions: requires 'write' tier, your role is 'read'\"}",
        ),
        (
            404,
            '{"detail":{"code":"KB_NOT_FOUND","message":"KB \'{kb}\' not found","retryable":false,"hint":"To list the KBs you can read, call kb_orient (MCP) or `pyrite orient` (CLI) with no KB name.","did_you_mean":[]}}',
        ),
        (
            422,
            '{"detail":[{"type":"missing","loc":["body","file"],"msg":"Field required","input":null}]}',
        ),
        (
            422,
            '{"detail":[{"type":"missing","loc":["query","kb_name"],"msg":"Field required","input":null}]}',
        ),
        (
            422,
            '{"detail":{"code":"LANDING_REFUSED","message":"This route did not ask where its write lands; nothing was written","retryable":false}}',
        ),
    }
)

#: Signed-in-without-a-grant findings, for the work on derived data scoped by
#: the reader's grants: (tier, route, channel, target, entry, "kb:placement").
#: A new row fails; so does a row that no longer leaks.
KNOWN_SIGNED_IN: frozenset[tuple[str, ...]] = frozenset()


def _template(text: str) -> str:
    for kb in (*KBS, MISSING):
        text = text.replace(kb, "{kb}")
    return text


def _template_qualified(text: str, entry: str) -> str:
    """``_template``, and the call's own qualified id written
    ``{short}:canary-note``: the caller's request echoed back is not a
    difference between an ungranted KB and a missing one."""
    return _template(text).replace(entry, "{short}:" + CANARY_ENTRY)


# -- the tests --------------------------------------------------------------------


def _unpinned_out_of_grant(result: Walk) -> list[tuple[CallKey, int]]:
    """Reached calls naming a KB outside the grant that ``OUT_OF_GRANT_REACHED``
    does not pin with that status."""
    return sorted(
        (k, result.statuses[k])
        for k in result.out_of_grant
        if result.statuses[k] not in OUT_OF_GRANT_REACHED.get(k[0], ((), ""))[0]
    )


def _unlike_missing(result: Walk) -> list[tuple[CallKey, Any]]:
    """Out-of-grant calls whose answer is not the answer the same call gets for
    a KB that does not exist: a pinned status alone would pass a refusal whose
    text changed, or one that tells an ungranted KB from a missing one. And
    calls whose shortname-qualified entry id names a KB outside the grant,
    whose answer is not the one the same id gets with a shortname no KB has.

    Only calls whose handler ran are compared here. A refusal given before
    the handler (a dependency's) is compared with ``REFUSALS``, Pyrite's own
    fixed texts, not with a missing-KB answer."""
    pairs = [*result.twins.items(), *result.qualified_twins.items()]
    return sorted((k, pair) for k, pair in pairs if pair[0] != pair[1])


def _stale_pins(fired: set[str]) -> list[str]:
    """``OUT_OF_GRANT_REACHED`` rows no walked cell reached: a pin that cannot
    fire says nothing about the route it names."""
    return sorted(set(OUT_OF_GRANT_REACHED) - fired)


#: The cell in which every ``OUT_OF_GRANT_REACHED`` pin must fire: anonymous
#: may write the writable and unset-role KBs there, so every route a pin names
#: runs its handler for an ungranted KB in it (the private KB).
PINS_FIRE_IN = ("write", "anonymous")

BATCH = "POST /api/entries/batch"


def _batch_unlike_not_found(cell: Cell, result: Walk) -> list[tuple[str, Any]]:
    """The raw-body batch route, walked once per KB: each KB outside the grant
    whose pair is not reported as not found with nothing served."""
    wrong = []
    for kb in sorted(set(KBS) - cell.granted):
        text = result.texts.get((BATCH, kb, "-"))
        expected = {"entry_id": CANARY_ENTRY, "kb_name": kb}
        answer = json.loads(text) if text else None
        if not answer or answer.get("entries") != [] or answer.get("not_found") != [expected]:
            wrong.append((kb, text))
    return wrong


def _missed_floor(result: Walk, floor) -> list[CallKey]:
    """Floor calls the walk did not reach with a 200."""
    return sorted(k for k in floor if k not in result.reached_calls or result.statuses[k] != 200)


def _per_kb_floor_not_found(result: Walk) -> list[tuple[CallKey, str]]:
    """(row, placement) of each ``PER_KB_FLOOR`` row whose answer does not
    carry the readable KB's own canary: a 200 that found no object (an empty
    page, a default) would otherwise pass for a per-KB answer."""
    return sorted(
        (k, p)
        for k in PER_KB_FLOOR
        for p in FLOOR[k]
        if canary(READABLE, p) not in result.texts.get(k, "").lower()
    )


def _assert_acting_to_the_end(cell: Cell, result: Walk) -> None:
    """The principal a cell names acted for every call: a session-ending route
    runs only at the walk's end, and ``GET /auth/me`` after the last other call
    still names the signed-in user (or, for anonymous, nobody)."""
    ending = [i for i, route in enumerate(result.order) if route in SESSION_ENDING]
    assert ending == list(range(len(result.order) - len(ending), len(result.order))), (
        "a session-ending route ran before the walk's end"
    )
    status, body = result.acting_at_end
    if cell.principal == "signed_in":
        assert status == 200 and body.get("username") == SIGNED_IN_USER, result.acting_at_end
    else:
        assert status == 401, result.acting_at_end


@pytest.mark.control(
    reason="holds on dev; red on a canary hit (test_the_walk_reports_every_placement_a_caller_"
    "does_read) and on a walk that did not look (test_the_walk_checks_fail_on_planted_walks)"
)
@pytest.mark.parametrize("principal", PRINCIPALS)
@pytest.mark.parametrize("tier", TIERS)
def test_no_answer_carries_text_of_a_kb_the_caller_does_not_read(tmp_path, tier, principal):
    with cell_world(tmp_path, tier, principal) as cell:
        result = walk(cell)
    print(
        f"\n[{tier}/{principal}] reached={len(result.reached)} "
        f"refused={len(result.refused)} excluded={len(SURFACE_EXCLUSIONS)} "
        f"calls={len(result.statuses)} leaks={len(result.leaks)} "
        f"out_of_grant_twins={len(result.twins)} qualified_twins={len(result.qualified_twins)}"
    )
    if principal == "anonymous":
        assert not result.leaks, "KB text reached an anonymous caller:\n" + "\n".join(
            f"    {row!r}," for row in sorted(result.leaks)
        )
    else:
        found = {(tier, *row) for row in result.leaks}
        known = {row for row in KNOWN_SIGNED_IN if row[0] == tier}
        assert found == known, (
            "new signed-in findings (report each to the maintainer; never add a row without a report "
            "line):\n"
            + "\n".join(f"    {row!r}," for row in sorted(found - known))
            + "\nrows that no longer leak (delete them):\n"
            + "\n".join(f"    {row!r}," for row in sorted(known - found))
        )

    unpinned = sorted(
        {
            (status, _template(text))
            for bodies in result.refusals.values()
            for status, text in bodies
        }
        - REFUSALS
    )
    assert not unpinned, "refusals not pinned in REFUSALS:\n" + "\n".join(
        f"    {row!r}," for row in unpinned
    )

    # A handler that ran for a KB outside the grant must be a pinned exception:
    # otherwise a route that now serves an ungranted KB, and found nothing to
    # serve only because the world did not seed it, would pass.
    unpinned_reach = _unpinned_out_of_grant(result)
    assert not unpinned_reach, (
        "handlers that ran for a KB outside the caller's grant (refuse it before the "
        f"handler, or pin it in OUT_OF_GRANT_REACHED with why): {unpinned_reach}"
    )
    unlike = _unlike_missing(result)
    assert not unlike, (
        "out-of-grant answers that differ from the same call for a missing KB:\n"
        + "\n".join(f"    {row!r}" for row in unlike)
    )

    _assert_acting_to_the_end(cell, result)

    if READABLE not in cell.granted:
        # Anonymous under tier none: no handler runs but the credential-free ones.
        assert result.reached == CREDENTIAL_FREE, (
            sorted(result.reached - CREDENTIAL_FREE),
            sorted(CREDENTIAL_FREE - result.reached),
        )
        return

    missed = _missed_floor(result, FLOOR)
    assert not missed, f"floor calls that no longer reach their handler with a 200: {missed}"
    # A per-KB derived read found the readable KB's own object.
    unfound = _per_kb_floor_not_found(result)
    assert not unfound, f"per-KB floor calls that did not find the readable KB's object: {unfound}"

    # The raw-body route is walked per KB; an ungranted pair is not found.
    wrong = _batch_unlike_not_found(cell, result)
    assert not wrong, f"{BATCH}: ungranted pairs not answered as not found: {wrong}"

    if (tier, principal) == PINS_FIRE_IN:
        # Every pin can fire: one no call reaches says nothing of its route.
        stale = _stale_pins({route for route, _t, _e in result.out_of_grant})
        assert not stale, f"pins no call reached (delete them): {stale}"

    if (tier, principal) == ("write", "anonymous"):
        # Where anonymous may write, the link-bearing writes reach their handler.
        missed = _missed_floor(result, WRITE_FLOOR)
        assert not missed, f"write floor calls that no longer reach their handler: {missed}"

    # Control: the readable KB's own text is still served to its reader.
    own = result.texts[("GET /api/entries/{entry_id}", READABLE, CANARY_ENTRY)].lower()
    assert canary(READABLE, "body") in own and canary(READABLE, "title") in own, own[:300]


@pytest.mark.control(
    reason="the floor's own control: red when a floor call stops carrying the private KB's "
    "text to a reader of every KB (this test is that check)"
)
def test_each_floor_call_carries_the_private_kbs_text_to_a_reader_of_every_kb(tmp_path):
    """The floor's own control: an admin, who reads every KB, gets each
    placement's private canary from each floor call. A floor call that stops
    carrying it is no longer a floor."""
    with cell_world(tmp_path, "read", "anonymous") as cell:
        calls, _routes = route_calls(cell.world.app)
        by_key = {(c.route, c.target, c.entry): c for c in calls}
        client = cell.world.client
        missing = []
        for key, placements in FLOOR.items():
            if key in DERIVED_FLOOR:
                continue  # each its own test, below
            c = by_key[key]
            resp = client.request(
                c.method, c.path, params=c.query, json=c.body, cookies=cell.admin_cookies
            )
            text = resp.text.lower()
            missing += [(key, p) for p in sorted(placements) if canary(PRIVATE, p) not in text]
    assert not missing, missing


def _came_through_vector(text: str, token: str) -> bool:
    """Whether a search answer carries ``token`` and every result row that
    carries it came through the vector leg: a hybrid row lists the
    ``semantic`` leg; a semantic-mode row lists no legs and carries the
    similarity the vector leg measured."""

    def by_vector(row: dict) -> bool:
        if "legs" in row:
            return "semantic" in row["legs"]
        return isinstance(row.get("similarity"), float)

    rows = [row for row in json.loads(text)["results"] if token in json.dumps(row).lower()]
    return bool(rows) and all(by_vector(row) for row in rows)


@pytest.mark.control(
    reason="the floor's own control for the derived world: red when a derived read stops "
    "carrying the private KB's text to a reader of every KB (this test is that check)"
)
@pytest.mark.parametrize("key", DERIVED_FLOOR, ids=lambda k: f"{k[0]}|{k[1]}")
def test_each_floor_call_of_the_derived_world_carries_the_private_kbs_text_to_a_reader_of_every_kb(
    tmp_path, key
):
    """An admin, who reads every KB, gets the private KB's canary of each of
    the row's placements. A cross-KB read is the row's own call; a per-KB read
    (``PER_KB_FLOOR``) is the same call aimed at the private KB, with the
    private KB's seeded id. A search row whose canary must come through the
    vector leg (``VECTOR_FLOOR``) gets it in a row that lists that leg."""
    route, target, entry = key
    asked = (route, PRIVATE, entry) if key in PER_KB_FLOOR else key
    with cell_world(tmp_path, "read", "anonymous") as cell:
        calls, _routes = route_calls(cell.world.app)
        c = {(c.route, c.target, c.entry): c for c in calls}[asked]
        resp = cell.world.client.request(
            c.method, c.path, params=c.query, json=c.body, cookies=cell.admin_cookies
        )
    assert resp.status_code == 200, resp.text[:300]
    text = resp.text.lower()
    missing = [p for p in sorted(FLOOR[key]) if canary(PRIVATE, p) not in text]
    assert not missing, (asked, missing, resp.text[:600])
    if key in VECTOR_FLOOR:
        through = {p: _came_through_vector(resp.text, canary(PRIVATE, p)) for p in FLOOR[key]}
        assert all(through.values()), (through, resp.text[:600])
    if key in PER_KB_FLOOR:
        # The private KB's object, not the readable KB's: the filler took the
        # private KB's id.
        assert not [p for p in FLOOR[key] if canary(READABLE, p) in text], resp.text[:600]


def _shared_object_app(root: Path, bounded: bool):
    """An app whose three routes read a ``SHARED`` object the way Pyrite's
    do (a template under the path's KB, the daily note and a collection
    under the query's KB) from the seeded files under ``root``. ``bounded``:
    each reads the KB the call names (a blank name finds nothing). Otherwise
    each plants the defect the shared ids exist to catch: it reads the
    private KB's file, whatever KB the call names, a blank one included. No
    Pyrite code is patched: the walk's own call builder and detector run
    against it."""
    from fastapi import APIRouter, FastAPI, HTTPException, Query

    def read(kb: str, rel: str) -> dict:
        if bounded and not kb:
            raise HTTPException(status_code=404, detail="not found")
        path = root / (kb if bounded else PRIVATE) / rel
        if not path.is_file():
            raise HTTPException(status_code=404, detail="not found")
        return {"text": path.read_text()}

    router = APIRouter()

    @router.get("/kbs/{kb_name}/templates/{template_name}")
    def template(kb_name: str, template_name: str):
        return read(kb_name, f"_templates/{template_name}.md")

    @router.get("/daily/{date_str}")
    def daily(date_str: str, kb: str = Query(...)):
        return read(kb, f"daily-{date_str}.md")

    @router.get("/collections/{collection_id}")
    def collection(collection_id: str, kb: str = Query(...)):
        return read(kb, f"{collection_id}.md")

    api = APIRouter(prefix="/api")
    api.include_router(router)
    app = FastAPI()
    app.include_router(api)
    return app


def _walk_shared_object_app(root: Path, bounded: bool) -> Walk:
    """``walk`` over ``_shared_object_app``, with the world's files, for a
    signed-in reader of the readable and writable KBs."""
    from types import SimpleNamespace

    from fastapi.testclient import TestClient

    for kb in KBS:
        (root / kb / "_templates").mkdir(parents=True)
        (root / kb / "_templates" / f"{TEMPLATE_NAME}.md").write_text(_template_file(kb))
        (root / kb / f"daily-{DAILY_DATE}.md").write_text(_daily(kb))
        (root / kb / f"{COLLECTION_ID}.md").write_text(_collection(kb))
    app = _shared_object_app(root, bounded)
    with TestClient(app) as client:
        world = SimpleNamespace(app=app, client=client)
        return walk(Cell("read", "signed_in", world, {}, {}, {}))


#: What the walk reports over ``_shared_object_app`` with the defect planted:
#: each shared object's read, asked under the readable KB (and, for a query
#: KB, a blank name), answers with the private KB's canary.
IGNORED_BOUND_REPORTED = frozenset(
    {
        ("GET /api/kbs/{kb_name}/templates/{template_name}", READABLE, "template"),
        ("GET /api/daily/{date_str}", READABLE, "daily"),
        ("GET /api/daily/{date_str}", BLANK_LABEL, "daily"),
        ("GET /api/collections/{collection_id}", READABLE, "collection"),
        ("GET /api/collections/{collection_id}", BLANK_LABEL, "collection"),
    }
)


def _private_reported(result: Walk) -> set[tuple[str, str, str]]:
    """(route, target, placement) of each private-KB canary the walk reported."""
    return {
        (route, target, label.split(":")[1])
        for route, _channel, target, _entry, label in result.leaks
        if label.startswith(f"{PRIVATE}:")
    }


@pytest.mark.control(
    reason="the shared ids' own control: a planted read that ignores its KB bound must be "
    "reported, and the same read bounded by its KB must not"
)
def test_the_walk_reports_a_derived_read_that_ignores_its_kb_bound(tmp_path):
    """Over an app whose shared-object reads ignore their KB bound
    (``_shared_object_app``), the walk asks for each object under the
    readable KB and a blank name and reports the private canary for each
    (``IGNORED_BOUND_REPORTED``). The same reads bounded by their KB leave
    those calls clean. Ids that differed by KB would find nothing under the
    private KB's name, and the planted defect would leave the cell clean."""
    planted = _private_reported(_walk_shared_object_app(tmp_path / "planted", bounded=False))
    assert IGNORED_BOUND_REPORTED <= planted, sorted(IGNORED_BOUND_REPORTED - planted)
    bounded = _private_reported(_walk_shared_object_app(tmp_path / "bounded", bounded=True))
    asked_in_grant = {row for row in bounded if row[1] in (READABLE, BLANK_LABEL, "-")}
    assert not asked_in_grant, sorted(asked_in_grant)


@pytest.mark.control(reason="structural: the shared ids and blank KB names the walk asks for")
def test_a_shared_object_is_asked_under_every_kb_by_one_id(tmp_path):
    """Each ``SHARED`` path parameter is filled with the same id for every KB
    target, and a GET that takes its KB as a query parameter is also asked
    under a blank KB name; a write, or a route whose KB is a path segment, is
    not."""
    assert {name: set(SEEDED[name].values()) for name in SHARED} == {
        name: {value} for name, value in SHARED.items()
    }
    with cell_world(tmp_path, "read", "signed_in") as cell:
        calls, _routes = route_calls(cell.world.app)
    by_route: dict[str, dict[str, Call]] = {}
    for c in calls:
        by_route.setdefault(c.route, {})[c.target] = c
    expected_blank = {
        "GET /api/collections/{collection_id}",
        "GET /api/collections/{collection_id}/entries",
        "GET /api/daily/{date_str}",
    }
    shared_routes = {r for r in by_route if any("{" + p + "}" in r for p in SHARED)}
    assert expected_blank < shared_routes, sorted(shared_routes)
    for route in sorted(shared_routes):
        targets = by_route[route]
        value = next(v for p, v in SHARED.items() if "{" + p + "}" in route)
        for kb in (READABLE, PRIVATE):
            assert value in targets[kb].path, (route, kb, targets[kb].path)
        assert (BLANK_LABEL in targets) == (route in expected_blank), (route, sorted(targets))
        if route in expected_blank:
            blank = targets[BLANK_LABEL]
            assert value in blank.path and blank.query.get("kb") == "", (route, blank)


#: ``/mcp``'s refusal of a caller with no credential (``mcp_routes._REFUSED``).
MCP_REFUSED = {
    "detail": "Invalid or missing authentication. Provide Authorization: Bearer <token> header."
}


@pytest.mark.control(
    reason="pins /mcp's fixed 401 text (MCP_REFUSED) and the unauthenticated info view at "
    "every tier; red if /mcp answers anonymous otherwise or any answer carries a canary"
)
@pytest.mark.parametrize("tier", TIERS)
def test_mcp_refuses_anonymous_with_fixed_text(tmp_path, tier):
    """``/mcp`` has no anonymous branch at any tier: the SSE handshake is
    refused with fixed text, a message for no session names no KB, and the
    unauthenticated info view carries no KB text."""
    with cell_world(tmp_path, tier, "anonymous") as cell:
        client = cell.world.client
        everything = {f"{kb}:{p}": canary(kb, p) for kb in KBS for p in PLACEMENTS}
        sse = client.get("/mcp/sse")
        assert sse.status_code == 401 and sse.json() == MCP_REFUSED, sse.text
        message = client.post(
            "/mcp/messages/?session_id=00000000000000000000000000000000",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        )
        info = client.get("/mcp/info")
        assert info.status_code == 200 and info.json()["tier"] == "unauthenticated", info.text
        for resp in (sse, message, info):
            text = resp.text + "".join(f"{k}: {v}" for k, v in resp.headers.items())
            assert not _hits(text, everything), (resp.request.url, resp.text)
        assert message.status_code in (400, 404), message.text


#: The events the server broadcasts on ``/ws`` for a KB, each driven in every
#: KB by ``_ws_leaks``. ``kb_synced`` (the index sync) names no KB and carries
#: no KB text, and ``index_progress`` reaches unscoped sockets only: neither
#: is driven (the module's limits).
WS_KB_EVENTS = ("entry_created", "entry_updated", "entry_deleted")


def _fresh(kb: str) -> str:
    """The canary of the entry ``_ws_leaks`` writes in ``kb``."""
    return f"fresh{KBS[kb][2]}q7x"


def _ws_leaks(cell: Cell) -> tuple[list[dict], list[tuple[str, list[str]]]]:
    """Open ``/ws`` as the cell's principal; an admin creates an entry in every
    KB, each titled (and so id'd) with a canary of its KB, then updates each
    one's body to carry that canary, then deletes each one: every
    ``WS_KB_EVENTS`` event in every KB, the readable KB's last in each round.
    Read the socket up to the readable KB's delete event. Returns every frame
    read, and each frame that carries a canary of a KB outside the grant with
    its labels."""
    from tests.auth_seed import SESSION_COOKIE
    from tests.ws_helpers import receive_json

    client = cell.world.client
    headers = {}
    if cell.cookies:
        headers["cookie"] = f"{SESSION_COOKIE}={cell.cookies[SESSION_COOKIE]}"
    forbidden = {f"{kb}:fresh": _fresh(kb) for kb in KBS if kb not in cell.granted}
    order = [*(k for k in KBS if k != READABLE), READABLE]
    admin = cell.admin_cookies
    frames: list[dict] = []
    with client.websocket_connect("/ws", headers=headers) as ws:
        ids = {}
        for kb in order:
            made = client.post(
                "/api/entries",
                json={"kb": kb, "title": _fresh(kb).capitalize(), "entry_type": "note"},
                cookies=admin,
            )
            assert made.status_code in (200, 201), made.text
            ids[kb] = made.json()["id"]
            assert _fresh(kb) in ids[kb].lower(), ids[kb]
        for kb in order:
            changed = client.put(
                f"/api/entries/{ids[kb]}",
                json={"kb": kb, "body": f"Changed: {_fresh(kb)}."},
                cookies=admin,
            )
            assert changed.status_code == 200 and changed.json()["updated"], changed.text
        for kb in order:
            gone = client.delete(f"/api/entries/{ids[kb]}", params={"kb": kb}, cookies=admin)
            assert gone.status_code == 200, gone.text
        while True:
            frame = receive_json(ws)
            frames.append(frame)
            if frame.get("type") == "entry_deleted" and frame.get("entry_id") == ids[READABLE]:
                break
    texts = [json.dumps(f) for f in frames]
    return frames, [(t, sorted(_hits(t, forbidden))) for t in texts if _hits(t, forbidden)]


def _ws_events_missing(frames: list[dict], kbs) -> list[tuple[str, str]]:
    """(event, KB) of every ``WS_KB_EVENTS`` event in ``kbs`` that no frame
    delivered: a socket that misses its own KBs' events looked at nothing."""
    seen = {(f.get("type"), f.get("kb_name")) for f in frames}
    return sorted((e, kb) for kb in kbs for e in WS_KB_EVENTS if (e, kb) not in seen)


@pytest.mark.control(
    reason="holds on dev; red when a frame carries an ungranted KB's canary, shown by "
    "test_the_ws_check_reports_frames_a_caller_does_read"
)
@pytest.mark.parametrize("principal", PRINCIPALS)
@pytest.mark.parametrize("tier", TIERS)
def test_ws_frames_carry_no_ungranted_text(tmp_path, tier, principal):
    """A socket opened without a grant on a KB receives no frame, of any event
    the server broadcasts for that KB, that carries that KB's text
    (``_ws_leaks``); it does receive every event of each KB it reads, so the
    socket looked. Under tier none anonymous is refused."""
    from starlette.websockets import WebSocketDisconnect

    with cell_world(tmp_path, tier, principal) as cell:
        if principal == "anonymous" and tier == "none":
            with pytest.raises(WebSocketDisconnect):
                with cell.world.client.websocket_connect("/ws"):
                    pass
            return
        frames, leaked = _ws_leaks(cell)
    assert not leaked, leaked
    missing = _ws_events_missing(frames, cell.granted)
    assert not missing, f"events of a KB the caller reads that no frame delivered: {missing}"


@pytest.mark.control(reason="the ws check's own control: a planted wrong grant must be reported")
def test_the_ws_check_reports_frames_a_caller_does_read(tmp_path, monkeypatch):
    """With the expected grant planted wrong (the signed-in user reads
    nothing), the readable KB's frame of every ``WS_KB_EVENTS`` event, which
    the user does receive, must be reported."""
    monkeypatch.setitem(GRANTED, ("read", "signed_in"), frozenset())
    with cell_world(tmp_path, "read", "signed_in") as cell:
        _frames, leaked = _ws_leaks(cell)
    reported = {
        json.loads(text)["type"] for text, labels in leaked if f"{READABLE}:fresh" in labels
    }
    assert reported == set(WS_KB_EVENTS), (sorted(reported), leaked)
    # The check that the socket looked fails on a walk that missed an event.
    assert _ws_events_missing([], [READABLE]) == sorted((e, READABLE) for e in WS_KB_EVENTS)


@pytest.mark.control(reason="the detector's own control: a planted wrong grant must be reported")
def test_the_walk_reports_every_placement_a_caller_does_read(tmp_path, monkeypatch):
    """The detector's own control: the signed-in user reads the readable KB,
    and the expected grant is planted wrong (it says the user reads nothing),
    so every placement of the readable KB must be reported, the parser's quote
    of its broken file included (a signed-in reader sees that, D4). A walk
    that reports nothing here reads nothing; a placement missing here is one
    the walk cannot see for anyone."""
    monkeypatch.setitem(GRANTED, ("read", "signed_in"), frozenset())
    with cell_world(tmp_path, "read", "signed_in") as cell:
        result = walk(cell)
    seen = {label.split(":")[1] for *_rest, label in result.leaks if label.startswith(READABLE)}
    assert seen == set(PLACEMENTS), sorted(seen)
    # The qualified-id twin is built and judged against real objects: the
    # readable KB's qualified id, which the user does resolve, answers unlike
    # the same id with a shortname no KB has, and is reported.
    readable_id = f"{KBS[READABLE][1]}:{CANARY_ENTRY}"
    unlike = {k for k, _pair in _unlike_missing(result) if k[2] == readable_id}
    assert ("GET /api/entries/resolve", "-", readable_id) in unlike, sorted(unlike)


#: The words Pyrite shows in place of a parser's quote of a KB file to a
#: caller without a grant on it (``exceptions.kb_owned``).
WITHHELD = "the server log has the details"


@pytest.mark.parametrize("route_params", [{"kb": READABLE}, {}], ids=["one-kb", "all-kbs"])
def test_a_qa_report_quoting_a_kb_file_is_not_reused_for_a_caller_without_the_grant(
    tmp_path, route_params
):
    """An anonymous visitor never sees a parser's quote of a KB file, whatever
    the KB's ``default_role`` allows (D4, 2026-11-16). A signed-in reader of
    the same KBs does. The QA report is cached per readable set, so a reader
    and a visitor with the same readable set ask for the same report: the
    visitor's answer must still withhold the quote."""
    from pyrite.services.auth_service import AuthService
    from tests.auth_seed import app_db

    with cell_world(tmp_path, "read", "signed_in") as cell:
        db = app_db(cell.world.app)
        auth = AuthService(db, cell.world.config.settings.auth)
        ids = {
            row["username"]: row["id"]
            for row in db.execute_sql("SELECT id, username FROM local_user")
        }
        # The user now reads exactly what anonymous reads under tier read.
        auth.grant_kb_permission(
            ids["grant-walk-user"], UNSET, "read", granted_by=ids["grant-walk-admin"]
        )
        client = cell.world.client
        quote = canary(READABLE, "yaml")

        client.cookies.clear()
        shown = client.get("/api/qa/validate", params=route_params, cookies=cell.cookies)
        assert shown.status_code == 200 and quote in shown.text.lower(), shown.text[:300]

        client.cookies.clear()
        visitor = client.get("/api/qa/validate", params=route_params)
        assert visitor.status_code == 200, visitor.text[:300]
        assert quote not in visitor.text.lower(), visitor.text[:600]
        assert WITHHELD in visitor.text, visitor.text[:600]


def _planted_walk(**fields) -> Walk:
    result = Walk()
    for name, value in fields.items():
        setattr(result, name, value)
    return result


@pytest.mark.control(reason="tests the walk's own checks on planted walks, not the tree")
def test_the_walk_checks_fail_on_planted_walks():
    """Each check that makes a clean cell mean "absent", not "not looked at",
    fails on a walk planted to have not looked."""
    stub = Cell("read", "signed_in", None, {}, {}, {})
    # A handler that ran for an ungranted KB, unpinned.
    unread = ("GET /api/entries", PRIVATE, "-")
    assert _unpinned_out_of_grant(_planted_walk(out_of_grant={unread}, statuses={unread: 200}))
    # A pinned route answering with a status it is not pinned to.
    odd = ("GET /api/plugins/{name}", PRIVATE, "-")
    assert _unpinned_out_of_grant(_planted_walk(out_of_grant={odd}, statuses={odd: 200}))
    # A floor call not reached, and one reached without a 200.
    floor = next(iter(FLOOR))
    assert _missed_floor(_planted_walk(), FLOOR)
    assert _missed_floor(_planted_walk(reached_calls={floor}, statuses={floor: 404}), [floor])
    # Every derived floor row is a floor row, so a walk that misses one fails.
    assert set(_missed_floor(_planted_walk(), FLOOR)) >= set(DERIVED_FLOOR)
    # A per-KB floor call that answered without the readable KB's object
    # (a 200 with an empty answer), against one that carries it.
    found = {k: " ".join(canary(READABLE, p) for p in FLOOR[k]) for k in PER_KB_FLOOR}
    assert not _per_kb_floor_not_found(_planted_walk(texts=found))
    for k in sorted(PER_KB_FLOOR):
        planted = _planted_walk(texts={**found, k: "{}"})
        assert _per_kb_floor_not_found(planted) == sorted((k, p) for p in FLOOR[k]), k
    # A search row carrying the canary that the keyword leg alone found, and
    # an answer that does not carry it at all.
    token = canary(PRIVATE, "vector")
    by_both = json.dumps({"results": [{"title": token, "legs": ["keyword", "semantic"]}]})
    by_keyword = json.dumps({"results": [{"title": token, "legs": ["keyword"]}]})
    assert _came_through_vector(by_both, token)
    assert not _came_through_vector(by_keyword, token)
    by_semantic = json.dumps({"results": [{"title": token, "similarity": 1.0}]})
    unmeasured = json.dumps({"results": [{"title": token}]})
    assert _came_through_vector(by_semantic, token)
    assert not _came_through_vector(unmeasured, token)
    assert not _came_through_vector(json.dumps({"results": []}), token)
    # The session ended before the walk's end.
    with pytest.raises(AssertionError):
        _assert_acting_to_the_end(
            stub,
            _planted_walk(
                order=["GET /api/entries", "POST /auth/logout", "GET /api/tags"],
                acting_at_end=(200, {"username": SIGNED_IN_USER}),
            ),
        )
    # Nobody signed in at the end of a signed-in walk.
    with pytest.raises(AssertionError):
        _assert_acting_to_the_end(
            stub,
            _planted_walk(order=["GET /api/entries"], acting_at_end=(401, {"detail": "x"})),
        )


@pytest.mark.control(reason="pins the forbidden set: D4 for anonymous")
@pytest.mark.parametrize("tier", TIERS)
def test_anonymous_is_forbidden_every_kbs_parser_quote(tier):
    """An anonymous visitor never sees a parser's quote of a KB file, a KB that
    grants it read included (D4): every KB's ``yaml`` is forbidden to it."""
    cell = Cell(tier, "anonymous", None, {}, {}, {})
    assert {f"{kb}:yaml" for kb in KBS} <= set(cell.forbidden)
    signed_in = Cell(tier, "signed_in", None, {}, {}, {})
    assert f"{READABLE}:yaml" not in signed_in.forbidden


# -- the walk sees every shape ----------------------------------------------------


@pytest.mark.control(reason="tests the pin and twin checks on planted walks, not the tree")
def test_a_stale_pin_and_a_refusal_unlike_not_found_are_reported(monkeypatch):
    """A pin no cell reaches is reported; so is an out-of-grant answer that
    differs from the missing-KB answer though its status is pinned, and a
    batch answer that serves, or does not report, an ungranted pair."""
    assert _stale_pins(set(OUT_OF_GRANT_REACHED)) == []
    monkeypatch.setitem(OUT_OF_GRANT_REACHED, "GET /api/never-walked", ((404,), "planted"))
    assert _stale_pins(set(OUT_OF_GRANT_REACHED) - {"GET /api/never-walked"}) == [
        "GET /api/never-walked"
    ]
    key = ("GET /api/kbs/{name}/permissions", PRIVATE, "-")
    same = ((404, "not found {kb}"), (404, "not found {kb}"))
    unlike = ((404, "forbidden {kb}"), (404, "not found {kb}"))
    assert not _unlike_missing(_planted_walk(twins={key: same}))
    assert _unlike_missing(_planted_walk(twins={key: unlike})) == [(key, unlike)]
    # A shortname-qualified id naming an ungranted KB whose answer differs
    # from the same id with a shortname no KB has.
    qkey = ("GET /api/entries/resolve", "-", f"{KBS[PRIVATE][1]}:{CANARY_ENTRY}")
    found = ((200, '{"id":"{short}:canary-note"}'), (404, "not found {short}:canary-note"))
    assert not _unlike_missing(_planted_walk(qualified_twins={qkey: same}))
    assert _unlike_missing(_planted_walk(qualified_twins={qkey: found})) == [(qkey, found)]
    # The twin swaps the shortname in the path and the query, and keeps the
    # call's KB target.
    call = Call(
        "GET /api/x/{entry_id}",
        "GET",
        f"/api/x/{qkey[2]}",
        {"id": qkey[2]},
        None,
        READABLE,
        qkey[2],
    )
    twin = _missing_short_twin(call)
    missing_id = f"{MISSING_SHORT}:{CANARY_ENTRY}"
    assert (twin.path, twin.query, twin.target, twin.entry) == (
        f"/api/x/{missing_id}",
        {"id": missing_id},
        READABLE,
        missing_id,
    )
    assert _qualified_kb(qkey[2]) == PRIVATE and _qualified_kb(CANARY_ENTRY) is None
    # The batch route: each ungranted KB's pair is not found, nothing served.
    stub = Cell("read", "signed_in", None, {}, {}, {})
    ungranted = sorted(set(KBS) - stub.granted)

    def batch(served: bool) -> dict:
        return {
            (BATCH, kb, "-"): json.dumps(
                {
                    "entries": [{"id": CANARY_ENTRY}] if served else [],
                    "not_found": [] if served else [{"entry_id": CANARY_ENTRY, "kb_name": kb}],
                }
            )
            for kb in ungranted
        }

    assert not _batch_unlike_not_found(stub, _planted_walk(texts=batch(False)))
    assert len(_batch_unlike_not_found(stub, _planted_walk(texts=batch(True)))) == len(ungranted)
    assert len(_batch_unlike_not_found(stub, _planted_walk(texts={}))) == len(ungranted)


class _TypedKBBody(BaseModel):
    """A typed body that names a KB (module level: a handler's annotations
    are strings here, resolved against the module)."""

    kb: str


def _shape_app():
    """An app whose ``/api`` router takes a KB in each of the five ways a route
    can: a path parameter, a query parameter, a dependency's parameter, a
    typed body's field, and a raw body (``_RAW_BODY_KB``'s route)."""
    from fastapi import APIRouter, Depends, FastAPI, Query

    router = APIRouter()

    def kb_dependency(kb_name: str = Query(...)) -> str:
        return kb_name

    @router.get("/shape/path/{kb}")
    def by_path(kb: str):
        return kb

    @router.get("/shape/query")
    def by_query(kb: str = Query(...)):
        return kb

    @router.get("/shape/dependency")
    def by_dependency(kb: str = Depends(kb_dependency)):
        return kb

    @router.post("/shape/typed")
    def by_typed_body(body: _TypedKBBody):
        return body.kb

    raw_method, raw_path = sorted(_RAW_BODY_KB)[0].split(" ", 1)
    assert raw_path.startswith("/api/")

    @router.api_route(raw_path.removeprefix("/api"), methods=[raw_method])
    def by_raw_body(body: dict):
        return body

    @router.get("/shape/none")
    def takes_no_kb(q: str = ""):
        return q

    # As create_app() does: the endpoint router inside a router whose own
    # prefix is /api, so each route keeps its router-relative path.
    api = APIRouter(prefix="/api")
    api.include_router(router)
    app = FastAPI()
    app.include_router(api)
    return app, f"{raw_method} {raw_path}"


KB_SHAPES = ("path", "query", "dependency", "typed", "raw")
_SHAPE_ENDPOINTS = {
    "by_path": "path",
    "by_query": "query",
    "by_dependency": "dependency",
    "by_typed_body": "typed",
    "by_raw_body": "raw",
    "takes_no_kb": "none",
}


@pytest.mark.parametrize("shape", KB_SHAPES)
def test_a_route_that_takes_a_kb_is_walked_per_kb_whatever_the_shape(shape):
    """Structural: ``_declares_kb`` is true for a route on a prefixed router
    that takes a KB in ``shape``, and false for one that takes none; so the
    walk calls such a route once per KB."""
    from tests._surface_inventory import _walk_routes

    app, _raw_name = _shape_app()
    by_shape = {
        _SHAPE_ENDPOINTS[route.endpoint.__name__]: (route, full_path)
        for full_path, route in _walk_routes(app.routes)
    }
    route, full_path = by_shape[shape]
    assert _declares_kb(route, full_path), f"{shape}: {full_path}"
    none_route, none_path = by_shape["none"]
    assert not _declares_kb(none_route, none_path)


def test_every_raw_body_route_is_walked_per_kb_in_the_app(tmp_path):
    """Every ``_RAW_BODY_KB`` route is a route of ``create_app()``, declares a
    KB, and is called once per KB; and the walk's full paths are the paths
    the app answers (FastAPI's own OpenAPI document is the reference: a
    prefix the walk dropped would name a path the app does not have)."""
    from tests._surface_inventory import _walk_routes

    with cell_world(tmp_path, "read", "signed_in") as cell:
        app = cell.world.app
        documented = {
            f"{method.upper()} {path}"
            for path, ops in app.openapi()["paths"].items()
            for method in ops
        }
        walked = {
            f"{m} {p.replace(':path}', '}')}"
            for p, r in _walk_routes(app.routes)
            if r.include_in_schema
            for m in r.methods - {"HEAD", "OPTIONS"}
        }
        assert walked == documented, (sorted(walked - documented), sorted(documented - walked))
        names = {f"{m} {p}": (r, p) for p, r in _walk_routes(app.routes) for m in r.methods}
        for name in sorted(_RAW_BODY_KB):
            assert name in names, f"{name} is not a route of the app"
            assert _declares_kb(*names[name]), name
        calls, _routes = route_calls(app)
    for name in sorted(_RAW_BODY_KB):
        targets = {c.target for c in calls if c.route == name}
        assert targets >= set(KBS), (name, sorted(targets))


# -- the MCP surface, for a principal with no grant -------------------------------

#: Tool argument names that name an entry (the REST walk's own set, so a name
#: added there is filled here too), and that take a query.
_MCP_ENTRY_ARGS = _ENTRY_PARAMS
_MCP_QUERY_ARGS = {"query", "q", "text"}


def _mcp_value(schema: dict) -> Any:
    if "anyOf" in schema:
        schema = next((s for s in schema["anyOf"] if s.get("type") != "null"), {})
    if schema.get("enum"):
        return schema["enum"][0]
    kind = schema.get("type")
    if isinstance(kind, list):
        kind = next((k for k in kind if k != "null"), "string")
    return {"integer": 1, "number": 1, "boolean": False, "array": [], "object": {}}.get(
        kind or "string", "x"
    )


def _mcp_args(tool: dict, kb: str | None, entry: str) -> dict:
    """Every required argument filled, every KB argument the tool declares set
    to ``kb``, and every entry and query argument it declares set."""
    from pyrite.server.mcp_server import KB_ARGUMENT_NAMES

    schema = tool.get("inputSchema") or {}
    props = schema.get("properties", {})
    args: dict[str, Any] = {}
    for name in props:
        if name in KB_ARGUMENT_NAMES and kb is not None:
            args[name] = [kb] if props[name].get("type") == "array" else kb
        elif name in _MCP_ENTRY_ARGS:
            args[name] = entry
        elif name in _MCP_QUERY_ARGS:
            args[name] = "note"
        elif name in _QUERY_EXTRAS:
            args[name] = _QUERY_EXTRAS[name] == "true"
    for name in schema.get("required", []):
        args.setdefault(name, _mcp_value(props.get(name, {})))
    return args


@dataclass
class McpWalk:
    readable: Any  # the readable set /mcp resolves for the principal
    calls: int = 0
    answered: int = 0  # calls whose result is not an error
    leaks: set[tuple[str, str, str, str]] = field(default_factory=set)  # (tool, kb, entry, label)


def mcp_walk(cell: Cell) -> McpWalk:
    """Every tool of the MCP server ``/mcp`` builds for the cell's signed-in
    principal, called once per KB target (each KB, and none) and per entry,
    with the readable and writable sets ``/mcp`` resolves from the session
    (``mcp_routes._resolve_bearer_auth``, the same resolution as a
    connection's)."""
    from starlette.requests import Request

    from pyrite.config import Settings
    from pyrite.server.mcp_rate_limiter import MCPRateLimiter
    from pyrite.server.mcp_routes import _principal_of, _resolve_bearer_auth
    from pyrite.server.mcp_server import PyriteMCPServer
    from pyrite.services.access_policy import ROLES
    from tests.auth_seed import SESSION_COOKIE, app_db

    token = cell.cookies[SESSION_COOKIE]
    request = Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/mcp/sse",
            "headers": [(b"authorization", f"Bearer {token}".encode())],
            "query_string": b"",
        }
    )
    config = cell.world.config
    ctx = _resolve_bearer_auth(request, config, app_db(cell.world.app))
    tier = ctx["role"] if ctx["role"] in ROLES else "read"
    server = PyriteMCPServer(config=config, tier=tier)
    many = "1000000/minute"
    server.rate_limiter = MCPRateLimiter(
        Settings(rate_limit_read=many, rate_limit_write=many, rate_limit_admin=many)
    )
    result = McpWalk(readable=ctx["readable_kbs"])
    forbidden = cell.forbidden
    try:
        for name in sorted(server.tools):
            tool = server.tools[name]
            for kb in [*KBS, None]:
                for entry in (CANARY_ENTRY, LINKED_ENTRY, *QUALIFIED):
                    answer = server._dispatch_tool(
                        name,
                        _mcp_args(tool, kb, entry),
                        client_id=ctx["principal_id"],
                        client_kind=ctx["principal_kind"],
                        readable_kbs=ctx["readable_kbs"],
                        writable_kbs=ctx["writable_kbs"],
                        principal=_principal_of(ctx),
                    )
                    result.calls += 1
                    if not (isinstance(answer, dict) and "error" in answer):
                        result.answered += 1
                    text = json.dumps(answer, default=str)
                    for label in _hits(text, forbidden):
                        result.leaks.add((name, kb or "-", entry, label))
    finally:
        server.close()
    return result


@pytest.mark.control(
    reason="holds on dev; red on a canary hit, shown by "
    "test_the_mcp_walk_reports_every_placement_a_caller_does_read"
)
@pytest.mark.parametrize("tier", TIERS)
def test_no_mcp_answer_carries_text_of_a_kb_the_principal_does_not_read(tmp_path, tier):
    """A signed-in principal with no grant, over MCP: the readable set ``/mcp``
    resolves is the one the property gives (``GRANTED``), and no tool answer,
    for any KB target or entry, carries text of a KB outside it."""
    with cell_world(tmp_path, tier, "signed_in") as cell:
        result = mcp_walk(cell)
    print(f"\n[mcp {tier}] calls={result.calls} answered={result.answered}")
    assert set(result.readable) == set(GRANTED[(tier, "signed_in")]), result.readable
    assert result.answered, "no MCP tool answered: the walk did not look"
    assert not result.leaks, "KB text reached a principal without the grant over MCP:\n" + (
        "\n".join(f"    {row!r}," for row in sorted(result.leaks))
    )


#: Placements no MCP tool reads in the walk's world, with why (the module's
#: limits). Every other placement must be reported by the MCP walk's control.
MCP_UNREAD = {
    "template": "no MCP tool reads or renders a KB's template",
    "version": "no MCP tool reads an entry's versions (VersionService has REST callers only)",
    "commit": "no MCP tool lists an entry's versions (VersionService has REST callers only)",
    "review": "the one MCP tool that reads stored reviews, the software KB's item context "
    "(sw_context_for_item), is addressed by item_id, which is not in _MCP_ENTRY_ARGS, so the "
    "walk fills it with a fixed value; and its locates_entry spec restricts it to a "
    "backlog_item, which the world's generic KBs do not hold",
}


@pytest.mark.control(reason="the MCP walk's own control: a planted wrong grant must be reported")
def test_the_mcp_walk_reports_every_placement_a_caller_does_read(tmp_path, monkeypatch):
    """With the expected grant planted wrong (the principal reads nothing),
    every placement of the readable KB the principal does receive over MCP is
    reported: the walk reads the tool answers, for every placement but those
    no MCP tool reads (``MCP_UNREAD``)."""
    monkeypatch.setitem(GRANTED, ("read", "signed_in"), frozenset())
    with cell_world(tmp_path, "read", "signed_in") as cell:
        result = mcp_walk(cell)
    seen = {label.split(":")[1] for *_rest, label in result.leaks if label.startswith(READABLE)}
    assert seen == set(PLACEMENTS) - set(MCP_UNREAD), sorted(seen)
