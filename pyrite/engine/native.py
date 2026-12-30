"""Pyrite's own engine: the contract over the files and the index in this process.

A facade. Each operation maps its JSON onto one call of ``KBService`` (or, for
search, ``SearchService``) and maps the answer back. The write path below is
the one ADR-0042 and ADR-0057 built; nothing here re-implements it.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from sqlalchemy.exc import SQLAlchemyError

from ..exceptions import (
    ConflictError,
    EntryExistsError,
    EntryNotFoundError,
    EntryUnreadableError,
    PyriteError,
    QuerySyntaxError,
    ValidationError,
    public_text,
)
from ..schema.kb_schema import plugin_validators
from ..schema.meta_ledger import (
    KB_META_KEY,
    after_boundary,
    ledger_name,
    ledger_names_in,
    meta_format_known,
    opted_in_at_all,
    parse_ledger,
    read_ledger,
)
from ..services import protocol_queries
from ..services.acting import acting_account, acting_as, local_process, read_grant
from ..services.hook_runner import HookRunner
from ..services.kb_service import KBService
from ..services.search_service import SearchService
from ..services.task_service import register_task_hooks
from ..storage.errors import storage_error_from
from ..storage.file_operations import Append, Remove, ReplaceBody, Set, Unset
from ..storage.index import content_hash
from ..storage.meta_append import append_records, copy_ledger, deleted_record, drop_ledger
from ..storage.repository import KBRepository
from ..utils.file_lock import NotInGitRepository, lock_dir_for
from ..utils.frontmatter import Frontmatter, split_frontmatter
from ..utils.json_utils import SafeEncoder
from ..utils.kb_files import KBFiles
from ..utils.yaml import load_yaml, read_kb_yaml
from .contract import OPERATIONS, Caller, claims, config_fault
from .records import to_link, to_record, without_native

_SORT = {
    "title": "title",
    "type": "entry_type",
    "created": "created_at",
    "updated": "updated_at",
    "importance": "importance",
    "date": "date",
}
_OPS: dict[str, Callable[..., Any]] = {"set": Set, "append": Append, "remove": Remove}
#: Keys of a search row that say how it was found, not what it is.
_FOUND = ("snippet", "rank", "rrf_score", "similarity", "distance", "legs")


class NativeEngine:
    """``plugins=False``: the engine never calls up. Core's own rules (a task's
    state machine) stay here; plugin hooks and validators are run above the
    line by ``host.Host``, the same way for either engine."""

    name = "native"

    def __init__(self, config: Any, db: Any, *, svc: KBService | None = None, plugins: bool = True):
        self._svc = svc or KBService(config, db)
        self._config = config
        self._db = db
        self._plugins = plugins
        if not plugins:
            self._svc.hook_runner = HookRunner(plugin_registry=None)
            register_task_hooks(self._svc.hook_runner)

    @classmethod
    def under(cls, service: KBService) -> NativeEngine:
        """The engine below a service a surface has already: its KBs, its index."""
        return cls(service.config, service.db, plugins=False)

    @classmethod
    def over(cls, kbs: Mapping[str, Path], scratch: Path, *, plugins: bool = True) -> NativeEngine:
        """An engine over KB folders alone: no config file, its index in ``scratch``."""
        from ..config import KBConfig, PyriteConfig, Settings
        from ..storage.database import PyriteDB
        from ..storage.index import IndexManager

        config = PyriteConfig(
            knowledge_bases=[
                KBConfig(name=name, path=path, kb_type=_kind_of(path)) for name, path in kbs.items()
            ],
            settings=Settings(index_path=scratch / "index.db", auto_embed=False),
        )
        db = PyriteDB(scratch / "index.db")
        IndexManager(db, config).index_all()
        return cls(config, db, plugins=plugins)

    def kb_names(self) -> list[str]:
        return [kb.name for kb in self._config.all_kbs()]

    def supports(self) -> Mapping[str, str]:
        return dict.fromkeys(OPERATIONS, "")

    def fault(self, kb: str) -> PyriteError | None:
        return config_fault(self._config.require_kb(kb))

    def close(self) -> None:
        self._db.close()

    def execute(self, op: str, params: dict[str, Any], caller: Caller) -> dict[str, Any]:
        method = getattr(self, "_" + op.replace(".", "_"))
        readable = caller.readable()
        # Below the line these four facts still travel in context variables
        # (ADR-0059 Context); this is the one place that binds them.
        with (
            local_process(caller.reach == "local"),
            acting_as(caller.acting),
            read_grant(lambda kb: readable is None or kb in readable),
            plugin_validators(self._plugins),
        ):
            try:
                answer: dict[str, Any] = method(params, None if readable is None else set(readable))
            except (sqlite3.Error, SQLAlchemyError) as exc:
                # No driver's exception crosses the line (ADR-0058 decision 3).
                raise storage_error_from(exc) from exc
            except QuerySyntaxError as exc:
                # Nor its sentence about a query, which names the driver's parser.
                said = str(exc).replace(f": {exc.__cause__}", "")
                raise QuerySyntaxError(said, suggestion=exc.suggestion) from exc
        return answer

    # -- kb ---------------------------------------------------------------

    def _kb_list(self, p: dict[str, Any], _: Any) -> dict[str, Any]:
        out = []
        for name in p["kb"]:
            kb = self._config.require_kb(name)
            out.append(
                {
                    "name": name,
                    "type": kb.kb_type,
                    "description": kb.description or "",
                    "read_only": bool(kb.read_only),
                    "entries": self._svc.count_entries(kb_name=name),
                }
            )
        return {"kbs": out}

    def _kb_schema(self, p: dict[str, Any], _: Any) -> dict[str, Any]:
        kb = self._config.require_kb(p["kb"])
        held = self._svc.get_distinct_types(kb_name=kb.name)
        types = {}
        for name, bound in protocol_queries.kb_bindings(kb, held).items():
            types[name] = {
                "fields": {
                    f: getattr(s, "field_type", None) or "text"
                    for f, s in kb.kb_schema.type_fields(name).items()
                },
                "slots": [
                    {"protocol": b.protocol, "origin": b.origin, "slots": b.to_dict()}
                    for b in bound.bindings
                ],
                "satisfies": sorted(bound.satisfied),
                "findings": bound.findings,
            }
        relations = protocol_queries.relations(self._config, [kb.name])
        return {"types": types, "relations": relations.to_dict()}

    # -- entry ------------------------------------------------------------

    def _root(self, kb: str) -> str:
        return str(self._config.require_kb(kb).path)

    def _record(
        self, row: Mapping[str, Any], written: Mapping[str, Any] | None = None
    ) -> dict[str, Any]:
        return to_record(row, root=self._root(row["kb_name"]), written=written)

    def _read(self, entry_id: str, kb: str) -> dict[str, Any]:
        """The entry's record with the fields its file has, no more and no less."""
        row = self._get(entry_id, kb)
        raw = self._bytes(row)
        if content_hash(raw) != row["content_hash"]:  # written between the two reads
            row = self._get(entry_id, kb)
            raw = self._bytes(row)
        return self._record(row, _written_fields(raw.decode("utf-8")))

    def _bytes(self, row: Mapping[str, Any]) -> bytes:
        raw = KBFiles(Path(self._root(row["kb_name"]))).read_bytes(Path(row["file_path"]))
        if raw is None:  # taken away since the row was read
            raise EntryNotFoundError(f"Entry '{row['id']}' not found")
        return raw

    def _get(self, entry_id: str, kb: str) -> dict[str, Any]:
        row = self._svc._read_entry(entry_id, kb)
        if row is None:
            raise EntryNotFoundError(f"Entry '{entry_id}' not found")
        return row

    def _entry_get(self, p: dict[str, Any], readable: Any) -> dict[str, Any]:
        out: dict[str, Any] = {"entry": self._read(p["id"], p["kb"])}
        if p["links"]:
            out["links"] = self._index_links(
                {**p, "direction": "both", "origin": "wikilink"}, readable
            )
        return out

    def _entry_scan(self, p: dict[str, Any], _: Any) -> dict[str, Any]:
        kb = self._config.require_kb(p["kb"])
        repo = KBRepository(kb)
        root, files = kb.path, KBFiles(kb.path)
        paths = sorted(str(f.relative_to(root)) for f in repo.list_files())
        if p["after"]:
            paths = [path for path in paths if path > p["after"]]
        page = paths[: p["limit"]]
        entries, unreadable = [], []
        for path in page:
            try:
                file = root / path
                raw = files.read_bytes(file)
                if raw is None:  # taken away since the files were listed
                    continue
                entry = repo.load_entry_from_bytes(file, raw)
                row = self._svc._index_mgr.read_fields(
                    entry, kb.name, file, content_hash=content_hash(raw), row=None, refused=[]
                )
                record = self._record(row, _written_fields(raw.decode("utf-8")))
                entries.append(without_native(record))
            except (PyriteError, OSError, ValueError, TypeError):
                unreadable.append({"path": path, "error_code": EntryUnreadableError.error_code})
        more = len(paths) > len(page)
        return {
            "entries": entries,
            "unreadable": unreadable,
            "next": page[-1] if more and page else None,
        }

    def _written(self, result: Any, kb: str, dry_run: bool) -> dict[str, Any]:
        out: dict[str, Any] = {"changed": result.changed, "warnings": result.warnings}
        if dry_run and result.preview is not None:
            out["entry"] = _record_of_text(kb, result.preview)
            out["text"] = result.preview
        else:
            out["entry"] = self._read(result.entry.id, kb)
        for key in ("not_moved", "removed", "not_found"):
            if (value := getattr(result, key, None)) is not None:
                out[key] = value
        return out

    def _edited(self, result: Any, p: dict[str, Any]) -> dict[str, Any]:
        out = self._written(result, p["kb"], p["dry_run"])
        if result.changed and not p["dry_run"]:
            out["locked"] = result.locked
        return out

    def _entry_create(self, p: dict[str, Any], _: Any) -> dict[str, Any]:
        spec = {**p["fields"], "entry_type": p["type"], "body": p["body"]}
        if p["id"]:
            spec["id"] = p["id"]
        config = self._svc._writable_kb(p["kb"])

        def save(dry_run: bool) -> Any:
            return self._svc._prepare_and_save(
                p["kb"],
                config,
                dict(spec),
                allow_undeclared=bool(p.get("allow_undeclared")),
                dry_run=dry_run,
            )

        warned: list[str] = []
        if not p["dry_run"] and ledger_names_in(config.path):
            # Records of an entry whose file somebody removed by hand are not
            # the new one's (ADR-0055 3a.4).
            entry_id = save(dry_run=True).entry.id
            if self._records(config, entry_id):
                warned = self._ended(config, entry_id, "entry absent when re-created")
        out = self._written(save(p["dry_run"]), p["kb"], p["dry_run"])
        return {**out, "warnings": [*out["warnings"], *warned]}

    def _entry_edit(self, p: dict[str, Any], _: Any) -> dict[str, Any]:
        config = self._svc.require_kb(p["kb"])
        config.refuse_writes()
        result = self._svc._update(
            p["id"],
            p["kb"],
            {},
            ops=[_operation(op) for op in p["ops"]],
            restrict=True,
            expected_hash=p["if_hash"],
            dry_run=p["dry_run"],
        )
        return self._edited(result, p)

    def _guard(self, p: dict[str, Any]) -> None:
        held = self._get(p["id"], p["kb"]).get("content_hash")
        if p["if_hash"] is not None and p["if_hash"] != held:
            raise ConflictError(f"'{p['id']}' changed: its content_hash is not the one given")

    def _entry_delete(self, p: dict[str, Any], readable: Any) -> dict[str, Any]:
        config = self._svc.require_kb(p["kb"])
        config.refuse_writes()
        self._guard(p)
        if p["dry_run"]:
            if (entry := KBRepository(config).load(p["id"])) is not None:
                self._svc._refuse_ungoverned_task_removal(entry)
            return {"id": p["id"], "changed": True, "warnings": []}
        result = self._svc.delete_entry(p["id"], p["kb"], readable_kbs=readable)
        out = {"id": p["id"], "changed": result.deleted, **result.as_dict()}
        kept = self._has_ledger(config, p["id"])
        if result.deleted and (kept or opted_in_at_all(config.kb_schema)):
            # Its ledger stays, closed: who has the id next reads none of it
            # (ADR-0055 4.3). A KB that keeps no meta gets no file (decision 1).
            out["warnings"] = [*out["warnings"], *self._ended(config, p["id"], "entry deleted")]
        return out

    @staticmethod
    def _has_ledger(config: Any, *ids: str) -> bool:
        return not {ledger_name(i) for i in ids}.isdisjoint(ledger_names_in(config.path) or ())

    def _records(self, config: Any, entry_id: str) -> list[dict[str, Any]]:
        """The ledger's records about the entry that has this id now."""
        text = read_ledger(config.path, ledger_name(entry_id))
        return after_boundary(parse_ledger(text or "")[0])

    def _append(self, config: Any, entry_id: str, record: dict[str, Any]) -> dict[str, Any]:
        live = self._db.backend.entry_ids_folding_like(entry_id, config.name)
        root, schema = config.path, config.kb_schema
        return append_records(root, schema, entry_id, [record], live_ids=live)[0]

    def _ended(self, config: Any, entry_id: str, note: str) -> list[str]:
        """Append the deletion boundary. One that is refused is a warning: the
        entry is gone by now."""
        try:
            self._append(config, entry_id, deleted_record(acting_account() or "pyrite", note))
        except (PyriteError, OSError) as exc:
            why = public_text(exc, local=False)
            return [f"The ledger of '{entry_id}' does not say that it was deleted: {why}"]
        return []

    def _entry_rename(self, p: dict[str, Any], _: Any) -> dict[str, Any]:
        config, old, new = self._svc.require_kb(p["kb"]), p["id"], p["to"]
        config.refuse_writes()
        self._get(old, p["kb"])
        if new != old and self._svc._read_entry(new, p["kb"]) is not None:
            raise EntryExistsError(f"Entry '{new}' already exists in KB '{p['kb']}'")
        # The ledger under the new id, then the entry, then the old ledger
        # (ADR-0055 4.3): cut short, no record is lost.
        carries = new != old and self._has_ledger(config, old, new)
        if carries:
            if not meta_format_known(config.kb_schema):
                raise ValidationError("This KB's ledgers are of a format this Pyrite cannot move")
            self._svc.rename_entry(old, new, p["kb"], dry_run=True)
            copy_ledger(config.path, old, new)
        result = self._svc.rename_entry(old, new, p["kb"])
        skipped = [
            f"{f['path']} still names the old id: {f['reason']}"
            for f in [*result.get("files_skipped", []), *result.get("files_partial", [])]
        ]
        warned = result.pop("warnings", [])
        if carries:
            try:
                drop_ledger(config.path, old, copied_to=new)
            except (PyriteError, OSError) as exc:
                why = public_text(exc, local=False)
                warned.append(f"The ledger of '{old}' is still there: {why}")
        result |= {"warnings": warned} if warned else {}
        return {
            "id": new,
            "changed": bool(result["renamed"]),
            "warnings": [*warned, *skipped],
            "native": result,
        }

    def _entry_claim(self, p: dict[str, Any], _: Any) -> dict[str, Any]:
        self._svc.require_kb(p["kb"]).refuse_writes()
        row, held = self._get(p["id"], p["kb"]), self._read(p["id"], p["kb"])

        def judge(raw: bytes) -> bool:
            return claims(p, _written_fields(raw.decode()), content_hash(raw))

        def write(dry_run: bool) -> dict[str, Any]:
            result = self._svc._update(
                p["id"],
                p["kb"],
                {"status": p["to_status"], "assignee": p["holder"]},
                restrict=False,
                precondition=lambda _entry, _path, raw: judge(raw),
                dry_run=dry_run,
            )
            return self._edited(result, {**p, "dry_run": dry_run})

        # The index row is a second mutex, for processes that share an index
        # outside git. It has nothing to swap for a type that declares no status.
        unswappable = row.get("status") is None and p["from_status"] != "open"
        taken = not claims(p, held["fields"], held["content_hash"])
        if p["dry_run"] or unswappable or taken:
            return write(p["dry_run"])
        result = self._svc.claim_entry(
            p["id"],
            p["kb"],
            p["holder"],
            from_status=p["from_status"],
            to_status=p["to_status"],
            judge=judge,
        )
        if not result.get("claimed"):
            write(dry_run=True)  # raises what is wrong with the claim itself
            raise ConflictError(str(result.get("error") or f"'{p['id']}' could not be claimed"))
        out = {"entry": self._read(p["id"], p["kb"]), "changed": True, "warnings": []}
        return {**out, "locked": _locks(row["file_path"])}

    # -- index ------------------------------------------------------------

    def _view(self, p: dict[str, Any]) -> dict[str, Any]:
        """The KBs of a spanning call, as the services spell them."""
        kbs = p["kb"]
        return {"kb_name": kbs[0]} if len(kbs) == 1 else {"kb_names": set(kbs)}

    def _index_query(self, p: dict[str, Any], _: Any) -> dict[str, Any]:
        view = self._view(p)
        where = self._svc.protocol_query(self._clauses(p), None, **view)
        include = set(p["include"] or ("fields",))
        out: dict[str, Any] = {}
        if p["text"] is None:
            filters = {"where": where, "include_archived": p["archived"], **view}
            rows = self._svc.list_entries(
                sort_by=_SORT.get(p["sort"] or "updated", p["sort"]),
                sort_order=p["order"],
                limit=p["limit"],
                offset=p["offset"],
                # These warnings re-read every listed file; only a surface
                # that prints them asks (`native`).
                include_warnings="native" in include,
                **filters,
            )
            total: int | None = self._svc.count_entries(**filters)
            more = p["offset"] + len(rows) < (total or 0)
            notes = self._svc.protocol_notices(where, **view) if where else []
        else:
            notes = self._svc.protocol_notices(where, **view) if where else []
            answer = SearchService(self._db, settings=self._config.settings).search_response(
                p["text"],
                caller_wrote_query=True,
                entry_types=p["types"],
                exclude_types=p["exclude_types"],
                tags=p["tags"],
                include_archived=p["archived"],
                mode=p["mode"],
                limit=p["limit"] or 1,
                offset=p["offset"],
                where=where,
                warnings=notes,
                **view,
            )
            rows = answer.pop("results")
            if not p["limit"]:  # asked only for what goes with the hits
                answer["has_more"], rows = bool(rows), []
            total, more = None, answer.pop("has_more")
            notes = answer.pop("warnings", [])
            out["search"] = answer
        hits = [self._hit(row, include) for row in rows]
        return {"hits": hits, "total": total, "more": more, "notes": notes, **out}

    @staticmethod
    def _clauses(p: dict[str, Any]) -> list[Any] | None:
        """The clauses asked. A listing's filters are clauses too: the services'
        listing takes one type and one tag, and no type to leave out."""
        where = p["where"]
        clauses = [where] if isinstance(where, str | dict) else list(where or [])
        if p["text"] is None:
            if p["types"]:
                clauses.append({"path": "type", "op": "in", "args": p["types"]})
            clauses += [{"path": "type", "op": "!=", "value": t} for t in p["exclude_types"] or ()]
            clauses += [{"path": "tags", "op": "=", "value": t} for t in p["tags"] or ()]
        return clauses or None

    def _hit(self, row: dict[str, Any], include: set[str]) -> dict[str, Any]:
        found = {k: row.pop(k) for k in _FOUND if k in row}
        hit = self._record(row)
        if "native" not in include:
            hit = without_native(hit)
        for key in ("fields", "body"):
            if key not in include and "native" not in include:
                hit.pop(key, None)
        if found:
            hit["found"] = found
        return hit

    def _index_aggregate(self, p: dict[str, Any], _: Any) -> dict[str, Any]:
        view = self._view(p)
        query = self._svc.protocol_query(p["where"], p["agg"], **view)
        assert query is not None
        filters = {
            **view,
            "entry_types": p["types"],
            "exclude_types": p["exclude_types"],
            "tags": p["tags"],
            "include_archived": p["archived"],
        }
        if p["text"] is None:
            answer = self._svc.aggregate(query, **filters)
        else:
            answer = self._svc.aggregate_search(query, p["text"], mode=p["mode"], **filters)
        return {**answer, "notes": self._svc.protocol_notices(query, **view)}

    def _index_links(self, p: dict[str, Any], readable: Any) -> dict[str, Any]:
        if self._db.get_entry(p["id"], p["kb"]) is None:  # its file is not needed
            self._get(p["id"], p["kb"])
        out: dict[str, Any] = {"out": [], "in": []}
        scope = {"readable_kbs": readable, "link_origin": p["origin"]}
        if p["direction"] in ("out", "both"):
            rows = self._db.get_outlinks(p["id"], p["kb"], **scope)
            out["out"] = [to_link(_reference(r, p["kb"], readable)) for r in rows]
        if p["direction"] in ("in", "both"):
            rows = self._db.get_backlinks(p["id"], p["kb"], **scope)
            out["in"] = [to_link(r) for r in rows]
        return out

    def _index_tags(self, p: dict[str, Any], _: Any) -> dict[str, Any]:
        return {"tags": self._svc.get_tags(limit=p["limit"], **self._view(p))}

    def _index_sync(self, p: dict[str, Any], _: Any) -> dict[str, Any]:
        counts = {"added": 0, "updated": 0, "removed": 0}
        for kb in p["kb"]:
            result = self._svc.sync_index(kb)
            for key in counts:
                counts[key] += int(result.get(key) or 0)
        return counts

    def _index_health(self, p: dict[str, Any], _: Any) -> dict[str, Any]:
        files: list[tuple[str, str]] = []
        stale: list[str] = []
        left: list[str] = []  # no fault of the index: said, and still ok (ADR-0055)
        for kb in p["kb"]:
            if self.fault(kb) is not None:
                files.append((kb, "kb.yaml"))
                continue
            root = self._root(kb).rstrip("/") + "/"
            health = self._svc.check_index_health(kb)
            for file in [*health["unreadable_files"], *health["malformed_frontmatter"]]:
                files.append((kb, str(file["path"]).removeprefix(root)))
            for key in ("missing_files", "unindexed_files", "stale_entries", "content_changed"):
                stale += [f"{kb}: {key}: {len(health[key])}"] if health[key] else []
            for row in health.get("kb_meta", []):
                if row["finding"] == "ledger_without_entry":
                    left.append(f"{kb}: {row['finding']}: {row['name']}")
        sound = [kb for kb in p["kb"] if (kb, "kb.yaml") not in files]
        for kb, types in protocol_queries.behind(self._config, self._db, sound).items():
            stale.append(f"{kb}: other_slots: {', '.join(types)}")
        unreadable = [{"kb": kb, "path": path} for kb, path in files]
        ok = not files and not stale
        return {"ok": ok, "unreadable": unreadable, "stale": [*stale, *left]}

    # -- meta -------------------------------------------------------------

    def _meta_read(self, p: dict[str, Any], _: Any) -> dict[str, Any]:
        row = self._get(p["id"], p["kb"])
        records = self._records(self._config.require_kb(p["kb"]), p["id"])
        return {"records": records, "meta": row.get(KB_META_KEY)}

    def _meta_append(self, p: dict[str, Any], _: Any) -> dict[str, Any]:
        config = self._svc.require_kb(p["kb"])
        config.refuse_writes()
        self._get(p["id"], p["kb"])
        return {"record": self._append(config, p["id"], p["record"]), "warnings": []}


