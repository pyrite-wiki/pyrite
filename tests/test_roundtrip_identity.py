"""The round-trip identity gate (quality, retro 2), on the one write path.

Writing an entry's own values back should change nothing on disk. Before
PR #69 a no-op load -> ``Entry.save`` rewrote 768 of 768 real ``kb/`` files;
#69, #557, #148, #150 and #151 brought the residual down to 8, all trailing
blank lines the model's emitter normalised. Since #955 (B6 P4) the model has
no emitter: every write is operations applied to the file's own bytes
(ADR-0042 decisions 1 and 3, ``file_operations.apply``), published by
``storage/entry_writer.py``. So the gate is now an **echo**: for every file,
one ``Set`` per frontmatter key with the value the loader read, and a
``ReplaceBody`` with the body as read, through ``KBService.apply_operations``.
Decision 3 says equal values write nothing; this test measures that over the
whole corpus instead of trusting it.

Every write-path bug in the run-up to the original gate -- #46 (an
incidental ``--tags`` update rewriting the whole file), #86 (``create``
leaking ``importance``/``rank`` into files that never had them), #87
(``link``/``update`` folding the body into a ``body:`` scalar) -- was a
special case of "the write put something the read did not take". An echo
that changes bytes is that class of bug; it fails here.

What is not echoed: ``id`` and ``type`` (identity, never set by an update)
and the managed lists ``links`` and ``sources`` (an update takes items of
them, never the whole list; the walking test covers those). A file the
write refuses (its own schema, #955's validation of the result) writes
nothing, which is the same property; the refusals are named in
``KNOWN_REFUSED`` so they only change on purpose.

Safety: this NEVER writes inside the real ``kb/``. Both the full-corpus
walk and the fixture walk copy their source into a ``tmp_path`` first and
operate only on the copy, so an agent running this file cannot corrupt the
checked-in KB no matter what the write path does.
"""

from __future__ import annotations

import difflib
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from pyrite.config import KBConfig, PyriteConfig, Settings
from pyrite.services.kb_service import KBService
from pyrite.storage.database import PyriteDB
from pyrite.storage.file_operations import ReplaceBody, Set
from pyrite.storage.index import IndexManager
from pyrite.storage.repository import KBRepository
from pyrite.utils.frontmatter import Frontmatter, split_frontmatter
from pyrite.utils.yaml import load_yaml

pytestmark = pytest.mark.control(
    reason="the gate pins a property the base already had (an echo through apply writes nothing); it is rewritten here because its old form used Entry.save, gone since #955 P4"
)

REPO_ROOT = Path(__file__).resolve().parents[1]
REAL_KB_DIR = REPO_ROOT / "kb"
FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures" / "roundtrip"

#: Keys an echo does not send: identity (an update never sets them) and the
#: managed lists (an update takes one item of them, never the list).
NOT_ECHOED = frozenset({"id", "type", "links", "sources"})

#: Real kb/ ids whose echo the write refuses today, with the reason's text:
#: the file itself violates its type's schema, so the validated result is
#: refused and nothing is written (the property still holds). Named exactly,
#: so the set changes only on purpose; fix the entry and remove it here.
#: Empty since #676 (ADR-0042 decision 8): adr-0003's missing `superseded_by`
#: is a violation already on disk, which an echo that does not touch it
#: gets as a warning, not a refusal.
KNOWN_REFUSED: dict[str, str] = {}

#: PR runs walk a fixed sample of the corpus instead of all ~1010 files
#: (#2251): the full walk costs every PR ~2 min of shard time and grows
#: with kb/. The full corpus still walks where it gates a release (the
#: merge queue, the dev push); see PYRITE_FULL_REAL_KB_WALK in ci.yml.
#: Stride 8 samples ~130 of ~1010 files: the sampled class costs ~7 s
#: locally (setup 6.6 s, measured 2026-12-08), ~17 s under CI shard
#: contention, inside the issue's 30 s budget; stride 5 cost ~17 s
#: locally, ~38 s in CI.
REAL_KB_SAMPLE_STRIDE = 8


def _full_real_kb_walk() -> bool:
    """True only where the full walk gates a release (merge queue, dev push).

    CI sets PYRITE_FULL_REAL_KB_WALK for those events in the `real-kb-walk`
    job, which runs without xdist (#2331); everywhere else -- the sharded
    `test` job, local runs, PR runs -- the walk samples.
    """
    return os.environ.get("PYRITE_FULL_REAL_KB_WALK", "").lower() in ("1", "true", "yes")


