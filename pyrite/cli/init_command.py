"""
Headless KB init command.

Creates a new knowledge base from a template with zero prompts.
"""

import copy
import logging
from pathlib import Path
from typing import Any

import typer

from ..models.task import TASK_KB_PRESET, TASK_STATUSES
from .output import cli_console, emit, markup_line, path_line, validate_output_format

logger = logging.getLogger(__name__)

console = cli_console()


def _format_output(data: dict, fmt: str) -> str | None:
    from .output import format_output

    return format_output(data, fmt)


# Built-in templates (no extension install required)
BUILTIN_TEMPLATES = {
    "software": {
        "name": "my-project",
        "description": "Software team knowledge base with ADRs, design docs, standards, components, backlog, and runbooks",
        "types": {
            "adr": {
                "description": "Architecture Decision Record",
                "required": ["title"],
                "optional": ["adr_number", "status", "deciders", "date", "superseded_by"],
                "subdirectory": "adrs/",
                "fields": {
                    "status": {
                        "type": "select",
                        "options": ["proposed", "accepted", "rejected", "deprecated", "superseded"],
                    }
                },
            },
            "design_doc": {
                "description": "Design document or specification",
                "required": ["title"],
                "optional": ["status", "reviewers", "date", "author", "url"],
                "subdirectory": "designs/",
                "fields": {
                    "status": {
                        "type": "select",
                        "options": [
                            "draft",
                            "review",
                            "approved",
                            "implemented",
                            "obsolete",
                            "active",
                        ],
                    }
                },
            },
            "standard": {
                "description": "Coding standard or convention",
                "required": ["title"],
                "optional": ["category", "enforced"],
                "subdirectory": "standards/",
                "fields": {
                    "category": {
                        "type": "select",
                        "options": [
                            "coding",
                            "testing",
                            "api",
                            "git",
                            "documentation",
                            "security",
                            "deployment",
                        ],
                    }
                },
            },
            "programmatic_validation": {
                "description": "Automated check with verifiable pass/fail criteria",
                "required": ["title"],
                "optional": ["category", "check_command", "pass_criteria"],
                "subdirectory": "validations/",
                "fields": {
                    "category": {
                        "type": "select",
                        "options": [
                            "coding",
                            "testing",
                            "api",
                            "git",
                            "documentation",
                            "security",
                            "deployment",
                        ],
                    }
                },
            },
            "development_convention": {
                "description": "Judgment-based guidance carried as context during work",
                "required": ["title"],
                "optional": ["category"],
                "subdirectory": "conventions/",
                "fields": {
                    "category": {
                        "type": "select",
                        "options": [
                            "coding",
                            "testing",
                            "api",
                            "git",
                            "documentation",
                            "security",
                            "deployment",
                        ],
                    }
                },
            },
            "component": {
                "description": "Module or service documentation",
                "required": ["title"],
                "optional": ["kind", "path", "owner", "dependencies"],
                "subdirectory": "components/",
                "fields": {
                    "kind": {
                        "type": "select",
                        "options": [
                            "module",
                            "service",
                            "package",
                            "library",
                            "cli",
                            "api",
                            "database",
                            "application",
                            "utility",
                            "endpoint",
                            "docs",
                        ],
                    }
                },
            },
            "backlog_item": {
                "description": "Feature, bug, or tech debt item",
                "required": ["title"],
                "optional": ["kind", "status", "priority", "assignee", "effort"],
                "subdirectory": "backlog/",
                "fields": {
                    "status": {
                        "type": "select",
                        "options": [
                            "proposed",
                            "planned",
                            "accepted",
                            "in_progress",
                            "review",
                            "done",
                            "retired",
                            "deferred",
                            "superseded",
                            "wont_do",
                        ],
                    },
                    "kind": {
                        "type": "select",
                        "options": [
                            "feature",
                            "bug",
                            "tech_debt",
                            "improvement",
                            "spike",
                            "enhancement",
                            "documentation",
                            "docs",
                            "task",
                            "epic",
                            "refactor",
                            "chore",
                            "process",
                        ],
                    },
                    "priority": {
                        "type": "select",
                        "options": ["critical", "high", "medium", "low"],
                    },
                    "effort": {"type": "select", "options": ["XS", "S", "M", "L", "XL"]},
                },
            },
            "runbook": {
                "description": "How-to guide or operational procedure",
                "required": ["title"],
                "optional": ["runbook_kind", "audience"],
                "subdirectory": "runbooks/",
                "fields": {
                    "runbook_kind": {
                        "type": "select",
                        "options": [
                            "howto",
                            "troubleshooting",
                            "setup",
                            "operations",
                            "onboarding",
                        ],
                    }
                },
            },
            "work_log": {
                "description": "Work session linked to a backlog item",
                "required": ["title"],
                "optional": ["item_id", "date", "decisions", "rejected", "open_questions"],
                "subdirectory": "work-logs/",
            },
            "milestone": {
                "description": "Project milestone for grouping backlog items",
                "required": ["title"],
                "optional": ["status"],
                "subdirectory": "milestones/",
                "fields": {
                    "status": {
                        "type": "select",
                        "options": ["open", "closed"],
                    }
                },
            },
            # #860: every template that ships task tooling must declare the
            # `task` type so `pyrite task create` works out of the box.
            "task": copy.deepcopy(TASK_KB_PRESET["types"]["task"]),
        },
        "policies": {"team_owned": True, "require_adr_number": True},
        # No rule enum on `status`: a rule applies to every type with the
        # field, and each type here has its own statuses. The software-kb
        # validator checks them per type only for a KB with
        # `kb_type: software`; `pyrite init -t software` registers it as
        # software when software-kb is installed (the plugin supplies this
        # preset, #1405), and as generic when it is not, so the per-type
        # fields above enforce the vocabulary either way.
        "validation": {
            "enforce": True,
            "rules": [],
        },
        "directories": [
            "adrs",
            "designs",
            "standards",
            "validations",
            "conventions",
            "components",
            "backlog",
            "runbooks",
            "work-logs",
            "milestones",
            "tasks",
        ],
    },
    "zettelkasten": {
        "name": "my-zettelkasten",
        "description": "Personal knowledge garden",
        "types": {
            "zettel": {
                "description": "Atomic knowledge note",
                "required": ["title"],
                "optional": ["zettel_type", "maturity", "source_ref", "processing_stage"],
                "subdirectory": "zettels/",
            },
            "literature_note": {
                "description": "Note capturing ideas from a source work",
                "required": ["title", "source_work"],
                "optional": ["author", "page_refs"],
                "subdirectory": "literature/",
            },
            # #860: same rule as the software template — declare the `task`
            # type so `pyrite task create` works in a fresh zettelkasten KB.
            "task": copy.deepcopy(TASK_KB_PRESET["types"]["task"]),
        },
        "policies": {"private": True, "single_author": True},
        "validation": {
            "enforce": True,
            "rules": [
                {"field": "zettel_type", "enum": ["fleeting", "literature", "permanent", "hub"]},
                {"field": "maturity", "enum": ["seed", "sapling", "evergreen"]},
                {
                    "field": "processing_stage",
                    "enum": ["capture", "elaborate", "question", "review", "connect"],
                },
            ],
        },
        "directories": ["zettels", "literature", "tasks"],
    },
    "research": {
        "name": "my-research",
        "description": "Research knowledge base",
        "types": {
            "note": {
                "description": "Research note",
                "required": ["title"],
                "optional": ["source_ref"],
                "subdirectory": "notes/",
            },
            "event": {
                "description": "Timeline event",
                "required": ["title", "date"],
                "optional": ["importance"],
                "subdirectory": "events/",
            },
            "person": {
                "description": "Person profile",
                "required": ["title"],
                "optional": ["role", "affiliations"],
                "subdirectory": "people/",
            },
            "organization": {
                "description": "Organization profile",
                "required": ["title"],
                "optional": ["org_type", "jurisdiction"],
                "subdirectory": "organizations/",
            },
            # #1384: a research KB needs a place for the works it cites, with
            # the same shape the intellectual-biography template already uses.
            "source": {
                "description": "Reference material",
                "required": ["title"],
                "optional": ["source_type", "author", "date", "url"],
                "subdirectory": "sources/",
            },
        },
        "policies": {},
        "validation": {"enforce": False},
        "directories": ["notes", "events", "people", "organizations", "sources"],
    },
    "intellectual-biography": {
        "name": "my-biography",
        "description": "Intellectual biography knowledge base for mapping a thinker's ideas, writings, and influence",
        "types": {
            "note": {
                "description": "Core concept or idea",
                "required": ["title"],
                "optional": ["source_ref"],
                "subdirectory": "notes/",
            },
            "writing": {
                "description": "Published work by the subject",
                "required": ["title"],
                "optional": ["writing_type", "date", "url"],
                "subdirectory": "writings/",
            },
            "era": {
                "description": "Biographical period",
                "required": ["title"],
                "optional": ["date_range"],
                "subdirectory": "eras/",
            },
            "event": {
                "description": "Key moment or milestone",
                "required": ["title"],
                "optional": ["date", "importance"],
                "subdirectory": "events/",
            },
            "person": {
                "description": "People in the subject's network",
                "required": ["title"],
                "optional": ["role", "affiliations"],
                "subdirectory": "people/",
            },
            "source": {
                "description": "Reference material",
                "required": ["title"],
                "optional": ["source_type", "author", "date", "url"],
                "subdirectory": "sources/",
            },
            "organization": {
                "description": "Institutions involved",
                "required": ["title"],
                "optional": ["org_type", "jurisdiction"],
                "subdirectory": "organizations/",
            },
        },
        "policies": {},
        "validation": {
            "enforce": True,
            "rules": [
                {
                    "field": "writing_type",
                    "enum": ["book", "paper", "talk", "blog-post", "report"],
                },
                {
                    "field": "source_type",
                    "enum": ["book", "paper", "article", "documentary", "interview"],
                },
            ],
        },
        "directories": [
            "notes",
            "writings",
            "eras",
            "events",
            "people",
            "sources",
            "organizations",
        ],
    },
    "movement": {
        "name": "my-movement",
        "description": "Movement knowledge base for mapping a school of thought, its practices, and participants",
        "types": {
            "note": {
                "description": "Core concept or idea",
                "required": ["title"],
                "optional": ["source_ref"],
                "subdirectory": "notes/",
            },
            "writing": {
                "description": "Published work by movement participants",
                "required": ["title"],
                "optional": ["writing_type", "date", "url"],
                "subdirectory": "writings/",
            },
            "era": {
                "description": "Movement period or phase",
                "required": ["title"],
                "optional": ["date_range"],
                "subdirectory": "eras/",
            },
            "event": {
                "description": "Key moment or milestone",
                "required": ["title"],
                "optional": ["date", "importance"],
                "subdirectory": "events/",
            },
            "person": {
                "description": "People in the movement",
                "required": ["title"],
                "optional": ["role", "affiliations"],
                "subdirectory": "people/",
            },
            "source": {
                "description": "Reference material",
                "required": ["title"],
                "optional": ["source_type", "author", "date", "url"],
                "subdirectory": "sources/",
            },
            "organization": {
                "description": "Institutions involved",
                "required": ["title"],
                "optional": ["org_type", "jurisdiction"],
                "subdirectory": "organizations/",
            },
            "practice": {
                "description": "Method, framework, or technique",
                "required": ["title"],
                "optional": ["origin", "status"],
                "subdirectory": "practices/",
                # A field enum, not a rule: a rule applies to every type with
                # the field, and an event's `status` is `confirmed` (#555).
                "fields": {
                    "status": {"type": "select", "options": ["active", "deprecated", "evolved"]},
                },
            },
        },
        "policies": {},
        "validation": {
            "enforce": True,
            "rules": [
                {
                    "field": "writing_type",
                    "enum": ["book", "paper", "talk", "blog-post", "report"],
                },
                {
                    "field": "source_type",
                    "enum": ["book", "paper", "article", "documentary", "interview"],
                },
            ],
        },
        "directories": [
            "notes",
            "writings",
            "eras",
            "events",
            "people",
            "sources",
            "organizations",
            "practices",
        ],
    },
    "empty": {
        "name": "my-kb",
        "description": "Empty knowledge base",
        "types": {},
        "policies": {},
        "validation": {"enforce": False},
        "directories": [],
    },
}


