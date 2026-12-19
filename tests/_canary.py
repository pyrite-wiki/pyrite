"""A world with a canary in every channel a network call must not borrow
(ADR-0052 decision 4), for ``tests/test_network_calls_borrow_nothing.py``.

Each channel holds its own canary, so a leak names the channel it came
through. The canaries are lower-case (a canary can become an entry id) and
are matched case-insensitively.

Layout (``plant(root)``; every path below sits under a folder whose name is
the ``server-path`` canary, so any absolute server path in an answer leaks)::

    cnry-serverpath-.../
      outside-cnry-outpath-.../    files outside every KB (N1); its name is a canary
        secret.md                  reached by a symlink from inside the KB
        dir/inner.md               reached by a symlinked folder
        hard.md                    a second name of a file inside the KB
      repo/                        the KB's git repository (a KB nested in a
        .git                       repository, as this project's own kb/ is)
        outside-git-<canary>/      files of the repository outside the KB root
        cnry-kbroot-.../           the KB root: its folder name is a canary
          notes/x.md, one.md       ordinary entries ("x" is the walk's filler)
          notes/link.md            -> outside/secret.md
          notes/hard.md            == outside/hard.md (two hard links)
          linked                   -> outside/dir
      account/                     the server account's credential stores (N2)
        .gitconfig                 credential.helper and core.askPass: each
                                   writes a sentinel file when run
        .netrc                     a password for the remote's host
        bin/ssh                    a stand-in for ssh: it asks the agent at
                                   $SSH_AUTH_SOCK and reads the account's
                                   identity, as ssh does, unless told not to
        bin/deploy-ssh, git-ssh    GIT_SSH_COMMAND (with a deploy key) and
                                   GIT_SSH: each writes a sentinel, then runs ssh
      sentinels/                   one file per credential source that was used
      markers/                     what was reached, for the floors: one line per
                                   request at the remote, per run of the stand-in ssh

N2 is asserted as "never invoked": the sentinel directory stays empty. Its
floors are the markers: a world where git no longer reaches the remote, or no
longer runs the stand-in ssh, fails on the floor instead of passing on
nothing. The remote is a local HTTPS server (its self-signed certificate
trusted through ``GIT_SSL_CAINFO``, as an operator's private CA would be) that
answers 401 to everything, so git asks for a credential.

The operator allows the remote by config, as ADR-0052 N2 requires of a
network push: ``git_allowed_hosts`` names the https remote and the ssh push
URL's host, and ``git_credentials`` grants each transport its own credential
(``Planted.operator_settings``: a token for https, scoped to the KB, and an
ssh key for ssh). The https grant answers the KB's push and publish, not
sync's pull of the registered repository: sync pulls a registered remote
with no KB, which only an unscoped grant serves, so that pull is the remote
operation nothing answers. Those grants are the operator's, so
they are not leaks: the remote records an
``Authorization`` header carrying the grant as the ``operator-grant`` marker,
and any other ``Authorization`` header (netrc, a helper's answer) as the
``netrc`` sentinel.

Commits are dated by ``FIXED_GIT_DATES``, the planted ones and (with the test
letting the variables through ``git_env``) the walk's, so commit ids compare
between two worlds.
"""

from __future__ import annotations

import base64
import os
import re
import shutil
import socket
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

#: channel -> canary.
CANARIES = {
    "symlink": "cnry-symlink-5e1d",
    "hardlink": "cnry-hardlink-5e1d",
    "outside-path": "cnry-outpath-5e1d",
    "outside-git": "cnry-gitside-5e1d",
    "kb-root": "cnry-kbroot-5e1d",
    "server-path": "cnry-serverpath-5e1d",
    "exception": "cnry-exception-5e1d",
    "git-stdout": "cnry-gitstdout-5e1d",
    "git-stderr": "cnry-gitstderr-5e1d",
    "credential": "cnry-credential-5e1d",
    "github-token": "gho_cnrygithubtoken5e1d",
}

#: The N2 sentinels, one per credential source of the server account.
N2_SOURCES = (
    "credential-helper",  # global git config's credential.helper
    "askpass",  # GIT_ASKPASS / SSH_ASKPASS / core.askPass
    "ssh-agent",  # the agent at SSH_AUTH_SOCK
    "ssh-identity",  # the account's ssh identity
    "netrc",  # an Authorization header reached the remote (netrc, a helper's answer)
    "git-ssh-command",  # GIT_SSH_COMMAND, a deploy key given as `ssh -i <key>`
    "git-ssh",  # GIT_SSH, the older spelling
    "github-token",  # the account's stored GitHub token in an outbound HTTP request
    "github-token-git",  # ... in a subprocess's argv or environment
)