def _file_type(path: Path) -> str | None:
    """The frontmatter `type:` of `path`, or None when it has none.

    Fast path first: a top-level `type:` line in the frontmatter block is
    the value the YAML parse would return, and reading it as text skips a
    YAML parse per file (the selection pass reads every file in kb/). The
    parse is the fallback for spellings the line match misses."""
    split = split_frontmatter(path.read_text(encoding="utf-8"))
    if not isinstance(split, Frontmatter):
        return None
    match = re.search(r"^type:\s*(?:\"([^\"]+)\"|'([^']+)'|(\S+))", split.text, re.M)
    if match:
        return next(g for g in match.groups() if g is not None)
    values = load_yaml(split.text)
    if not isinstance(values, dict):
        return None
    entry_type = values.get("type")
    return entry_type if isinstance(entry_type, str) else None


def _real_kb_paths() -> list[Path]:
    """The corpus as the walk sees it: every markdown entry file under the
    real kb/, in sorted order. A lightweight repo over the source tree --
    no DB, no index -- so the listing costs a directory walk, not a copy."""
    source = KBRepository(KBConfig(name="roundtrip-test", path=REAL_KB_DIR, kb_type="software"))
    return sorted(source.list_files())


def _select_real_kb_files(paths: list[Path]) -> list[Path]:
    """The files the round-trip walk echoes: every file when
    ``_full_real_kb_walk()`` is true, otherwise a fixed deterministic sample.

    The sample is every REAL_KB_SAMPLE_STRIDE-th file in sorted order, plus
    the first file of each frontmatter type, so every type is covered even
    when the stride skips it. Deterministic for a fixed tree: the same
    commit samples the same files."""
    if _full_real_kb_walk():
        return list(paths)
    sampled = set(paths[::REAL_KB_SAMPLE_STRIDE])
    seen_types: set[str] = set()
    for path in paths:
        entry_type = _file_type(path)
        if entry_type is not None and entry_type not in seen_types:
            seen_types.add(entry_type)
            sampled.add(path)
    return sorted(sampled)


def _copy_kb_to(tmp_path: Path, source: Path, paths: list[Path] | None = None) -> Path:
    """Copy `source` into a temp dir the walk may write in. `paths` limits
    the copy to those files of `source` (#2251: a PR run copies only its
    sample); None copies the whole tree. A limited copy still carries the
    KB's own config (`kb.yaml`): the walk reads its schema from there, so a
    sample without it would validate against plugin defaults instead of the
    KB's own types (#2264 review)."""
    dest = tmp_path / "kb_copy"
    if paths is None:
        shutil.copytree(source, dest, ignore=shutil.ignore_patterns(".git"))
    else:
        dest.mkdir(parents=True)
        for path in paths:
            target = dest / path.relative_to(source)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
        kb_yaml = source / "kb.yaml"
        if kb_yaml.is_file():
            shutil.copyfile(kb_yaml, dest / "kb.yaml")
    subprocess.run(["git", "init", "-q"], cwd=dest, check=True, capture_output=True, timeout=30)
    return dest


def _service_for(tmp_path: Path, kb_path: Path, kb_type: str = "generic"):
    """A service over ``kb_path``, indexed; the caller closes ``db``."""
    config = PyriteConfig(
        knowledge_bases=[KBConfig(name="roundtrip-test", path=kb_path, kb_type=kb_type)],
        settings=Settings(index_path=tmp_path / "index.db", auto_embed=False),
    )
    db = PyriteDB(config.settings.index_path)
    IndexManager(db, config).index_all()
    return KBService(config, db), db, KBRepository(config.knowledge_bases[0])