def _reference(row: dict[str, Any], kb: str, readable: Any) -> dict[str, Any]:
    """The far end of a derived edge of ``kb``. One out of the caller's reach is
    the text of its field, as one that no KB has is (ADR-0059)."""
    at = row["kb_name"]
    if row.get("origin", "wikilink") == "wikilink" or readable is None or at in readable:
        return row
    return {**row, "kb_name": kb, "id": f"{at}:{row['id']}", "resolved_in_kbs": []}


def _kind_of(root: Path) -> str:
    """The KB's type as its own ``kb.yaml`` says it, which picks its plugin. One
    that cannot be read is that KB's fault to report, not the others' to share."""
    try:
        return str(read_kb_yaml(root).get("kb_type") or "generic")
    except PyriteError:
        return "generic"


def _frontmatter(text: str) -> tuple[dict[str, Any], str]:
    split = split_frontmatter(text)
    if not isinstance(split, Frontmatter):
        return {}, text
    return json.loads(json.dumps(load_yaml(split.text) or {}, cls=SafeEncoder)), split.body


def _locks(path: str) -> bool:
    """Whether a write of this file is made under a lock (``publish_entry_text``)."""
    try:
        return lock_dir_for(path) is not None
    except NotInGitRepository:
        return False


def _written_fields(text: str) -> dict[str, Any]:
    """``metadata.k`` in a file is a second spelling of ``k`` (ADR-0051)."""
    fields, _ = _frontmatter(text)
    nested = fields.get("metadata")
    if isinstance(nested, dict):
        fields = {k: v for k, v in fields.items() if k != "metadata"}
        fields = {**{k: v for k, v in nested.items() if k not in fields}, **fields}
    return {k: v for k, v in fields.items() if k not in ("id", "type", "title")}


def _record_of_text(kb: str, text: str) -> dict[str, Any]:
    """The record a file holding ``text`` would read as."""
    fields, body = _frontmatter(text)
    return {
        "kb": kb,
        "id": fields.get("id"),
        "type": fields.get("type", "note"),
        "title": fields.get("title"),
        "path": None,
        "fields": _written_fields(text),
        "body": body.strip(),
        "content_hash": content_hash(text.encode()),
    }


def _operation(op: dict[str, Any]) -> Any:
    """One edit, its shape checked by the contract, as the file operation it means."""
    kind = op["op"]
    if kind == "body":
        return ReplaceBody(str(op["value"]))
    return Unset(op["field"]) if kind == "unset" else _OPS[kind](op["field"], op["value"])
