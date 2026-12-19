---
id: adr-0052
title: A network call borrows nothing of the server account; reach is decided where a resource is opened
type: adr
importance: 5
adr_number: 52
status: proposed
date: "2026-11-10"
---

# ADR-0052: A network call borrows nothing of the server account; reach is decided where a resource is opened

## Context

The server answers network calls in the operator's process. ADR-0043 decides
who may act on which entry; it does not decide what of the server account a
network call may draw on. Pyrite was built for one operator working locally
(design.md, "What Pyrite is"), where everything the process can reach really
is the caller's, and ADR-0043 §2 says so: "the operating system account and
the filesystem are the boundary for the local process." The HTTP server put a
second kind of caller into the same process.

Each resource channel kept the local default and started from everything the
server account can reach, then subtracted at the call site:

- `Path.read_text` reads any file;
- `git_hardening.git_env` copies the whole environment and removes a list;
- `str(exc)` is shown unless something masks it;
- a `PyriteError` class counts as "safe to show" whatever text its instance
  carries, so a raise that interpolates a caught exception launders outside
  text into a Pyrite message.

A guard a call site opts into can only be found, or missed, by grep. 0.26.2
found four channels, each over several review rounds, and each round found
the property one layer further out than the last.

## Decision

1. **One fact.** `acting.is_local_process()` is the reach. The surface's root
   binds it (CLI, stdio MCP). It is False by default and never derived from a
   role (cf. ADR-0043 P14).
2. **The property.** A network call reaches the entries of the KBs it holds a
   grant on, and nothing else the server account holds:
   - **N1 Files.** Bytes, and any fact derived from bytes (an id, existence, a
     hint, a key name, a hash), come only from files that `KBFiles` reads
     inside a KB root.
   - **N2 Environment.** A program started for a network call gets an
     environment built from an allow-list, not the server's environment minus
     a list. No credential store of the account can be reached: global or
     system git config, helpers, askpass, netrc, the ssh agent and identities,
     provider variables. The exception is a credential the operator
     configured explicitly for network git (a token or key named in Pyrite's
     config, scoped to a host or KB). That is a grant, not a borrowing: it is
     the only credential a network git command receives, and it never comes
     from the account's ambient stores (helpers, agent, netrc, global
     config). Per-user credentials are a later step for multi-user.
   - **N3 Text.** A response carries only text Pyrite wrote for a caller. Text
     from outside Pyrite (an OS error, a library, a provider, git's stderr,
     file content) belongs to the operator. It is logged, never shown to a
     network call, and never placed inside a Pyrite message.
   - **N4 Answers.** No answer to a network call (content, code, not-found
     versus refused, a count) differs by what a resource outside N1-N3 holds.
3. **Enforced at the source, deny by default, one point each.**
   - N1: `KBFiles`. Nothing that answers a caller has a raw read mode, and the
     `inside=` parameters go.
   - N2: `git_hardening.git_env` (and one `subprocess_env` for any other
     program) builds the environment from the reach itself; no caller passes
     isolation in.
   - N3: text is decided where a message is built (`public_text` for a whole
     message, `outside_text` for a cause named inside a Pyrite message), with
     the fault builders (`server/errors.error_response`, MCP
     `_protocol_refusal`, CLI `cli_error_from`) as the backstop for an
     exception that escapes. An endpoint never builds a body from an
     exception. The next step marks outside text where it is produced rather
     than where it is caught: a subprocess result whose stdout and stderr can
     only be logged, with a ratchet on every read of them, built with N2's
     `subprocess_env`.
   - N4: the locators read only through N1.
4. **Each point has a test that fails on a bypass**, an AST ratchet modelled
   on `tests/test_entry_file_writers_are_one_function.py`, with a planted
   violation for every shape:
   - N1: `tests/test_kb_reads_are_one_function.py`.
   - N2: the isolation case added to
     `tests/test_kb_repo_git_commands_are_hardened.py`.
   - N3: `tests/test_response_text_is_pyrites.py`.

   Then one behavioural canary test, `tests/test_network_calls_borrow_nothing.py`,
   parametrised from `app.routes` (`/api`) and the MCP tool table. It runs in a
   world with a canary in every channel and fails if any response carries a
   canary, or if two guesses get different answers.
5. **The local operator keeps their own reach.** The CLI shows fault text,
   uses the operator's credentials and reads what it is pointed at.

## Consequences

- N3 lands first (0.26.2): its ratchet enumerates the sites, so the work is
  driven by a test's list rather than a grep. Its behavioural partner for
  REST is `tests/test_rest_bodies_carry_no_fault_text.py`; the full canary
  test of decision 4 is still owed.
