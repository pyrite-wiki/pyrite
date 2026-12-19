"""The README's install-from-a-tag line names the current release.

It pinned v0.24.3 through six later releases: nothing tied it to the version.
Release prep sets `version` in pyproject.toml, so this test makes the same
PR move the README's tag with it.
"""

import re
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def test_readme_install_tag_is_the_declared_version():
    version = tomllib.loads((REPO / "pyproject.toml").read_text())["project"]["version"]
    readme = (REPO / "README.md").read_text()
    tags = re.findall(r"git\+https://github\.com/pyrite-wiki/pyrite@v([0-9][^\s\"'#]*)", readme)
    assert tags, "README no longer shows a git+...@v<version> install line"
    assert set(tags) == {version}, f"README installs v{tags}, pyproject declares {version}"


def test_software_kb_readme_install_tag_is_the_declared_version():
    """The extension's README names the release too, and goes stale with it."""
    version = tomllib.loads((REPO / "pyproject.toml").read_text())["project"]["version"]
    readme = (REPO / "extensions" / "software-kb" / "README.md").read_text()
    tags = re.findall(
        r"pyrite-software-kb @ git\+https://github\.com/pyrite-wiki/pyrite@v([0-9][^\s\"'#]*)"
        r"#subdirectory=extensions/software-kb",
        readme,
    )
    assert tags, "the software-kb README no longer shows a git+...@v<version> install line"
    assert set(tags) == {version}, (
        f"software-kb README installs v{tags}, pyproject declares {version}"
    )


EXTENSION_DISTRIBUTIONS = {
    "software-kb": "pyrite-software-kb",
    "zettelkasten": "pyrite-zettelkasten",
    "encyclopedia": "pyrite-encyclopedia",
    "social": "pyrite-social",
    "journalism-investigation": "pyrite-journalism-investigation",
}


def _no_clone_line(directory: str, version: str) -> str:
    return (
        f'pip install "{EXTENSION_DISTRIBUTIONS[directory]} @ '
        f'git+https://github.com/pyrite-wiki/pyrite@v{version}#subdirectory=extensions/{directory}"'
    )


def test_the_docs_give_the_no_clone_extension_lines_at_the_declared_version():
    """#1457: the README shows each extension's no-clone line, and getting-started
    the software-kb one, at the declared version: the same lines `pyrite sw`
    and `pyrite init -t software` print (tests/test_cli_usage_error_plain.py)."""
    version = tomllib.loads((REPO / "pyproject.toml").read_text())["project"]["version"]
    readme = (REPO / "README.md").read_text()
    for directory in EXTENSION_DISTRIBUTIONS:
        assert _no_clone_line(directory, version) in readme, directory
    started = (REPO / "docs" / "getting-started.md").read_text()
    assert _no_clone_line("software-kb", version) in started
    core_no_clone = (
        f'pip install "pyrite[server,cli] @ git+https://github.com/pyrite-wiki/pyrite@v{version}"'
    )
    assert core_no_clone in readme and core_no_clone in started
    first_bash = re.search(r"```bash\n(.*?)```", started, re.S)
    assert first_bash and "git+https://github.com/pyrite-wiki/pyrite@v" in first_bash.group(1), (
        "getting-started.md's first install block must lead with the pinned no-clone git+ line"
    )
    tags = re.findall(r"pyrite@v([0-9][^\s\"'#]*)", started)
    assert tags and set(tags) == {version}, tags


def test_agentic_development_tutorial_install_tag_is_the_declared_version():
    version = tomllib.loads((REPO / "pyproject.toml").read_text())["project"]["version"]
    tutorial = (REPO / "docs" / "tutorials" / "agentic-development.md").read_text()
    assert _no_clone_line("software-kb", version) in tutorial
    tags = re.findall(r"pyrite@v([0-9][^\s\"'#]*)", tutorial)
    assert tags and set(tags) == {version}, tags
    clone_tags = re.findall(
        r"github\.com/pyrite-wiki/pyrite(?:\.git)?\s+--branch\s+v([0-9][^\s\"'#]*)",
        tutorial,
    )
    assert clone_tags and set(clone_tags) == {version}, clone_tags


def test_developer_skills_pin_the_declared_version_with_absolute_links():
    """#2370: copied skills live outside the Pyrite repo, so every link and tag pin
    uses an absolute GitHub URL or pip install line pinned to pyproject's version."""
    version = tomllib.loads((REPO / "pyproject.toml").read_text())["project"]["version"]
    skills_dir = REPO / "extensions" / "software-kb" / "skills"
    for skill in ("project-memory-bootstrap", "session-start", "session-wrap"):
        text = (skills_dir / skill / "SKILL.md").read_text(encoding="utf-8")
        assert "](../" not in text, f"{skill}/SKILL.md still contains a relative ../ link"
        install_tags = re.findall(
            r"git\+https://github\.com/pyrite-wiki/pyrite@v([0-9][^\s\"'#]*)", text
        )
        blob_tags = re.findall(
            r"https://github\.com/pyrite-wiki/pyrite/blob/v([0-9][^\s\"'#/]*)/", text
        )
        all_tags = install_tags + blob_tags
        assert all_tags, f"{skill}/SKILL.md has no pinned v<version> URL or install line"
        assert set(all_tags) == {version}, (
            f"{skill}/SKILL.md pins v{sorted(set(all_tags))}, pyproject declares {version}"
        )


def test_a_wiki_in_20_minutes_tutorial_install_tag_is_the_declared_version():
    """#1666: the flagship page installs from the README's tag line, no clone."""
    version = tomllib.loads((REPO / "pyproject.toml").read_text())["project"]["version"]
    tutorial = (REPO / "docs" / "tutorials" / "a-wiki-in-20-minutes.md").read_text()
    line = f'pip install "pyrite[cli] @ git+https://github.com/pyrite-wiki/pyrite@v{version}"'
    assert line in tutorial
    tags = re.findall(r"pyrite@v([0-9][^\s\"'#]*)", tutorial)
    assert tags and set(tags) == {version}, tags
