"""
Repo Service — High-level repository management.

Orchestrates GitService + DB + Config to implement subscribe, fork, sync,
and unsubscribe workflows. This is the main entry point for collaboration
operations.
"""

import logging
import os
import shutil
import sys
from pathlib import Path

from pyrite.utils.yaml import read_kb_yaml

from ..config import (
    ConfigError,
    KBConfig,
    KBType,
    PyriteConfig,
    auto_discover_kbs,
    check_config_save,
    save_config,
)
from ..exceptions import (
    PyriteError,
    RegistrationIncompleteError,
    RemoteNotAllowedError,
    public_text,
)
from ..github_auth import get_github_token
from ..storage.database import PyriteDB
from ..storage.index import IndexManager
from .credential_events import announce_kb_policy_change
from .git_service import GitService
from .kb_names import PLAIN_KB_NAME_RULE, is_plain_kb_name
from .undo_log import UndoKept, UndoLog
from .user_service import UserService

logger = logging.getLogger(__name__)

# The error codes a repo operation's refusal may show a caller, on REST
# (`detail.code`) and on the CLI alike. A result's `error_code` outside this
# set is an internal identifier and is replaced by the surface's default:
# naming internals to a caller is the same class of disclosure as naming
# paths. Documented in docs/json-contracts.md ("Repo endpoint errors").
PUBLIC_REPO_ERROR_CODES = frozenset(
    {
        "REPO_NOT_FOUND",
        "AUTH_REQUIRED",
        "BRANCH_NOT_FOUND",
        "PATH_EXISTS",
        "CLONE_TIMEOUT",
        "CLONE_FAILED",
        "INVALID_REQUEST",
        "SUBSCRIBE_FAILED",
        "FORK_FAILED",
        "SYNC_FAILED",
        "UNSUBSCRIBE_FAILED",
        "PR_FAILED",
        "GITHUB_NOT_CONNECTED",
        "KB_NAME_CONFLICT",
        "INVALID_KB_NAME",
        "REPO_NAME_CONFLICT",
        "REMOTE_NOT_ALLOWED",
        "REMOTE_REDIRECTED",
        "REMOTE_ADD_FAILED",
        "REGISTRATION_INCOMPLETE",
    }
)


