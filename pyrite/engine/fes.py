"""fes2, a second engine, behind the engine contract.

fes2 is a program of its own with its own index. This module starts it, asks it,
and turns its answers into the contract's words. It is the only module that
knows fes2 exists, and it holds to one rule: **an answer is fes2's or there is
none.** Where fes2 cannot say what the contract asks, or says it with another
meaning, the operation is refused with ``ENGINE_UNSUPPORTED`` and the reason.
KB files are never read here to fill a gap. ``kb.yaml`` is, to decide what to
refuse: a protocol fes2 binds in another way, a type with rules fes2 has not.

**Scope.** fes2 has no per-KB grants, so what a caller may read is decided by
what its library holds: one library, one index and one process for each set of
KBs some caller reads. fes2 cannot name, count or walk through a KB it was
never given.

**Transport.** ``fes serve --socket``, one connection kept open. Measured on
1,034 entries (median): one process per call 15.9 ms for a get and 27.9 ms for
a query, this 0.6 ms and 11.6 ms. The process is tied to this one by a pipe: it
ends when the engine is closed and when this process dies.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import os
import re
import select
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from typing import IO, Any

from ..config import KBConfig
from ..exceptions import (
    ConflictError,
    EngineUnsupportedError,
    EntryExistsError,
    EntryNotFoundError,
    EntryUnreadableError,
    Forbidden,
    PyriteError,
    QuerySyntaxError,
    SchemaViolationError,
    StorageError,
    UndeclaredTypeError,
    ValidationError,
)
from ..protocols.bindings import TypeBindings, bindings_for_type
from ..protocols.compile import MAX_GROUPS, Compiler, Context, grouping, protocol_of
from ..protocols.graph import WALKS, traverse
from ..protocols.project import project
from ..protocols.registry import PROTOCOLS
from ..protocols.relations import Relations
from ..protocols.values import from_minor, parse_number, parse_time, unit_name
from ..protocols.where import aggregate, clauses
from ..schema import (
    CORE_TYPES,
    FieldSchema,
    KBSchema,
    expand_subdirectory_template,
    generate_entry_id,
    get_all_relationship_types,
)
from ..schema.kb_schema import plugin_validators
from ..schema.meta_fields import opted_in_at_all
from ..schema.meta_ledger import JUDGING_KINDS
from ..utils.frontmatter import Frontmatter, split_frontmatter
from ..utils.yaml import load_yaml, read_kb_yaml
from .contract import Caller, claims, config_fault

#: fes2 closes a connection it has not heard from for 60 s.
IDLE_SECONDS = 45
#: fes2's own largest page.
PAGE = 10_000
#: Archived entries that are taken off an answer; more would be past a limit of its SQL.
MAX_LEFT_OUT = 500
#: Libraries kept open at once; the one used longest ago is closed for a new one.
MAX_LIBRARIES = 6
#: A value no entry holds. A ``where`` that must match nothing, or everything, uses it.
NOTHING = "no-entry-holds-this-value"

#: What is offered, and with which limit. What is absent is not offered.
SUPPORTS: dict[str, str] = {
    "kb.list": "`type` is null: fes2 does not keep a KB's kind",
    "kb.schema": "declared types and their fields; no `slots` and no `satisfies`, and `relations` "
    "is null: fes2 reads neither `slots:` nor `relationship_types:` as Pyrite does",
    "entry.get": "`content_hash` is fes2's BLAKE3; `links` has the limits of index.links",
    "entry.scan": "",
    "entry.create": "`importance` and a declared field that was not given are not written, unless "
    "kb.yaml has a default for it; no type with a `file_pattern`, and no folder that only a plugin "
    "names; the file is put in its type's `subdirectory` by a second write, a moment later; a "
    "`dry_run` only of what is refused or has a body that starts with `# `; ids of a-z, 0-9, `-`, "
    "`_`, `.`",
    "entry.edit": "top-level keys only, a `dry_run` only of what is refused or changes nothing; a "
    "list in one line becomes a block, and a changed value is quoted fes2's way; on a task or a type "
    "with a state machine only title, summary, tags and body; CONFLICT without an `if_hash` too, "
    "when the file changes meanwhile",
    "entry.delete": "no warning about the links that are left, and a record of the delete stays in "
    "`.kb/meta/<id>.jsonl`",
    "entry.claim": "a task only from open to claimed, and not a task that has children; a "
    "`dry_run` only of what is refused or changes nothing",
    "index.query": "keyword text over title, summary, tags, aliases and body, in plain words, "
    "phrases and one of AND, OR, NOT; `where` as far as fes2 can say it; not where more than "
    f"{MAX_LEFT_OUT} entries are archived and `archived` is not set",
    "index.aggregate": "count(*) by at most one field, and amounts by unit and kind where kb.yaml "
    "lists every protocol of a type's `slots:` under `protocols:`; the limits of index.query",
    "index.links": "`origin: all` only where no type binds connective",
    "index.tags": "",
    "index.sync": "`added` and `updated` are null: fes2 says how many files it indexed, not which "
    "were new, and leaves out what its watcher had taken in already",
    "index.health": "asking brings the index up to the files first, so `stale` is always empty",
    "meta.read": "not where the KB declares `meta_fields`: fes2 rebuilds meta in another shape",
    "meta.append": "records about the entry that need no `value_hash`",
}


_NO_PREVIEW = "its dry run of a change gives the changed lines and the new hash, not the entry"


def unsupported(why: str) -> EngineUnsupportedError:
    return EngineUnsupportedError(f"fes2 cannot answer this: {why}")


def _binary() -> str:
    named = os.environ.get("PYRITE_FES")
    found = shutil.which(named or "fes")
    if found is None:
        where = f"at {named}, where PYRITE_FES says" if named else "on PATH; name it in PYRITE_FES"
        raise unsupported(f"its program `fes` is not {where}")
    return found


# -- the process --------------------------------------------------------------


class FesError(Exception):
    """A refusal in fes2's own words, on its way to one of Pyrite's."""

    def __init__(self, body: Mapping[str, Any]):
        super().__init__(str(body.get("message") or body))
        self.body = body
        self.code = str(body.get("code") or "")


#: Runs fes and waits for its own input to close, which happens when the engine
#: closes it or the process that holds it dies. fes is this shell's child and is
#: not waited for before it is killed, so the pid can be no other program's. Only
#: fes keeps descriptor 3: the reader sees its end when fes ends by itself.
_TIED = (
    '"$@" 3>&1 >log 2>&1 & pid=$!; exec >&-; read -r _; kill "$pid"; wait "$pid"; '
    '[ -z "$FES_SHORT" ] || rm -rf -- "$FES_SHORT"'
)


def _own_folder(scratch: Path, kbs: Mapping[str, Path]) -> tuple[Path, IO[bytes]]:
    """A folder for these KBs that no other process uses now, and the lock on it.
    The first one that is free is taken again, for the index it holds."""
    import fcntl

    named = hashlib.sha256(json.dumps([[n, str(p)] for n, p in kbs.items()]).encode())
    for number in itertools.count(1):
        folder = scratch / f"{named.hexdigest()[:12]}-{number}"
        folder.mkdir(parents=True, exist_ok=True)
        held = open(folder / "lock", "wb")
        try:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return folder, held
        except BlockingIOError:
            held.close()
    raise AssertionError


class Library:
    """One ``fes serve`` over one set of KBs, and the connection to it."""

    def __init__(self, scratch: Path, kbs: Mapping[str, Path]):
        self.kbs = dict(kbs)
        self.folder, self._held = folder, held = _own_folder(scratch, kbs)
        #: KBs written through another library since this one last looked.
        self.behind: set[str] = set()
        self._lock = threading.RLock()
        self._socket: socket.socket | None = None
        self._used = 0.0
        lines = ["[libraries.pyrite]"]
        lines += [f"{_toml(name)} = {_toml(str(path))}" for name, path in kbs.items()]
        (folder / "config.toml").write_text("\n".join(lines) + "\n", encoding="utf-8")
        # A socket's path is at most about 100 bytes; a scratch folder's may be longer.
        short = ""
        self._at = str(folder / "socket")
        if len(os.fsencode(self._at)) > 90:
            short = tempfile.mkdtemp(prefix="fes-")
            self._at = str(Path(short) / "s")
        command = [_binary(), "serve", "--bind", "127.0.0.1:0", "--socket", self._at]
        self._process = subprocess.Popen(
            ["sh", "-c", _TIED, "sh", *command, "--token-file", str(folder / "token")],
            cwd=folder,
            env=self._environment() | {"FES_SHORT": short},
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            pass_fds=[held.fileno()],  # so that the lock lasts as long as fes does
        )
        try:
            self._await()
        except BaseException:
            self.close()
            raise

    def _environment(self) -> dict[str, str]:
        """Everything fes2 keeps is under the folder; its default cache is denied."""
        env = {k: v for k, v in os.environ.items() if not k.startswith("FES2_")}
        return env | {
            "FES2_CACHE_DIR": str(self.folder / "cache"),
            "FES2_CONFIG": str(self.folder / "config.toml"),
            "FES2_LIBRARY": "pyrite",
            "FES2_DENY_DEFAULT_CACHE": "1",
            "XDG_CONFIG_HOME": str(self.folder / "config"),
            "XDG_STATE_HOME": str(self.folder / "state"),
        }

    def _await(self) -> None:
        """Until it answers. The first start indexes every file."""
        ends = time.monotonic() + 300
        assert self._process.stdout is not None
        while time.monotonic() < ends:
            ended, _, _ = select.select([self._process.stdout], [], [], 0.005)
            if ended:
                log = (self.folder / "log").read_text(errors="replace").strip()
                said = re.search(r'"message": (".*")', log)
                if said and "SCHEMA_MISMATCH" in log:
                    # One kb.yaml it cannot read stops it for every KB.
                    raise unsupported(f"it does not open these KBs: {json.loads(said[1])}")
                raise StorageError(f"fes2 did not start: {log[-500:]}")
            if os.path.exists(self._at):
                try:
                    self._connect()
                    return
                except OSError:
                    continue
        raise StorageError("fes2 did not start in time")

    def _connect(self) -> socket.socket:
        self._hang_up()
        made = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            made.connect(self._at)
        except OSError:
            made.close()
            raise
        self._socket, self._used = made, time.monotonic()
        return made

    def _hang_up(self) -> None:
        if self._socket is not None:
            self._socket.close()
            self._socket = None

    def ask(self, op: str, params: Any, *, writes: bool = False) -> Any:
        """fes2's answer, or :class:`FesError`. A write is sent once: whether a
        connection that broke had carried it is not known."""
        line = json.dumps(
            {
                "cwd": str(self.folder),
                "library_override": "pyrite",
                "request": {"op": op, "params": params},
            }
        ).encode()
        with self._lock:
            for attempt in (1, 2):
                try:
                    answer = self._exchange(line + b"\n")
                    break
                except OSError as exc:
                    self._hang_up()
                    if writes or attempt == 2:
                        raise StorageError(f"fes2 did not answer `{op}`") from exc
        if answer.get("ok"):
            return answer.get("result") or {}
        raise FesError(answer.get("error") or {"message": f"no answer to `{op}`"})

    def _exchange(self, line: bytes) -> dict[str, Any]:
        link = self._socket
        if link is None or time.monotonic() - self._used > IDLE_SECONDS:
            link = self._connect()
        link.sendall(line)
        parts: list[bytes] = []
        while not parts or not parts[-1].endswith(b"\n"):
            part = link.recv(1 << 20)
            if not part:
                raise ConnectionError("the connection closed")
            parts.append(part)
        self._used = time.monotonic()
        return dict(json.loads(b"".join(parts)))

    def close(self) -> None:
        with self._lock:
            self._hang_up()
            if self._process.stdin is not None and not self._process.stdin.closed:
                self._process.stdin.close()
            self._process.wait(timeout=30)
            if self._process.stdout is not None:
                self._process.stdout.close()
            self._held.close()


def _toml(text: str) -> str:
    return json.dumps(text, ensure_ascii=False)


# -- the engine ---------------------------------------------------------------


@dataclass
class _Ask:
    """A query as fes2 takes it, and what must be said about its answer."""

    where: list[dict[str, str]] = field(default_factory=list)
    exclude_tags: list[str] = field(default_factory=list)
    text: str | None = None
    #: The words of a query with no operator, which may be asked again as any of them.
    words: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    #: Entries that are no hit to Pyrite: archived, or a file with no frontmatter.
    out: set[tuple[str, str]] = field(default_factory=set)

    def add(self, target: str, op: str, value: str) -> None:
        self.where.append({"target": target, "op": op, "value": value})

    def add_in(self, target: str, values: Iterable[str]) -> None:
        self.add(target, "in", ",".join(_quoted(v) for v in values))


@dataclass
class _Amounts:
    """How the amounts of the types in view are labelled on both sides."""

    types: list[str]
    #: ``{(fes unit, fes kind): (unit, kind, scale)}``
    labels: dict[tuple[str, str], tuple[str, str, int]] = field(default_factory=dict)
    #: Units fes2 made up for a value that has none.
    invented: set[str] = field(default_factory=set)
    not_summable: set[str] = field(default_factory=set)


class FesEngine:
    name = "fes"

    def __init__(self, kbs: Mapping[str, Path], scratch: Path):
        self._kbs = {name: Path(path).resolve() for name, path in kbs.items()}
        self._configs = {name: KBConfig(name=name, path=path) for name, path in self._kbs.items()}
        self._scratch = Path(scratch).resolve() / "fes"
        self._open: OrderedDict[tuple[str, ...], Library] = OrderedDict()
        self._lock = threading.RLock()

    @classmethod
    def over(cls, kbs: Mapping[str, Path], scratch: Path) -> FesEngine:
        """An engine over KB folders; every file fes2 keeps for itself is in ``scratch``."""
        _binary()
        return cls(kbs, scratch)

    def kb_names(self) -> list[str]:
        return list(self._kbs)

    def supports(self) -> Mapping[str, str]:
        return SUPPORTS

    def fault(self, kb: str) -> PyriteError | None:
        return config_fault(self._configs[kb])

    def close(self) -> None:
        with self._lock:
            while self._open:
                self._open.popitem()[1].close()

    def execute(self, op: str, params: dict[str, Any], caller: Caller) -> dict[str, Any]:
        if op not in SUPPORTS:
            raise unsupported(f"it has no `{op}`")
        method: Callable[[dict[str, Any], Caller], dict[str, Any]]
        method = getattr(self, "_" + op.replace(".", "_"))
        with self._lock:  # one request at a time, as on one connection
            try:
                answer: dict[str, Any] = method(params, caller)
            except FesError as exc:
                raise self._translated(exc, params) from exc
        return answer

    # -- which fes, and what its refusals mean ------------------------------

    def _library(self, caller: Caller) -> Library:
        """The library of the KBs this caller reads, brought up to other libraries' writes."""
        readable = caller.readable()
        found: Library | None
        # One kb.yaml that cannot be read would stop fes2 for every KB beside it.
        names = tuple(
            n for n in self._kbs if (readable is None or n in readable) and self.fault(n) is None
        )
        found = self._open.pop(names, None)
        if found is None:
            while len(self._open) >= MAX_LIBRARIES:
                self._open.popitem(last=False)[1].close()
            found = Library(self._scratch, {n: self._kbs[n] for n in names})
        self._open[names] = found
        behind, found.behind = found.behind, set()
        for kb in sorted(behind):
            found.ask("sync", {"kb": kb})
        return found

    def _write(self, caller: Caller, op: str, params: dict[str, Any]) -> dict[str, Any]:
        library = self._library(caller)
        try:
            return dict(library.ask(op, params, writes=True))
        finally:
            for other in self._open.values():
                if other is not library and params["kb"] in other.kbs:
                    other.behind.add(params["kb"])

    def _translated(self, exc: FesError, p: Mapping[str, Any]) -> PyriteError:
        said = str(exc)
        for root in (*self._kbs.values(), self._scratch):
            said = said.replace(f"{root}/", "").replace(str(root), "")
        code, rows = exc.code, exc.body.get("violations")
        if code in ("NOT_FOUND", "KB_NOT_FOUND"):
            return EntryNotFoundError(f"Entry '{p.get('id')}' not found")
        if code in ("CONFLICT", "LEASE_HELD"):
            return ConflictError(f"'{p.get('id')}' changed: its content_hash is not the one given")
        if code == "DUPLICATE_ID" and said.startswith("entry ") and "collides" not in said:
            return EntryExistsError(said[0].upper() + said[1:])
        if code == "DUPLICATE_ID":  # Pyrite finds the new one another name
            return unsupported(f"it has one name for the file, and {said}")
        if code == "VALIDATION_FAILED" and rows:  # after Pyrite's own rules let it pass
            return unsupported(f"it refuses what Pyrite writes: {said}")
        if code == "VALIDATION_FAILED" and "unknown entry type" in said:
            known = list(self._declared(p["kb"]))
            return UndeclaredTypeError(
                f"Type '{p.get('type')}' is not declared in KB '{p['kb']}'", known
            )
        if code == "VALIDATION_FAILED" and re.search("non-list|required field|title must", said):
            return ValidationError(said)
        if code in ("IO_ERROR", "INDEX_ERROR"):
            return StorageError(f"fes2: {said}")
        return unsupported(f"it refused with {code or 'no code'}: {said}")

    def _declared(self, kb: str) -> dict[str, Any]:
        return dict(read_kb_yaml(self._kbs[kb]).get("types") or {})

    def _schema(self, kb: str) -> KBSchema:
        schema: KBSchema = self._configs[kb].kb_schema
        return schema

    # -- kb -----------------------------------------------------------------

    def _kb_list(self, p: dict[str, Any], caller: Caller) -> dict[str, Any]:
        out = []
        for name in p["kb"]:
            if self.fault(name) is not None:
                known = {"type": None, "description": "", "read_only": False, "entries": None}
                out.append({"name": name, **known})
                continue
            seen = self._library(caller).ask("orient", {"kb": name})["kbs"][0]
            ask = _Ask()
            self._leave_out(caller, [name], ask, archived=False)
            out.append(
                {
                    "name": name,
                    "type": None,
                    "description": seen.get("description") or "",
                    "read_only": False,  # each KB is mounted here, and to be written
                    "entries": self._net(caller, [name], ask, limit=1)["total"],
                }
            )
        return {"kbs": out}

    def _kb_schema(self, p: dict[str, Any], caller: Caller) -> dict[str, Any]:
        said = self._library(caller).ask("schema", {"kb": p["kb"]})["kbs"][0]
        types = {
            name: {"fields": {f: _field_type(t) for f, t in (spec.get("fields") or {}).items()}}
            for name, spec in said["types"].items()
        }
        return {"types": types, "relations": None}

    def _fes_types(self, caller: Caller, kb: str) -> dict[str, Any]:
        """``{type: (fields, protocols)}`` as fes2 reads the KB's kb.yaml."""
        said = self._library(caller).ask("schema", {"kb": kb})["kbs"][0]["types"]
        return {
            name: (spec.get("fields") or {}, set((spec.get("protocols") or {}).get("bound") or ()))
            for name, spec in said.items()
        }

    # -- entry --------------------------------------------------------------

    def _get(self, caller: Caller, kb: str, entry_id: str) -> dict[str, Any]:
        # fes2 reads `other:x` as an entry of the KB `other`, whatever `kb` says.
        gone = EntryNotFoundError(f"Entry '{entry_id}' not found")
        if ":" in entry_id:
            raise gone
        try:
            row = self._library(caller).ask("get", {"kb": kb, "id": entry_id})
        except FesError as exc:
            if exc.code == "NOT_FOUND" and any(
                PurePosixPath(path).stem == entry_id for path in self._skipped(caller, kb)
            ):
                raise EntryUnreadableError(f"The file of '{entry_id}' cannot be read") from exc
            raise
        if (row.get("kb"), row.get("id")) != (kb, entry_id) or _bare(row):
            raise gone
        return dict(row)

    def _skipped(self, caller: Caller, kb: str) -> list[str]:
        """The KB's files that fes2 could not index."""
        found = self._ask(caller, [kb], _Ask(), limit=1)
        named = [f.partition(":") for f in found.get("skipped_files", ())]
        return sorted(path for of, _, path in named if of == kb)

    def _many(self, caller: Caller, keys: Iterable[tuple[str, str]]) -> list[dict[str, Any]]:
        """Those entries, read from their files; one that is gone is left out."""
        asked = [{"kb": kb, "id": i} for kb, i in keys]
        if not asked:
            return []
        library = self._library(caller)
        try:
            return list(library.ask("get_many", asked))
        except FesError as exc:
            if exc.code != "NOT_FOUND":
                raise
        found = []
        for one in asked:
            try:
                found.append(library.ask("get", one))
            except FesError as exc:
                if exc.code != "NOT_FOUND":
                    raise
        return found

    def _entry_get(self, p: dict[str, Any], caller: Caller) -> dict[str, Any]:
        out: dict[str, Any] = {"entry": _record(self._get(caller, p["kb"], p["id"]))}
        if p["links"]:
            asked = {**p, "direction": "both", "origin": "wikilink"}
            out["links"] = self._index_links(asked, caller)
        return out

    def _entry_scan(self, p: dict[str, Any], caller: Caller) -> dict[str, Any]:
        kb, ask = p["kb"], _Ask()
        if p["after"]:
            ask.add("path", ">", p["after"])
        # fes2 has no order by path: every path after the last is listed, then sorted.
        ids: dict[str, str] = {}
        while True:
            seen = self._ask(caller, [kb], ask, limit=PAGE, offset=len(ids), sort="id:asc")
            ids |= {hit["path"]: hit["id"] for hit in seen["hits"]}
            if len(ids) >= seen["total"] or not seen["hits"]:
                break
        skipped = self._skipped(caller, kb)
        unreadable = {path for path in skipped if not p["after"] or path > p["after"]}
        paths = sorted({*ids, *unreadable})
        page = paths[: p["limit"]]
        entries = []
        faults = [
            {"path": path, "error_code": "ENTRY_UNREADABLE"} for path in page if path in unreadable
        ]
        for row in self._many(caller, [(kb, ids[path]) for path in page if path not in unreadable]):
            if _bare(row):
                faults.append({"path": row["path"], "error_code": "ENTRY_UNREADABLE"})
            else:
                entries.append(_record(row))
        faults.sort(key=lambda fault: fault["path"])
        more = len(paths) > len(page) and page
        return {"entries": entries, "unreadable": faults, "next": page[-1] if more else None}

    def _entry_create(self, p: dict[str, Any], caller: Caller) -> dict[str, Any]:
        fields = dict(p["fields"])
        title, body = fields.pop("title", None), p["body"].strip("\n")
        if not isinstance(title, str) or not title.strip():
            raise ValidationError("An entry needs a `title`")
        entry_id = p["id"] or generate_entry_id(title)  # fes2 would make another
        if kept := sorted((_MANAGED - {"links", "sources"}) & set(fields)):
            raise ValidationError(f"Cannot set {', '.join(kept)}: Pyrite maintains these fields")
        if re.match(r"\.|.*[/\\]", str(entry_id)):
            raise ValidationError(f"'{entry_id}' is no id: it would name a file elsewhere")
        if not re.fullmatch(r"[a-z0-9][a-z0-9._-]*", str(entry_id)):
            raise unsupported(f"it takes no id like '{entry_id}'")
        if not self._declared(p["kb"]):
            raise unsupported("it creates only declared types, and this KB declares none")
        if odd := sorted(_WRITTEN_OTHERWISE & set(fields)):
            raise unsupported(f"it writes `{odd[0]}` as given, and Pyrite does not")
        if self._ruled(p["kb"], p["type"]) and set(fields) - {"summary", "tags"}:
            raise unsupported(f"it does not keep the rules of `{p['type']}`")
        _judge(fields, caller)
        for name in fields:
            _one_key(name)
        kb, kind, warnings, path = p["kb"], p["type"], [], f"{entry_id}.md"
        if kind in self._declared(kb):
            declared = self._schema(kb).type_fields(kind)
            new = {
                n: _stored(spec, n, spec.default)
                for n, spec in declared.items()
                if spec.default is not None
            }
            new |= {n: _stored(declared.get(n), n, value) for n, value in fields.items()}
            new |= {"id": entry_id, "type": kind, "title": title}
            warnings = self._judged(kb, kind, {}, new)
            if self._schema(kb).types[kind].file_pattern:
                raise unsupported("it names no file by a type's `file_pattern`")
            path = str(PurePosixPath(self._folder(kb, kind, new), path))
        # fes2 writes the title as a heading above a body that has none.
        plain = not body.startswith("# ")
        asked = {
            "kb": p["kb"],
            "id": entry_id,
            "entry_type": p["type"],
            "title": title,
            "fields": fields,
            "body": body,
            "dry_run": p["dry_run"],
        }
        done = self._write(caller, "create", asked)
        if p["dry_run"]:
            if plain:
                raise unsupported(
                    "it adds a heading to this body, and taking it out again is a second write, "
                    "which a dry run cannot show"
                )
            text = _added(str(done.get("diff") or ""))
            entry = _record_of(kb, text, {**done, "path": path})
            return {"entry": entry, "changed": True, "warnings": warnings, "text": text}
        key = {"kb": kb, "id": done["id"], "expect_hash": done["content_hash"]}
        try:
            if path != done["path"]:
                self._write(caller, "move", {**key, "new_rel_path": path})
            if plain:
                exact = [{"ReplaceBody": {"content": body + "\n" if body else ""}}]
                self._write(caller, "patch", {**key, "ops": exact})
        except BaseException:
            self._write(caller, "delete", key)  # no half-made entry is left
            raise
        entry = _record(self._get(caller, kb, done["id"]))
        return {"entry": entry, "changed": True, "warnings": warnings}

    def _judged(
        self, kb: str, kind: str, before: Mapping[str, Any], after: Mapping[str, Any]
    ) -> list[dict[str, Any]]:
        """The warnings of Pyrite's own rules about an entry with these keys, or
        their refusal. fes2 reads no `validation:` and no `min` or `max`. A fault
        the entry had already, in a key that is as it was, is a warning."""
        schema = self._schema(kb)
        with plugin_validators(False):
            had = schema.validate_entry(kind, dict(before))["errors"] if before else []
            found = schema.validate_entry(kind, dict(after))
        old = {(fault.get("field"), fault.get("rule")) for fault in had}
        warnings, errors = list(found["warnings"]), []
        for fault in found["errors"]:
            name = fault.get("field")
            if (name, fault.get("rule")) in old and before.get(name) == after.get(name):
                warnings.append({**fault, "severity": "warning"})
            else:
                errors.append(fault)
        if errors:
            said = "; ".join(
                f"{f.get('field')}: "
                + (f.get("message") or f"{f['rule']}, {f.get('expected')} and not {f.get('got')!r}")
                for f in errors
            )
            raise SchemaViolationError(f"Invalid {kind} for KB '{kb}': {said}", errors=errors)
        return warnings

    def _folder(self, kb: str, kind: str, fields: Mapping[str, Any]) -> str:
        """Where Pyrite keeps an entry with these fields. fes2 reads no
        `subdirectory`, but moves an entry to a path it is given."""
        spec = self._schema(kb).types.get(kind)
        folder = spec.subdirectory if spec else None
        if folder is None:
            folder = CORE_TYPES.get(kind, {}).get("subdirectory")
        for name in re.findall(r"\{(\w+)\}", folder or ""):
            if name in ("id", "type") or fields.get(name) is None:
                raise unsupported(f"its folder is made from `{name}`, which the entry has not")
        entry: Any = SimpleNamespace(**fields)
        return str(PurePosixPath(expand_subdirectory_template(folder or "", entry).strip("/")))

    def _stays(self, kb: str, row: Mapping[str, Any], after: Mapping[str, Any]) -> None:
        """A folder made from a field is another one when the field changes."""
        spec = self._schema(kb).types.get(row["entry_type"])
        if spec and "{" in (spec.subdirectory or ""):
            if self._folder(kb, row["entry_type"], after) != str(PurePosixPath(row["path"]).parent):
                raise unsupported("it would leave the file where it is, and Pyrite moves it")

    def _entry_edit(self, p: dict[str, Any], caller: Caller) -> dict[str, Any]:
        ops = [_edit(op) for op in p["ops"]]
        row = self._get(caller, p["kb"], p["id"])
        kind, held = row["entry_type"], row["fields"]
        ruled = self._ruled(p["kb"], kind)
        declared = self._schema(p["kb"]).type_fields(kind)
        after = dict(held)
        for op, name, value in ops:
            if name in ("id", "type") or (op != "Append" and op != "Remove" and name in _MANAGED):
                raise ValidationError(f"Cannot set {name} on {kind} '{p['id']}' with an update")
            if ruled and name not in ("title", "summary", "tags", ""):
                raise unsupported(f"it does not keep the rules of `{kind}`, so not its `{name}`")
            if name == "assignee":
                raise unsupported("it does not check who may change a holder; use entry.claim")
            if name in _WRITTEN_OTHERWISE:
                raise unsupported(f"it writes `{name}` as given, and Pyrite does not")
            if op == "Set":
                _judge({name: value}, caller)
                after[name] = _stored(declared.get(name), name, value)
            now = after.get(name)
            items = now if isinstance(now, list) else [] if now is None else [now]
            if op == "Append":
                if value in items:
                    raise unsupported(f"it does not append a second {value!r} to `{name}`")
                after[name] = [*items, value]
            elif op == "Remove":
                after[name] = [item for item in items if item != value]
            elif op == "Unset":
                after.pop(name, None)
        if p["if_hash"] not in (None, row["content_hash"]):
            raise ConflictError(f"'{p['id']}' changed: its content_hash is not the one given")
        if held.get("title") and not str(after.get("title") or "").strip():
            raise ValidationError("An entry needs a `title`")
        warnings = self._judged(p["kb"], kind, held, after)
        self._stays(p["kb"], row, after)
        # What was judged is what is changed.
        asked = {"kb": p["kb"], "id": p["id"], "expect_hash": row["content_hash"]}
        asked["ops"] = [{op: _operand(op, name, value, row["body"])} for op, name, value in ops]
        done = self._write(caller, "patch", {**asked, "dry_run": p["dry_run"]})
        if p["dry_run"] and done["changed"]:
            raise unsupported(_NO_PREVIEW)
        out = {"entry": _record(self._get(caller, p["kb"], p["id"])), "warnings": warnings}
        # Its lock is on the KB, against other writers of its own only.
        return {**out, "changed": bool(done["changed"])} | (
            {"locked": True} if done["changed"] else {}
        )

    def _ruled(self, kb: str, kind: str) -> bool:
        """Whether Pyrite judges changes to this type by rules fes2 does not have."""
        spec = self._declared(kb).get(kind)
        return kind == "task" or (isinstance(spec, dict) and "state_machine" in spec)

    def _entry_delete(self, p: dict[str, Any], caller: Caller) -> dict[str, Any]:
        row = self._get(caller, p["kb"], p["id"])
        if p["if_hash"] not in (None, row["content_hash"]):
            raise ConflictError(f"'{p['id']}' changed: its content_hash is not the one given")
        holder = row["fields"].get("assignee")
        if row["entry_type"] == "task" and holder and holder != caller.acting:
            raise Forbidden(f"'{p['id']}' is held by '{holder}', who alone may remove it")
        if not p["dry_run"]:
            asked = {"kb": p["kb"], "id": p["id"], "expect_hash": row["content_hash"]}
            self._write(caller, "delete", asked)
        return {"id": p["id"], "changed": True, "warnings": []}

    def _entry_claim(self, p: dict[str, Any], caller: Caller) -> dict[str, Any]:
        """fes2's compare-and-set of the whole file, on the file this read."""
        kb, holder = p["kb"], p["holder"]
        row = self._get(caller, kb, p["id"])
        if not claims(p, row["fields"], row["content_hash"]):
            return {"entry": _record(row), "changed": False, "warnings": []}
        held = bool(row["fields"].get("assignee"))
        if not held:
            _may_hold(holder, caller)
        if self._ruled(kb, row["entry_type"]):
            if (p["from_status"], p["to_status"]) != ("open", "claimed") or held:
                raise unsupported("it does not keep a task's state machine")
            if self._derived(caller, [kb]):
                raise unsupported("it does not know a task that its children have finished")
        after = row["fields"] | {"status": p["to_status"], "assignee": holder}
        warnings = self._judged(kb, row["entry_type"], row["fields"], after)
        self._stays(kb, row, after)
        if p["dry_run"]:
            raise unsupported(_NO_PREVIEW)
        ops = [
            {"Set": {"field": "status", "value": p["to_status"]}},
            {"Set": {"field": "assignee", "value": holder}},
        ]
        asked = {"kb": kb, "id": p["id"], "ops": ops, "expect_hash": row["content_hash"]}
        self._write(caller, "patch", asked)
        entry = _record(self._get(caller, kb, p["id"]))
        return {"entry": entry, "changed": True, "warnings": warnings, "locked": True}

    # -- index --------------------------------------------------------------

    def _ask(self, caller: Caller, kbs: list[str], ask: _Ask, **more: Any) -> dict[str, Any]:
        """One query. A field, relation or protocol no entry in view has matches
        none, which fes2 calls an error."""
        nothing: dict[str, Any] = {"hits": [], "total": 0, "facets": {}, "aggregations": {}}
        if not kbs:  # to fes2, no KBs means every one
            return nothing
        body = {"kbs": kbs, "where_clauses": ask.where, "exclude_tags": ask.exclude_tags, **more}
        if ask.text is not None:
            body |= {"text": ask.text, "mode": "lexical"}
        try:
            return dict(self._library(caller).ask("query", body))
        except FesError as exc:
            none = "unknown where field|unknown graph relation|no type in .* binds the"
            if exc.code == "INVALID_ARGUMENT" and re.match(none, str(exc)):
                return nothing
            raise

    def _net(self, caller: Caller, kbs: list[str], ask: _Ask, **more: Any) -> dict[str, Any]:
        """``_ask`` without ``ask.out``. fes2 has no filter for those, and one `!=`
        for each costs it some 20 ms, so it is asked which of them match, and
        they are taken off its page and off its counts."""
        if not ask.out:
            return self._ask(caller, kbs, ask, **more)
        ask.add_in("id", sorted({entry_id for _, entry_id in ask.out}))
        gone = self._ask(caller, kbs, ask, limit=PAGE, group_by=more.get("group_by"))
        ask.where.pop()
        keys = {(row["kb"], row["id"]) for row in gone["hits"]}
        if keys - ask.out:
            raise unsupported("an id to leave out in one KB is an entry of another")
        if keys and more.get("facets_only"):  # a least or a greatest cannot be taken off
            only = replace(ask, where=[*ask.where])
            for _, entry_id in sorted(keys):
                only.add("id", "!=", entry_id)
            return self._ask(caller, kbs, only, **more)
        first, size = more.get("offset", 0), more["limit"]
        wide = {**more, "offset": 0, "limit": first + size + len(keys)} if keys else more
        if wide["limit"] > PAGE:
            raise unsupported(f"its largest page is {PAGE}")
        found = self._ask(caller, kbs, ask, **wide)
        hits = [row for row in found["hits"] if (row["kb"], row["id"]) not in keys]
        facets = {
            name: [
                {"value": value, "count": n - _facet(gone, name).get(value, 0)}
                for value, n in _facet(found, name).items()
                if n > _facet(gone, name).get(value, 0)
            ]
            for name in found.get("facets") or ()
        }
        hits = hits[first : first + size] if keys else hits
        return {**found, "hits": hits, "total": found["total"] - len(keys), "facets": facets}

    def _found(self, caller: Caller, p: dict[str, Any], ask: _Ask, **more: Any) -> dict[str, Any]:
        """``_net`` with Pyrite's rule for text: every word, or else any of them."""
        found = self._net(caller, p["kb"], ask, **more)
        weak = found.get("match_verdict") == "weak"
        if ask.text is None or (found["total"] and not weak):
            return found
        if len(ask.words) < 2:  # operators are kept to: fes2 loosens those too
            return {**found, "hits": [], "total": 0, "facets": {}} if weak else found
        if not weak:
            ask.text = " OR ".join(ask.words)
            found = self._net(caller, p["kb"], ask, **more)
        if found["total"]:
            ask.notes.append("No entry has every word; these have some of them.")
        return found

    def _bare_files(self, caller: Caller, kbs: list[str]) -> list[dict[str, Any]]:
        """The files with no frontmatter, each a note with no title to fes2."""
        notes = _Ask()
        notes.add("type", "=", "note")
        found = self._ask(caller, kbs, notes, limit=PAGE, fields=["title"])
        if found["total"] > len(found["hits"]):
            raise unsupported(f"more than {PAGE} notes, some of which may be no entry to Pyrite")
        untitled = [h for h in found["hits"] if "title" not in (h.get("fields") or {})]
        rows = self._many(caller, [(h["kb"], h["id"]) for h in untitled])
        return [row for row in rows if _bare(row)]

    def _leave_out(self, caller: Caller, kbs: list[str], ask: _Ask, archived: bool) -> None:
        """Find what is no hit to Pyrite: archived entries, unless asked for, and
        files with no frontmatter, which are notes to fes2."""
        ask.out = {(row["kb"], row["id"]) for row in self._bare_files(caller, kbs)}
        if not archived:
            old = _Ask()
            old.add("lifecycle", "=", "archived")
            hits = self._ask(caller, kbs, old, limit=PAGE)["hits"]
            ask.out |= {(row["kb"], row["id"]) for row in hits}
        if len(ask.out) > MAX_LEFT_OUT:
            raise unsupported(f"it has no filter for the {len(ask.out)} archived entries here")

    def _index_query(self, p: dict[str, Any], caller: Caller) -> dict[str, Any]:
        ask = self._filters(p, caller)
        include = set(p["include"] or ("fields",))
        if p["sort"] not in _SORTS and not (p["text"] and p["sort"] is None):
            raise unsupported(f"it does not sort by `{p['sort']}`")
        if p["limit"] > PAGE:
            raise unsupported(f"its largest page is {PAGE}")
        more: dict[str, Any] = {"limit": max(p["limit"], 1), "offset": p["offset"]}
        if p["text"] is None or p["sort"]:
            more["sort"] = f"{_SORTS[p['sort']]}:{p['order']}"
        found = self._found(
            caller,
            p,
            ask,
            include_fields="fields" in include,
            **more,
        )
        rows = found["hits"]
        bodies = {}
        if "body" in include:
            keys = [(row["kb"], row["id"]) for row in rows]
            bodies = {(r["kb"], r["id"]): r["body"] for r in self._many(caller, keys)}
        hits = []
        for row in rows:
            hit = _record({**row, "body": bodies.get((row["kb"], row["id"]))})
            for key in {"fields", "body"} - include:
                del hit[key]
            if p["text"] is not None:
                hit["found"] = {k: row[k] for k in ("snippet", "score") if row.get(k) is not None}
            hits.append(hit)
        hits, total = hits[: p["limit"]], found["total"]
        return {
            "hits": hits,
            "total": total,
            "more": p["offset"] + len(hits) < total,
            "notes": ask.notes,
        }

    def _index_aggregate(self, p: dict[str, Any], caller: Caller) -> dict[str, Any]:
        agg = aggregate(p["agg"])
        assert agg is not None
        shape = grouping(agg)
        ask = self._filters(p, caller)
        head = {"fn": shape.fn, "path": shape.path, "by": shape.by}
        if shape.path == "*":
            groups = self._counts(p, caller, ask, shape.by)
        elif shape.amounts and set(shape.by) <= {"quantifiable.unit", "quantifiable.kind"}:
            groups = self._sums(p, caller, ask, shape.fn, shape.by)
        else:
            raise unsupported(f"it has no `{p['agg']}`")
        cut = len(groups) > MAX_GROUPS
        return {**head, "groups": groups[:MAX_GROUPS], "truncated": cut, "notes": ask.notes}

    def _counts(
        self, p: dict[str, Any], caller: Caller, ask: _Ask, by: list[str]
    ) -> list[dict[str, Any]]:
        if not by:
            total = self._found(caller, p, ask, limit=1)["total"]
            return [{"key": {}, "count": total, "value": total}]
        if len(by) > 1:
            raise unsupported("it groups by one field at a time")
        name = self._field(caller, p["kb"], by[0])
        if name in ("importance", "lifecycle"):
            raise unsupported(f"it groups an entry with no `{name}` apart, not under the default")
        found = self._found(caller, p, ask, group_by=name, limit=0)
        counts = {None if v == "(unset)" else v: n for v, n in _facet(found, name).items()}
        ordered = sorted(counts.items(), key=lambda kv: (kv[0] is None, str(kv[0])))
        return [{"key": {by[0]: v}, "count": n, "value": n} for v, n in ordered]

    def _sums(
        self, p: dict[str, Any], caller: Caller, ask: _Ask, fn: str, by: list[str]
    ) -> list[dict[str, Any]]:
        amounts = self._amounts(caller, p["kb"])
        if amounts.not_summable:
            names = ", ".join(sorted(amounts.not_summable))
            raise unsupported(f"it leaves kinds that do not add up out of an aggregate: {names}")
        self._amounts_only(ask, amounts)
        found = self._found(caller, p, ask, limit=0, facets_only=True)
        groups = []
        for row in (found.get("aggregations") or {}).values():
            unit, kind, scale = amounts.labels.get((row["unit"], row["kind"]), ("", "", 0))
            if not unit:
                raise unsupported("an amount changed while it was asked")
            count, total = row["count"], row["sum_micros"]
            if abs(total) >= 2**63 - 1:
                raise unsupported("the sum is past its limit of about 9.2e12")
            if fn == "count":
                value: Any = count
            elif fn == "avg":
                exact = Decimal(total).scaleb(-6) / count
                value = format(exact.quantize(Decimal(1).scaleb(-scale - 4)), "f")
            else:
                micros = {"sum": total, "min": row["min_micros"], "max": row["max_micros"]}[fn]
                value = from_minor(micros // 10 ** (6 - scale), scale)
            known = {"quantifiable.unit": unit, "quantifiable.kind": kind}
            key = {path: known[path] for path in by}
            groups.append({"key": key, "unit": unit, "kind": kind, "count": count, "value": value})
        return sorted(groups, key=lambda g: (g["unit"], g["kind"]))

    def _index_links(self, p: dict[str, Any], caller: Caller) -> dict[str, Any]:
        """fes2's edges, each with the word its own file wrote. fes2 names an
        incoming edge by the inverse, so each file that points here is asked for
        its outgoing ones."""
        me = (p["kb"], p["id"])
        mine = self._get(caller, *me)
        library = self._library(caller)
        if p["origin"] == "all":
            self._all_edges(caller, list(library.kbs))
        out: dict[str, list[dict[str, Any]]] = {"out": [], "in": []}

        def edges(key: tuple[str, str], direction: str) -> list[dict[str, Any]]:
            asked = {"kb": key[0], "id": key[1], "direction": direction, "limit": PAGE}
            return list(library.ask("neighbors", asked)["edges"])

        def kept(edge: dict[str, Any], by: dict[str, Any], far: Any) -> list[dict[str, Any]]:
            origin = _origin(edge["relation"], by["fields"])
            if p["origin"] == "wikilink" and origin != "wikilink":
                return []
            end = {"kb": edge["kb"], "id": edge["id"], "type": None, "title": None}
            if edge["kb"] not in library.kbs and origin != "wikilink":
                # A reference to a KB out of view is its whole text (ADR-0059).
                end |= {"kb": by["kb"], "id": f"{edge['kb']}:{edge['id']}"}
            if far is not None:
                end = {k: _record(far)[k] for k in ("kb", "id", "type", "title")}
            named = {"relation": edge["relation"], "origin": origin}
            return [{**end, **named, "resolved": far is not None}]

        if p["direction"] in ("out", "both"):
            going = edges(me, "outgoing")
            keys = dict.fromkeys((e["kb"], e["id"]) for e in going if e["resolved"])
            rows = [row for row in self._many(caller, keys) if not _bare(row)]
            ends = {(row["kb"], row["id"]): row for row in rows}
            for edge in going:
                out["out"] += kept(edge, mine, ends.get((edge["kb"], edge["id"])))
        if p["direction"] in ("in", "both"):
            coming = dict.fromkeys((e["kb"], e["id"]) for e in edges(me, "incoming"))
            for row in self._many(caller, coming):
                key = (row["kb"], row["id"])
                for edge in () if _bare(row) else edges(key, "outgoing"):
                    if (edge["kb"], edge["id"]) == me:
                        out["in"] += kept({**edge, "kb": key[0], "id": key[1]}, row, row)
        return out

    def _index_tags(self, p: dict[str, Any], caller: Caller) -> dict[str, Any]:
        found = self._ask(caller, p["kb"], _Ask(), group_by="tags", limit=0)
        tags = [(name, n) for name, n in _facet(found, "tags").items() if name != "(unset)"]
        return {"tags": [{"name": name, "count": n} for name, n in tags[: p["limit"]]]}

    def _index_sync(self, p: dict[str, Any], caller: Caller) -> dict[str, Any]:
        indexed = removed = 0
        for kb in p["kb"]:
            done = self._library(caller).ask("sync", {"kb": kb})
            indexed += done["files_indexed"]
            removed += done["files_removed"]
        for other in self._open.values():
            other.behind |= set(p["kb"]) & set(other.kbs)
        new = None if p["kb"] else 0
        return {"added": new, "updated": new, "removed": removed, "indexed": indexed}

    def _index_health(self, p: dict[str, Any], caller: Caller) -> dict[str, Any]:
        broken = [kb for kb in p["kb"] if self.fault(kb) is not None]
        kbs = [kb for kb in p["kb"] if kb not in broken]
        for kb in kbs:
            self._library(caller).ask("sync", {"kb": kb})
        files = [(kb, "kb.yaml") for kb in broken]
        for kb in kbs:
            bare = [row["path"] for row in self._bare_files(caller, [kb])]
            files += [(kb, path) for path in sorted([*self._skipped(caller, kb), *bare])]
        unreadable = [{"kb": kb, "path": path} for kb, path in files]
        return {"ok": not unreadable, "unreadable": unreadable, "stale": []}

    # -- meta ---------------------------------------------------------------

    def _meta_read(self, p: dict[str, Any], caller: Caller) -> dict[str, Any]:
        self._get(caller, p["kb"], p["id"])
        if opted_in_at_all(self._schema(p["kb"])):
            raise unsupported("it rebuilds meta fields in a shape of its own")
        said = self._library(caller).ask("meta_list", {"kb": p["kb"], "id": p["id"]})
        return {"records": [r["record"] for r in said["records"]], "meta": None}

    def _meta_append(self, p: dict[str, Any], caller: Caller) -> dict[str, Any]:
        record = p["record"]
        self._get(caller, p["kb"], p["id"])
        for key in ("author", "kind", "target", "note"):
            if not isinstance(record.get(key), str):
                raise ValidationError(f"`{key}` is required and must be a string")
        if record["kind"] not in _META_KINDS:
            raise ValidationError(f"`kind` {record['kind']!r} is not one of {sorted(_META_KINDS)}")
        data = record.get("data") or {}
        if not isinstance(data, dict):
            raise ValidationError("`data` must be an object")
        if not record["author"].strip():
            raise unsupported("it writes a name of its own for an empty author")
        if given := set(record) - _META_KEYS:
            raise unsupported(f"it takes no {', '.join(sorted(given))} in a new record")
        judges = record["kind"] in JUDGING_KINDS or record["target"] != "entry"
        if judges or "item_id" in data or ("value" in data and "source_key" not in data):
            raise unsupported("it records no `value_hash`, which this record needs")
        said = self._write(caller, "meta_append", {"kb": p["kb"], "id": p["id"], **record})
        return {"record": said["records"][-1]["record"], "warnings": []}

    # -- a query in fes2's words --------------------------------------------

    def _filters(self, p: dict[str, Any], caller: Caller) -> _Ask:
        ask, kbs = _Ask(), p["kb"]
        self._leave_out(caller, kbs, ask, p["archived"])
        tree = clauses(p["where"])
        relations = Relations(
            get_all_relationship_types(), *(self._schema(kb).relationship_types for kb in kbs)
        )
        # Pyrite's own compiler and walk judge whether each clause can be read,
        # so a fault is the same fault on either engine.
        walks = {n for n, c in enumerate(tree) if c["path"] == "connective" and c["op"] in WALKS}
        for number in walks:
            traverse(tree[number], _NoEdges(), relations, kbs)
        reach: dict[int, set[tuple[str, str]]] = {number: set() for number in walks}
        named = {n: {("", "")} for n, c in enumerate(tree) if c["path"] == "identifiable"}
        now = "2000-01-01T00:00:00"
        Compiler(Context(now=now, kbs=kbs, reach=reach, identifiers=named)).where(tree)

        if p["text"] is not None:
            if p["mode"] != "keyword":
                raise unsupported("semantic search is not wired to it")
            ask.text, ask.words = _words(p["text"])
        if p["types"]:
            ask.add_in("type", p["types"])
        for name in p["exclude_types"] or ():
            ask.add("type", "!=", name)
        for name in p["tags"] or ():
            ask.add("tags", "=", name)
        spans: list[str] | None = None
        amounts: _Amounts | None = None
        hops: set[int] = set()
        for number, clause in enumerate(tree):
            protocol, rest = protocol_of(clause["path"])
            if protocol is None:
                self._plain(caller, kbs, ask, clause)
            elif number in walks:
                hops.add(self._walk(caller, kbs, ask, clause, relations))
            elif protocol.name == "quantifiable":
                if amounts is None:
                    amounts = self._amounts(caller, kbs)
                    self._amounts_only(ask, amounts)
                _amount_clause(ask, amounts, rest, clause)
            elif protocol.name == "temporal" and rest in ("", "start", "end"):
                if spans is None:
                    spans = self._spans(caller, kbs)
                    self._of_types(ask, spans, "temporal")
                _span_clause(ask, rest, clause)
            else:
                raise unsupported(f"it has no `{clause['path']}` as Pyrite reads it")
        if len(hops) > 1:
            raise unsupported("two walks in one query must be as many hops")
        for depth in hops:
            ask.add("graph.max_depth", "=", str(depth))
        return ask

    def _field(self, caller: Caller, kbs: list[str], path: str) -> str:
        """A plain field's name in fes2, or why it is not the same field there."""
        name = path.removeprefix("metadata.")
        name = {"entry_type": "type", "kb_name": "kb"}.get(name, name)
        if name in _NOT_THE_SAME or protocol_of(name)[0] or not re.fullmatch(r"[\w-]+", name, re.A):
            raise unsupported(f"it has no field `{name}` that means the same")
        if name == "status" and self._derived(caller, kbs):
            raise unsupported("it does not know the status a task has from its children")
        return name

    def _plain(self, caller: Caller, kbs: list[str], ask: _Ask, clause: dict[str, Any]) -> None:
        op = clause["op"]
        values = clause["args"] if op == "in" else [clause["value"]]
        name = self._field(caller, kbs, clause["path"])
        numbers = [parse_number(v) for v in values]
        if not all(v.strip() for v in values):
            raise unsupported("it compares with no empty value")
        if clause.get("text") and any(n is not None for n in numbers):
            raise unsupported("it reads a quoted number as a number")
        if name == "importance":
            compared = [_holds(Decimal(5), "=" if op == "in" else op, n) for n in numbers]
            if any(compared):
                raise unsupported("it does not read a missing `importance` as 5")
        if name == "lifecycle" and (op not in ("=", "in") or "active" in values):
            raise unsupported("it does not read a missing `lifecycle` as active")
        if name == "tags" and op == "!=":
            ask.exclude_tags += values
        elif op == "!=" and name not in _ALWAYS:
            raise unsupported(f"`{name} != ...` leaves out the entries that have no `{name}`")
        elif op in ("<", "<=", ">", ">=") and name in _ALWAYS:
            raise unsupported(f"it does not order by `{name}`")
        elif op in ("<", "<=", ">", ">=") and None not in numbers:
            self._numbers(caller, kbs, name)
            ask.add(name, op, values[0])
        elif op == "in":
            ask.add_in(name, values)
        else:
            ask.add(name, op, values[0])

    def _numbers(self, caller: Caller, kbs: list[str], name: str) -> None:
        """Refuse unless fes2 compares every ``name`` in view as a number. It does
        by the declared type and by how the file writes it, Pyrite by the value."""
        said = [t[name] for kb in kbs for t, _ in self._fes_types(caller, kb).values() if name in t]
        if name != "importance" and not (said and all(str(s)[:6] == "Number" for s in said)):
            raise unsupported(f"it compares `{name}` with a number only where it is a number field")
        for values in self._rows(caller, kbs, None, [name]):
            if isinstance(held := values.get(name), str) and parse_number(held) is not None:
                raise unsupported(f"it does not read the `{name}` {held!r}, a text, as a number")

    def _having(self, caller: Caller, kb: str, kind: str, name: str) -> int:
        """How many entries of a type have this field."""
        ask = _Ask()
        ask.add("type", "=", kind)
        found = self._ask(caller, [kb], ask, group_by=name, limit=0)
        return int(found["total"] - _facet(found, name).get("(unset)", 0))

    def _derived(self, caller: Caller, kbs: list[str]) -> bool:
        return any(self._having(caller, kb, "task", "parent") for kb in kbs)

    # -- whether fes2's protocol rows are Pyrite's --------------------------

    def _bound(self, caller: Caller, kbs: list[str], protocol: str) -> Iterable[Any]:
        """``(kb, type, Pyrite's binding or None, bound in fes2?, slots as written)``
        for every type held."""
        for kb in kbs:
            schema, declared = self._schema(kb), self._declared(kb)
            types = self._fes_types(caller, kb)
            held = _facet(self._ask(caller, [kb], _Ask(), group_by="type", limit=0), "type")
            for kind in held:
                found = bindings_for_type(kind, schema).bindings
                mine = next((b for b in found if b.protocol == protocol), None)
                spec = declared.get(kind)
                slots = (spec.get("slots") or {}).get(protocol) if isinstance(spec, dict) else None
                yield kb, kind, mine, protocol in types.get(kind, ({}, ()))[1], slots

    def _rows(
        self, caller: Caller, kbs: list[str], kind: str | None, names: list[str]
    ) -> list[dict[str, Any]]:
        """These fields of every entry, or of every one of a type."""
        ask = _Ask()
        if kind:
            ask.add("type", "=", kind)
        found = self._ask(caller, kbs, ask, limit=PAGE, fields=names)
        if found["total"] > len(found["hits"]):
            raise unsupported(f"more than {PAGE} entries to compare its reading of")
        return [hit.get("fields") or {} for hit in found["hits"]]

    def _amounts(self, caller: Caller, kbs: list[str]) -> _Amounts:
        """The amounts in view, once every one is known to be the same on both sides.

        fes2 reads a protocol only from a type that lists it (``protocols:
        [quantifiable]``) and then differs in ways a query cannot see: a value
        with no unit gets one, a value with too many decimals is kept, an amount
        is a float in millionths. So each is compared here, and one that fes2
        holds otherwise refuses the query.
        """
        out = _Amounts([])
        for kb, kind, mine, bound, slots in self._bound(caller, kbs, "quantifiable"):
            if mine is None and not bound:
                continue
            source = mine.first("value") if mine else None
            if not bound:
                if source and self._having(caller, kb, kind, source.value):
                    raise unsupported(f"it binds {_listed('quantifiable', kind, kb)}")
                continue
            if mine is None or source is None or not _spelled(slots, {"value", "unit", "kind"}):
                raise unsupported(f"it binds quantifiable on `{kind}` in '{kb}' in its own way")
            names = [s for s in slots.values() if isinstance(s, str)]
            for values in self._rows(caller, [kb], kind, names):
                self._compare(out, values, TypeBindings(kind, [mine]), slots)
            out.types.append(kind)
        units = {fes: unit for (fes, _), (unit, _, _) in out.labels.items()}
        kinds = {fes: kind for (_, fes), (_, kind, _) in out.labels.items()}
        for labels in (units, kinds):
            if len(set(labels.values())) != len(labels):
                raise unsupported("two units or kinds are one to it")
        if any(
            (units[u], kinds[k]) != named[:2] for (u, k), named in out.labels.items()
        ) or out.invented & set(units):
            raise unsupported("one of its units or kinds stands for two of Pyrite's")
        return out

    @staticmethod
    def _compare(
        out: _Amounts, values: dict[str, Any], bound: TypeBindings, slots: dict[str, str]
    ) -> None:
        rows = project(values, bound, key=("", ""), resolve_ref=lambda name: (name, "")).rows
        mine = next(iter(rows[PROTOCOLS["quantifiable"].table]), None)
        theirs = _as_float(values.get(slots["value"]))
        if theirs is None:
            if mine is not None:
                raise unsupported(f"it does not read the amount {values.get(slots['value'])!r}")
            return

        def named(slot: str, default: str) -> str:
            spelled = slots.get(slot)
            given = values.get(spelled) if spelled else None
            return (given.strip() if isinstance(given, str) else "") or spelled or default

        unit, kind = named("unit", "UNIT"), named("kind", slots["value"])
        unit = "".join(c.upper() if c.isascii() else c for c in unit)
        if mine is None and slots.get("unit") and values.get(slots["unit"]):
            raise unsupported(f"it counts the amount {values.get(slots['value'])!r} {unit}")
        if mine is None:
            out.invented.add(unit)
            return
        scale = mine["scale"]
        if scale > 6 or round(theirs * 1e6) != mine["minor"] * 10 ** (6 - scale):
            raise unsupported(f"it does not hold the amount {values.get(slots['value'])!r} exactly")
        if not mine["summable"] or kind.lower() in _FES_NOT_SUMMABLE:
            out.not_summable.add(mine["kind"])
        label = (mine["unit"], mine["kind"], scale)
        if out.labels.setdefault((unit, kind), label) != label:
            raise unsupported("one of its units or kinds stands for two of Pyrite's")

    @staticmethod
    def _of_types(ask: _Ask, types: list[str], protocol: str) -> None:
        ask.add_in("type", types or [NOTHING])
        note = f"No entry in these KBs is of a type that satisfies `{protocol}`."
        if not types and note not in ask.notes:
            ask.notes.append(note)

    @staticmethod
    def _amounts_only(ask: _Ask, amounts: _Amounts) -> None:
        """Keep the types compared, and no value whose unit fes2 made up."""
        FesEngine._of_types(ask, amounts.types, "quantifiable")
        for unit in sorted(amounts.invented):
            ask.add("quantifiable.unit", "!=", unit)

    def _spans(self, caller: Caller, kbs: list[str]) -> list[str]:
        """The types whose spans are the same on both sides (as ``_amounts``)."""
        out = []
        for kb, kind, mine, bound, slots in self._bound(caller, kbs, "temporal"):
            sources = {
                slot: [s.value for s in mine.slots.get(slot, ())] if mine else []
                for slot in ("at", "start", "end")
            }
            names = [name for of in sources.values() for name in of]
            if not bound:
                if any(self._having(caller, kb, kind, name) for name in names):
                    raise unsupported(f"it binds {_listed('temporal', kind, kb)}")
                continue
            if mine is None or (slots is not None and not _spelled(slots, {"start", "end", "due"})):
                raise unsupported(f"it binds temporal on `{kind}` in '{kb}' in its own way")
            for values in self._rows(caller, [kb], kind, names):
                read = {
                    slot: _span(values[name])
                    for slot, of in sources.items()
                    for name in of
                    # What starts with no digit is no date to either.
                    if values.get(name) and re.match(r"\s*[-+\d]", str(values[name]))
                }
                start, end = read.get("start"), read.get("end")
                rows = 2 if "at" in read and len(read) > 1 else 1
                unnamed = slots is not None and set(read) - set(slots)
                if (end and (not start or end[1] <= start[0])) or None in read.values():
                    dates = sorted(str(values[n]) for n in names if values.get(n))
                    raise unsupported(f"it reads the dates {dates} of a `{kind}` otherwise")
                if rows > 1 or unnamed:
                    raise unsupported(f"it binds temporal on `{kind}` in '{kb}' in its own way")
            out.append(kind)
        return out

    def _walk(
        self,
        caller: Caller,
        kbs: list[str],
        ask: _Ask,
        clause: dict[str, Any],
        relations: Relations,
    ) -> int:
        """A walk along one relation; returns its hops."""
        op, named = clause["op"], clause.get("named", {})
        name = named.get("relation")
        if (
            op not in ("links_to", "linked_from", "reachable")
            or named.get("origin", "all") != "all"
        ):
            raise unsupported(f"it has no `connective.{op}` as Pyrite walks it")
        if name is None:
            raise unsupported("its walk with no relation leaves out the links in a body")
        relation = relations.get(name)
        if (
            relation.inverse
            or relation.topology == "symmetric"
            or not re.fullmatch(r"[\w-]+", name)
        ):
            raise unsupported(f"it does not follow `{name}` and its inverse as one")
        self._same_edges(caller, kbs, name)
        anchor = clause["args"][0]
        if ":" not in anchor:
            ask_id = _Ask()
            ask_id.add("id", "=", anchor)
            there = [h["kb"] for h in self._ask(caller, kbs, ask_id, limit=2)["hits"]]
            if len(there) != 1:
                raise unsupported(f"it walks from one entry that is there, and not from '{anchor}'")
            anchor = f"{there[0]}:{anchor}"
        elif anchor.partition(":")[0] not in kbs:
            raise unsupported(f"it walks from one entry that is there, and not from '{anchor}'")
        ask.add(f"graph.{'upstream_of' if op == 'links_to' else 'reachable'}({name})", "=", anchor)
        return 1 if op != "reachable" else int(named.get("hops", 10))

    def _same_edges(self, caller: Caller, kbs: list[str], relation: str) -> None:
        """Refuse unless ``relation`` is written, where it is, as the same reference field."""
        for kb, kind, mine, bound, _ in self._bound(caller, kbs, "connective"):
            const = mine.first("relation") if mine else None
            clash = const is not None and (const.kind == "field" or const.value == relation)
            if (bound and kind == relation) or clash:
                raise unsupported(f"it gives the connective edges of `{kind}` another relation")
            self._same_references(caller, kb, kind, relation)

    def _same_references(self, caller: Caller, kb: str, kind: str, only: str | None) -> None:
        mine = {
            name
            for name, spec in self._schema(kb).type_fields(kind).items()
            if getattr(spec, "field_type", None) == "object-ref"
        }
        fields = self._fes_types(caller, kb).get(kind, ({}, ()))[0]
        theirs = {name for name, said in fields.items() if str(said).startswith("Ref")}
        for name in (mine ^ theirs) & ({only} if only else mine | theirs):
            if self._having(caller, kb, kind, name):
                raise unsupported(f"`{name}` of `{kind}` in '{kb}' is a link to one engine only")

    def _all_edges(self, caller: Caller, kbs: list[str]) -> None:
        for kb, kind, mine, bound, _ in self._bound(caller, kbs, "connective"):
            if mine is not None or bound:
                raise unsupported(f"it gives the connective edges of `{kind}` another relation")
            self._same_references(caller, kb, kind, None)


# -- words, values and shapes -------------------------------------------------

#: The contract's sorts fes2 has. It has none by type or created, and it puts an
#: entry with no importance last, not at 5.
_SORTS = {None: "updated", "updated": "updated", "title": "title", "date": "date"}
#: Fields Pyrite sets itself. A list among them takes an item, never a whole value.
_MANAGED = {"kb_name", "file_path", "provenance", "extra_frontmatter", "links", "sources"}
#: Fields Pyrite drops or spreads out when it writes.
_WRITTEN_OTHERWISE = {"created_at", "updated_at", "created_by", "modified_by", "metadata"}
#: Every entry has these, so `!=` leaves none out.
_ALWAYS = ("id", "type", "title", "kb")
#: Names that are something else, or nothing, on one of the two sides.
_NOT_THE_SAME = {
    "alias", "aliases", "body", "content_hash", "created", "created_at", "created_by",
    "financial", "graph", "links", "meta", "modified_by", "mtime", "path", "sources", "updated",
    "updated_at",
}  # fmt: skip
_META_KINDS = {
    "absorption", "challenge", "comment", "pass_log", "review", "sweep", "verification", "work_log",
}  # fmt: skip
_META_KEYS = {"author", "kind", "target", "note", "quote", "scope", "verdict", "supersedes", "data"}
_FES_NOT_SUMMABLE = {"per_diem", "rate", "ratio", "percent", "pct"}
_TYPES = {"Number": "number", "Text": "text", "Date": "date", "List": "list", "Ref": "object-ref"}


class _NoEdges:
    """A graph with nothing in it, to hear what a walk says about its arguments."""

    def protocol_step(self, *_: Any, **__: Any) -> set[Any]:
        return set()

    protocol_keys = protocol_identifiers = protocol_waiting = protocol_kb_names = protocol_step


def _quoted(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _field_type(said: Any) -> str:
    name = str(said).partition(" (")[0]
    return "select" if name.startswith("select") else _TYPES.get(name, name.lower())


def _facet(found: Mapping[str, Any], name: str) -> dict[str, int]:
    return {b["value"]: b["count"] for b in (found.get("facets") or {}).get(name, ())}


def _bare(row: Mapping[str, Any]) -> bool:
    """A file with no frontmatter: an entry to fes2, not to Pyrite."""
    return row.get("frontmatter_lines") == [0, 0]


def _record(row: Mapping[str, Any]) -> dict[str, Any]:
    fields = {
        k: v for k, v in (row.get("fields") or {}).items() if k not in ("id", "type", "title")
    }
    return {
        "kb": row["kb"],
        "id": row["id"],
        "type": row["entry_type"],
        "title": row.get("title"),
        "path": row.get("path"),
        "fields": fields,
        "body": None if row.get("body") is None else row["body"].replace("\r\n", "\n").strip(),
        "content_hash": row.get("content_hash"),
    }


def _added(diff: str) -> str:
    """The text of a new file, every line of which its diff adds."""
    lines = re.findall(r"[^\n]*\n|[^\n]+", diff)
    return "".join(line[1:] for line in lines[3:] if line.startswith("+"))


def _record_of(kb: str, text: str, done: Mapping[str, Any]) -> dict[str, Any]:
    split = split_frontmatter(text)
    if not isinstance(split, Frontmatter):
        raise StorageError("fes2 showed a new file that cannot be read")
    fields = json.loads(json.dumps(load_yaml(split.text), default=str))
    kind, title = fields.get("type"), fields.get("title")
    row = {**done, "kb": kb, "entry_type": kind, "title": title, "fields": fields}
    return _record({**row, "body": split.body})


def _may_hold(who: str, caller: Caller) -> None:
    """An account's hold on an entry is taken and given up by the account alone."""
    if who.startswith("user:") and who != caller.acting:
        raise Forbidden("only an account itself takes or gives up its hold on an entry")


def _judge(fields: Mapping[str, Any], caller: Caller) -> None:
    """Pyrite's rules about a value that fes2 has not."""
    _may_hold(str(fields.get("assignee") or ""), caller)
    level = fields.get("importance", 5)
    if isinstance(level, bool) or not isinstance(level, int):
        raise unsupported(f"it does not check that `importance` is a number: {level!r}")
    if not 1 <= level <= 10:
        raise ValidationError(f"Importance must be 1-10, got: {level}")
    if fields.get("lifecycle", "active") not in ("active", "archived"):
        raise ValidationError(f"Invalid lifecycle: {fields['lifecycle']!r}")


def _stored(spec: FieldSchema | None, name: str, value: Any) -> Any:
    """The value as Pyrite stores it, where fes2 stores the same."""
    if spec is None:
        return value
    if spec.field_type == "text" and isinstance(value, int | float):
        raise unsupported(f"it writes {value!r} as text, for `{name}` is a text field")
    if spec.field_type == "date" and str(value).strip().lower() == "today":
        raise unsupported(f"it writes the date of today into `{name}`")
    return spec.coerce(value)


def _one_key(name: str) -> None:
    if re.search(r"[.\[\]]", name):
        raise unsupported(f"it reads `{name}` as one key, not as a path into a value")


def _edit(op: dict[str, Any]) -> tuple[str, str, Any]:
    """One edit, its shape checked by the contract, as fes2's ``(operation, field, value)``."""
    if op["op"] == "body":
        return "ReplaceBody", "", str(op["value"])
    name = op["field"]
    if not name.strip():
        raise ValidationError("A field's name is more than spaces")
    if name in ("body", "content_hash", "entry_type"):
        raise ValidationError(f"Cannot set `{name}` as a frontmatter key")
    _one_key(name)
    return op["op"].capitalize(), name, op.get("value")


def _operand(op: str, name: str, value: Any, held: str) -> dict[str, Any]:
    if op != "ReplaceBody":
        return {"field": name} if op == "Unset" else {"field": name, "value": value}
    # fes2 writes what it is given; the blank lines around the text, and its
    # line ends, are the file's and not the body's.
    new = value.replace("\r\n", "\n")
    if new.strip() == held.replace("\r\n", "\n").strip():
        return {"content": held}
    eol = "\r\n" if "\r\n" in held else "\n"
    lead = re.match(r"(?:[ \t]*\r?\n)*", held)
    core = re.sub(r"\A(?:[^\S\n]*\n)*", "", new).rstrip().replace("\n", eol)
    trail = held[len(held.rstrip()) :] if held.strip() else eol
    return {"content": f"{lead.group() if lead else ''}{core}{trail}"}


def _origin(relation: str, fields: Mapping[str, Any]) -> str:
    """Which part of its file an edge comes from: fes2 gives only the relation."""
    links = fields.get("links")
    items = [link for link in links if isinstance(link, dict)] if isinstance(links, list) else []
    listed = any(link.get("relation", "related") == relation for link in items)
    if listed and relation in fields:
        raise unsupported(f"`{relation}` is a field and a link of one entry, and one edge to it")
    if relation in ("wikilink", "markdown_link") or listed:
        return "wikilink"
    return "reference" if relation in fields else "relationship"


_TERM = r'(?:\w+|"[\w\s]*\w[\w\s]*")'


def _words(text: str) -> tuple[str, list[str]]:
    """Text both engines read alike, and its words when it is only words."""
    if not text.strip():
        raise QuerySyntaxError("Search query is empty or contains only whitespace.")
    if text.count('"') % 2:
        raise QuerySyntaxError("Query could not be parsed: a quotation mark is not closed.")
    words = text.split()
    if re.fullmatch(r"[\w\s]+", text) and not {"AND", "OR", "NOT"} & set(words):
        return text, words
    joined = "|".join(rf"{_TERM}(?:\s+{op}\s+{_TERM})*" for op in ("AND", "OR", "NOT"))
    if not re.fullmatch(joined, text.strip()):
        raise unsupported("text is plain words, phrases, and one of AND, OR and NOT between them")
    return text, []


def _holds(left: Decimal, op: str, right: Decimal | None) -> bool:
    if right is None:
        return False
    return {
        "=": left == right,
        "!=": left != right,
        "<": left < right,
        "<=": left <= right,
        ">": left > right,
        ">=": left >= right,
    }[op]


def _listed(protocol: str, kind: str, kb: str) -> str:
    return (
        f"{protocol} on `{kind}` in '{kb}' only when kb.yaml lists it under `protocols:`, with "
        "every other protocol of the type's `slots:`"
    )


def _spelled(slots: Any, names: set[str]) -> bool:
    """A slot map of these slots only, each a plain name: what both read alike."""
    return (
        isinstance(slots, dict)
        and set(slots) <= names
        and all(isinstance(v, str) for v in slots.values())
    )


def _as_float(raw: Any) -> float | None:
    """The number fes2 reads in a value."""
    if isinstance(raw, str):
        if not re.fullmatch(r"\s*[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?\s*", raw, re.A):
            return None
        return float(raw)
    return float(raw) if isinstance(raw, (int, float)) and not isinstance(raw, bool) else None


def _amount_clause(ask: _Ask, amounts: _Amounts, rest: str, clause: dict[str, Any]) -> None:
    op = clause["op"]
    values: list[str] = clause["args"] if op == "in" else [clause.get("value") or ""]
    if rest == "value" and op != "in":
        micros = (parse_number(values[0]) or Decimal(0)).scaleb(6)
        if micros != micros.to_integral_value() or abs(micros) > 2**53:
            raise unsupported(f"it does not hold {values[0]} exactly")
        ask.add("quantifiable.value_micros", op, str(int(micros)))
        return
    if rest not in ("unit", "kind") or op not in ("=", "!=", "in"):
        raise unsupported(f"it has no `quantifiable.{rest} {op}` as Pyrite reads it")
    at = 0 if rest == "unit" else 1
    known = {named[at]: fes[at] for fes, named in amounts.labels.items()}
    if rest == "unit":
        values = [unit_name(v) or v for v in values]
    asked = [known.get(v, NOTHING) for v in values]
    if op == "in":
        ask.add_in(f"quantifiable.{rest}", asked)
    else:
        ask.add(f"quantifiable.{rest}", op, asked[0])


def _span(raw: Any) -> tuple[str, str] | None:
    """A date as ``[start, end)``, in the forms both engines read alike: a year, a
    month, a day, and a second that says its offset."""
    text = str(raw)
    second = r"T\d\d:\d\d:\d\d(Z|[+-]\d\d:\d\d)"
    if not re.fullmatch(rf"\d{{4}}(-\d\d(-\d\d({second})?)?)?", text, re.A):
        return None
    read = parse_time(text)
    if not read or not read.end_excl or "T00:00:00" in f"{read.start}{read.end_excl}":
        return None
    return str(read.start), read.end_excl


def _before(day: str) -> str:
    return (date.fromisoformat(day) - timedelta(days=1)).isoformat()


def _span_clause(ask: _Ask, rest: str, clause: dict[str, Any]) -> None:
    """A clause on a span. fes2's `a..b` holds the whole of ``b`` and its `end`
    is compared with the end of the unit named, so a bound is moved by a day."""
    op = clause["op"]
    args = clause.get("args") or [clause.get("value")]
    read = [None if "T" in str(a) else _span(a) for a in args]
    if None in read or op == "in":
        raise unsupported("a time here is a year, a month or a day, one at a time")
    first, last = read[0], read[-1]
    assert first is not None and last is not None
    stop = last[0] if len(read) == 2 else first[1]
    if rest == "start":
        ask.add("temporal.start", op, first[0])
    elif rest == "end":
        ask.add("temporal.end", op, _before(first[0]))
        ask.add("temporal.end_open", "=", "false")
    elif op == "overlaps":
        ask.add("temporal", "overlaps", f"{first[0]}..{_before(stop)}")
    elif op == "before":
        ask.add("temporal.end", "<=", _before(first[0]))
    elif op == "after":
        ask.add("temporal.start", ">=", first[1])
    else:  # during
        ask.add("temporal.start", ">=", first[0])
        ask.add("temporal.end", "<=", _before(stop))
