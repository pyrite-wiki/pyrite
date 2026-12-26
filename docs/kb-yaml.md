# `kb.yaml` reference

A KB's `kb.yaml`, at the root of its folder, names the KB and declares its
entry types, their fields, and how entries are checked and filed. Pyrite reads
it and never writes it. This page lists every key Pyrite reads;
`tests/test_doc_kb_yaml.py` fails when the code reads a key this page has no
row for, or this page has a row for a key nothing reads.

A `kb.yaml` that cannot be loaded stops only its own KB: see "A KB whose files
cannot be read" in [JSON contracts](json-contracts.md).

```yaml
name: legal-research
description: Cases and the parties to them.
kb_type: generic
types:
  case:
    description: Legal case or proceeding
    subdirectory: cases
    fields:
      jurisdiction:
        type: select
        options: [federal, state, international]
      filing_date:
        type: date
validation:
  enforce: true
```

## Top-level keys

| Key | Type | Default | What it does |
|---|---|---|---|
| `name` | string | the folder's name | The KB's name when `pyrite kb discover` registers the folder. |
| `description` | string | `""` | The KB's description when `pyrite kb discover` registers the folder. |
| `kb_type` | string | `generic` | The KB type `pyrite kb discover` registers it with; plugin validators for that type run on its entries. A KB already registered keeps the type in `config.yaml`. |
| `types` | mapping | none | Entry types, by name; see [Type keys](#type-keys). Once any type is declared, a create of a type not declared is refused (`UNDECLARED_TYPE`) unless the caller passes `--allow-undeclared`. A type mapped to anything but a mapping is declared with all defaults. |
| `policies` | mapping | `{}` | KB-wide policies; see [Policies](#policies). |
| `validation` | mapping | `{}` | How strictly entries are checked; see [Validation](#validation). |
| `schema_version` | integer | `0` | Shown by `pyrite schema diff`; nothing else reads it. A type's own `version` is what migrations use. |
| `guidelines` | mapping or string | `{}` | Guidance for writers, merged over Pyrite's own and shown by `pyrite orient` and the agent schema. A string is read as `{general: <string>}`. |
| `goals` | mapping or string | `{}` | What the KB is for, shown with `guidelines`. A string is read as `{general: <string>}`. |
| `evaluation_rubric` | list | `[]` | Criteria for judging an entry. A string item is for judgment only; a mapping item has `text` and may name a `checker` (with `params`, `covered_by` and `action: warn` or `fail`) that `pyrite qa` runs. |
| `rubric_action` | `fail` or `warn` | `fail` | Whether a named checker's finding is a failure or a warning in `pyrite qa`; a rubric item's own `action` overrides it. Any other value is reported as a `config_error` and read as `fail`. |

### Policies

| Key | Type | Default | What it does |
|---|---|---|---|
| `minimum_sources` | integer | `0` | An entry with fewer `sources` gets a warning (never an error). |

## Type keys

Under `types: {<name>: ...}`. A type's `ai_instructions`, `field_descriptions`,
`display` and `field_aliases` are merged over the core type's and the plugin's
(`kb.yaml` wins), so a KB can adjust a built-in or plugin type without
redeclaring it.

| Key | Type | Default | What it does |
|---|---|---|---|
| `description` | string | `""` | What the type is for, shown in the schema. |
| `required` | list of names | `[title]` | Fields a write must give a non-empty value; a missing one is refused (`SCHEMA_VIOLATION`). |
| `optional` | list of names | `[]` | More fields the type declares without typing them: a write may set them. |
| `subdirectory` | string | the type's default folder | The folder entries are written to; see [Where an entry is filed](#where-an-entry-is-filed). |
| `file_pattern` | string | `<id>.md` | The file name a create writes; see [Where an entry is filed](#where-an-entry-is-filed). |
| `fields` | mapping | `{}` | Typed fields, by name; see [Field keys](#field-keys). A field named like a reserved key (`id`, `type`, `title`, ...) is dropped with a log warning. |
| `protocols` | list | `[]` | Protocols the type implements: `assignable`, `temporal`, `locatable`, `statusable`, `prioritizable`, `parentable` (`pyrite protocol list`). The index copies their fields into its columns, and `pyrite schema validate` reports a protocol whose fields the type lacks. |
| `layout` | string | `""` | Echoed in the type's schema output; nothing else reads it. |
| `ai_instructions` | string | `""` | Instructions for an agent writing this type, in the agent schema and `pyrite orient`. |
| `field_descriptions` | mapping | `{}` | `{field: text}`, describing fields in the agent schema and the REST type listing. |
| `display` | mapping | `{}` | Display hints merged over the core and plugin ones; core types set `icon` and `layout`. |
| `version` | integer | `0` | The type's schema version. A write stamps it into the entry as `_schema_version`; an entry behind it is upgraded by the registered migrations on read and by `pyrite schema migrate`. |
| `guidelines` | string | `""` | Guidance for this type, shown with the KB's. |
| `goals` | string | `""` | Goals for this type, shown with the KB's. |
| `evaluation_rubric` | list | `[]` | Criteria for this type, as the top-level `evaluation_rubric`. |
| `settled_statuses` | list of names | the plugin's | Statuses that count as settled. `[]` clears the plugin's set; any other shape is ignored and reported by `pyrite qa validate` as a `config_error`; a name not among the type's `status` options is a warning. What `pyrite qa duplicates` does with it is in [JSON contracts](json-contracts.md), "QA duplicate candidates". |
| `edge_type` | boolean | `false` | The type is an edge between two entries, named by its `endpoints`. |
| `endpoints` | mapping | `{}` | `{role: {field, accepts}}` for an `edge_type`; see [Endpoint keys](#endpoint-keys). |
| `state_machine` | mapping | Pyrite's task workflow | The type's own workflow (`states`, `initial`, `field`, `transitions`), which task transitions are checked against. |
| `field_aliases` | mapping | `{}` | `{alias: target}`: a file that spells a field `alias` is read as `target`. A malformed map is ignored and reported by `pyrite schema validate`. |

### Endpoint keys

Under `endpoints: {<role>: ...}`. An entry of an `edge_type` with an endpoint
field empty is refused (`edge_endpoint_required`); the index records each
endpoint, by role, with the entry it names.

| Key | Type | Default | What it does |
|---|---|---|---|
| `field` | string | `""` | The entry field that names the endpoint entry. |
| `accepts` | list of types | `[]` | The entry types the endpoint is meant to name. |

## Field keys

Under `fields: {<name>: ...}`.

| Key | Type | Default | What it does |
|---|---|---|---|
| `type` | field type | `text` | One of the [field types](#field-types). |
| `required` | boolean | `false` | A write must give the field a non-empty value. |
| `since_version` | integer | none | With `required`, an entry whose `_schema_version` is older than this gets a warning instead of a refusal. |
| `default` | any | none | What a create writes when the caller gave no value. |
| `description` | string | `""` | What the field holds, in the schema. |
| `options` | list | `[]` | The allowed values of a `select`, `multi-select` or `list` field; see [Validation](#validation). |
| `values` | list | `[]` | An alias of `options`. When both are given, `options` wins and `pyrite schema validate` reports the conflict. |
| `items` | mapping | `{}` | For a `list`: what each element is, e.g. `{type: text}`; `items: {options: [...]}` (or `values:`) constrains the elements. |
| `allow_other` | boolean | `false` | A value not in `options` is a warning, never a refusal. |
| `format` | string | none | Kept in the field's schema output; nothing checks it. For a date check, use a `format` rule under [Validation](#validation). |
| `min_length` | integer | none | Kept in the field's schema output; nothing checks it. |
| `max_length` | integer | none | Kept in the field's schema output; nothing checks it. |
| `min` | number | none | The smallest a `number` may be (`field_range`). |
| `max` | number | none | The largest a `number` may be (`field_range`). |
| `target_type` | string | none | For an `object-ref`: the entry type it names, recorded with the reference in the index. |

### Field types

| Type | Holds |
|---|---|
| `text` | a string |
| `number` | a number |
| `date` | a date, `YYYY-MM-DD` |
| `datetime` | a date and time, ISO 8601 |
| `checkbox` | `true` or `false` |
| `select` | one of `options` |
| `multi-select` | a list of `options` |
| `object-ref` | the id of another entry (`[[id]]` or `id`) |
| `list` | a list, of `items` |
| `tags` | a list of tags |

## Where an entry is filed

A create writes `<subdirectory>/<file name>` inside the KB.

**`subdirectory`.** Not given: the type's default folder (a core type's own,
such as `people/`, or the owning plugin's). `""`: the KB's root. A path:
that folder, which may name fields of the entry, as `{phase}` in
`stages/{phase}`; a value is lowercased with spaces as `-`, and a field with
no value is `_unknown`. A type declared only in `kb.yaml` without a
`subdirectory` is filed at the root.

**`file_pattern`.** Not given: `<id>.md`. Otherwise the pattern's placeholders
are filled from the entry:

- `{id}` and `{slug}`: the entry's id;
- `{title}`: the title, as an id would spell it;
- `{date}`: the entry's `date` (a type declared only in `kb.yaml` reads it from
  its fields);
- `{type}`: the entry type;
- `{<field>}`: any other field of the entry, by a plain name, with an optional
  format spec, as `{adr_number:04d}`.

A placeholder whose value is missing, empty, blank or starts with `.` makes the
create use `<id>.md` instead. These are refused (`VALIDATION_FAILED`), and no
file is written: a placeholder that is not a plain field name (`{0}`,
`{title.upper}`), a private or non-data field, a format spec the value cannot
take (`:03d` on a string), a NUL byte, a name over 200 bytes, a path
separator, or a name that is `.` or `..`.

The file name is chosen once. Renaming an entry of a `file_pattern` type
changes its `id:` and keeps its file name.

**Worked example.** This `kb.yaml`, for a KB named `team`:

<!-- worked-example: kb.yaml -->
```yaml
name: team
types:
  meeting:
    description: A team meeting
    subdirectory: meetings
    file_pattern: "{date}--{slug}.md"
    fields:
      date:
        type: date
        required: true
```

and this command:

<!-- worked-example: command -->
```bash
pyrite create -k team -t meeting --title "Kickoff" -f date=2026-11-12
```

write the entry `kickoff` to this file, relative to the KB's folder:

<!-- worked-example: file -->
```text
meetings/2026-11-12--kickoff.md
```

## Validation

Every write is checked against the type's declaration, and so are
`pyrite schema validate` and `pyrite qa validate`. A finding is an error, which
refuses a write (`SCHEMA_VIOLATION`), or a warning, which the write reports
and makes anyway.

- A missing `required` field is always an error (a warning only under
  `since_version`).
- A value off a declared list (a field's `options`, `values` or
  `items.options`, or a rule's `enum`) is an error by default:
  `validation.enforce_enums: false` makes it a warning. `allow_other: true`
  on the field makes it a warning either way. An update that leaves a value
  already off the list unchanged still succeeds and reports it, and
  `pyrite index health` lists every off-list value under `off_list_values`.
- Every other check (a value of the wrong type, a number outside `min`/`max`,
  a `range` or `format` rule, an entry of a type not in `types` on a file
  already on disk; a create of one is refused, see `types`) is a warning by
  default:
  `validation.enforce: true` makes it an error.

| Key | Type | Default | What it does |
|---|---|---|---|
| `enforce` | boolean | `false` | Type, `min`/`max`, `range`, `format` and unknown-type findings are errors, not warnings. |
| `enforce_enums` | boolean | `true` | Off-list values are errors; `false` makes them warnings. |
| `rules` | list | `[]` | Extra checks on one field each; see [Rule keys](#rule-keys). |

### Rule keys

Each item of `validation.rules` names a `field` and one check. A rule on a
field the entry does not have is skipped.

| Key | Type | Default | What it does |
|---|---|---|---|
| `field` | string | none | The field the rule checks. |
| `range` | `[low, high]` | none | The value, read as an integer, must be between `low` and `high`. |
| `format` | `ISO8601` | none | A string value must be a date, `YYYY-MM-DD`. |
| `enum` | list | none | The value must be one of the list, as `options`. |

```yaml
name: survey
types:
  response:
    fields:
      score:
        type: number
      answered:
        type: date
      channel:
        type: text
validation:
  enforce: true
  enforce_enums: false
  rules:
    - field: score
      range: [1, 5]
    - field: answered
      format: ISO8601
    - field: channel
      enum: [email, phone, web]
```

## Types a removed extension owned

A KB still holding entries of a type a removed extension declared (the cascade
extension's `timeline_event`, for one) gets a notice in `pyrite orient`
(`notices`) and `pyrite index health` (`removed_extensions`). Declaring those
types under `types:` makes them the KB's own, and the notice no longer lists
them. A KB whose `kb_type` itself belonged to the extension (`cascade-*`)
keeps its notice whatever it declares; change the `kb_type` to clear it. See
[Upgrading](upgrading.md), step 4.