class RepoService:
    """High-level repo operations for collaboration workflows."""

    def __init__(
        self,
        config: PyriteConfig,
        db: PyriteDB,
        git_service: GitService | None = None,
        user_service: UserService | None = None,
        github_token: str | None = None,
    ):
        self.config = config
        self.db = db
        self.git = git_service or GitService()
        self.user_service = user_service or UserService(db)
        self._github_token = github_token

    def _get_token(self) -> str | None:
        """The caller's GitHub token: the one injected for this caller, else,
        for the operator's own local process only, the token ``pyrite auth
        github-login`` stored for the CLI. A network caller with no token of
        its own gets none: the stored token is the operator's (ADR-0052 N2,
        D3), and an operator grant for network git is ``git_credentials``."""
        if self._github_token:
            return self._github_token
        from .acting import is_local_process

        return get_github_token() if is_local_process() else None

    def _current_user(self) -> dict:
        """Who the workspace rows are recorded for: the caller's own GitHub
        identity (by its own token), else, for the local process only, the
        operator's stored CLI token's; else the local sentinel. Never the
        operator's stored token for a network caller."""
        return self.user_service.get_current_user(
            token=self._github_token, proxy=self.config.settings.git_proxy
        )

    def subscribe(
        self,
        remote_url: str,
        name: str | None = None,
        branch: str = "main",
    ) -> dict:
        """
        Subscribe to a remote repo: clone, discover KBs, index with attribution.

        Returns dict with repo info and discovered KBs.
        """
        parsed = GitService.parse_github_url(remote_url)
        if not parsed:
            return {"success": False, "error": "Could not parse GitHub URL"}

        owner, repo_name = parsed
        result = self._clone_and_register(
            remote_url,
            name or f"{owner}/{repo_name}",
            depth=1,  # shallow for subscriptions
            branch=branch,
            read_only=True,  # Subscriptions are read-only
            workspace_role="subscriber",
        )
        if not result["success"]:
            return result
        result["entries_indexed"] = sum(
            self.db.count_entries(kb, include_archived=True) for kb in result["kbs"]
        )
        return result

    def fork_and_subscribe(self, remote_url: str) -> dict:
        """
        Fork a repo on GitHub, then subscribe to the fork.

        Returns dict with fork info.

        The fork is on the caller's GitHub account, which is not Pyrite's: a
        refusal or failure after GitHub answers with the fork leaves it there
        (maintainer decision 2026-11-28: report, never delete) and the answer
        names it, because it is recorded in the call's `UndoLog` as a host
        resource, which has no undo step. GitHub may answer with a fork that
        already existed, so the answer says the fork exists, not that this
        call made it. A refusal knowable before the host call (the fork's
        name, when the caller's login is known) is answered before it.
        """
        parsed = GitService.parse_github_url(remote_url)
        if not parsed:
            return {"success": False, "error": "Could not parse GitHub URL"}

        owner, repo_name = parsed
        refusal = self._refuse_remote(remote_url)
        if refusal:
            return refusal
        token = self._get_token()
        if not token:
            return {"success": False, "error": "GitHub authentication required for forking"}
        # Before the fork on GitHub, the clone and the index rows (#377).
        check_config_save(self.config)
        # Who the workspace row is for, resolved once; it also names the fork
        # before it is asked for, when the caller's login is known.
        user = self._current_user()
        refusal = self._refuse_known_fork_name(user, repo_name)
        if refusal:
            return refusal

        # Opened before the host call: the fork is recorded the moment GitHub
        # answers with it, so every answer after that names it.
        log = UndoLog(before_undo=("uncommitted index changes", self.db.session.rollback))
        success, fork_data = GitService.fork_repo(
            owner, repo_name, token, proxy=self.config.settings.git_proxy
        )
        if not success:
            return {"success": False, "error": fork_data.get("error", "Fork failed")}

        fork_clone_url = fork_data.get("clone_url", "")
        fork_full_name = fork_data.get("full_name", "")
        log.record_host(f"the fork {fork_full_name or f'of {owner}/{repo_name}'} on GitHub")

        if not fork_clone_url:
            return self._fork_failed(log, "Fork created but no clone URL returned")

        # Subscribe to our fork (full clone, not shallow — we need history),
        # linked to its upstream and with the upstream remote, all or nothing.
        upstream = f"{owner}/{repo_name}"
        try:
            result = self._clone_and_register(
                fork_clone_url,
                fork_full_name,
                depth=None,
                read_only=False,
                workspace_role="contributor",
                upstream=(upstream, remote_url),
                user=user,
                log=log,
            )
        except PyriteError as exc:
            # A refusal raised after the fork (a config save refused by
            # another writer, before or inside the unit): the same exception,
            # so its code, status and retryable stay its own, naming the fork.
            self._name_host_resources_on(log, exc)
            raise
        except Exception:
            # Everything local was undone (the unit answers a local remain as
            # incomplete), so nothing blocks a retry: a refusal, never a 500
            # that hides the fork. The cause is the operator's: logged.
            logger.exception("Forking %s failed after GitHub answered with the fork", upstream)
            return self._fork_failed(
                log, "The fork could not be registered; nothing was registered"
            )
        except BaseException:
            # An interrupt is re-raised unchanged (the unit undid the local
            # work); the operator's log still names the fork.
            for label in log.on_host:
                logger.warning("Fork interrupted: %s exists and was left in place", label)
            raise
        if not result["success"]:
            return self._naming_host_resources(log, result)

        result["is_fork"] = True
        result["upstream"] = upstream
        return result

    def scrub_workspace_remotes(self) -> int:
        """Remove embedded credentials from the remote URLs of every registered
        workspace (a clone made by an earlier version carries the token it was
        cloned with). Idempotent; returns the number of URLs rewritten. Run at
        server start and by the repo commands, so a workspace is clean without
        waiting for its next pull or push."""
        scrubbed = 0
        for repo in self.db.list_repos():
            local_path = Path(repo["local_path"])
            if local_path.exists():
                scrubbed += GitService.scrub_remote_credentials(local_path)
        return scrubbed

    def sync(self, repo_name: str | None = None) -> dict:
        """
        Sync repo(s): pull, detect changes, re-index changed files with attribution.

        ``repo_name=None`` -- and only None -- syncs every repo (the CLI's
        "all if omitted"). Any string, the empty one included, names one
        repo: an empty name from a request path is an unknown repo, never a
        request to sync all of them (P-R7).

        Returns dict with sync results.
        """
        if repo_name is not None:
            repos = [self.db.get_repo(name=repo_name)]
            repos = [r for r in repos if r]
        else:
            repos = self.db.list_repos()

        if not repos:
            return {"success": False, "error": "No repos found"}

        results = {}
        token = self._get_token()

        for repo in repos:
            name = repo["name"]
            local_path = Path(repo["local_path"])

            if not local_path.exists():
                results[name] = {"success": False, "error": "Path does not exist"}
                continue

            old_head = repo.get("last_synced_commit") or GitService.get_head_commit(local_path)

            # Pull
            pulled = GitService.pull(
                local_path,
                token=token,
                allowed_hosts=self.config.settings.git_allowed_hosts,
                credentials=self.config.settings.git_credentials,
                # The subscribed clone's own remote, configured when it was
                # registered: an unscoped git_credentials entry may serve it.
                registered_remote=True,
                proxy=self.config.settings.git_proxy,
            )
            if not pulled.ok:
                # Pyrite's sentence for a network caller, git's words for the
                # local process; the code says which outcome it was.
                results[name] = {
                    "success": False,
                    "error_code": pulled.code,
                    "error": pulled.shown(),
                }
                continue

            new_head = GitService.get_head_commit(local_path)

            if old_head == new_head:
                results[name] = {"success": True, "message": "Already up to date", "changes": 0}
                continue

            # Get changed files
            changed = GitService.get_changed_files(local_path, since_commit=old_head)

            # Re-index changed files per KB
            index_mgr = IndexManager(self.db, self.config)
            total_reindexed = 0
            unreadable_folders: list[dict[str, str]] = []

            # Find KBs in this repo
            kb_rows = self.db.get_kbs_for_repo(repo["id"])

            for kb_row in kb_rows:
                kb_name = kb_row["name"]
                kb_config = self.config.get_kb(kb_name)
                if not kb_config:
                    continue

                # Filter changed files that belong to this KB's subpath
                subpath = kb_row["repo_subpath"] or ""
                kb_changed = [f for f in changed if f.startswith(subpath)] if subpath else changed

                if kb_changed:
                    report: dict = {}
                    count = index_mgr.index_with_attribution(
                        kb_name, self.git, since_commit=old_head, report=report
                    )
                    total_reindexed += count
                    unreadable_folders.extend(report.get("unreadable_folders") or [])

            # Update synced state
            self.db.update_repo_synced(name, new_head)

            # HEAD moved: say what the sync found, in Pyrite's words (git's
            # own report goes to the local process only).
            files = "file" if len(changed) == 1 else "files"
            results[name] = {
                "success": True,
                "message": pulled.local_text()
                or f"Pulled new commits from the remote: {len(changed)} changed entry {files}",
                "changes": len(changed),
                "reindexed": total_reindexed,
                "unreadable_folders": unreadable_folders,
            }

        return {"success": True, "repos": results}

    def unsubscribe(self, repo_name: str, delete_files: bool = False) -> dict:
        """Remove a repo from the workspace."""
        repo = self.db.get_repo(name=repo_name)
        if not repo:
            return {"success": False, "error": f"Repo '{repo_name}' not found"}

        # Remove KBs associated with this repo -- but first make sure the
        # config save at the end will go through, before any row or clone is
        # deleted (#377).
        kb_rows = self.db.get_kbs_for_repo(repo["id"])
        removed = [kb_row["name"] for kb_row in kb_rows]
        check_config_save(self.config, removed=removed)
        for kb_row in kb_rows:
            self.config.remove_kb(kb_row["name"])
            self.config.forget_db_kb(kb_row["name"])
            self.db.unregister_kb(kb_row["name"])
            announce_kb_policy_change(kb_row["name"])

        # Remove workspace membership
        user = self._current_user()
        self.db.remove_workspace_repo(user["id"], repo["id"])

        # Remove repo from DB
        self.db.delete_repo(repo_name)

        # Optionally delete files
        if delete_files:
            import shutil

            local_path = Path(repo["local_path"])
            if local_path.exists():
                shutil.rmtree(local_path)

        save_config(self.config, removed=removed)

        return {
            "success": True,
            "repo": repo_name,
            "kbs_removed": [r["name"] for r in kb_rows],
            "files_deleted": delete_files,
        }

    def create_pr(
        self,
        repo_name: str,
        title: str,
        body: str = "",
        branch: str | None = None,
    ) -> dict:
        """Create a pull request from a fork to its upstream.

        Requires the repo to be a fork with a recorded upstream.
        """
        repo = self.db.get_repo(name=repo_name)
        if not repo:
            return {"success": False, "error": f"Repo '{repo_name}' not found"}

        if not repo.get("upstream_repo_id"):
            return {"success": False, "error": "Repo is not a fork (no upstream)"}

        upstream = self.db.get_repo(repo_id=repo["upstream_repo_id"])
        if not upstream:
            return {"success": False, "error": "Upstream repo not found in DB"}

        # Parse upstream remote URL to get owner/repo
        upstream_url = upstream.get("remote_url", "")
        parsed = GitService.parse_github_url(upstream_url)
        if not parsed:
            return {"success": False, "error": "Cannot parse upstream URL"}

        upstream_owner, upstream_repo = parsed

        # Determine head branch (fork_owner:branch)
        fork_owner = repo.get("owner", "")
        local_path = Path(repo["local_path"])
        if branch is None:
            branch = GitService.get_current_branch(local_path) if local_path.exists() else "main"

        head = f"{fork_owner}:{branch}"
        base = upstream.get("default_branch", "main")

        token = self._get_token()
        if not token:
            return {"success": False, "error": "GitHub authentication required for PR creation"}

        success, result = GitService.create_pull_request(
            upstream_owner,
            upstream_repo,
            title,
            body,
            head,
            base,
            token,
            proxy=self.config.settings.git_proxy,
        )
        if success:
            return {"success": True, **result}
        return {"success": False, "error": result.get("error", "PR creation failed")}

    def list_repos(self, user_id: int | None = None) -> list[dict]:
        """List repos, optionally filtered by user workspace."""
        if user_id is not None:
            return self.db.get_workspace_repos(user_id)
        return self.db.list_repos()

    def get_repo(self, name: str) -> dict | None:
        """The repo row named ``name``, or ``None``."""
        return self.db.get_repo(name=name)

    def repo_kb_names(self, repo_id: int) -> list[str]:
        """The KBs a repository holds, as recorded when it was subscribed."""
        return [row["name"] for row in self.db.get_kbs_for_repo(repo_id)]

    def kb_entry_count(self, kb_name: str) -> int:
        """How many indexed entries ``kb_name`` has (archived included)."""
        return self.db.count_entries(kb_name, include_archived=True)

    def get_repo_status(self, repo_name: str) -> dict:
        """Get detailed status for a repo."""
        repo = self.db.get_repo(name=repo_name)
        if not repo:
            return {"success": False, "error": f"Repo '{repo_name}' not found"}

        local_path = Path(repo["local_path"])
        status = dict(repo)

        if local_path.exists():
            status["current_branch"] = GitService.get_current_branch(local_path)
            status["head_commit"] = GitService.get_head_commit(local_path)
            status["is_git_repo"] = GitService.is_git_repo(local_path)
        else:
            status["path_exists"] = False

        # Count KBs and entries
        kb_rows = self.db.get_kbs_for_repo(repo["id"])
        status["kb_count"] = len(kb_rows)
        status["kb_names"] = [r["name"] for r in kb_rows]

        total_entries = sum(
            self.db.count_entries(r["name"], include_archived=True) for r in kb_rows
        )
        status["total_entries"] = total_entries

        # Contributors
        contributors = []
        for kb_row in kb_rows:
            contributors.extend(self.db.get_contributors(kb_row["name"]))
        status["contributors"] = contributors

        return status

    def discover_kbs(self, repo_path: Path) -> list[KBConfig]:
        """Discover KBs in a repository path."""
        # First try auto_discover_kbs (looks for kb.yaml)
        discovered = auto_discover_kbs([repo_path])

        if not discovered:
            # Fallback: check if the repo root itself looks like a KB
            kb_yaml = repo_path / "kb.yaml"
            if kb_yaml.exists():
                try:
                    data = read_kb_yaml(repo_path)  # inside the clone; the one kb.yaml loader
                    kb = KBConfig(
                        name=data.get("name", repo_path.name),
                        path=repo_path,
                        kb_type=KBType(data.get("kb_type", "research")),
                        description=data.get("description", ""),
                    )
                    kb.load_kb_yaml()
                    discovered.append(kb)
                except Exception as e:
                    logger.warning("Could not parse %s: %s", kb_yaml, e)

        return discovered

    @staticmethod
    def _naming_host_resources(log: UndoLog, result: dict) -> dict:
        """A refusal or failure `result`, its message also saying that each
        host resource in `log` exists and was left in place (never deleted).
        The error code and every other key are unchanged."""
        if not log.on_host:
            return result
        notes = RepoService._host_resources_sentence(log)
        error = str(result.get("error") or "The request failed").rstrip()
        if not error.endswith((".", "!", "?")):
            error += "."
        named = dict(result)
        named["error"] = f"{error} {notes}"
        return named

    @classmethod
    def _fork_failed(cls, log: UndoLog, message: str) -> dict:
        """A fork refusal with no code of its own (the surfaces answer it
        FORK_FAILED), after GitHub answered with the fork, naming the fork.
        Nothing local is left, so it is not marked unretryable."""
        return cls._naming_host_resources(log, {"success": False, "error": message})

    @staticmethod
    def _host_resources_sentence(log: UndoLog) -> str:
        """ "<Label> exists and was left in place." for each host resource."""
        return " ".join(
            f"{label[:1].upper()}{label[1:]} exists and was left in place." for label in log.on_host
        )

    @classmethod
    def _name_host_resources_on(cls, log: UndoLog, exc: PyriteError) -> None:
        """Make the text every surface shows for `exc` (its public text, as
        ``public_text`` decides it) also saying that each host resource in
        `log` exists and was left in place. Class, code, status and retryable
        are unchanged, so every surface answers it as it would have."""
        sentence = cls._host_resources_sentence(log)
        if sentence:
            shown = public_text(exc, local=False).rstrip()
            exc.public_message = f"{shown} {sentence}"
            # The local process (the CLI) is shown the operator's own text,
            # not the public one; it reads this line on stderr beside it.
            logger.warning("Fork refused after GitHub answered: %s", sentence)

    def _refuse_known_fork_name(self, user: dict, repo_name: str) -> dict | None:
        """Before a fork is asked for: a refusal when the fork's name is
        knowable (the caller's GitHub login is known, and GitHub names a new
        fork ``<login>/<repo>``) and a repository row or a workspace folder
        already holds it. Unknown login: None, and the checks run after the
        fork as before."""
        login = user.get("github_login") if user.get("github_id") else None
        if not login:
            return None
        name = f"{login}/{repo_name}"
        refusal = self._refuse_repo_name(name)
        if refusal is None:
            path, refusal = self._workspace_clone_path(login, repo_name)
            if refusal is None and path.exists():
                refusal = self._path_exists(path, name)
        if refusal is not None:
            refusal["error"] = f"{refusal['error']}; no fork was made"
        return refusal

    def _clone_and_register(
        self,
        clone_url: str,
        full_name: str,
        *,
        depth: int | None,
        read_only: bool,
        workspace_role: str,
        branch: str = "main",
        upstream: tuple[str, str] | None = None,
        user: dict | None = None,
        log: UndoLog | None = None,
    ) -> dict:
        """Clone a repository into the workspace and register it with its KBs,
        all or nothing: the one owner of the unwind for subscribe and fork.

        Everything from the first folder this call makes to its answer is one
        `UndoLog` unit. Each step records what it created the moment it proves
        it made it; a refusal or failure at any step, before or after the
        repository name is claimed, undoes exactly those records, the latest
        first. A refusal is then answered and a failure re-raised.
        When an undo step itself fails, the answer is
        `_registration_incomplete`, naming what remains, never a plain
        refusal while a row still claims the name. `upstream` is a fork's
        ``(name, url)``: the upstream link and remote are steps of the unit.

        `log` is the caller's own `UndoLog` when the caller made something
        first (the fork, a host resource): a host resource is never undone,
        so it never makes a refusal incomplete, and the caller names it.
        `user` is the caller's user row when the caller already resolved it.
        """
        if log is None:
            # Uncommitted index changes go first, before any recorded row.
            log = UndoLog(before_undo=("uncommitted index changes", self.db.session.rollback))
        parsed = GitService.parse_github_url(clone_url)
        if not parsed:
            return {"success": False, "error": "Could not parse clone URL"}

        owner, repo_name = parsed
        refusal = self._refuse_remote(clone_url) or self._refuse_repo_name(full_name)
        if refusal:
            return refusal
        # Before the clone and the index rows (#377).
        check_config_save(self.config)
        workspace_path, refusal = self._workspace_clone_path(owner, repo_name)
        if refusal:
            return refusal

        if workspace_path.exists():
            return self._path_exists(workspace_path, f"{owner}/{repo_name}")

        # Who the workspace row is recorded for, resolved once and before the
        # first write. The caller's user row is identity, not state this
        # registration created: it is never undone.
        user = user if user is not None else self._current_user()
        token = self._get_token()
        label = f"{owner}/{repo_name}"
        try:
            with log.unit(full_name):
                if not self._make_clone_folder(log, workspace_path, label):
                    # Another writer made it since the check: theirs, left alone.
                    outcome = self._path_exists(workspace_path, label)
                else:
                    outcome = self._clone_into(
                        log,
                        workspace_path,
                        clone_url,
                        full_name=full_name,
                        owner=owner,
                        depth=depth,
                        branch=branch,
                        token=token,
                        read_only=read_only,
                        workspace_role=workspace_role,
                        user=user,
                        upstream=upstream,
                    )
        except RegistrationIncompleteError as incomplete:
            return self._registration_incomplete(full_name, incomplete.left_behind)
        if not outcome["success"]:
            report = log.undo()
            # Only a local step that would not undo makes the refusal
            # incomplete, and only local steps are listed: a host resource
            # (the fork) is never undone and never listed for removal; the
            # caller names it.
            if report.left_behind:
                logger.warning(
                    "Registering %s was refused (%s) and not fully undone",
                    full_name,
                    outcome.get("error_code"),
                )
                return self._registration_incomplete(full_name, report.left_behind)
            return outcome

        return {
            "success": True,
            "repo": full_name,
            "path": str(workspace_path),
            "kbs": outcome["kbs"],
            "kb_default_role": None,
        }

    # =========================================================================
    # Registering a fresh clone
    # =========================================================================
    #
    # A KB's name in a cloned repository comes from that repository's own
    # kb.yaml, which whoever controls the repository chooses. Registering a
    # clone therefore never adopts, re-points or re-links a KB or repository
    # that already exists: a collision refuses the whole operation, the clone
    # directory is removed, and nothing is left half-registered.
    #
    # KBs registered from a clone have no default_role: every user reaches
    # them at their global role (subscriptions are also read-only).

    def _refuse_remote(self, url: str) -> dict | None:
        """A refusal result unless `url` is https on a `git_allowed_hosts` host.

        Checked before anything is created or any call leaves the process, so
        the CLI and the server are bound alike; GitService repeats the check
        before git runs.
        """
        try:
            GitService.check_remote_allowed(url, self.config.settings.git_allowed_hosts)
        except RemoteNotAllowedError as e:
            return {"success": False, "error_code": e.error_code, "error": str(e)}
        return None

    def _workspace_clone_path(self, owner: str, repo_name: str) -> tuple[Path, dict | None]:
        """`<workspace root>/<owner>/<repo>`, refused unless it resolves
        strictly inside the workspace root without passing through a link.

        parse_github_url already refuses dot segments and leading dots; this
        is the check on the path itself, made before any mkdir or clone.
        """
        root = Path(os.path.realpath(self.config.settings.workspace_path))
        path = root / owner / repo_name
        if os.path.realpath(path) != str(path) or root not in path.parents:
            logger.warning("Clone refused: %s does not resolve inside %s", path, root)
            return path, {
                "success": False,
                "error_code": "INVALID_REQUEST",
                "error": f"'{owner}/{repo_name}' cannot be placed in the workspace",
            }
        return path, None

    def _refuse_repo_name(self, full_name: str) -> dict | None:
        """A refusal result when a repository row already has this name."""
        if self.db.get_repo(name=full_name) is not None:
            return self._repo_name_conflict(full_name)
        return None

    @staticmethod
    def _repo_name_conflict(full_name: str) -> dict:
        return {
            "success": False,
            "error_code": "REPO_NAME_CONFLICT",
            "error": f"A repository named '{full_name}' is already registered",
        }

    @staticmethod
    def _refuse_invalid_kb_names(kbs: list[KBConfig]) -> dict | None:
        """A refusal result unless every discovered KB name is a plain name."""
        for kb in kbs:
            if not is_plain_kb_name(kb.name):
                return {
                    "success": False,
                    "error_code": "INVALID_KB_NAME",
                    "error": f"The repository names a KB that is not a valid KB name: "
                    f"use {PLAIN_KB_NAME_RULE}",
                }
        return None

    @staticmethod
    def _kb_name_conflict(name: str) -> dict:
        return {
            "success": False,
            "error_code": "KB_NAME_CONFLICT",
            "error": f"The repository names a KB '{name}', which is already registered "
            "or named twice; nothing was subscribed",
        }

    def _clone_into(
        self,
        log: UndoLog,
        workspace_path: Path,
        clone_url: str,
        *,
        full_name: str,
        owner: str,
        depth: int | None,
        branch: str,
        token: str | None,
        read_only: bool,
        workspace_role: str,
        user: dict,
        upstream: tuple[str, str] | None,
    ) -> dict:
        """Clone into the folder this call made, then register it. A clone
        that fails (a timeout included) leaves whatever git wrote in a folder
        that is provably this call's, so the unwind removes it."""
        success, code, msg = GitService.clone_with_code(
            clone_url,
            workspace_path,
            branch=branch,
            depth=depth,
            token=token,
            allowed_hosts=self.config.settings.git_allowed_hosts,
            credentials=self.config.settings.git_credentials,
            proxy=self.config.settings.git_proxy,
        )
        if not success:
            return {"success": False, "error_code": code, "error": msg}
        return self._register_clone(
            log,
            workspace_path,
            full_name=full_name,
            remote_url=clone_url,
            owner=owner,
            branch=branch,
            read_only=read_only,
            workspace_role=workspace_role,
            user=user,
            upstream=upstream,
        )

    @staticmethod
    def _path_exists(workspace_path: Path, label: str) -> dict:
        # The absolute path is for the operator only (CodeQL #51): a caller
        # who can name owner/repo learns nothing from "already subscribed".
        logger.warning("Clone refused: %s already exists", workspace_path)
        return {
            "success": False,
            "error_code": "PATH_EXISTS",
            "error": f"'{label}' is already present in the workspace",
        }

    @staticmethod
    def _registration_incomplete(full_name: str, left_behind: list[str]) -> dict:
        """The answer when a refused or failed registration could not be fully
        undone (`RegistrationIncompleteError`'s code and message)."""
        exc = RegistrationIncompleteError(full_name, left_behind)
        return {
            "success": False,
            "error_code": exc.error_code,
            "retryable": exc.retryable,
            "error": str(exc),
            "left_behind": exc.left_behind,
        }

    @staticmethod
    def _make_clone_folder(log: UndoLog, path: Path, label: str) -> bool:
        """Make the clone's folder and any missing folders above it, each by
        an exclusive mkdir, recording in `log` only the folders a mkdir of
        this call made: that is the undo's proof it may remove them. A folder
        another writer made meanwhile is not recorded. False, with nothing
        made at the clone path, when that folder already exists (git clones
        into the empty folder this makes). `label` is ``owner/repo``, how the
        clone is named to a caller."""
        root = path.parent.parent  # the workspace root
        missing = []
        parent = path.parent
        while not parent.exists():
            missing.append(parent)
            parent = parent.parent
        for folder in reversed(missing):  # outermost first
            try:
                folder.mkdir()
            except FileExistsError:
                continue  # another writer's: not this call's to remove
            name = folder.relative_to(root) if root in folder.parents else None
            log.record(
                f"workspace folder {name}" if name else "workspace root folder",
                lambda folder=folder: RepoService._remove_made_folder(folder),
            )
        try:
            path.mkdir()
        except FileExistsError:
            return False
        log.record(f"workspace folder {label}", lambda: RepoService._remove_clone_folder(path))
        return True

    def _register_clone(
        self,
        log: UndoLog,
        workspace_path: Path,
        *,
        full_name: str,
        remote_url: str,
        owner: str,
        branch: str,
        read_only: bool,
        workspace_role: str,
        user: dict,
        upstream: tuple[str, str] | None,
    ) -> dict:
        """Register a fresh clone's repository row and KBs, recording in
        `log` each thing it creates once its insert-only claim succeeds; a
        refusal result, or a raise, leaves the undo to `_clone_and_register`.

        The repository row is claimed insert-only, so a name registered since
        `_refuse_repo_name` (by any process) is refused and left untouched.
        """
        # Sorted, so a partial registration unwinds in a predictable order.
        discovered_kbs = sorted(self.discover_kbs(workspace_path), key=lambda k: str(k.path))
        refusal = self._refuse_invalid_kb_names(discovered_kbs)
        if refusal:
            return refusal

        head = GitService.get_head_commit(workspace_path)
        repo_row = self.db.insert_new_repo(
            name=full_name,
            local_path=str(workspace_path),
            remote_url=remote_url,
            owner=owner,
            visibility="public",
            default_branch=branch,
        )
        if repo_row is None:
            return self._repo_name_conflict(full_name)
        repo_id = repo_row["id"]
        # By the id this call inserted, never by name.
        log.record(f"repository {full_name}", lambda: self.db.delete_repo_by_id(repo_id))

        self.db.update_repo_synced(full_name, head)

        index_mgr = IndexManager(self.db, self.config)
        registered: list[str] = []
        unreadable_folders: list[dict[str, str]] = []
        for kb_config in discovered_kbs:
            kb_config.repo = full_name
            kb_config.repo_subpath = str(kb_config.path.relative_to(workspace_path))
            if read_only:
                kb_config.read_only = True
            # A name is claimed in both stores insert-only, which is the
            # collision check: a KB already in config, in the registry (from
            # any process), or named twice in this repository is refused and
            # left untouched, and this call's work unwinds.
            try:
                self.config.add_kb(kb_config)
            except ConfigError:
                return self._kb_name_conflict(kb_config.name)
            name = kb_config.name
            log.record(f"KB {name} (config)", lambda name=name: self.config.remove_kb(name))
            if not self.db.insert_new_kb(
                name=kb_config.name,
                kb_type=kb_config.kb_type,
                path=str(kb_config.path),
                description=kb_config.description,
            ):
                return self._kb_name_conflict(kb_config.name)
            log.record(f"KB {name} (index)", lambda name=name: self.db.unregister_kb(name))
            registered.append(name)
            self.db.link_kb_to_repo(kb_config.name, repo_row["id"], kb_config.repo_subpath)
            report: dict = {}
            index_mgr.index_with_attribution(kb_config.name, self.git, report=report)
            unreadable_folders.extend(report.get("unreadable_folders") or [])

        self.db.add_workspace_repo(user["id"], repo_row["id"], workspace_role)

        if upstream is not None:
            upstream_name, upstream_url = upstream
            upstream_repo = self.db.get_repo(name=upstream_name)
            if upstream_repo:
                self.db.set_repo_upstream(repo_row["id"], upstream_repo["id"])
            added = GitService.add_remote(
                workspace_path,
                "upstream",
                upstream_url,
                allowed_hosts=self.config.settings.git_allowed_hosts,
            )
            if not added.ok:
                logger.warning("Fork of %s: adding the upstream remote: %s", full_name, added.code)
                return {
                    "success": False,
                    "error_code": added.code,
                    "error": "The fork's upstream remote could not be added; nothing was "
                    "registered",
                }

        save_config(self.config)
        return {"success": True, "kbs": registered, "unreadable_folders": unreadable_folders}

    # -- the undo steps of a clone's folders (recorded by _make_clone_folder) --

    @staticmethod
    def _remove_clone_folder(path: Path) -> None:
        """Undo step: remove the clone folder this call made, with whatever
        git wrote in it. Raises when it is still there afterwards."""

        def keep_going(_func, name, exc):
            # Removes what it can and logs the rest (dev ignored the rest);
            # whether the folder is gone is checked below.
            logger.warning("Undo: could not remove %s: %s", name, exc)

        if sys.version_info >= (3, 12):
            shutil.rmtree(path, onexc=keep_going)  # py311-ok: gated on 3.12 above
        else:  # requires-python >= 3.11: onexc is 3.12+, onerror its 3.11 form
            shutil.rmtree(path, onerror=lambda func, name, info: keep_going(func, name, info[1]))
        if path.exists() or path.is_symlink():
            raise OSError(f"could not remove {path}")

    @staticmethod
    def _remove_made_folder(folder: Path) -> None:
        """Undo step: remove a folder this call made above the clone, only
        while it is empty. Kept (`UndoKept`) when something else uses it now;
        raises when it is empty and still will not go."""
        try:
            folder.rmdir()
        except FileNotFoundError:
            return  # already gone
        except OSError:
            if folder.is_dir() and not any(folder.iterdir()):
                raise
            raise UndoKept("no longer empty") from None
