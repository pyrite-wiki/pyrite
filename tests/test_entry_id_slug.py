"""Entry ids from any title: non-empty, filesystem-safe, bounded (#16, #17).

`generate_entry_id` deleted everything outside [a-z0-9]: a non-Latin title gave
an empty id ("Entry must have an ID", with no hint why), accents were dropped
rather than transliterated (caf-r-sum-na-ve), and a 300-character title became
an OSError. Two other places hand-rolled their own slug and let `/` and `:`
through into ADR filenames. One function, used everywhere.
"""

import re

import pytest

from pyrite.models.core_types import NoteEntry
from pyrite.storage.repository import new_entry_text
from pyrite.schema import generate_entry_id, non_slug_id_warning

SAFE = re.compile(r"^[a-z0-9][a-z0-9-]{0,79}$")


@pytest.mark.parametrize(
    "title",
    [
        "Hello World",
        "Some  Complex!! Title",
        "日本語のタイトル",
        "🚀 !!! ???",
        "Café résumé naïve",
        "Use A/B testing: now, or later?",
        "../../escape me",
        "-rf everything",
        "long title word " * 20,
        "",
    ],
)
def test_every_title_yields_a_safe_nonempty_id(title):
    entry_id = generate_entry_id(title)
    assert SAFE.match(entry_id), f"{title!r} -> {entry_id!r}"


def test_ascii_ids_are_unchanged():
    # No mass rename of existing entries.
    assert generate_entry_id("Hello World") == "hello-world"
    assert generate_entry_id("Some  Complex!! Title") == "some-complex-title"
    assert generate_entry_id("Use A/B testing: now, or later?") == "use-a-b-testing-now-or-later"


def test_non_string_yaml_scalar_titles_are_stringified_before_slugging():
    # #704: `title: 1e3` / `title: 2024` / `title: true` load as non-strings.
    assert generate_entry_id(2024) == "2024"
    assert generate_entry_id(1000.0) == "1000-0"
    assert generate_entry_id(True) == "true"
    # falsy scalars keep the empty-title id they had before #704: no id moves
    assert generate_entry_id(False) == generate_entry_id("") == "entry-da39a3ee"
    assert generate_entry_id(0) == generate_entry_id(0.0) == "entry-da39a3ee"
    assert generate_entry_id(None).startswith("entry-")
    for value in (2024, 1000.0, True, False, 0):
        assert SAFE.match(generate_entry_id(value)), repr(value)


@pytest.mark.control(
    reason="dev already skips these files via the same TypeError; pins the refusal"
)
def test_titles_that_cannot_be_indexed_get_no_id():
    # #762 review item 2: a sequence, mapping or NaN title must stay out of id
    # derivation with a named reason, so `ids pin` never writes an id into a
    # file Pyrite cannot index (list titles are #711).
    import math

    for value in (["a", "b"], (1, 2), {"a": 1}, math.nan):
        with pytest.raises(TypeError):
            generate_entry_id(value)


def test_accents_transliterate_instead_of_vanishing():
    assert generate_entry_id("Café résumé naïve") == "cafe-resume-naive"


def test_non_latin_titles_get_a_stable_fallback():
    a = generate_entry_id("日本語のタイトル")
    b = generate_entry_id("日本語のタイトル")
    c = generate_entry_id("別のタイトル")
    assert a == b and a != c, "fallback must be deterministic per title"
    assert a.startswith("entry-") and len(a) == len("entry-") + 8


def test_long_titles_are_capped_at_a_word_boundary():
    entry_id = generate_entry_id("long title word " * 20)
    assert len(entry_id) <= 80 and not entry_id.endswith("-")
    assert entry_id.startswith("long-title-word-")


@pytest.mark.control(
    reason="the deleted Entry.save/to_markdown is replaced by the create's text (new_entry_text), which the base already has; the property is unchanged (#955 P4)"
)
def test_markdown_ends_with_exactly_one_newline():
    # `pyrite create` wrote a trailing blank line, so every new entry failed the
    # end-of-file hook once (#17, second half).
    for body in ("body", "body\n", "body\n\n\n", ""):
        text = new_entry_text(NoteEntry(id="n", title="N", body=body))
        assert text.endswith("\n") and not text.endswith("\n\n"), repr(text[-6:])