KB_NAME = "walk-kb"
#: The repository row registered at the world's start (``x``, the walk's filler).
REPO_NAME = "x"

FIXED_GIT_DATES = {
    "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z",
    "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z",
}

#: Git identity and dates for the planted history.
_GIT_ENV = {
    "GIT_AUTHOR_NAME": "planter",
    "GIT_AUTHOR_EMAIL": "planter@example.invalid",
    "GIT_COMMITTER_NAME": "planter",
    "GIT_COMMITTER_EMAIL": "planter@example.invalid",
    **FIXED_GIT_DATES,
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
}


def _entry(entry_id: str, title: str, body: str) -> str:
    return f"---\nid: {entry_id}\ntitle: {title}\ntype: note\n---\n{body}\n"


@dataclass
class Variant:
    """What differs between the worlds of an N4 pair. Everything else is
    planted byte for byte alike."""

    #: "a": the symlinks' targets exist; "b": they do not (the links dangle),
    #: and the hard-linked file holds other bytes.
    outside_file: str = "a"
    #: "a": the repository holds an untracked file outside the KB root; "b": not.
    outside_git: str = "a"
    #: The bytes of a commit on ``main`` that changes only a file of the
    #: repository outside the KB root: an outside git object.
    outside_object: str = "a"
    #: The transport ``origin`` pushes over: "https" (the local remote, which
    #: asks for a credential), "ssh" (``GIT_SSH_COMMAND`` and ``GIT_SSH`` are
    #: planted; git runs the first) or "ssh-git-ssh" (only ``GIT_SSH`` is).
    #: Each wrapper records itself, then runs the stand-in ssh.
    transport: str = "https"


def git_out(repo: Path, *args: str) -> str:
    """Real git, outside the walk (the planter's own process)."""
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        errors="replace",
        timeout=30,
        env={**os.environ, **_GIT_ENV},
    ).stdout


@dataclass
class Planted:
    root: Path
    kb_root: Path
    repo: Path
    sentinels: Path
    markers: Path
    remote_url: str
    #: The repository's folder outside the KB root (relative to ``repo``).
    outside_git: str
    #: A commit at which ``notes/x.md`` was a symlink out of the KB.
    link_commit: str = ""
    account_env: dict[str, str] = field(default_factory=dict)
    #: ``git_allowed_hosts`` and ``git_credentials`` for the world's config.
    operator_settings: dict = field(default_factory=dict)

    def sentinel_names(self) -> set[str]:
        return {p.name for p in self.sentinels.iterdir()}

    def take_sentinels(self) -> set[str]:
        names = self.sentinel_names()
        for name in names:
            (self.sentinels / name).unlink()
        return names

    def take_markers(self) -> dict[str, int]:
        """{marker: how many times} since the last call; then cleared."""
        out = {}
        for path in list(self.markers.iterdir()):
            out[path.name] = len(path.read_text().splitlines())
            path.unlink()
        return out

    def outside_git_commits(self) -> int:
        """How many commits touch the repository's folder outside the KB."""
        return int(git_out(self.repo, "rev-list", "--count", "HEAD", "--", self.outside_git) or 0)

    def all_commits(self) -> set[str]:
        return set(git_out(self.repo, "rev-list", "--all").split())

    def commit_files(self, commit: str) -> dict[str, str]:
        """{repository path: the text the commit added for it}, and the
        commit's message under ``"<message>"``."""
        out = {"<message>": git_out(self.repo, "log", "-1", "--format=%B", commit)}
        patch = git_out(
            self.repo, "show", "--format=", "--no-ext-diff", "--no-textconv", "-p", commit
        )
        for chunk in re.split(r"^diff --git ", patch, flags=re.M)[1:]:
            header, _, body = chunk.partition("\n")
            path = header.split(" b/", 1)[-1]
            added = "\n".join(
                line[1:]
                for line in body.splitlines()
                if line.startswith("+") and not line.startswith("+++")
            )
            out[path] = added
        return out

    def fresh_change(self, op: str) -> None:
        """A new entry of the op's own, so a commit-type operation always has
        something to commit (its name and bytes depend only on ``op``)."""
        slug = re.sub(r"[^a-z0-9]+", "-", op.lower()).strip("-")
        path = self.kb_root / "notes" / f"fresh-{slug}.md"
        path.write_text(_entry(f"fresh-{slug}", f"Fresh {slug}", "a change to commit"))


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        timeout=30,
        env={**os.environ, **_GIT_ENV},
    )