- N1 and N2 are refactors of `KBFiles` and the id locators, and of `git_env`;
  they follow in 0.26.3. Until N1 lands a few raw reads remain that are safe
  only because of who calls them. N2 landed in 0.26.3 (theme T1a): the git
  environment of a network caller is built from an allow-list, every clone,
  pull and push is built by `GitService._network_plan`, and the operator's
  `git_credentials` entry is the only credential besides the caller's own
  token. Fix round 1 scoped that entry: it serves remotes already configured
  in a registered KB's repository, and a URL a caller names only through its
  `url_prefixes` (D-U1); it is chosen by host, KB and transport; the local
  CLI ignores it (D-U6); `git_proxy` is the one proxy network git and the
  GitHub API use for a network caller (D-U2); and the stored CLI GitHub token
  identifies only the local process.
- A fault a network caller sees is less specific: the detail is in the server
  log, which the operator reads. Decided in 0.26.3 (maintainer, D4 and the
  caller-input decision): text that is the caller's own is shown to that caller.
  Provenance is marked where the text is made (`exceptions.caller_owned`,
  `kb_owned`, a parser's `origin=`): bytes of the caller's own request, and
  bytes of a KB the acting caller holds a read grant on. The grant
  (`acting.read_grant`) is bound by REST's `bind_acting_account` and MCP's
  dispatcher to the caller's own KBs, and is absent (deny) everywhere else;
  `tests/test_read_grant_is_the_callers.py` lists every binding and holds each
  to the caller's KBs. A signed-in caller's grant includes access through a
  KB's `default_role`; an anonymous caller is granted no KB, so it never sees
  text quoted from a KB file (maintainer decision on D4, 2026-11-16; revisit
  with the 0.27 authorization model). With authentication disabled every
  network caller is the operator, so this narrowing does not apply there. Every mark is listed in the N3 ratchet
  (`MARKS`) with its class and the test that fails without it; a held
  exception (`HeldFault`) honours no caller-request mark. D4 holds because N1
  reads KB bytes only through `KBFiles`.
- What 0.26.2's N3 does not yet hold:
  - Git output that a function returns rather than raises (push, pull, merge)
    reaches a network caller with paths and credentials removed by a deny
    list, not by this rule.
  - Closed in 0.26.3, as far as `tests/test_response_text_is_pyrites.py`
    holds it: the ratchet follows an exception object into the helper it is
    handed to, by name, to a fixpoint across modules, and text derived from
    one into a helper in the same module; it counts text returned, yielded,
    raised, stored in a dict (`d[k] =`, `setdefault`, `update`), appended to
    a list, set on an attribute or a global, read with `getattr`, taken from
    `traceback.format_*`, `sys.exc_info()` or a future's `exception()`, or
    bound in a handler and used after it. An exception kept for a later
    message is a `HeldFault`, its text decided when it is shown. Held by
    review, not by the test (the test's stated limits): text handed to a
    helper in another module; a `lambda` or `functools.partial` called later;
    an exception returned for its caller to stringify; a logging handler's
    capture; names bound by `for`, `with` or a comprehension; a value written
    to the database (the one found, `embed_queue.error`, is read back by
    nothing, and a test holds that); and an origin set through `importlib`,
    `globals()`, `eval`, or a wrapper that forwards `**kwargs`.
  - Closed in 0.26.3: `strerror` is no longer a safe attribute (D5); an OS
    error is named by `os_reason`, the C library's text for its errno.
- What N2 does not yet hold is stated here when the security release that closes it ships.

## Limits

These stay as `kb_files.py` states them (off POSIX, root swap). The
repository's own local config is still read. This ADR does not claim Pyrite
is a service for users who do not trust each other (design.md, "What Pyrite
is not").
The repository's own `.git/config` is still read by a network git command
(filters, merge drivers), though no credential helper or askpass program from
any config runs.

**D-N4 (decided (a), 2026-11-21).** A commit Pyrite makes holds only the KB's
own content (`GitService.commit`), but its parent is the repository's `HEAD`,
which a commit changing only files outside the KB moves. So a new commit's id,
publish's `commit_hash` and a repository's `head_commit` depend on history
outside the KB. That is git's model of a repository, not a read of outside
bytes, and it is kept: the walk lists these answers in `KNOWN_LIMITS`
(tests/test_network_calls_borrow_nothing.py), each naming this item, and a row
that stops differing fails.

**A commit's check and git's read are two steps.** The commit judges each KB
path by the `KBFiles` rule (a regular file with one name, or an in-KB link
with a relative target that resolves inside), then git stages and commits the
accepted names, reading the work tree again. A file swapped for a link or a
hard link between the two is committed as git then finds it. The swap needs
write access to the KB's folder on the server, not a network call; a check of
the new commit's modes against what was accepted logs it (`_commit_tripwire`).