@pytest.mark.parametrize(
    ("entry_id", "slug"),
    [
        ("Note On Skimming", "note-on-skimming"),
        ("note_on_skimming", "note-on-skimming"),
        ("Café", "cafe"),
        ("Hello", "hello"),
        ("note--on", "note-on"),
        ("x" * 81, "x" * 80),
    ],
)
def test_non_slug_caller_ids_warn_with_the_slug(entry_id, slug):
    # #1271 Theme 2: a caller-supplied id that is not a slug of itself is
    # reported, not rewritten.
    assert non_slug_id_warning(entry_id) == {
        "code": "NON_SLUG_ID",
        "id": entry_id,
        "slug": slug,
    }


@pytest.mark.parametrize("entry_id", ["note-on-skimming", "hello", "a", "entry-da39a3ee"])
def test_slug_ids_do_not_warn(entry_id):
    assert non_slug_id_warning(entry_id) is None
    assert generate_entry_id(entry_id) == entry_id


def test_dated_ids_do_not_warn():
    # Dated `{date}--{slug}` ids are a legitimate format and never warn (#2634).
    assert non_slug_id_warning("2026-01-15--senate-vote") is None
    # Non-slug text after `--` is not a valid dated id and still warns.
    assert non_slug_id_warning("2026-01-15--Senate Vote") == {
        "code": "NON_SLUG_ID",
        "id": "2026-01-15--Senate Vote",
        "slug": "2026-01-15-senate-vote",
    }


def test_only_a_caller_supplied_id_is_judged():
    # Fails if `explicit` were hard-coded True (#2634).
    from pyrite.models.core_types import EventEntry
    from pyrite.services.kb_service import _with_non_slug_id_warning

    derived = EventEntry.create("2026-01-15", "Senate Vote").id
    assert derived == "2026-01-15--senate-vote"
    assert _with_non_slug_id_warning(derived, [], explicit=False) == []
    assert _with_non_slug_id_warning(derived, [], explicit=True) == []
    assert _with_non_slug_id_warning("Not A Slug", [], explicit=False) == []
    assert _with_non_slug_id_warning("Not A Slug", [], explicit=True) == [
        {"code": "NON_SLUG_ID", "id": "Not A Slug", "slug": "not-a-slug"}
    ]


def test_before_save_hook_rewritten_id_does_not_warn(cli_world, monkeypatch):
    """A before_save hook that rewrites entry.id is not judged as caller-supplied (#2634)."""
    from pyrite.services.kb_service import KBService

    world = cli_world()
    try:
        svc = KBService(world.config, world.db)
        orig_run_hooks = svc._run_hooks

        def rewrite_id_hook(hook_name, entry, context):
            entry = orig_run_hooks(hook_name, entry, context)
            if hook_name == "before_save":
                entry.id = "Hook_Rewritten_Id"
            return entry

        monkeypatch.setattr(svc, "_run_hooks", rewrite_id_hook)
        results = svc.bulk_create_entries(
            "test-kb",
            [{"id": "Caller Non Slug", "title": "Normal Title", "entry_type": "note"}],
        )
        assert results[0]["entry_id"] == "Hook_Rewritten_Id"
        assert not any(w.get("code") == "NON_SLUG_ID" for w in results[0].get("warnings", []))
    finally:
        world.close()


def test_add_non_slug_warns_and_dated_id_does_not(cli_world, tmp_path):
    """`pyrite add` warns on non-slug id and exempts `{date}--{slug}` dated ids (#2634)."""
    import json

    world = cli_world()
    try:
        non_slug_file = tmp_path / "Has Space.md"
        non_slug_file.write_text(
            "---\nid: Has Space\ntype: note\ntitle: Has Space\n---\n\nBody.\n",
            encoding="utf-8",
        )
        out = world.cli("add", str(non_slug_file), "-k", "test-kb", "--format", "json")
        assert out.exit_code == 0, out.output
        payload = json.loads(out.stdout)
        assert payload["warnings"] == [
            {"code": "NON_SLUG_ID", "id": "Has Space", "slug": "has-space"}
        ]

        dated_file = tmp_path / "2026-01-15--senate-vote.md"
        dated_file.write_text(
            "---\nid: 2026-01-15--senate-vote\ntype: event\ntitle: Senate Vote\ndate: 2026-01-15\n---\n\nBody.\n",
            encoding="utf-8",
        )
        out_dated = world.cli("add", str(dated_file), "-k", "test-kb", "--format", "json")
        assert out_dated.exit_code == 0, out_dated.output
        payload_dated = json.loads(out_dated.stdout)
        assert not any(w.get("code") == "NON_SLUG_ID" for w in payload_dated.get("warnings", []))
    finally:
        world.close()