def _echo_ops(text: str) -> list[object] | None:
    """The echo of ``text``: one ``Set`` per frontmatter key with the value as
    loaded, and the body as read; None for a file with no frontmatter.

    ``metadata`` is not a field (#1001, Andon #994): a key under the
    ``metadata:`` block is echoed at its own spelling, ``("metadata", k)``,
    never as one ``Set`` of the block. A field the file spells twice (``k:``
    and ``metadata.k``) takes no write at all until one spelling goes, so the
    echo leaves both of its spellings out: the property (nothing changes) is
    still stated for every other key, and ``index health`` reports the pair
    (``double_spellings``)."""
    split = split_frontmatter(text)
    if not isinstance(split, Frontmatter):
        return None
    values = load_yaml(split.text)
    if not isinstance(values, dict):
        return None
    nested = values.get("metadata")
    nested = nested if isinstance(nested, dict) else {}
    spelled_twice = {k for k in nested if k in values}
    ops: list[object] = [
        Set(k, v)
        for k, v in values.items()
        if k not in NOT_ECHOED and k != "metadata" and k not in spelled_twice
    ]
    ops += [Set(("metadata", k), v) for k, v in nested.items() if k not in spelled_twice]
    if "metadata" in values and not isinstance(values["metadata"], dict):
        ops.append(Set("metadata", values["metadata"]))
    ops.append(ReplaceBody(split.body))
    return ops


def _echo(svc: KBService, repo: KBRepository, path: Path) -> tuple[str, str, str | None]:
    """Echo one file; returns ``(before, after, refusal)``."""
    before = path.read_text(encoding="utf-8")
    ops = _echo_ops(before)
    refusal = None
    if ops is not None:
        try:
            svc.apply_operations(repo.id_of_file(path), repo.name, ops)
        except Exception as e:  # noqa: BLE001 - the refusal is the finding
            refusal = f"{type(e).__name__}: {e}"
    return before, path.read_text(encoding="utf-8"), refusal


def _echo_diffs(
    svc: KBService, repo: KBRepository
) -> tuple[list[tuple[str, Path, str, str]], dict[str, str]]:
    """Echo every file through the service: the files whose bytes changed
    (entry_id, path, before, after) and the refusals by id."""
    diffs: list[tuple[str, Path, str, str]] = []
    refused: dict[str, str] = {}
    for path in sorted(repo.list_files()):
        entry_id = repo.id_of_file(path)
        before, after, refusal = _echo(svc, repo, path)
        if refusal:
            refused[entry_id] = refusal
        if before != after:
            diffs.append((entry_id, path, before, after))
    return diffs, refused


def _format_diffs(diffs: list[tuple[str, Path, str, str]], limit: int = 10) -> str:
    chunks = []
    for entry_id, file_path, before, after in diffs[:limit]:
        unified = "".join(
            difflib.unified_diff(
                before.splitlines(keepends=True),
                after.splitlines(keepends=True),
                fromfile=f"{file_path.name} (before)",
                tofile=f"{file_path.name} (after)",
            )
        )
        chunks.append(f"--- entry {entry_id} ---\n{unified}")
    more = len(diffs) - limit
    header = f"{len(diffs)} file(s) changed on an echo of their own values"
    if more > 0:
        header += f" (showing first {limit}, {more} more not shown)"
    return header + "\n\n" + "\n".join(chunks)


@pytest.fixture(scope="module", autouse=True)
def real_kb_walk_calls():
    """Count actual walks of real-corpus copies, including calls outside the
    shared fixture. Check at module teardown so a later test cannot bypass
    the guard by walking again after the assertion test has already passed.
    Smaller synthetic KBs are not part of this shared-corpus budget.
    """
    real_copies: set[Path] = set()
    calls: list[Path] = []
    original_copy = _copy_kb_to
    original_walk = _echo_diffs

    def tracked_copy(tmp_path, source, paths=None):
        copied = original_copy(tmp_path, source, paths)
        if source.resolve() == REAL_KB_DIR.resolve():
            real_copies.add(copied.resolve())
        return copied

    def tracked_walk(svc, repo):
        if repo.path.resolve() in real_copies:
            calls.append(repo.path.resolve())
        return original_walk(svc, repo)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sys.modules[__name__], "_copy_kb_to", tracked_copy)
        patch.setattr(sys.modules[__name__], "_echo_diffs", tracked_walk)
        yield calls
        if real_copies:
            assert len(calls) == 1, (
                f"real kb/ was walked {len(calls)} times in this module; "
                "reuse real_kb_walk instead of walking the corpus per test"
            )


