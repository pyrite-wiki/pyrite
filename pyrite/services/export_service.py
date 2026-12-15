"""
Export Service

KB export and git operations, including export-to-repo (clone, export, commit, push).
"""

import logging
import os
import re
import tempfile
from pathlib import Path

from ..config import PyriteConfig
from ..exceptions import (
    NotAGitRepoError,
    PyriteError,
    RemoteNotAllowedError,
    UnsafeDestinationError,
)
from ..storage.database import PyriteDB
from ..utils.kb_files import KBFileOutsideRootError, KBFiles
from ..utils.no_follow import NoFollowWriter
from ..utils.sanitize import sanitize_filename, unique_path_component

logger = logging.getLogger(__name__)


def _yaml_quote(value: str) -> str:
    """Quote a YAML scalar value if it contains special characters."""
    if not value:
        return '""'
    # Values that need quoting: contains :, #, newline, leading/trailing spaces,
    # looks like a boolean/null, or starts with special chars
    needs_quoting = (
        ":" in value
        or "#" in value
        or "\n" in value
        or value != value.strip()
        or value.startswith(("{", "[", "'", '"', "&", "*", "!", "|", ">", "%", "@", "`"))
        or value.lower() in ("true", "false", "yes", "no", "null", "~", "on", "off")
        or re.match(r"^[\d.]+$", value)  # looks like a number
    )
    if needs_quoting:
        escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
        return f'"{escaped}"'
    return value