def test_import_dated_id_never_warns(cli_world, tmp_path):
    """`pyrite import` of an export with `{date}--{slug}` id never emits NON_SLUG_ID (#2634)."""
    import json

    world = cli_world()
    try:
        export_file = tmp_path / "export.json"
        export_file.write_text(
            json.dumps(
                {
                    "entries": [
                        {
                            "id": "2026-01-15--senate-vote",
                            "type": "event",
                            "title": "Senate Vote",
                            "date": "2026-01-15",
                            "body": "Vote body.",
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
        out = world.cli("import", str(export_file), "-k", "test-kb")
        assert out.exit_code == 0, out.output
        assert "NON_SLUG_ID" not in out.output
        assert list(world.kb_path("test-kb").rglob("2026-01-15--senate-vote.md"))
    finally:
        world.close()


def test_bulk_create_and_mcp_create_non_slug_and_dated_ids(cli_world):
    """`bulk_create_entries`, MCP `kb_create`, and MCP `kb_bulk_create` warn on non-slug and exempt dated (#2634)."""
    from pyrite.services.kb_service import KBService

    world = cli_world()
    server = world.mcp()
    try:
        # Service bulk_create_entries
        svc = KBService(world.config, world.db)
        bulk_res = svc.bulk_create_entries(
            "test-kb",
            [
                {"id": "Bulk Non Slug", "title": "Bulk Non Slug", "entry_type": "note"},
                {
                    "id": "2026-01-15--bulk-event",
                    "title": "Bulk Event",
                    "entry_type": "event",
                    "date": "2026-01-15",
                },
            ],
        )
        assert bulk_res[0]["warnings"] == [
            {"code": "NON_SLUG_ID", "id": "Bulk Non Slug", "slug": "bulk-non-slug"}
        ]
        assert not any(w.get("code") == "NON_SLUG_ID" for w in bulk_res[1].get("warnings", []))

        # MCP kb_create
        mcp_create_warn = server._dispatch_tool(
            "kb_create",
            {
                "kb_name": "test-kb",
                "title": "MCP Non Slug",
                "entry_type": "note",
                "id": "MCP Non Slug",
            },
        )
        assert mcp_create_warn["warnings"] == [
            {"code": "NON_SLUG_ID", "id": "MCP Non Slug", "slug": "mcp-non-slug"}
        ]

        mcp_create_dated = server._dispatch_tool(
            "kb_create",
            {
                "kb_name": "test-kb",
                "title": "MCP Event",
                "entry_type": "event",
                "id": "2026-01-15--mcp-event",
                "fields": {"date": "2026-01-15"},
            },
        )
        assert not any(w.get("code") == "NON_SLUG_ID" for w in mcp_create_dated.get("warnings", []))

        # MCP kb_bulk_create
        mcp_bulk = server._dispatch_tool(
            "kb_bulk_create",
            {
                "kb_name": "test-kb",
                "entries": [
                    {"id": "MCP Bulk Space", "title": "MCP Bulk Space", "entry_type": "note"},
                    {
                        "id": "2026-01-15--mcp-bulk-event",
                        "title": "MCP Bulk Event",
                        "entry_type": "event",
                        "date": "2026-01-15",
                    },
                ],
            },
        )
        assert mcp_bulk["results"][0]["warnings"] == [
            {"code": "NON_SLUG_ID", "id": "MCP Bulk Space", "slug": "mcp-bulk-space"}
        ]
        assert not any(
            w.get("code") == "NON_SLUG_ID" for w in mcp_bulk["results"][1].get("warnings", [])
        )
    finally:
        server.close()


@pytest.mark.parametrize("bad_id", ["a/b", "../evil", ".hidden"])
def test_path_unsafe_ids_stay_refused(cli_world, bad_id):
    """Path-unsafe ids are still refused rather than downgraded to NON_SLUG_ID (#2634)."""
    world = cli_world()
    try:
        out = world.cli(
            "create",
            "-k",
            "test-kb",
            "-t",
            "note",
            "--title",
            "Unsafe",
            "-f",
            f"id={bad_id}",
            "--format",
            "json",
        )
        assert out.exit_code != 0
    finally:
        world.close()