@pytest.fixture(scope="module")
def real_kb_walk(tmp_path_factory, real_kb_walk_calls):
    """Echo a temp copy of the real ``kb/`` once per module, as the software
    KB it is (its plugin types validate the result, as in production).

    A PR run echoes a fixed deterministic sample of the corpus, not all
    ~1010 files (#2251); the full corpus echoes only where it gates a
    release (merge queue, dev push -- PYRITE_FULL_REAL_KB_WALK). The copy
    holds only the sampled files plus the KB's own kb.yaml, so the copy
    and the index stay cheap too."""
    pytest.importorskip("pyrite_software_kb.plugin")
    from pyrite.plugins.registry import PluginRegistry
    from pyrite_software_kb.plugin import SoftwareKBPlugin

    PluginRegistry().register(SoftwareKBPlugin())
    tmp_path = tmp_path_factory.mktemp("real_kb_walk")
    selected = _select_real_kb_files(_real_kb_paths())
    kb_copy = _copy_kb_to(tmp_path, REAL_KB_DIR, paths=selected)
    svc, db, repo = _service_for(tmp_path, kb_copy, kb_type="software")
    try:
        return _echo_diffs(svc, repo)
    finally:
        db.close()


@pytest.mark.timeout(
    # The full walk still runs in the merge queue under this mark, so the
    # 300 s budget from #2237 stays even though a PR run now samples: the
    # mark must cover the slowest run, not the common one.
    300
)
class TestRealKBRoundTrip:
    """The full corpus: every file under the real ``kb/`` (a copy)."""

    def test_real_kb_is_byte_identical_after_an_echo(self, real_kb_walk):
        diffs, _refused = real_kb_walk
        assert not diffs, _format_diffs(diffs)

    def test_real_kb_walk_is_shared(self, real_kb_walk, real_kb_walk_calls):
        assert len(real_kb_walk_calls) == 1

    def test_the_refused_echoes_are_exactly_the_known_set(self, real_kb_walk):
        """A refusal writes nothing, which is the property; the set is named so
        a new refusal (a schema the write now checks, a file that stopped
        loading) is a finding, and a fixed entry leaves here on purpose."""
        _diffs, refused = real_kb_walk
        assert set(refused) == set(KNOWN_REFUSED), refused
        for entry_id, reason in KNOWN_REFUSED.items():
            assert reason in refused[entry_id], refused[entry_id]