def _research_queue_template() -> dict:
    task_type = copy.deepcopy(TASK_KB_PRESET["types"]["task"])
    for opt in ("target_kb", "question", "sources_wanted"):
        if opt not in task_type.setdefault("optional", []):
            task_type["optional"].append(opt)
    task_type["fields"] = {
        "target_kb": {
            "type": "text",
            "description": "Knowledge base the research writes into",
        },
        "question": {
            "type": "text",
            "description": "Specific research question to answer",
        },
        "sources_wanted": {
            "type": "list",
            "description": "Types or locations of sources to consult",
        },
    }
    task_type["field_descriptions"] = {
        "target_kb": "Knowledge base the research writes into",
        "question": "Specific research question to answer",
        "sources_wanted": "Types or locations of sources to consult",
    }
    task_type["ai_instructions"] = (
        "Write tickets that an agent can work autonomously: specify target_kb, "
        "the concrete research question to answer, and what sources to consult."
    )
    task_type["guidelines"] = (
        "When spawning follow-up research tasks, link them to the originating "
        "ticket (e.g. via follows link or parent) so the research lineage is traceable."
    )
    return {
        "name": "my-research-queue",
        "description": "Research queue knowledge base for tracking research tasks and tickets",
        "types": {
            "task": task_type,
        },
        "policies": {
            "enforce_workflow": True,
        },
        "validation": {
            "enforce": True,
            "rules": [
                {
                    "field": "status",
                    "enum": list(TASK_STATUSES),
                },
                {"field": "priority", "range": [1, 10]},
            ],
        },
        "directories": ["tasks"],
    }


