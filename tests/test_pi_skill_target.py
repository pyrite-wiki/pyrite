"""Install Pi's CLI instructions in the current project (#2613)."""

import json
import re
import sys

import pytest
import yaml

from pyrite.utils.kb_files import KBFiles
from tests.test_doc_kb_lifecycle_skill import commands, parse_command

pytestmark = pytest.mark.cli


@pytest.fixture
def project(tmp_path, monkeypatch, cli_world):
    root = tmp_path / "project"
    root.mkdir()
    monkeypatch.chdir(root)
    return cli_world(kbs=[]), root / ".pi" / "skills" / "pyrite" / "SKILL.md"


def install(world):
    return world.cli("skill", "install", "--target", "pi")


def test_pi_skill_has_runnable_cli_examples_and_exit_codes(project):
    world, path = project
    result = install(world)
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["status"] == "created"
    assert payload["path"] == str(path)
    assert payload["target"] == "pi"
    text = path.read_text(encoding="utf-8")
    _, header, body = text.split("---\n", 2)
    frontmatter = yaml.safe_load(header)
    assert frontmatter["name"] == "pyrite"
    assert frontmatter["description"]
    assert "mcp" not in text.lower() and "inputSchema" not in text
    examples = list(commands(body))
    assert {example.split()[1] for example in examples} >= {
        "orient",
        "search",
        "get",
        "create",
        "update",
        "qa",
    }
    for example in examples:
        parse_command(example)
    assert re.findall(r"^- `(\d)`", body, re.MULTILINE) == list("0123")


def test_rerun_leaves_installed_and_customized_files_alone(project):
    world, path = project
    assert install(world).exit_code == 0
    stamp = path.stat()
    again = install(world)
    assert again.exit_code == 0, again.output
    assert json.loads(again.stdout)["status"] == "unchanged"
    assert path.stat().st_mtime_ns == stamp.st_mtime_ns
    path.write_bytes(b"# My local instructions")
    result = install(world)
    assert result.exit_code == 1
    assert json.loads(result.stdout)["error_code"] == "VALIDATION_FAILED"
    assert path.read_bytes() == b"# My local instructions"


def test_file_in_place_of_skill_folder_is_preserved(project):
    world, path = project
    path.parent.parent.mkdir(parents=True)
    path.parent.write_bytes(b"custom")
    result = install(world)
    assert result.exit_code == 1, result.output
    assert json.loads(result.stdout)["error_code"] == "VALIDATION_FAILED"
    assert path.parent.read_bytes() == b"custom"


def test_concurrent_install_cannot_overwrite_local_instructions(project, monkeypatch):
    world, path = project
    read = KBFiles.read_bytes

    def read_then_create(files, target):
        data = read(files, target)
        if target == path and data is None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"Created by another writer")
        return data

    monkeypatch.setattr(KBFiles, "read_bytes", read_then_create)
    result = install(world)
    assert path.read_bytes() == b"Created by another writer"
    assert result.exit_code == 1, result.output
    assert json.loads(result.stdout)["error_code"] == "VALIDATION_FAILED"


@pytest.mark.parametrize("target", [[], ["--target", "unknown"]])
def test_target_is_required_and_checked(project, target):
    world, path = project
    result = world.cli("skill", "install", *target)
    assert result.exit_code == 2, result.output
    error = json.loads(result.stdout)
    assert error["error_code"] == "USAGE_ERROR"
    assert "--target" in error["error"]
    if target:
        assert "pi" in error["error"]
    assert not path.exists()


@pytest.mark.filesystem
@pytest.mark.skipif(sys.platform == "win32", reason="symlinks can require elevation")
@pytest.mark.parametrize("parent", [False, True])
def test_link_cannot_redirect_installation(project, parent, tmp_path):
    world, path = project
    link = path.parent if parent else path
    link.parent.mkdir(parents=True)
    outside = tmp_path / "other"
    if parent:
        outside.mkdir()
    link.symlink_to(outside, target_is_directory=parent)
    result = install(world)
    assert result.exit_code == 1, result.output
    assert json.loads(result.stdout)["error_code"] == "UNSAFE_DESTINATION"
    assert link.is_symlink()
    assert not (outside / path.name if parent else outside).exists()
