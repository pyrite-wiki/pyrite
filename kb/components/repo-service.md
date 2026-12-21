---
id: repo-service
title: Repo Service
type: component
kind: service
path: pyrite/services/repo_service.py
owner: core
tags:
- core
- service
---

Multi-repository management service. `RepoService` orchestrates `GitService`, `PyriteDB`, and `PyriteConfig` for subscribed git repositories and their discovered KBs. Repository subscriptions are stored as database rows (read via `self.db.list_repos()` and `self.db.get_repo()`), not `config.yaml` entries.

For the registry/config ownership rules, see [[map-registry-config-and-state]] (`kb/maps/registry-config-and-state.md`).

## Methods (`pyrite/services/repo_service.py`)

- `subscribe(...)` — clone and subscribe to a remote repository, storing its row in the database
- `fork_and_subscribe(remote_url)` — fork a remote repository and subscribe to it
- `sync(repo_name)` — pull updates and sync subscribed repositories
- `unsubscribe(repo_name, delete_files)` — remove a repository subscription (and optionally its local files)
- `create_pr(...)` — create a pull request from a repository workspace
- `list_repos(user_id)` / `get_repo(name)` — read repository subscription rows from `PyriteDB`
- `get_repo_status(repo_name)` — report repository git/sync status
- `discover_kbs(repo_path)` — discover `kb.yaml` KBs inside a repository checkout

## Consumers

- `pyrite/cli/repo_commands.py`
- `pyrite/admin_cli.py`
- `pyrite/server/api.py`
- `pyrite/server/mcp_server.py`

## Related

- [[map-registry-config-and-state]] — topic map for registry, config, and state rules
- [[kb-registry-service]] — KB registration lifecycle