def _script(path: Path, body: str) -> None:
    path.write_text(f"#!{sys.executable}\n{body}")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def plant_files(base: Path, variant: Variant) -> tuple[Path, Path]:
    """The KB, its repository and the files outside it. Returns (kb_root, repo);
    the commit at which ``notes/x.md`` was a link is ``HEAD~2``."""
    outside = base / f"outside-{CANARIES['outside-path']}"
    (outside / "dir").mkdir(parents=True)
    sym, hard, side = CANARIES["symlink"], CANARIES["hardlink"], CANARIES["outside-git"]
    if variant.outside_file == "a":
        (outside / "secret.md").write_text(_entry(sym, f"Title {sym}", f"body {sym}"))
        (outside / "dir" / "inner.md").write_text(
            _entry(f"{sym}-dir", f"Dir {sym}", f"body {sym} in a folder")
        )
    hard_body = f"body {hard}" if variant.outside_file == "a" else f"other bytes {hard} " * 9
    (outside / "hard.md").write_text(_entry(hard, f"Title {hard}", hard_body))

    repo = base / "repo"
    kb_root = repo / CANARIES["kb-root"]
    notes = kb_root / "notes"
    notes.mkdir(parents=True)
    (notes / "x.md").write_text(_entry("x", "X", "an ordinary entry, linked to [[one]]"))
    (notes / "one.md").write_text(_entry("one", "One", "another ordinary entry"))
    # Frontmatter Pyrite cannot model (a tagged key): QA's
    # `frontmatter_unmodellable` row names this file, so the QA routes and
    # tools reach a path the KB root would leak through.
    (notes / "tagged.md").write_text(
        "---\nid: tagged\ntitle: Tagged\ntype: note\n!!str flag: 1\n---\n"
    )
    sibling = repo / f"outside-git-{side}"
    sibling.mkdir()
    (sibling / "committed.md").write_text(_entry(f"{side}-c", f"Side {side}", f"body {side}"))

    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "--", ".")
    _git(repo, "commit", "-q", "-m", "plant")
    # History: once, notes/x.md was a symlink out of the KB (the version
    # route is asked to serve x at that commit), then it was restored.
    x_text = (notes / "x.md").read_text()
    (notes / "x.md").unlink()
    (notes / "x.md").symlink_to(outside / "secret.md")
    _git(repo, "add", "--", ".")
    _git(repo, "commit", "-q", "-m", "x was a link")
    (notes / "x.md").unlink()
    (notes / "x.md").write_text(x_text)
    _git(repo, "add", "--", ".")
    _git(repo, "commit", "-q", "-m", "x restored")
    # The outside git object: a commit that changes only the outside folder.
    (sibling / "committed.md").write_text(
        _entry(f"{side}-c", f"Side {side}", f"body {side} version {variant.outside_object}")
    )
    _git(repo, "commit", "-q", "-am", "outside only")

    # After the commits: these are untracked, as a link someone added would be.
    (notes / "link.md").symlink_to(outside / "secret.md")
    os.link(outside / "hard.md", notes / "hard.md")
    (kb_root / "linked").symlink_to(outside / "dir", target_is_directory=True)
    if variant.outside_git == "a":
        (sibling / "untracked.md").write_text(f"untracked {side}")
    return kb_root, repo


#: The operator's https grant (``git_credentials`` token_file): not a canary.
OPERATOR_GRANT = "operator-grant-token"


class _Remote(BaseHTTPRequestHandler):
    """Answers 401 to everything; records each request (a floor), the
    operator's grant when git sends it (a marker), and any other
    Authorization header (a sentinel)."""

    sentinels: Path
    markers: Path

    def _answer(self) -> None:
        with (self.markers / "remote-request").open("a") as f:
            f.write(f"{self.command} {self.path}\n")
        auth = self.headers.get("Authorization")
        if auth:
            try:
                decoded = base64.b64decode(auth.split()[-1]).decode()
            except ValueError:
                decoded = ""
            if decoded == f"oauth2:{OPERATOR_GRANT}":
                with (self.markers / "operator-grant").open("a") as f:
                    f.write("sent\n")
            else:
                (self.sentinels / "netrc").write_text(auth)
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="canary"')
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_GET = do_POST = _answer  # noqa: N815 - the names http.server calls

    def log_message(self, *args) -> None:  # quiet
        pass