class ExportService:
    """Service for KB export and git operations."""

    def __init__(self, config: PyriteConfig, db: PyriteDB):
        self.config = config
        self.db = db

    def export_kb_to_directory(self, kb_name: str, target_dir: Path) -> dict:
        """Export all entries in a KB as markdown files to a directory.

        Args:
            kb_name: Name of the KB to export
            target_dir: Target directory for exported files

        Returns:
            Summary dict with entries_exported and files_created
        """

        kb_config = self.config.require_kb(kb_name, db=self.db)  # the one resolver (#952)

        # The caller chose target_dir (it may itself be a link); everything
        # created or written beneath it goes through one writer that follows
        # no link beneath it (UNSAFE_DESTINATION).
        writer = NoFollowWriter(target_dir)
        writer.make_dir()

        # Copy kb.yaml if it exists, read only where it resolves inside the
        # KB: a kb.yaml that is a link out of the KB is refused
        # (`KBFileOutsideRootError`, OUTSIDE_KB_ROOT), never copied.
        kb_yaml = KBFiles(kb_config.path).read_bytes(kb_config.kb_yaml_path)
        if kb_yaml is not None:
            writer.put_bytes("kb.yaml", kb_yaml)

        # Get all entries from the KB
        entries = self.db.list_entries(kb_name=kb_name, limit=100000)

        files_created = 0
        for entry in entries:
            entry_type = entry.get("entry_type", "note")
            entry_id = entry.get("id", "unknown")
            title = entry.get("title", "")
            body = entry.get("body", "")

            # Organize by entry_type subdirectory. entry_type is a stored,
            # caller-controlled value (unknown types pass through verbatim
            # for GenericEntry/plugin support) -- sanitize it before it
            # becomes a path component so an absolute or `..`-bearing type
            # cannot write outside target_dir (#221).
            type_dir = sanitize_filename(entry_type)

            # Build YAML frontmatter
            frontmatter_fields = {
                "title": title,
                "type": entry_type,
            }
            if entry.get("date"):
                frontmatter_fields["date"] = entry["date"]
            if entry.get("status"):
                frontmatter_fields["status"] = entry["status"]
            if entry.get("tags"):
                frontmatter_fields["tags"] = entry["tags"]

            # Format as markdown with frontmatter using proper YAML quoting
            fm_lines = ["---"]
            for key, val in frontmatter_fields.items():
                if isinstance(val, list):
                    fm_lines.append(f"{key}:")
                    for item in val:
                        fm_lines.append(f"  - {_yaml_quote(str(item))}")
                else:
                    fm_lines.append(f"{key}: {_yaml_quote(str(val))}")
            fm_lines.append("---")
            fm_lines.append("")

            content = "\n".join(fm_lines) + (body or "")

            # unique_path_component (not sanitize_filename directly) so
            # distinct ids that sanitize alike (e.g. "a/b" and "a_b") get
            # distinct filenames instead of one silently overwriting the
            # other (#221 redispatch cold read).
            writer.put_text(Path(type_dir, f"{unique_path_component(entry_id)}.md"), content)
            files_created += 1

        return {
            "entries_exported": len(entries),
            "files_created": files_created,
        }

    def export_kb_to_repo(
        self,
        kb_name: str,
        repo_url: str,
        github_token: str | None = None,
        branch: str = "main",
        commit_message: str | None = None,
    ) -> dict:
        """Export a KB's entries into a target repo: clone, write entries, commit, push.

        Entries are written into a ``kb_name/`` subdirectory inside the target repo
        so that multiple KBs can coexist.

        Args:
            kb_name: KB to export
            repo_url: Remote repo URL to push to
            github_token: OAuth token (optional for public repos)
            branch: Branch to push to
            commit_message: Custom commit message

        Returns:
            Summary dict with entries_exported, commit_hash, etc.

        The destination must be an https:// URL on a host in the operator's
        ``git_allowed_hosts`` setting (refused before any git call, with
        ``error_code`` ``REMOTE_NOT_ALLOWED``), and every path the export
        creates or writes resolves inside the temporary clone without passing
        through a link the cloned repository contains (refused, nothing
        committed or pushed, ``UNSAFE_DESTINATION``).

        Raises:
            InvalidGitRefError: `branch` is not a plain branch name.
        """
        from .git_service import GitService

        self.config.require_kb(kb_name, db=self.db)  # the one resolver (#952)
        allowed_hosts = self.config.settings.git_allowed_hosts
        try:
            GitService.check_remote_allowed(repo_url, allowed_hosts)
        except RemoteNotAllowedError as e:
            return {"success": False, "error_code": e.error_code, "error": str(e)}
        # The branch is cloned and then pushed: refuse a value that is not a
        # plain branch name before either runs.
        GitService.validate_branch_name(branch)

        with tempfile.TemporaryDirectory() as tmpdir:
            clone_path = Path(os.path.realpath(tmpdir)) / "repo"

            # Clone the target repo
            cloned = GitService.clone(
                repo_url,
                clone_path,
                branch=branch,
                depth=None,
                token=github_token,
                allowed_hosts=allowed_hosts,
                credentials=self.config.settings.git_credentials,
                # The URL is the caller's: an operator entry serves it only
                # through its url_prefixes (registered_remote is False).
                proxy=self.config.settings.git_proxy,
            )
            if not cloned.ok:
                return {
                    "success": False,
                    "error_code": cloned.code,
                    "error": f"Clone failed: {cloned.shown()}",
                }

            # Export entries into kb_name/ subdirectory
            try:
                export_dir = NoFollowWriter(clone_path).make_dir(sanitize_filename(kb_name))
                result = self.export_kb_to_directory(kb_name, export_dir)
            except (UnsafeDestinationError, KBFileOutsideRootError) as e:
                return {"success": False, "error_code": e.error_code, "error": str(e)}

            if result["entries_exported"] == 0:
                return {"success": True, "entries_exported": 0, "message": "No entries to export"}

            # Commit
            if not commit_message:
                commit_message = f"Export KB '{kb_name}': {result['entries_exported']} entries"

            commit_ok, commit_result = GitService.commit(
                clone_path, commit_message, identity=self.config.settings.git_identity
            )
            if not commit_ok:
                return {
                    "success": False,
                    "error": commit_result.get("error", "Commit failed"),
                }

            # Push
            pushed = GitService.push(
                clone_path,
                remote="origin",
                branch=branch,
                token=github_token,
                allowed_hosts=allowed_hosts,
                credentials=self.config.settings.git_credentials,
                # The URL is the caller's: an operator entry serves it only
                # through its url_prefixes (registered_remote is False).
                proxy=self.config.settings.git_proxy,
            )
            if not pushed.ok:
                return {"success": False, "error_code": pushed.code, "error": pushed.shown()}

            return {
                "success": True,
                **result,
                "commit_hash": commit_result.get("commit_hash", ""),
                "branch": branch,
                "message": f"Exported {result['entries_exported']} entries and pushed to {repo_url}",
            }

    def commit_kb(
        self,
        kb_name: str,
        message: str,
        paths: list[str] | None = None,
        sign_off: bool = False,
        run_hooks: bool = False,
    ) -> dict:
        """
        Commit changes in a KB's git repository.

        Args:
            kb_name: Knowledge base name
            message: Commit message
            paths: Specific file paths to stage (all changes if None)
            sign_off: Add Signed-off-by line
            run_hooks: run the repository's own commit hooks (the operator's own
                CLI command only; see ``GitService.commit``)

        Returns:
            dict with success, commit_hash, files_changed, etc.

        After a successful commit, the commit's entry versions are recorded
        in the index database (#432). If that recording fails, the shared
        database session is rolled back so it stays usable -- which also
        discards any database work the caller left pending (uncommitted) on
        that session. Commit your own session work before calling this.

        Raises:
            KBNotFoundError: KB doesn't exist
            NotAGitRepoError: KB is not in a git repository (``NOT_A_GIT_REPO``)
            PyriteError: git could not answer whether it is (not NOT_A_GIT_REPO)
        """
        from ..utils.kb_files import location_for_caller
        from .git_service import GitService

        kb = self.config.require_kb(kb_name, db=self.db)  # the one resolver (#952)
        kb.refuse_writes()  # a read-only KB takes no write, its git state included

        # Three-state: NOT_A_GIT_REPO only when git positively says so. A git
        # that cannot start or read the repository is not "no repository", and
        # must not tell the caller to run ``git init`` in an existing one.
        in_repo = GitService.in_repository(kb.path)
        if in_repo is False:
            raise NotAGitRepoError(kb_name, location_for_caller(kb.path, kb.path))
        if in_repo is None:
            raise PyriteError(f"Could not check whether KB '{kb_name}' is in a git repository")

        success, result = GitService.commit(
            kb.path,
            message,
            paths=paths,
            sign_off=sign_off,
            run_hooks=run_hooks,
            identity=self.config.settings.git_identity,
        )

        if success:
            # Record entry_version rows for this commit so the version list
            # and read endpoints serve it immediately, without a reindex
            # (#432). Every commit path (REST, MCP, CLI, KBService.publish)
            # goes through this method, so recording here covers them all.
            commit_hash = result.get("commit_hash")
            if commit_hash:
                try:
                    from .version_service import VersionService

                    VersionService(self.config, self.db).record_commit(kb_name, commit_hash)
                except Exception:
                    # A recording failure must not turn a successful commit
                    # into a reported failure -- the commit already
                    # happened. The next `index build --with-attribution`
                    # still recovers these rows.
                    #
                    # The rollback is not optional: a failed INSERT (e.g.
                    # "database is locked" under write contention from a
                    # concurrent index sync) leaves this ORM session's
                    # transaction in a failed state. Without rolling it
                    # back here, every later call on this exact session --
                    # which the MCP server and the CLI both reuse across
                    # requests, not just this one call -- raises
                    # PendingRollbackError instead of doing its own work
                    # (coordinator cold read on #432).
                    self.db.session.rollback()
                    logger.warning(
                        "Failed to record entry_version rows for %s@%s",
                        kb_name,
                        commit_hash,
                        exc_info=True,
                    )
            return {"success": True, **result}
        # The refusal's code (OUTSIDE_KB_ROOT) and what was left out of the
        # commit (`skipped`, KB-relative) reach the caller on a failure too.
        extra = {k: result[k] for k in ("error_code", "skipped") if k in result}
        return {"success": False, "error": result.get("error", "Unknown error"), **extra}

    @staticmethod
    def export_collection_entries(
        entries: list,
        output_dir: Path,
        bundle_strategy=None,
        source_mode=None,
        title: str = "Exported Knowledge Base",
    ) -> dict:
        """Export a list of Entry objects as NotebookLM-ready markdown.

        Args:
            entries: List of Entry objects to export
            output_dir: Directory to write output files
            bundle_strategy: How to group entries into files (default: AUTO)
            source_mode: How to handle source visibility (default: PUBLIC)
            title: Title for the manifest document

        Returns:
            Summary dict with entries_exported, files_created
        """
        from ..renderers.notebooklm import (
            BundleStrategy,
            SourceMode,
            bundle_entries,
            generate_manifest,
        )

        if bundle_strategy is None:
            bundle_strategy = BundleStrategy.AUTO
        if source_mode is None:
            source_mode = SourceMode.PUBLIC

        if not entries:
            return {"entries_exported": 0, "files_created": 0}

        # output_dir is the caller's choice (it may itself be a link); every
        # file beneath it goes through the writer that follows no link.
        writer = NoFollowWriter(output_dir)
        writer.make_dir()

        # Bundle entries into files
        files = bundle_entries(entries, strategy=bundle_strategy, source_mode=source_mode)

        # Write bundled files
        for filename, content in files.items():
            writer.put_text(filename, content)

        # Generate and write manifest
        manifest = generate_manifest(entries, title=title)
        writer.put_text("_manifest.md", manifest)

        return {
            "entries_exported": len(entries),
            "files_created": len(files),
        }

    def push_kb(
        self,
        kb_name: str,
        remote: str = "origin",
        branch: str | None = None,
    ) -> dict:
        """
        Push KB commits to a remote repository.

        Args:
            kb_name: Knowledge base name
            remote: Remote name (default: origin)
            branch: Branch to push (default: current branch)

        Returns:
            dict with ``success``, ``code`` (``PUSHED`` or why not, see
            ``GitService.push``), ``message`` and, on a failure,
            ``error_code`` (the same code)

        Raises:
            KBNotFoundError: KB doesn't exist
            NotAGitRepoError: KB is not in a git repository (``NOT_A_GIT_REPO``)
            PyriteError: git could not answer whether it is (not NOT_A_GIT_REPO)
        """
        from ..utils.kb_files import location_for_caller
        from .git_service import GitService

        kb = self.config.require_kb(kb_name, db=self.db)  # the one resolver (#952)
        kb.refuse_writes()  # a read-only KB takes no write, its git state included

        # The same refusal as commit_kb, so push answers one coded error with
        # a suggestion on every surface (#2098). Three-state, as there: only
        # a git that positively says "no repository" is NOT_A_GIT_REPO.
        in_repo = GitService.in_repository(kb.path)
        if in_repo is False:
            raise NotAGitRepoError(kb_name, location_for_caller(kb.path, kb.path))
        if in_repo is None:
            raise PyriteError(f"Could not check whether KB '{kb_name}' is in a git repository")

        # Held to git_allowed_hosts and the transport rule for every caller;
        # only the operator's own local process keeps an unrestricted push to
        # the remote they configured (operator_push; ADR-0052 N2, D2).
        pushed = GitService.push(
            kb.path,
            remote=remote,
            branch=branch,
            allowed_hosts=self.config.settings.git_allowed_hosts,
            credentials=self.config.settings.git_credentials,
            kb_name=kb_name,
            operator_push=True,
            # A remote already configured in this registered KB's repository.
            registered_remote=True,
            proxy=self.config.settings.git_proxy,
        )
        # `code` classifies the outcome; `message` is Pyrite's sentence for a
        # network caller and git's words for the local process (ADR-0052 N3).
        result = {"success": pushed.ok, "code": pushed.code, "message": pushed.shown()}
        if not pushed.ok:
            result["error_code"] = pushed.code
        return result