BUILTIN_TEMPLATES["research-queue"] = _research_queue_template()


def available_templates() -> list[str]:
    """All template names accepted by init_kb: built-in templates plus registry presets."""
    templates = set(BUILTIN_TEMPLATES.keys())
    try:
        from ..plugins import get_registry

        templates.update(get_registry().get_all_kb_presets().keys())
    except Exception:
        pass
    return sorted(templates)


def resolve_template(template: str) -> dict | None:
    """Resolve a template name against plugin presets first, then built-in templates."""
    try:
        from ..plugins import get_registry

        plugin_presets = get_registry().get_all_kb_presets()
        if template in plugin_presets:
            return plugin_presets[template]
    except Exception:
        logger.warning("Failed to load plugin presets for template '%s'", template, exc_info=True)

    if template in BUILTIN_TEMPLATES:
        return BUILTIN_TEMPLATES[template]

    return None


def plugin_kb_type_for_template(template: str) -> str:
    """KB type a template registers with: the plugin's, else ``generic``.

    Mirrors ``resolve_template``: a plugin preset wins over a built-in of the
    same name, and registers with the KB type the plugin declares under that
    name (``get_kb_type_for_preset``). Built-in templates give ``generic``.
    """
    from ..plugins import get_registry

    registry = get_registry()
    if template not in registry.get_all_kb_presets():
        return "generic"
    return registry.get_kb_type_for_preset(template) or "generic"