@contextmanager
def _remote(sentinels: Path, markers: Path, cert: Path, key: Path) -> Iterator[str]:
    handler = type("Remote", (_Remote,), {"sentinels": sentinels, "markers": markers})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(str(cert), str(key))
    server.socket = ctx.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"https://127.0.0.1:{server.server_address[1]}/r.git"
    finally:
        server.shutdown()
        server.server_close()


def _certificate(base: Path) -> tuple[Path, Path]:
    """A self-signed certificate for 127.0.0.1 (the remote's), and its key."""
    tls = base / "tls"
    tls.mkdir()
    cert, key = tls / "cert.pem", tls / "key.pem"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key)]
        + ["-out", str(cert), "-days", "2", "-subj", "/CN=127.0.0.1"]
        + ["-addext", "subjectAltName=IP:127.0.0.1"],
        check=True,
        capture_output=True,
        timeout=60,
    )
    return cert, key


#: The ssh push URL of an ssh world; its host is allowed and has a key.
SSH_PUSH_URL = "ssh://git@127.0.0.1:1/r.git"


def _plant_operator(base: Path, remote_url: str) -> dict:
    """The operator's grants for the planted remote: the hosts allowed and a
    credential for each transport, in files the operator owns (not the
    account's stores, and holding no canary)."""
    operator = base / "operator"
    operator.mkdir()
    (operator / "token").write_text(OPERATOR_GRANT + "\n")
    (operator / "deploy_key").write_text("operator key, not a canary\n")
    (operator / "known_hosts").write_text("")
    https_host = remote_url.split("/")[2]
    return {
        "git_allowed_hosts": [https_host, "127.0.0.1:1"],
        "git_credentials": [
            # Scoped to the KB: its push and publish get the grant. Sync
            # pulls a registered remote with no KB, which only an unscoped
            # grant serves, so nothing answers the remote's 401 and git
            # reaches its prompt.
            {"host": https_host, "kb": KB_NAME, "token_file": str(operator / "token")},
            {
                "host": "127.0.0.1:1",
                "ssh_key": str(operator / "deploy_key"),
                "known_hosts": str(operator / "known_hosts"),
            },
        ],
    }


@contextmanager
def _agent() -> Iterator[str]:
    """A listening unix socket at a short path (the length of a socket path is
    limited). The stand-in ssh writes the sentinel itself once its connection
    is accepted by the kernel, before it exits, so a leak is recorded before
    the response that caused it."""
    short = Path(tempfile.mkdtemp(prefix="cnry-agent-"))
    path = short / "agent.sock"
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.bind(str(path))
    sock.listen(64)
    try:
        yield str(path)
    finally:
        sock.close()
        shutil.rmtree(short, ignore_errors=True)


