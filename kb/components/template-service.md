---
id: template-service
title: Template Service
type: component
tags:
- core
- templates
kind: service
path: pyrite/services/template_service.py
owner: core
---

Manages user-defined markdown templates that scaffold new KB entries. Templates are stored as markdown files with YAML frontmatter in `_templates/` within each KB directory.

`TemplateService` (`pyrite/services/template_service.py`) provides `list_templates`, `get_template`, and `render_template` only; preset template provisioning happens when a new KB is created through `KBRegistryService.add_kb` (`pyrite/services/kb_registry_service.py`) and `pyrite init` (`pyrite/cli/init_command.py`). Built-in variables substituted during rendering are defined by `BUILTIN_VARIABLES` in `pyrite/services/template_service.py` (`date`, `datetime`, `title`, `kb`, `author`).

## Related

- [[map-registry-config-and-state]] — topic map for registry, config, and state rules
- [[kb-registry-service]] — provisions plugin presets during `add_kb`