def _template_help() -> str:
    return f"Template: {', '.join(available_templates())}"


def _say_if_software_kb_is_missing(template: str) -> None:
    """One line on stderr when the software template is made without the
    extension whose ``pyrite sw`` commands it is meant for (#1457). stderr, so
    the JSON or CSV document on stdout is unchanged; nothing when the
    extension is importable."""
    if template != "software":
        return
    import importlib.util

    if importlib.util.find_spec("pyrite_software_kb") is not None:
        return
    from ..utils.errors import extension_install_line

    typer.echo(
        "Note: the `pyrite sw` commands come from the software-kb extension, which is "
        f"not installed. {extension_install_line('software-kb')}",
        err=True,
    )


def _is_software_kb_yaml(data: dict[str, Any]) -> bool:
    """True if an existing ``kb.yaml`` describes a software KB (either with
    ``kb_type: software`` when software-kb is installed, or with the built-in
    software preset types when it is not)."""
    if data.get("kb_type") == "software":
        return True
    types = data.get("types")
    return isinstance(types, dict) and {"adr", "backlog_item", "component"} <= set(types)


def _apply_agents_md(target: Path, block: str) -> dict[str, Any]:
    """Write the project-memory block to ``target``, converting ``PyriteError`` into
    the structured ``agents_md`` sub-object so ``init`` can exit ``PARTIAL_EXIT`` (#1903)."""
    from ..exceptions import PyriteError
    from .agent_instructions import write_agents_md_block

    try:
        return write_agents_md_block(target, block)
    except PyriteError as exc:
        return {
            "status": "error",
            "path": str(target),
            "error_code": exc.error_code,
            "error": str(exc),
        }


