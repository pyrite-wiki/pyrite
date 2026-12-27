"""Pin the CLI's treatment of tool-owned dot-directories (ADR-0055)."""

import json
import logging
import shutil

import pytest

KB = "test-kb"
DOT_FILES = {
    ".kb/meta/some-entry.jsonl": b'{"kind":"review","outcome":"passed"}\n',
    ".kb/notes.txt": b"reserved for other tooling\r\n",
    ".obsidian/app.json": b'{ "showLineNumber": true }\n',
    ".obsidian/scratch.md": b"# Editor scratchpad, not a KB entry\n",
}


@pytest.mark.cli
@pytest.mark.parametrize("with_meta_dir", [True, False], ids=["with-dot-kb", "without-dot-kb"])
def test_cli_does_not_index_or_change_dot_directory_files(cli_world, caplog, with_meta_dir):
    world = cli_world()
    root = world.kb_path(KB)
    (root / "kb.yaml").write_text("types:\n  note: {}\n", encoding="utf-8")
    for entry_id in ("some-entry", "keep-entry"):
        (root / f"{entry_id}.md").write_text(
            f"---\nid: {entry_id}\ntitle: {entry_id}\ntype: note\n---\nOriginal body.\n",
            encoding="utf-8",
        )
    for name, contents in DOT_FILES.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(contents)
    if not with_meta_dir:
        shutil.rmtree(root / ".kb")

    expected_files = {
        name: contents
        for name, contents in DOT_FILES.items()
        if with_meta_dir or not name.startswith(".kb/")
    }

    def run(*args):
        caplog.clear()
        result = world.cli(*args)
        assert result.exit_code == 0, (args, result.output, result.exception)
        assert ".kb/" not in result.stderr and ".kb\\" not in result.stderr, result.stderr
        assert not [
            rec.message
            for rec in caplog.records
            if rec.levelno >= logging.WARNING and ".kb" in rec.message
        ]
        actual_files = {
            path.relative_to(root).as_posix(): path.read_bytes()
            for directory in (root / ".kb", root / ".obsidian")
            for path in directory.rglob("*")
            if path.is_file()
        }
        assert actual_files == expected_files, args
        if not with_meta_dir:
            assert not (root / ".kb").exists(), args
        return result.stdout

    def assert_index(*expected):
        result = json.loads(run("list-entries", "-k", KB, "--format", "json"))
        assert sorted(entry["id"] for entry in result["entries"]) == sorted(expected)
        assert result["total"] == len(expected)
        health = json.loads(run("index", "health", "-k", KB, "--format", "json"))
        assert health["status"] == "healthy", health
        assert not health["unlisted_entry_files"]
        assert not health["unreadable_files"]

    run("index", "build", "-k", KB, "--no-embed")
    assert_index("some-entry", "keep-entry")
    run("index", "sync", "-k", KB, "--no-embed")
    assert_index("some-entry", "keep-entry")
    run("update", "some-entry", "-k", KB, "--title", "Updated", "--format", "json")
    assert "title: Updated" in (root / "some-entry.md").read_text(encoding="utf-8")
    run("rename", "some-entry", "renamed-entry", "-k", KB, "--format", "json")
    assert_index("renamed-entry", "keep-entry")
    run("delete", "renamed-entry", "-k", KB, "--force", "--format", "json")
    run("kb", "schema", "add-type", KB, "--type", "visit", "--format", "json")
    assert "visit:" in (root / "kb.yaml").read_text(encoding="utf-8")
    assert_index("keep-entry")
    assert "Original body." in (root / "keep-entry.md").read_text(encoding="utf-8")
