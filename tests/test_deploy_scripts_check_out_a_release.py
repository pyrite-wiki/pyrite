"""Run the deployment scripts against local Git repos, without host or service access."""

import os
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    os.name == "nt", reason="Deployment scripts use Bash and POSIX symlinks"
)

DEPLOY = Path(__file__).resolve().parents[1] / "deploy"
SITES = ("selfhost", "demo", "journalists")
# What each site deploys when neither PYRITE_REF nor an argument names a ref.
DEFAULT_REF = {"selfhost": "v1.10.0", "demo": "main", "journalists": "v1.10.0"}
_CONTROL = "#3014 moved only the demo's default ref; the other cases held before it"


def git(repo, *args):
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True, timeout=10
    ).stdout.strip()


@pytest.fixture
def releases():
    return ("v1.9.0", "pin$HOME", "v1.10.0", "v1.10.0rc1", "v1.10.0-rc2", "v2.0")


@pytest.fixture
def host(tmp_path, monkeypatch, releases):
    # Only these tools are on PATH. Never run a real installer or switch users.
    tools = tmp_path / "bin"
    tools.mkdir()
    for name in ("git", "bash", "dirname", "grep", "head"):
        (tools / name).symlink_to(shutil.which(name))
    for name in ("useradd", "curl", "timeout", "sh", "id"):
        (tools / name).symlink_to("/usr/bin/true")
    su = tools / "su"
    su.write_text(
        "#!/bin/bash\n"
        '[[ "$1 $2 $3" == "- deploy -c" ]] || exit 2\n'
        "cmd=$4; shift 4\n"
        "if [[ $1 == -- ]]; then shift; fi\n"
        "unset PYRITE_REF\n"
        'exec /bin/bash -c "$cmd" "$@"\n'
    )
    docker = tools / "docker"
    docker.write_text('#!/bin/bash\necho "$PYRITE_DOMAIN $*" >> "$HOME/docker.log"\n')
    for stub in (su, docker):
        stub.chmod(0o700)
    monkeypatch.setenv("PATH", str(tools))
    monkeypatch.setenv("HOME", str(tmp_path))
    for name in list(os.environ):
        if name.startswith("GIT_") or name == "PYRITE_REF":
            monkeypatch.delenv(name)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "file")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", f"url.{tmp_path.as_uri()}/.insteadOf")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "https://github.com/pyrite-wiki/")
    src = tmp_path / "source"
    src.mkdir()
    git(src, "init", "-b", "dev")
    shutil.copy(DEPLOY.parent / ".gitignore", src)
    git(src, "add", ".gitignore")
    for version in (*releases, "dev"):
        (src / "version").write_text(version)
        git(src, "add", "version")
        git(
            src,
            "-c",
            "user.name=test",
            "-c",
            "user.email=test@example.com",
            "commit",
            "-m",
            version,
        )
        if version == "v1.9.0":
            git(src, "branch", "main")
        if version in releases:
            git(src, "tag", version)
    git(src, "clone", "--bare", "--no-hardlinks", ".", str(tmp_path / "pyrite.git"))
    git(src, "clone", "--bare", "--no-hardlinks", ".", str(tmp_path / "pyrite-kb-demo.git"))
    return tmp_path


def run_script(host, site, action, *args):
    script = "setup-server" if (site, action) == ("demo", "setup") else action
    return subprocess.run(
        ["bash", str(DEPLOY / site / f"{script}.sh"), *args],
        cwd=host,
        text=True,
        capture_output=True,
        timeout=15,
    )


@pytest.mark.control(reason=_CONTROL)
@pytest.mark.parametrize("site", SITES)
@pytest.mark.parametrize("ref", ["", "pin$HOME"])
def test_setup_selects_and_prints_the_release(host, site, ref, monkeypatch):
    monkeypatch.setenv("PYRITE_REF", ref)
    result = run_script(host, site, "setup", "kb.example.com")
    assert result.returncode == 0, result.stderr
    target = ref or DEFAULT_REF[site]
    if site == "journalists":
        line = next(line for line in result.stdout.splitlines() if "git clone" in line)
        # Run the printed instruction, including the shell quoting of pin$HOME.
        command = line.strip().removeprefix("1. ")
        assert command.startswith("git clone --branch ")
        subprocess.run(["bash", "-c", command], cwd=host, check=True, timeout=10)
    clone = host / "pyrite"
    assert git(clone, "rev-parse", "HEAD") == git(host / "pyrite.git", "rev-parse", target)
    if site == "journalists":
        return
    assert target in result.stdout and git(clone, "rev-parse", "--short", "HEAD") in result.stdout
    assert f"deploy/{site}/docker-compose.yml up -d --build" in (host / "docker.log").read_text()
    if site == "selfhost":
        assert "kb.example.com compose" in (host / "docker.log").read_text()
    if site == "demo":
        assert (host / "pyrite-kb-demo" / "version").read_text() == "dev"