class TestRealKBSample:
    """#2251: the PR-run sample of the real corpus. Small tests: they call
    the selection function on the checked-in tree, never the walk."""

    @pytest.mark.control(
        reason=(
            "#2251: the sample must stay deterministic for a fixed tree and "
            "cover every type, or a PR run silently stops checking part of "
            "the corpus"
        )
    )
    def test_sample_is_deterministic_and_covers_every_type(self, monkeypatch):
        # The merge queue sets PYRITE_FULL_REAL_KB_WALK=true, under which
        # the selection returns every path and the sample assertion below
        # fails; this test is about the sample, so it pins the var off
        # (#2264 review).
        monkeypatch.delenv("PYRITE_FULL_REAL_KB_WALK", raising=False)
        paths = _real_kb_paths()
        first = _select_real_kb_files(paths)
        second = _select_real_kb_files(paths)
        assert first == second, "same tree must sample the same files"
        assert len(first) < len(paths) // 2, f"sample {len(first)} of {len(paths)} is not a sample"
        # The stride itself: every Nth file is in the sample.
        assert set(paths[::REAL_KB_SAMPLE_STRIDE]) <= set(first)
        types_in_corpus = {_file_type(p) for p in paths} - {None}
        types_in_sample = {_file_type(p) for p in first} - {None}
        assert types_in_sample == types_in_corpus, (
            f"sample misses types {types_in_corpus - types_in_sample}"
        )

    @pytest.mark.control(
        reason=(
            "#2251: the full walk must still run where it gates a release; "
            "the env var is the only switch between the two"
        )
    )
    def test_full_walk_is_selected_by_env(self, monkeypatch):
        paths = _real_kb_paths()
        monkeypatch.setenv("PYRITE_FULL_REAL_KB_WALK", "true")
        assert _select_real_kb_files(paths) == paths
        monkeypatch.setenv("PYRITE_FULL_REAL_KB_WALK", "false")
        assert len(_select_real_kb_files(paths)) < len(paths)

    @pytest.mark.control(
        reason=(
            "#2251: a sampled copy must carry the KB's own kb.yaml, or the "
            "walk validates against plugin-default schema instead of the "
            "KB's own types"
        )
    )
    def test_sampled_copy_carries_kb_yaml(self, tmp_path):
        """#2264 review: a sampled copy without kb.yaml walks against
        plugin-default schema, not the KB's own types. A synthetic source
        keeps this out of the module's real-corpus walk budget."""
        source = tmp_path / "source"
        source.mkdir()
        (source / "kb.yaml").write_text("name: tiny\n", encoding="utf-8")
        entry = source / "entry.md"
        entry.write_text("---\ntype: note\n---\nbody\n", encoding="utf-8")
        dest = _copy_kb_to(tmp_path, source, paths=[entry])
        assert (dest / "kb.yaml").read_text(encoding="utf-8") == "name: tiny\n"
        assert (dest / "entry.md").is_file()

    @pytest.mark.control(
        reason=(
            "#2251: a KB with no kb.yaml still copies; the config is carried "
            "only when the source has one"
        )
    )
    def test_sampled_copy_without_kb_yaml_still_copies(self, tmp_path):
        """A KB with no kb.yaml copies fine; the config is carried only
        when the source has one."""
        source = tmp_path / "source"
        source.mkdir()
        entry = source / "entry.md"
        entry.write_text("---\ntype: note\n---\nbody\n", encoding="utf-8")
        dest = _copy_kb_to(tmp_path, source, paths=[entry])
        assert not (dest / "kb.yaml").exists()
        assert (dest / "entry.md").is_file()

    @pytest.mark.control(
        reason=("#2251: the fast-path type read must not truncate a quoted type containing a space")
    )
    @pytest.mark.parametrize(
        ("type_line", "expected"),
        [
            ("type: component", "component"),
            ('type: "my type"', "my type"),
            ("type: 'my type'", "my type"),
        ],
    )
    def test_file_type_reads_quoted_types_whole(self, tmp_path, type_line, expected):
        """#2264 review (nit): the fast-path regex truncated a quoted type
        containing a space (`"my` instead of `my type`)."""
        path = tmp_path / "entry.md"
        path.write_text(f"---\n{type_line}\n---\nbody\n", encoding="utf-8")
        assert _file_type(path) == expected