def init_kb(
    template: str = typer.Option(
        ...,
        "--template",
        "-t",
        help=_template_help(),
    ),
    path: Path = typer.Option(..., "--path", "-p", help="Directory for the new KB"),
    name: str | None = typer.Option(
        None, "--name", "-n", help="KB name (defaults to directory name)"
    ),
    no_examples: bool = typer.Option(
        False,
        "--no-examples",
        help="Deprecated (removed in 0.28): accepted for compatibility; init creates no "
        "example entries",
    ),
    schema_file: Path | None = typer.Option(
        None, "--schema-file", help="Custom schema YAML file to use as preset override"
    ),
    agents_md: bool = typer.Option(
        False,
        "--agents-md",
        help="Create or append the Pyrite project-memory block to ./AGENTS.md in the current "
        "directory (software template only)",
    ),
    output_format: str = typer.Option(
        "json",
        "--format",
        callback=validate_output_format,
        help="Output format: json, rich, markdown, csv, csv-safe, yaml",
    ),
):
    """Initialize a new knowledge base from a template.

    Creates the directory structure, kb.yaml, registers the KB in config,
    and runs initial indexing. Zero interactive prompts.
    """
    from ..config import KBConfig, load_config, save_config
    from ..exceptions import UnsafeDestinationError
    from ..services.kb_service import KBService
    from ..utils.errors import cli_error_from
    from ..utils.no_follow import NoFollowWriter, no_link
    from ..utils.yaml import dump_yaml_text, load_yaml_file
    from .context import open_index_db

    if no_examples:
        typer.echo(
            "Warning: --no-examples is deprecated and does nothing; init creates no "
            "example entries. It will be removed in 0.28.",
            err=True,
        )

    if agents_md and (template != "software" or schema_file is not None):
        from ..utils.errors import cli_error

        cli_error(
            "--agents-md is only supported with --template software (without --schema-file).",
            output_format,
            error_code="VALIDATION_FAILED",
        )

    path = path.expanduser().resolve()
    kb_name = name or path.name
    from ..exceptions import ConfigError, KBNotFoundError
    from ..services.kb_names import refuse_non_plain_kb_name, refuse_reserved_kb_name

    config = load_config()
    try:
        # Whether the name is taken, not a read: `pyrite init` at a KB's own
        # path is how a KB whose folder is gone gets one back (#2403).
        existing = config.require_kb(kb_name, require_folder=False)
    except KBNotFoundError:
        existing = None
    if existing is not None and Path(existing.path).resolve() != path:
        from ..exceptions import KBAlreadyExistsError
        from ..utils.errors import cli_error_from

        conflict = KBAlreadyExistsError(f"KB '{kb_name}' already exists")
        cli_error_from(conflict, output_format)

    if schema_file is not None:
        from .context import input_file_or_exit

        input_file_or_exit(schema_file, "Schema file", output_format)

    # A link at kb.yaml (dangling or not) is refused, never followed or
    # taken for an existing KB: the one file init writes stays inside `path`.
    kb_yaml_path = path / "kb.yaml"
    try:
        no_link(kb_yaml_path)  # `path` is resolved: only a link at kb.yaml differs
    except UnsafeDestinationError as exc:
        cli_error_from(exc, output_format)

    # Idempotency: if kb.yaml exists, warn and return (still honor --agents-md
    # so re-running `init -t software --agents-md` is an idempotent no-op or
    # populates AGENTS.md for an already-initialized software KB, #1903).
    if kb_yaml_path.exists():
        # Without --agents-md the file is not read, exactly as before #1903: a
        # plain rerun answers `exists` with the CLI name, even over a kb.yaml
        # that does not load.
        effective_name = kb_name
        if agents_md:
            from ..exceptions import PyriteError
            from ..utils.yaml import read_kb_yaml

            try:
                # The one reader of a kb.yaml (#1547): a file that does not load is
                # KB_CONFIG_INVALID / KB_UNREADABLE, reported as init reports any error.
                existing_yaml = read_kb_yaml(path)
            except PyriteError as exc:
                cli_error_from(exc, output_format)
            raw_existing_name = existing_yaml.get("name")
            if isinstance(raw_existing_name, str) and raw_existing_name.strip():
                effective_name = raw_existing_name.strip()
            if not _is_software_kb_yaml(existing_yaml):
                from ..utils.errors import cli_error

                cli_error(
                    f"Existing KB '{effective_name}' is not a software KB; --agents-md is only "
                    "supported for software KBs.",
                    output_format,
                    error_code="VALIDATION_FAILED",
                )
        result: dict[str, Any] = {
            "status": "exists",
            "name": effective_name,
            "path": str(path),
            "message": "kb.yaml already exists",
        }
        agents_result: dict[str, Any] | None = None
        if agents_md:
            from .agent_instructions import render_software_agent_instructions

            block = render_software_agent_instructions(effective_name, path)
            agents_result = _apply_agents_md(Path.cwd() / "AGENTS.md", block)
            result["agents_md"] = agents_result
        formatted = _format_output(result, output_format)
        if formatted is not None:
            emit(formatted, output_format)
        else:
            console.print(
                path_line("[yellow]Warning:[/yellow] ", path, "/kb.yaml already exists. Skipping.")
            )
            if agents_result is not None and agents_result["status"] != "error":
                typer.echo(agents_result["message"])
        if agents_result is not None and agents_result["status"] == "error":
            from ..utils.errors import PARTIAL_EXIT

            emit(f"Could not update AGENTS.md: {agents_result['error']}", err=True)
            raise typer.Exit(PARTIAL_EXIT)
        return

    # An existing KB returns above before its name is judged: a KB written by
    # hand in config.yaml as `My Notes` must keep answering `exists`, as it did
    # before this check existed (#2287). Only a name that would be written now
    # is refused.
    try:
        refuse_reserved_kb_name(kb_name)
        refuse_non_plain_kb_name(kb_name)
    except ConfigError as exc:
        from ..utils.errors import cli_error

        cli_error(str(exc), output_format, error_code="INVALID_KB_NAME")

    # Resolve preset: try plugin presets first, fall back to built-in.
    # A preset supplied by a plugin registers with that plugin's KB type
    # (e.g. "software"), so the plugin's validators run on the new KB;
    # a built-in template, or one given via --schema-file, stays generic.
    preset = None
    kb_type = "generic"
    if schema_file is not None:
        preset = load_yaml_file(schema_file)
    else:
        preset = resolve_template(template)
        kb_type = plugin_kb_type_for_template(template)
        if preset is None:
            from ..utils.errors import cli_error

            available = ", ".join(available_templates())
            cli_error(
                f"Unknown template '{template}'.",
                output_format,
                error_code="UNKNOWN_TEMPLATE",
                suggestion=f"Available templates: {available}",
            )

    # Create directory structure
    path.mkdir(parents=True, exist_ok=True)
    for subdir in preset.get("directories", []):
        (path / subdir).mkdir(parents=True, exist_ok=True)

    # Write kb.yaml. A plugin preset's KB type goes into the file, not only
    # into this machine's registry: kb.yaml is what a clone has, and
    # `kb discover` reads the type from it (ADR-0039 amendment, #1861).
    kb_yaml_data: dict = {"name": kb_name}
    if kb_type != "generic":
        kb_yaml_data["kb_type"] = kb_type
    kb_yaml_data.update(
        {
            "description": preset.get("description", ""),
            "types": preset.get("types", {}),
            "policies": preset.get("policies", {}),
            "validation": preset.get("validation", {}),
        }
    )
    try:
        NoFollowWriter(path).put_text("kb.yaml", dump_yaml_text(kb_yaml_data))
    except UnsafeDestinationError as exc:
        cli_error_from(exc, output_format)

    # Register KB in config
    config = load_config()
    if config.get_kb(kb_name):
        # Already registered, skip
        pass
    else:
        kb_config = KBConfig(name=kb_name, path=path, kb_type=kb_type)
        kb_config.load_kb_yaml()
        config.add_kb(kb_config)
        save_config(config)

    # Index the KB
    entries_indexed = 0
    index_error: str | None = None
    db = None
    try:
        config = load_config()  # reload to get the newly added KB
        db = open_index_db(config)
        entries_indexed = KBService(config, db).index_kb(kb_name)
    except Exception as exc:
        logger.warning("Initial indexing failed for %s", kb_name, exc_info=True)
        index_error = str(exc) or type(exc).__name__
    finally:
        if db is not None:
            db.close()

    # Result
    type_names = list(preset.get("types", {}).keys())
    result = {
        "status": "created",
        "name": kb_name,
        "path": str(path),
        "template": template,
        "types": type_names,
        "entries_indexed": entries_indexed,
    }
    if index_error:
        result["indexing_error"] = index_error

    agent_instructions: dict[str, str] | None = None
    agents_md_result: dict[str, Any] | None = None
    if template == "software" and schema_file is None:
        from .agent_instructions import (
            AGENT_INSTRUCTIONS_DOCS_PATH,
            AGENT_INSTRUCTIONS_DOCS_URL,
            render_software_agent_instructions,
        )

        agent_instructions = {
            "docs_path": AGENT_INSTRUCTIONS_DOCS_PATH,
            "docs_url": AGENT_INSTRUCTIONS_DOCS_URL,
            "block": render_software_agent_instructions(kb_name, path),
        }
        result["agent_instructions"] = agent_instructions
        if agents_md:
            agents_md_result = _apply_agents_md(
                Path.cwd() / "AGENTS.md", agent_instructions["block"]
            )
            result["agents_md"] = agents_md_result

    formatted = _format_output(result, output_format)
    if formatted is not None:
        emit(formatted, output_format)
    else:
        console.print(markup_line("[green]Created KB:[/green] {}", kb_name))
        console.print(path_line("  Path: ", path))
        console.print(markup_line("  Template: {}", template))
        if type_names:
            console.print(markup_line("  Types: {}", ", ".join(type_names)))
        console.print(markup_line("  Entries indexed: {}", entries_indexed))
        if agents_md_result is not None and agents_md_result["status"] != "error":
            typer.echo("")
            typer.echo(agents_md_result["message"])
            if agent_instructions is not None:
                typer.echo(
                    f"Guide and developer skills: {agent_instructions['docs_path']} "
                    f"({agent_instructions['docs_url']})"
                )
        elif agent_instructions is not None:
            typer.echo("")
            typer.echo("Add this block to your repository's AGENTS.md (or CLAUDE.md / GEMINI.md):")
            typer.echo("")
            typer.echo(agent_instructions["block"])
            typer.echo("")
            typer.echo(
                f"Guide and developer skills: {agent_instructions['docs_path']} "
                f"({agent_instructions['docs_url']})"
            )

    _say_if_software_kb_is_missing(template)

    agents_md_error = (
        agents_md_result["error"]
        if agents_md_result is not None and agents_md_result["status"] == "error"
        else None
    )
    if index_error or agents_md_error:
        # The KB exists and is registered; indexing and/or AGENTS.md write failed (#526, #1903).
        from ..utils.errors import PARTIAL_EXIT

        if index_error:
            emit(
                f"KB '{kb_name}' was created, but its initial indexing failed: {index_error}\n"
                f"Run `pyrite index sync -k {kb_name}` to index it.",
                err=True,
            )
        if agents_md_error:
            emit(f"Could not update AGENTS.md: {agents_md_error}", err=True)
        raise typer.Exit(PARTIAL_EXIT)