@pytest.mark.parametrize("site", ["selfhost", "demo"])
def test_setup_stops_when_the_clone_already_exists(host, site):
    git(host, "clone", "--no-hardlinks", "pyrite.git", "pyrite")
    result = run_script(host, site, "setup", "kb.example.com")
    assert result.returncode != 0
    assert not (host / "docker.log").exists()
    assert (host / "pyrite" / "version").read_text() == "dev"


@pytest.mark.control(reason=_CONTROL)
@pytest.mark.parametrize("site", SITES)
@pytest.mark.parametrize("ref", ["", "pin$HOME", "dev"])
def test_update_from_detached_release(host, site, ref, monkeypatch):
    git(host, "clone", "--no-hardlinks", "--no-tags", "pyrite.git", "pyrite")
    git(host / "pyrite", "checkout", "--detach", git(host / "source", "rev-parse", "v1.9.0"))
    git(host, "clone", "--no-hardlinks", "pyrite-kb-demo.git", "pyrite-kb-demo")
    # Release merged, tag not cut yet: main moves past v1.10.0 (v2.0 is not a release tag).
    git(host / "pyrite.git", "branch", "-f", "main", "v2.0")
    monkeypatch.setenv("PYRITE_REF", ref)
    result = run_script(host, site, "update")
    assert result.returncode == 0, result.stderr
    clone = host / "pyrite"
    target = ref or DEFAULT_REF[site]
    assert git(clone, "rev-parse", "HEAD") == git(host / "pyrite.git", "rev-parse", target)
    assert target in result.stdout and git(clone, "rev-parse", "--short", "HEAD") in result.stdout
    assert f"deploy/{site}/docker-compose.yml up -d --build" in (host / "docker.log").read_text()


def test_journalists_update_keeps_local_kbs(host):
    git(host, "clone", "--no-hardlinks", "--branch", "v1.9.0", "pyrite.git", "pyrite")
    clone = host / "pyrite"
    note = clone / "deploy/journalists/kbs/news/story.md"
    note.parent.mkdir(parents=True)
    note.write_text("local story")

    result = run_script(host, "journalists", "update")

    assert result.returncode == 0, result.stderr
    assert git(clone, "rev-parse", "HEAD") == git(clone, "rev-parse", "v1.10.0")
    assert note.read_text() == "local story"
    assert (
        "deploy/journalists/docker-compose.yml up -d --build" in (host / "docker.log").read_text()
    )


@pytest.mark.parametrize("site", SITES)
@pytest.mark.parametrize("reason", ["ahead", "untracked", "tracked"])
def test_update_refuses_before_deploying(host, site, reason):
    git(host, "clone", "--no-hardlinks", "pyrite.git", "pyrite")
    clone = host / "pyrite"
    if reason != "ahead":
        git(clone, "checkout", "--detach", "v1.9.0")
        (clone / ("version" if reason == "tracked" else "local")).write_text("keep")
    before = git(clone, "rev-parse", "HEAD")
    result = run_script(host, site, "update")
    assert result.returncode != 0
    assert git(clone, "rev-parse", "HEAD") == before
    assert not (host / "docker.log").exists()
    if reason == "ahead":
        assert "dev" in result.stderr and "ancestor" in result.stderr
        assert "back to an older release" in result.stderr
        prefix = "PYRITE_REF=dev bash "
        assert prefix in result.stderr
        argument = result.stderr.split(prefix, 1)[1].splitlines()[0]
        assert shlex.split(argument) == [str(DEPLOY / site / "update.sh")]
    else:
        assert (clone / ("version" if reason == "tracked" else "local")).read_text() == "keep"
        assert "v1.9.0" in result.stderr and "local changes" in result.stderr
        assert "PYRITE_REF=dev" not in result.stderr
    assert "git checkout" in result.stderr