class TestAdversarialFixtures:
    """The smaller, hand-built adversarial shapes under tests/fixtures/roundtrip/.

    Each file is its own parametrized case rather than one walk, so a
    failure names the exact fixture and shape at fault instead of "some file
    in kb/ changed".
    """

    @staticmethod
    def _kb_with(tmp_path: Path, name: str, text: str | None = None) -> tuple[Path, object]:
        kb = tmp_path / "kb"
        kb.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=kb, check=True, capture_output=True, timeout=30)
        dest = kb / name
        if text is None:
            shutil.copyfile(FIXTURES_DIR / name, dest)
        else:
            dest.write_text(text, encoding="utf-8")
        return dest, _service_for(tmp_path, kb)

    # anchors_and_merge_keys.md has its own test below: `apply` refuses a
    # file whose frontmatter defines or uses an anchor, so its echo is a
    # refusal (nothing written), not a byte-identical write.
    _DEDICATED_TEST_FIXTURES = frozenset({"anchors_and_merge_keys.md"})

    @pytest.mark.parametrize(
        "fixture_name",
        sorted(p.name for p in FIXTURES_DIR.glob("*.md")),
    )
    def test_fixture_is_byte_identical_after_an_echo(self, tmp_path, fixture_name):
        if fixture_name in self._DEDICATED_TEST_FIXTURES:
            pytest.skip("covered by its own dedicated test in this file, see the class comment")
        dest, (svc, db, repo) = self._kb_with(tmp_path, fixture_name)
        try:
            before, after, refusal = _echo(svc, repo, dest)
        finally:
            db.close()

        assert refusal is None, refusal
        assert before == after, _format_diffs([(fixture_name, dest, before, after)])

    def test_anchors_and_merge_keys_fixture_is_refused_and_left_as_written(self, tmp_path):
        """No real kb/ file uses a YAML anchor or merge key (checked directly
        against the corpus). The model's emitter used to resolve
        ``<<: *defaults`` into its constituent keys on a no-op save; ``apply``
        refuses to edit a frontmatter that defines or uses an anchor (it
        cannot say which bytes a merged key's value owns), names the anchor,
        and writes nothing: the file keeps its merge key.
        """
        dest, (svc, db, repo) = self._kb_with(tmp_path, "anchors_and_merge_keys.md")
        try:
            before, after, refusal = _echo(svc, repo, dest)
        finally:
            db.close()

        assert refusal is not None and "anchor" in refusal, refusal
        assert before == after
        assert "<<: *defaults" in after

    _TRAILING_NEWLINE_FRONTMATTER = (
        "---\n"
        "id: trailing-newline-shape\n"
        "title: Trailing newline shape probe\n"
        "type: backlog_item\n"
        "tags:\n"
        "- roundtrip\n"
        "kind: feature\n"
        "priority: low\n"
        "effort: S\n"
        "status: planned\n"
        "---\n\n"
    )

    @pytest.mark.parametrize(
        "body_suffix",
        [
            pytest.param("Body text with no trailing newline.", id="no_trailing_newline"),
            pytest.param(
                "Body text followed by several blank lines.\n\n\n",
                id="many_trailing_blank_lines",
            ),
        ],
    )
    def test_trailing_newline_shapes_are_left_as_written(self, tmp_path, body_suffix):
        """Neither shape is a committed fixture FILE: this repo's own pre-commit
        end-of-file-fixer hook normalizes exactly "missing trailing newline" /
        "extra trailing blank lines" on every commit. Built as bytes here
        instead. The model's emitter used to normalise both to one newline;
        an echo through ``apply`` writes nothing, so the file keeps its shape
        (decision 3: a request that changes nothing writes nothing).
        """
        text = self._TRAILING_NEWLINE_FRONTMATTER + body_suffix
        dest, (svc, db, repo) = self._kb_with(tmp_path, "trailing_newline_shape.md", text)
        try:
            before, after, refusal = _echo(svc, repo, dest)
            assert refusal is None, refusal
            assert after == before == text
            _before, twice, refusal = _echo(svc, repo, dest)
        finally:
            db.close()

        assert refusal is None, refusal
        assert twice == text


class TestPristineProbeIsolation:
    """Pins the exact bug #69's last commit fixed: ``_pristine_frontmatter``
    is an ``@cache``d-per-class probe, so it is SHARED across every entry of
    that class loaded during one walk. If the write path ever read or wrote
    through that shared dict instead of only comparing against it, one
    entry's absent-key decisions would leak into another entry of the same
    type. With ``apply`` the write names only the keys it is given, so the
    probe cannot reach the file at all; the pin stays as the guard.
    """

    def test_pristine_probe_does_not_leak_between_entries_of_same_type(self, tmp_path):
        # Two backlog_item entries, same type, different absent-key sets:
        # one has no `status:` at all, the other sets status explicitly.
        # Loading both and echoing both must not let the first entry's
        # "status was absent" fact bleed into the second, or vice versa.
        kb = tmp_path / "kb"
        kb.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=kb, check=True, capture_output=True, timeout=30)
        no_status = kb / "no_status.md"
        no_status.write_text(
            "---\n"
            "id: probe-no-status\n"
            "title: Probe without status\n"
            "type: backlog_item\n"
            "kind: feature\n"
            "priority: low\n"
            "effort: S\n"
            "---\n\n"
            "Body.\n",
            encoding="utf-8",
        )
        with_status = kb / "with_status.md"
        with_status.write_text(
            "---\n"
            "id: probe-with-status\n"
            "title: Probe with status\n"
            "type: backlog_item\n"
            "kind: feature\n"
            "priority: low\n"
            "effort: S\n"
            "status: done\n"
            "---\n\n"
            "Body.\n",
            encoding="utf-8",
        )
        svc, db, repo = _service_for(tmp_path, kb)
        try:
            # Load BOTH before writing either, so any leak through the shared
            # cached probe has the chance to happen between the two loads.
            repo.load_entry_from_file(no_status)
            repo.load_entry_from_file(with_status)
            for path in (no_status, with_status):
                _before, _after, refusal = _echo(svc, repo, path)
                assert refusal is None, refusal
        finally:
            db.close()

        assert "status:" not in no_status.read_text(encoding="utf-8")
        assert "status: done" in with_status.read_text(encoding="utf-8")