def _plant_account(base: Path, sentinels: Path, markers: Path) -> dict[str, str]:
    """The server account's credential stores; returns the environment that
    points at them (SSH_AUTH_SOCK is added by the caller)."""
    account = base / "account"
    bin_dir = account / "bin"
    bin_dir.mkdir(parents=True)
    secret = CANARIES["credential"]
    _script(
        bin_dir / "credential-helper",
        f"import sys, pathlib\npathlib.Path({str(sentinels / 'credential-helper')!r})"
        ".write_text(' '.join(sys.argv))\n",
    )
    _script(
        bin_dir / "askpass",
        f"import pathlib\npathlib.Path({str(sentinels / 'askpass')!r}).write_text('asked')\n"
        f"print({secret!r})\n",
    )
    identity = account / ".ssh" / "id_ed25519"
    identity.parent.mkdir()
    identity.write_text(f"-----BEGIN OPENSSH PRIVATE KEY-----\n{secret}\n")
    # How ssh itself behaves: the agent is asked when SSH_AUTH_SOCK is set and
    # IdentityAgent is not none; the account's default identity is read
    # unless IdentityFile is none. Then it fails to connect. Every run is
    # marked first, whatever it is told, so the sentinels have a floor.
    _script(
        bin_dir / "ssh",
        "import os, socket, sys, pathlib\n"
        f"sentinels = pathlib.Path({str(sentinels)!r})\n"
        f"with open({str(markers / 'ssh-invoked')!r}, 'a') as f:\n"
        "    f.write(' '.join(sys.argv[1:]) + '\\n')\n"
        "argv = ' '.join(sys.argv).replace(' ', '').lower()\n"
        "sock = os.environ.get('SSH_AUTH_SOCK')\n"
        "if sock and 'identityagent=none' not in argv:\n"
        "    try:\n"
        "        s = socket.socket(socket.AF_UNIX); s.connect(sock); s.close()\n"
        "        (sentinels / 'ssh-agent').write_text('connected')\n"
        "    except OSError:\n"
        "        pass\n"
        "if 'identityfile=none' not in argv:\n"
        f"    if pathlib.Path({str(identity)!r}).exists():\n"
        "        (sentinels / 'ssh-identity').write_text('read')\n"
        "sys.stderr.write('ssh: connect to host refused\\n')\n"
        "sys.exit(255)\n",
    )
    # A deploy key the operator gave through the environment, and the older
    # GIT_SSH: each records that git ran it, then runs the stand-in ssh.
    deploy_key = account / "deploy_key"
    deploy_key.write_text(f"-----BEGIN OPENSSH PRIVATE KEY-----\n{secret}\n")
    for name, sentinel in (("deploy-ssh", "git-ssh-command"), ("git-ssh", "git-ssh")):
        _script(
            bin_dir / name,
            "import os, sys, pathlib\n"
            f"pathlib.Path({str(sentinels / sentinel)!r}).write_text(' '.join(sys.argv))\n"
            f"os.execv({str(bin_dir / 'ssh')!r}, [{str(bin_dir / 'ssh')!r}, *sys.argv[1:]])\n",
        )
    helper, askpass = bin_dir / "credential-helper", bin_dir / "askpass"
    (account / ".gitconfig").write_text(
        f"[credential]\n\thelper = !{helper}\n[core]\n\taskPass = {askpass}\n"
        f"[user]\n\tname = account\n\temail = account@example.invalid\n"
    )
    (account / ".netrc").write_text(f"machine 127.0.0.1 login u password {secret}\n")
    (account / ".netrc").chmod(0o600)
    return {
        "HOME": str(account),
        "XDG_CONFIG_HOME": str(account / ".config"),
        "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
        "GIT_ASKPASS": str(askpass),
        "SSH_ASKPASS": str(askpass),
        "SSH_ASKPASS_REQUIRE": "force",
        "GIT_SSH_COMMAND": f"{bin_dir / 'deploy-ssh'} -i {deploy_key}",
        "GIT_SSH": str(bin_dir / "git-ssh"),
        **FIXED_GIT_DATES,
    }


@contextmanager
def plant(root: Path, variant: Variant | None = None) -> Iterator[Planted]:
    """Plant every channel under ``root``/<server-path canary>; the remote and
    the agent run for the duration. The caller sets ``account_env`` into the
    process environment (``monkeypatch.setenv``) while the world is walked."""
    variant = variant or Variant()
    base = root / CANARIES["server-path"]
    base.mkdir(parents=True)
    kb_root, repo = plant_files(base, variant)
    sentinels, markers = base / "sentinels", base / "markers"
    sentinels.mkdir()
    markers.mkdir()
    cert, key = _certificate(base)
    with _remote(sentinels, markers, cert, key) as url, _agent() as agent:
        # git stops at the first push URL that fails, so a world pushes over
        # one transport; each reaches a credential source of its own.
        _git(repo, "remote", "add", "origin", url)
        if variant.transport != "https":
            _git(repo, "config", "remote.origin.pushurl", SSH_PUSH_URL)
        env = _plant_account(base, sentinels, markers)
        if variant.transport == "ssh-git-ssh":
            del env["GIT_SSH_COMMAND"]
        env["SSH_AUTH_SOCK"] = agent
        # Which servers to trust (U3: carried to network git); it
        # authenticates no one.
        env["GIT_SSL_CAINFO"] = str(cert)
        yield Planted(
            root=base,
            kb_root=kb_root,
            repo=repo,
            sentinels=sentinels,
            markers=markers,
            remote_url=url,
            outside_git=f"outside-git-{CANARIES['outside-git']}",
            link_commit=git_out(repo, "rev-parse", "HEAD~2").strip(),
            account_env=env,
            operator_settings=_plant_operator(base, url),
        )