def test_demo_update_follows_the_fetched_main_not_the_local_branch(host):
    # The v0.27.0 updater left demo servers on a local main branch.
    git(host, "clone", "--no-hardlinks", "--branch", "main", "pyrite.git", "pyrite")
    git(host, "clone", "--no-hardlinks", "pyrite-kb-demo.git", "pyrite-kb-demo")
    git(host / "pyrite.git", "branch", "-f", "main", "v2.0")
    result = run_script(host, "demo", "update")
    assert result.returncode == 0, result.stderr
    assert (host / "pyrite" / "version").read_text() == "v2.0"


def test_demo_set_up_from_dev_moves_to_main_with_the_printed_checkout(host):
    git(host, "clone", "--no-hardlinks", "pyrite.git", "pyrite")
    git(host, "clone", "--no-hardlinks", "pyrite-kb-demo.git", "pyrite-kb-demo")
    clone = host / "pyrite"
    refused = run_script(host, "demo", "update")
    assert refused.returncode != 0
    assert "Refusing to update dev. HEAD is not an ancestor of main." in refused.stderr
    assert (clone / "version").read_text() == "dev"
    assert not (host / "docker.log").exists()

    command = refused.stderr.split("after review, run ", 1)[1]
    subprocess.run(["bash", "-c", command], cwd=host, check=True, timeout=10)
    main = git(host / "pyrite.git", "rev-parse", "main")
    assert git(clone, "rev-parse", "HEAD") == main

    result = run_script(host, "demo", "update")
    assert result.returncode == 0, result.stderr
    assert git(clone, "rev-parse", "HEAD") == main
    assert "deploy/demo/docker-compose.yml up -d --build" in (host / "docker.log").read_text()


@pytest.mark.control(reason=_CONTROL)
@pytest.mark.parametrize("site", SITES)
@pytest.mark.parametrize("action", ["setup", "update"])
@pytest.mark.parametrize("releases", [(), ("v2.0.0rc1", "v2.0.0-rc2", "v1.2", "v1.2.3.4")])
def test_no_release_refuses_without_deploying(host, site, action):
    if action == "update":
        git(host, "clone", "--no-hardlinks", "pyrite.git", "pyrite")
    args = ["kb.example.com"] if action == "setup" else []
    result = run_script(host, site, action, *args)
    assert result.returncode != 0
    # The demo needs no tag. It stops here because these repositories have no main either.
    refusal = "unknown pyrite ref main" if site == "demo" else "no release"
    assert refusal in result.stderr.lower()
    assert not (host / "docker.log").exists()


def test_unknown_ref_leaves_the_checkout_alone(host, monkeypatch):
    git(host, "clone", "--no-hardlinks", "pyrite.git", "pyrite")
    monkeypatch.setenv("PYRITE_REF", "no-such-release")
    result = run_script(host, "selfhost", "update")
    assert result.returncode != 0
    assert "no-such-release" in result.stderr
    assert not (host / "docker.log").exists()
    assert (host / "pyrite" / "version").read_text() == "dev"


def test_update_from_an_old_branch_leaves_the_branch_alone(host):
    git(host, "clone", "--no-hardlinks", "--branch", "main", "pyrite.git", "pyrite")
    clone = host / "pyrite"
    result = run_script(host, "selfhost", "update")
    assert result.returncode == 0, result.stderr
    assert git(clone, "rev-parse", "HEAD") == git(clone, "rev-parse", "v1.10.0")
    assert git(clone, "rev-parse", "main") == git(clone, "rev-parse", "v1.9.0")


def test_demo_positional_tag_takes_precedence(host, monkeypatch):
    git(host, "clone", "--no-hardlinks", "--branch", "v1.9.0", "pyrite.git", "pyrite")
    git(host, "clone", "--no-hardlinks", "pyrite-kb-demo.git", "pyrite-kb-demo")
    monkeypatch.setenv("PYRITE_REF", "v1.10.0")
    result = run_script(host, "demo", "update", "v1.9.0")
    assert result.returncode == 0, result.stderr
    assert (host / "pyrite" / "version").read_text() == "v1.9.0"
    assert git(host / "pyrite", "rev-parse", "--short", "HEAD") in result.stdout
