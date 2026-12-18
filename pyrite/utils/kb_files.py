"""The one way Pyrite writes, moves and removes a KB file: inside its root.

A file is part of a KB only if it resolves, links followed, inside that KB's
resolved root. :class:`KBFiles` decides that for one KB and makes the write
itself, so the path it approves is the path it writes, with no window between
them. Reads whose bytes may reach someone else go through ``read_bytes``
too: every entry load in ``KBRepository`` (and so the indexer, which most
exports write from) and the exports that read files directly. A read refuses
a link out of the root and a file with more than one hard link.

How a write stays inside, on POSIX (``dir_fd`` and ``O_NOFOLLOW``):

* the path is resolved once, and refused when the result leaves the root
  (``KBFileOutsideRootError``, ``OUTSIDE_KB_ROOT``). A link inside the root to
  a file or folder inside it resolves to its target, which is what is
  written; the link stays a link (ADR-0042 decision 12);
* the root is opened, and each folder of the resolved path is opened beneath
  it with ``O_NOFOLLOW``. A folder swapped for a link after the resolve makes
  that open fail, and the write is refused (``KBFileOutsideRootError``);
* every later step goes through the folder's descriptor, never through a path
  resolved again: the file is read ``O_NOFOLLOW``, the temp file is created
  ``O_CREAT | O_EXCL | O_NOFOLLOW`` beside it, and ``rename`` (which never
  follows its target) or ``link`` (exclusive, for a create) publishes it. A
  link swapped in for the file itself is replaced, never followed.

The rules, one per kind of write:

* **write** (``write_bytes``): inside the root; a file with more than one hard
  link is refused (``HardLinked``, ADR-0042 A2): its other names may be outside
  the root, and cannot be told from the inode. With ``expect`` the file is
  compared with the bytes the change was computed on, under the momentary
  lock where the KB is in git (ADR-0042 decision 10, §10a A1), and without one
  outside git (D1 (b)).
* **move** (``move_bytes``, ``move``): the source is not a symbolic link
  (moving the name would leave the target behind; moving the bytes would
  remove the target) and has one link; the destination is never replaced.
* **remove** (``unlink``): the name and the folder it is in resolve inside the
  root. The name itself is removed (a link as a link); removing one name of a
  hard-linked file leaves its other names as they were.

A refusal raises before anything is written, and its message names neither
the root nor an absolute path (the server log does).

Limits, stated rather than claimed away:

* off POSIX (no ``dir_fd``) the resolved path is used directly, which leaves
  the swap window open there;
* the root itself is resolved once per ``KBFiles`` object (one per entry
  write; one per batch for the reconcile) and opened by that path: a root
  replaced meanwhile is not detected (the root is the operator's);
* a hard link made to the file after the last check: the replace path puts
  a new file at the name and leaves the other name as it was; the in-place
  path checks the link count on the descriptor it writes through, so only a
  link made after that ``fstat`` sees the write;
* the replace path compares the bytes at the name and then renames over the
  name: an editor that takes no lock and replaces the file in between loses
  its save (ADR-0042 decision 10 states this window for every writer);
* the in-place path has two such windows. An editor that saves by renaming a
  new file over the name between the compare and the write leaves Pyrite
  writing the unlinked old file: the name is looked at again after the
  write's fsync, and the write is then ``FileChanged``, not done (closed).
  An editor that writes into the same file between Pyrite's read and its
  truncate loses that edit: no check can see it without the editor taking
  the lock (stated, not closed);
* a folder already opened that is then moved out of the root (a rename of
  the folder itself, not a link swapped in) keeps its descriptor, and the
  write lands where the folder went. Moving a KB folder out of the KB is a
  local process acting on the operator's files, not a link a checkout can
  bring.
"""

from __future__ import annotations

import contextlib
import errno
import logging
import os
import secrets
import stat
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import Literal

from ..exceptions import KBUnreadableError, ValidationError
from .atomic_write import ABSENT, FileChanged, HardLinked
from .containment import inside_or_warn
from .file_lock import LOCK_TIMEOUT, NotInGitRepository, check_timeout, file_lock

logger = logging.getLogger(__name__)

__all__ = [
    "KBFileIsLinkError",
    "KBFileOutsideRootError",
    "KBFiles",
    "KBFilesUnreadableError",
    "KBFolderChanged",
    "KBPresenceUnknownError",
    "KB_YAML_REFUSALS",
    "OwnerNotKeptError",
]

_HAS_DIR_FD = (
    os.open in os.supports_dir_fd
    and os.mkdir in os.supports_dir_fd
    and os.unlink in os.supports_dir_fd
    and os.rename in os.supports_dir_fd
    and os.link in os.supports_dir_fd
    and hasattr(os, "O_DIRECTORY")
    and hasattr(os, "O_NOFOLLOW")
)
_DIR_FLAGS = getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
# The ``os.stat`` errors ``KBFiles.present`` answers "absent" for: nothing is
# there (ENOENT), a file stands where a folder would (ENOTDIR), the name
# cannot be looked up (EBADF), a link loop (ELOOP), and a name no file can
# have (ENAMETOOLONG). Any other errno is "could not tell"
# (``KBPresenceUnknownError``): a folder the process cannot search, an I/O
# error, a stale mount.
_ABSENT_ERRNOS = {errno.ENOENT, errno.ENOTDIR, errno.EBADF, errno.ELOOP, errno.ENAMETOOLONG}
_UNSUPPORTED = {errno.ENOTSUP, errno.ENOSYS, getattr(errno, "EOPNOTSUPP", errno.ENOTSUP)}


#: Why a reader left a file out that it would not read: it may not be the
#: KB's. One wording for every report that names such a file (the index's
#: skipped list, an export's left-out list), true of both cases: a link
#: resolves somewhere, a hard link does not. Follows "the file" or a path.
OUTSIDE_KB_REASON = (
    "may lead outside the KB's folder (a symbolic link out of it, or a file with "
    "more than one hard link); not read"
)


class KBFileOutsideRootError(ValidationError):
    """A path left its KB's root; nothing was written. The message names no
    path."""

    error_code = "OUTSIDE_KB_ROOT"

    def __init__(self) -> None:
        super().__init__(
            "Refusing to write a KB file whose path leaves its KB's folder: a symbolic "
            "link on the path (to a file or a folder), or a configured path such as a "
            "type's subdirectory, leads outside the KB; nothing was written"
        )
        self.suggestion = (
            "replace the link with the file or folder it points to, inside the KB, or "
            "correct the configured path, then retry"
        )


class KBFileReadOutsideRootError(KBFileOutsideRootError):
    """A read (an export's) of a path that leaves its KB's root; nothing was
    read. The same code, OUTSIDE_KB_ROOT, and no path in the message."""

    def __init__(self) -> None:
        super().__init__()
        self.args = (
            "Refusing to read a KB file whose path may leave its KB's folder: a "
            "symbolic link on the path (to a file or a folder) leads outside the KB, "
            "or the file has more than one hard link, whose other names may be "
            "outside it; nothing was read",
        )


#: The per-KB refusals a read of a KB's kb.yaml can raise (``read_kb_yaml``,
#: ``KBConfig.kb_schema``, ``KBConfig.check_readable``): ``KB_UNREADABLE``
#: (the OS refused), ``KB_CONFIG_INVALID`` (it does not load as a mapping)
#: and ``OUTSIDE_KB_ROOT`` (a link out of the KB, or a second hard link). A
#: walk over KBs catches exactly these, names the KB with ``error_code`` and
#: goes on; a call that names only that KB answers the refusal (#1547).
#: ``KBFileOutsideRootError`` is a ``ValidationError``, not a
#: ``KBUnreadableError``, hence a tuple.
KB_YAML_REFUSALS: tuple[type[KBUnreadableError], type[KBFileOutsideRootError]] = (
    KBUnreadableError,
    KBFileOutsideRootError,
)


class KBFolderChanged(FileChanged):
    """The folder opened is not the one the caller checked (``expect_folder``):
    a folder was replaced between the check and the write; nothing written."""


class OwnerNotKeptError(Exception):
    """A replace that may not fall back to writing in place
    (``write_bytes(in_place=False)``) could not give its new file the
    original's owner and group; nothing was written."""

    def __init__(self, uid: int, gid: int):
        super().__init__(f"cannot preserve owner {uid} and group {gid}")
        self.uid = uid
        self.gid = gid


class KBFilesUnreadableError(KBUnreadableError):
    """A KB's files cannot be read: the OS refused (a KB folder the process
    cannot list or search, a ``kb.yaml`` it cannot open, an I/O error), so
    Pyrite cannot say what the KB holds (#1542).

    One answer whatever the cause and wherever it is raised: one code
    (``KB_UNREADABLE``), never retryable, and a fixed message that names no
    path, no errno and no OS text, so a network caller learns nothing about
    the server's filesystem from it. The ``OSError`` is kept as ``__cause__``
    for a local report that names the file (index health's
    ``unreadable_files``). A KB in this state is never read as empty or as
    having no schema: whatever needs its files stops with this error, and
    nothing derived from them (its index rows) is removed.
    """

    MESSAGE = (
        "Pyrite could not read this knowledge base's files: the operating "
        "system refused (for example, a folder or file Pyrite may not open)."
    )
    # No ``public_message``: ``str(exc)`` is always ``MESSAGE`` (the
    # constructor takes no text), so it masks nothing and every transport
    # shows it through ``public_text`` as it is. A class that sets one must
    # be on tests/test_public_message_logged_once.py's reviewed list.
    retryable = False

    def __init__(self) -> None:
        super().__init__(self.MESSAGE)


class KBPresenceUnknownError(KBFilesUnreadableError):
    """``KBFiles.present`` could not tell whether a path is there (a folder
    the process cannot search, an I/O error, a stale mount), so neither
    "there" nor "absent" would be true. The same code and message as every
    ``KBFilesUnreadableError``."""


#: ADR-0055 3.2's ledger folder, as parts below a KB's root. Only
#: ``storage.meta_append`` writes beneath it (``folder(..., ledger=True)``);
#: every other write through ``KBFiles`` that resolves there is refused.
_LEDGER_PARTS = (".kb", "meta")


class KBLedgerDirWriteError(ValidationError):
    """A write, move or removal through ``KBFiles`` that resolves under the
    KB's ``.kb/meta/`` folder, from anything but the one ledger writer
    (``storage.meta_append``); nothing was written. The message names no
    path."""

    def __init__(self) -> None:
        super().__init__(
            "Refusing to write under the KB's .kb/meta/ folder: its ledgers are appended "
            "only by Pyrite's one ledger writer; nothing was written"
        )


class KBFileIsLinkError(ValidationError):
    """A move of a KB file that is itself a symbolic link; nothing was
    written. The message names no path."""

    def __init__(self) -> None:
        super().__init__(
            "Refusing to move a KB file that is a symbolic link: moving the link would "
            "leave its target behind, and moving the file would remove the target; "
            "nothing was written"
        )
        self.suggestion = "replace the link with the file it points to, then retry"


def _parts_below(real_root: str, real: str) -> tuple[str, ...] | None:
    """The components of ``real`` below ``real_root``, or None when it is not
    below it. Compared by name first, then (case-insensitive filesystems and
    other spellings of one directory) by identity of an ancestor."""
    try:
        if os.path.commonpath([real_root, real]) == real_root:
            rel = os.path.relpath(real, real_root)
            return () if rel == "." else tuple(rel.split(os.sep))
    except ValueError:
        pass
    try:
        if not os.path.isdir(real_root):
            return None
        parts: list[str] = []
        cur = real
        while True:
            if os.path.exists(cur) and os.path.samefile(cur, real_root):
                return tuple(reversed(parts))
            up = os.path.dirname(cur)
            if up == cur:
                return None
            parts.append(os.path.basename(cur))
            cur = up
    except OSError:
        return None


def location_for_caller(root: Path | str | None, path: Path | str | None) -> str | None:
    """Where ``path`` is, as the current caller may be told: the one
    constructor of every server location placed in an answer
    (ADR-0052 decisions 3 and 5).

    The local process (the CLI, stdio MCP under it; ``is_local_process``)
    is the operator and gets ``path`` as given. A network caller -- REST, MCP
    over HTTP, at any tier or role, an operator key included -- gets the
    KB-relative POSIX path of a file inside ``root`` (``Folder.label``'s
    form), and None for the KB root itself, for a path that resolves outside
    the root (``..``, a link out), and when there is no root to measure
    against. A relative ``path`` is taken as KB-relative. The root may be
    registered through a link: both its spelling and its resolved folder
    count as the root.

    None means "leave it out": a caller drops the key rather than send an
    absolute path or a guess. No path (None or "") is no location: None,
    except that the local process keeps "" as it was.
    """
    from ..services.acting import is_local_process

    if path is None:
        return None
    if is_local_process():
        return str(path)
    if root is None or str(path) == "":
        return None
    given = Path(path) if Path(path).is_absolute() else Path(root) / path
    real_root = os.path.realpath(root)
    if not _parts_below(real_root, os.path.realpath(given)):
        return None  # the root itself, or a path that resolves outside it
    lexical = os.path.normpath(given)
    for base in (os.path.normpath(root), real_root):
        try:
            if os.path.commonpath([base, lexical]) == base and lexical != base:
                return os.path.relpath(lexical, base).replace(os.sep, "/")
        except ValueError:
            continue
    parts = _parts_below(real_root, os.path.realpath(given))
    return "/".join(parts) if parts else None


def kb_path_for_caller(root: Path | str | None) -> str | None:
    """A KB's own path as the caller may be told it: as configured for the
    local process, None (leave it out) for every network caller."""
    return location_for_caller(root, root)


def placed(row: dict, key: str, location: str | None) -> dict:
    """``row`` with ``key`` set to ``location`` where a ``location_for_caller``
    result is placed, and without it when that is None: left out, never
    null or a stand-in. Keeps the key's place in the row."""
    if location is None:
        row.pop(key, None)
    else:
        row[key] = location
    return row


def entry_for_caller(row: dict | None, root_of: Callable[[str | None], Path | None]) -> dict | None:
    """An entry row (a read's answer) with its ``file_path`` -- the entry's
    location, a column every read carries -- made by ``location_for_caller``
    against its KB's root (``root_of(kb_name)``). A location the caller may
    not be told is left out (the key is absent). Only that column is
    touched: an entry's own fields, a plugin type's ``path:`` included, are
    entry data. A copy; the local process gets the row itself."""
    from ..services.acting import is_local_process

    if not isinstance(row, dict) or "file_path" not in row or is_local_process():
        return row
    shaped = dict(row)
    location = location_for_caller(root_of(row.get("kb_name")), row["file_path"])
    if location is None:
        del shaped["file_path"]
    else:
        shaped["file_path"] = location
    return shaped


def entries_for_caller(
    rows: list[dict], root_of: Callable[[str | None], Path | None]
) -> list[dict]:
    """``entry_for_caller`` for each row of a list."""
    from ..services.acting import is_local_process

    if is_local_process():
        return rows
    return [entry_for_caller(row, root_of) for row in rows]  # type: ignore[misc]


def config_roots(config) -> Callable[[str | None], Path | None]:
    """``root_of`` for ``entry_for_caller``: a KB's configured root, None for
    a KB the configuration does not hold."""

    roots: dict[str, Path] | None = None

    def root_of(kb_name: str | None) -> Path | None:
        nonlocal roots
        if roots is None:  # once per call, on the first row
            roots = {kb.name: kb.path for kb in config.all_kbs()}
        return roots.get(kb_name) if kb_name else None

    return root_of


#: What a removal of one name would remove, as it stood when read
#: (:meth:`KBFiles.removal_state`): ``("bytes", data)`` for a regular file
#: with one name, else ``("name", ...)`` the name's identity (a link, a file
#: with more than one hard link, anything that is not a regular file); None
#: for no name. The two shapes are typed exactly, so a ``state[0]`` check
#: narrows the rest: ``state[3]`` of a "name" state is the file-type bits
#: from ``stat.S_IFMT``, an int.
RemovalState = (
    tuple[Literal["bytes"], bytes | None]
    | tuple[Literal["name"], int, int, int, int, int, int, int]
    | None
)
#: Told of each name a write itself created: ``(path under the root as the KB
#: names it, "folder" | "file")``. The record an undo may trust: a name found
#: taken, or made by another writer meanwhile, is never reported.
OnCreate = Callable[[Path, str], None]


def _removal_state(d: Folder, name: str) -> RemovalState:
    st = d.lstat(name)
    if st is None:
        return None
    if stat.S_ISREG(st.st_mode) and st.st_nlink == 1:
        return ("bytes", d.read(name, one_name=True))
    return (
        "name",
        st.st_dev,
        st.st_ino,
        stat.S_IFMT(st.st_mode),
        st.st_nlink,
        st.st_size,
        st.st_mtime_ns,
        st.st_ctime_ns,
    )


class Folder:
    """One KB folder, opened beneath the root without following a link.
    Every operation is relative to it (``fd``); off POSIX, to ``real``."""

    def __init__(self, fd: int | None, real: Path, rel: tuple[str, ...]):
        self.fd = fd
        self.real = real
        self.rel = rel

    def label(self, name: str) -> str:
        """``name``'s KB-relative path, for a message."""
        return "/".join((*self.rel, name))

    def _at(self, name: str) -> dict:
        return {"dir_fd": self.fd} if self.fd is not None else {}

    def _p(self, name: str) -> str:
        return name if self.fd is not None else str(self.real / name)

    def lstat(self, name: str) -> os.stat_result | None:
        try:
            return os.stat(self._p(name), follow_symlinks=False, **self._at(name))
        except FileNotFoundError:
            return None

    def readlink(self, name: str) -> Path:
        return Path(os.readlink(self._p(name), **self._at(name)))

    def read(self, name: str, *, one_name: bool = False) -> bytes | None:
        """The file's bytes, read without following a link; None when absent.
        A link where the file was is a refusal. With ``one_name``, so is a
        file with more than one hard link, checked on the open descriptor:
        its other name may be anywhere on the filesystem, and the inode
        cannot say where (ADR-0042 A2, the write rule, applied to a read),
        and a name that is not a regular file (a FIFO, a device) reads as
        absent, None."""
        try:
            fd = os.open(self._p(name), os.O_RDONLY | _NOFOLLOW | os.O_NONBLOCK, **self._at(name))
        except FileNotFoundError:
            return None
        except OSError as e:
            if e.errno == errno.ELOOP:
                raise KBFileOutsideRootError() from e
            raise
        try:
            if one_name:
                st = os.fstat(fd)
                if not stat.S_ISREG(st.st_mode):
                    # A FIFO or a device at the name holds no entry, and a
                    # read of one could block or never end: absent.
                    return None
                if st.st_nlink > 1:
                    logger.warning(
                        "Refusing %s: it has %d hard links", self.label(name), st.st_nlink
                    )
                    raise KBFileReadOutsideRootError()
            chunks = []
            while chunk := os.read(fd, 1 << 16):
                chunks.append(chunk)
            return b"".join(chunks)
        finally:
            os.close(fd)

    def writable(self, name: str) -> bool:
        if self.fd is not None:
            return os.access(name, os.W_OK, dir_fd=self.fd, follow_symlinks=False)
        return os.access(self.real / name, os.W_OK)

    def write_temp(
        self, name: str, data: bytes, like: os.stat_result | None, *, in_place: bool = True
    ) -> str | None:
        """``data`` in a new temp file beside ``name`` (fsynced; the mode and
        owner of ``like``, else a new file's mode under the umask). None when
        the folder takes no new file or the owner cannot be kept: the caller
        then writes in place. With ``in_place=False`` those raise instead (the
        ``OSError``, or ``OwnerNotKeptError``), and no temp file is left."""
        # The temp name keeps at most 64 bytes of the entry's, so a long entry
        # name (230+ bytes) still has a temp name under the 255-byte limit.
        # Cut on the name's bytes as the filesystem holds them (``fsencode``
        # undoes a non-UTF-8 name's surrogate escapes, which ``encode("utf-8")``
        # refused), then keep only what is valid UTF-8, so the temp name is
        # one every filesystem takes, APFS included.
        stem = os.fsencode(name)[:64].decode("utf-8", "ignore")
        tmp = f".{stem}.{secrets.token_hex(8)}.tmp"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW
        try:
            fd = os.open(self._p(tmp), flags, 0o600 if like else 0o666, **self._at(tmp))
        except OSError as e:
            # A folder that takes no new file, or (a filesystem with a shorter
            # limit) a temp name too long: an existing file is written in place.
            if (
                like is None
                or not in_place
                or not (isinstance(e, PermissionError) or e.errno == errno.ENAMETOOLONG)
            ):
                raise
            return None
        try:
            try:
                if like is not None:
                    os.fchmod(fd, stat.S_IMODE(like.st_mode))
                    mine = os.fstat(fd)
                    if hasattr(os, "fchown") and (
                        os.geteuid() == 0
                        or (mine.st_uid, mine.st_gid) != (like.st_uid, like.st_gid)
                    ):
                        try:
                            os.fchown(fd, like.st_uid, like.st_gid)
                        except OSError as e:
                            os.close(fd)
                            fd = -1
                            self.remove(tmp)
                            if not in_place:
                                raise OwnerNotKeptError(like.st_uid, like.st_gid) from e
                            return None
                view = memoryview(data)
                while view:
                    view = view[os.write(fd, view) :]
                os.fsync(fd)
            finally:
                if fd >= 0:
                    os.close(fd)
        except BaseException:
            self.remove(tmp)
            raise
        return tmp

    def write_in_place(
        self,
        name: str,
        data: bytes,
        why: str,
        checked: os.stat_result,
        *,
        expect: bytes | bytearray | memoryview | None = None,
    ) -> None:
        """Write ``data`` into the file the caller checked (``checked``), and
        only that inode, comparing ``expect`` in that same file: one
        descriptor reads the bytes compared and takes the bytes written.

        The name is opened ``O_NOFOLLOW | O_NONBLOCK`` (a FIFO swapped in
        cannot hang the lock), read-write when there is a compare and
        write-only when not (a file this process may write but not read is
        written, as before). The descriptor must be a regular file with one
        link and ``checked``'s ``st_dev``/``st_ino``: a hard link swapped in
        between the check and the open is refused (``HardLinked``), any other
        file is ``FileChanged``. Then ``O_NONBLOCK`` is cleared, the bytes are
        read through the descriptor and compared with ``expect`` (any
        bytes-like value; ``FileChanged`` with what is there), and only then
        is the file truncated and written. Nothing is changed before every
        check passes.

        After the write and its fsync the name is looked at again: if it no
        longer names the file written (an editor saved by renaming a new file
        over it meanwhile, so the bytes went to the unlinked old file), or
        that file gained a link, the write is ``FileChanged``, never reported
        as done.
        """
        access = os.O_WRONLY if expect is None else os.O_RDWR
        try:
            fd = os.open(self._p(name), access | _NOFOLLOW | os.O_NONBLOCK, **self._at(name))
        except OSError as e:
            if e.errno == errno.ELOOP:
                raise KBFileOutsideRootError() from e
            if e.errno in (errno.ENXIO, errno.ENOENT, errno.EISDIR):
                raise FileChanged(self.real / name, None) from e
            raise
        try:
            st = os.fstat(fd)
            if st.st_nlink > 1:
                raise HardLinked(self.label(name), st.st_nlink)
            if not stat.S_ISREG(st.st_mode) or (st.st_dev, st.st_ino) != (
                checked.st_dev,
                checked.st_ino,
            ):
                raise FileChanged(self.real / name, None)
            if hasattr(os, "set_blocking"):
                os.set_blocking(fd, True)  # a regular file now: plain blocking I/O
            if expect is not None:
                chunks = []
                while chunk := os.read(fd, 1 << 16):
                    chunks.append(chunk)
                on_disk = b"".join(chunks)
                if on_disk != bytes(expect):
                    raise FileChanged(self.real / name, on_disk)
        except BaseException:
            os.close(fd)
            raise
        logger.warning("Writing %s in place, not atomically: %s", self.label(name), why)
        with os.fdopen(fd, "r+b" if expect is not None else "wb") as f:
            f.seek(0)
            f.truncate(0)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
            written = os.fstat(f.fileno())
        now = self.lstat(name)
        if (
            now is None
            or (now.st_dev, now.st_ino) != (written.st_dev, written.st_ino)
            or now.st_nlink != 1
        ):
            raise FileChanged(self.real / name, None)

    def rename(self, tmp: str, name: str) -> None:
        """Put ``tmp`` at ``name``; never follows ``name``."""
        if self.fd is not None:
            os.rename(tmp, name, src_dir_fd=self.fd, dst_dir_fd=self.fd)
        else:
            os.replace(self.real / tmp, self.real / name)

    def link_exclusive(self, tmp: str, src: Folder, name: str) -> None:
        """Give ``src``'s ``tmp`` the name ``name`` here, refusing
        (``FileExistsError``) when the name is taken: a hard link, which is
        atomic; where the filesystem has none, claim the name with ``O_EXCL``
        and rename over the claim.

        Publish exactly the new file at ``name`` and leave nothing behind the
        caller cannot name, or raise with ``name`` as it was and ``tmp`` still
        the caller's. A link can be made and still raise (EIO after the link,
        or EEXIST on an NFS retransmit of a link that succeeded): either error
        first checks whether ``name`` now names ``tmp``'s file and treats that
        as the publish it is (#914). The O_EXCL placeholder is removed on a
        failure only while it is still ours (the claim's inode, or empty when
        that could not be read; #477, #914)."""
        try:
            if self.fd is not None:
                os.link(tmp, name, src_dir_fd=src.fd, dst_dir_fd=self.fd, follow_symlinks=False)
            else:
                os.link(src.real / tmp, self.real / name)
        except FileExistsError:
            if self._names_the_same_file(src, tmp, name):
                src.unlink_published(tmp, self.label(name))
                return
            raise
        except OSError:
            # EIO can be reported after the link was created (#914). Only when
            # the name is not ours does the O_EXCL fallback run, which is still
            # exclusive and re-raises real errors.
            if self._names_the_same_file(src, tmp, name):
                src.unlink_published(tmp, self.label(name))
                return
        else:
            src.unlink_published(tmp, self.label(name))
            return
        try:
            claim = os.open(
                self._p(name), os.O_CREAT | os.O_EXCL | os.O_WRONLY | _NOFOLLOW, **self._at(name)
            )
        except FileExistsError:
            raise
        except OSError as e:
            if e.errno not in _UNSUPPORTED:
                raise
            claim = None
        # From here the placeholder at ``name`` is ours: everything up to a
        # successful rename runs inside one cleanup scope.
        claimed: os.stat_result | None = None
        try:
            if claim is not None:
                try:
                    claimed = os.fstat(claim)
                finally:
                    os.close(claim)
            if self.fd is not None:
                os.rename(tmp, name, src_dir_fd=src.fd, dst_dir_fd=self.fd)
            else:
                os.replace(src.real / tmp, self.real / name)
        except BaseException:
            if claim is not None:
                with contextlib.suppress(OSError):
                    st = self.lstat(name)
                    ours = st is not None and (
                        os.path.samestat(claimed, st) if claimed is not None else st.st_size == 0
                    )
                    if ours:
                        self.remove(name)
            raise

    def _names_the_same_file(self, src: Folder, tmp: str, name: str) -> bool:
        """Whether ``name`` here now names the inode ``src``'s ``tmp`` holds."""
        try:
            a, b = src.lstat(tmp), self.lstat(name)
        except OSError:
            return False
        return a is not None and b is not None and os.path.samestat(a, b)

    def unlink_published(self, tmp: str, published: str) -> None:
        """Remove the temp name after a successful publish; one retry for a
        transient sharing error, then a warning (a second hard link blocks
        ``ids pin`` and keeps today's bytes past the next update, #752)."""
        try:
            self.unlink(tmp)
        except FileNotFoundError:
            return
        except OSError:
            try:
                self.unlink(tmp)
            except FileNotFoundError:
                return
            except OSError:
                logger.warning(
                    "published %s, but could not remove its temp name %s, a second "
                    "hard link to the same file; delete it by hand",
                    published,
                    self.label(tmp),
                    exc_info=True,
                )

    def unlink(self, name: str) -> None:
        os.unlink(self._p(name), **self._at(name))

    def rmdir(self, name: str) -> None:
        """Remove the empty folder ``name`` (never a link: ``rmdir`` of one
        is ENOTDIR)."""
        os.rmdir(self._p(name), **self._at(name))

    def remove(self, name: str) -> None:
        with contextlib.suppress(FileNotFoundError):
            self.unlink(name)

    def fsync(self) -> None:
        if self.fd is None:
            return
        with contextlib.suppress(OSError):  # a filesystem that refuses a directory fsync
            os.fsync(self.fd)


class KBFiles:
    """Writes, moves and removes the files of one KB, strictly inside its
    resolved root."""

    def __init__(self, root: str | os.PathLike[str]):
        self.root = Path(root)
        #: The root resolved once, when this object is made: every decision
        #: and every open made through this object use the same answer. The
        #: entry writer makes one per write; the reconcile one per batch.
        self.real_root = os.path.realpath(self.root)

    def _absolute(self, path: str | os.PathLike[str]) -> Path:
        p = Path(path)
        return p if p.is_absolute() else self.root / p

    def contains(self, path: str | os.PathLike[str]) -> bool:
        """Whether ``path`` resolves inside the root (no I/O beyond resolving),
        against the root as resolved for this write."""
        return self.resolved(path) is not None

    def resolved(self, path: str | os.PathLike[str]) -> Path | None:
        """Where ``path`` leads, spelled under ``self.root`` (the root as the
        KB names it, not its real path), or None when it leads out of the
        root or cannot be resolved. The one answer to "does this name lead
        out of the KB" (``contains``); no I/O beyond resolving, and nothing
        is opened. A dangling link resolves to the missing name it points
        at. Used to find which KB file an in-KB link names (#1262)."""
        try:
            real = os.path.realpath(self._absolute(path))
        except (OSError, ValueError, RuntimeError):
            return None
        parts = _parts_below(self.real_root, real)
        return None if parts is None else self.root.joinpath(*parts)

    def check(self, path: str | os.PathLike[str], what: str = "file") -> bool:
        """``contains``, logging once per file when not."""
        if self.contains(path):
            return True
        return inside_or_warn(self.root, self._absolute(path), what)

    def require(self, path: str | os.PathLike[str]) -> None:
        """Raise ``KBFileOutsideRootError`` unless ``path`` resolves inside the root."""
        self._rel_resolved(path)

    def _rel_resolved(self, path: str | os.PathLike[str]) -> tuple[str, ...]:
        """Components of the fully resolved ``path`` below the root."""
        real = os.path.realpath(self._absolute(path))
        parts = _parts_below(self.real_root, real)
        if parts is None:
            logger.warning("Refusing %s: it resolves outside the KB root %s", path, self.root)
            raise KBFileOutsideRootError()
        return parts

    @staticmethod
    def _refuse_ledger_dir(parts: tuple[str, ...]) -> None:
        """Refuse ``parts`` (resolved, below the root) when they lie under
        ``.kb/meta/``: the guard is on where a path leads, so any spelling of
        it (``root / ".kb" / "meta"``, a joined string, a linked folder that
        resolves there) is caught alike. Compared without letter case, so a
        case-insensitive filesystem's ``.KB/Meta`` is caught too."""
        if tuple(p.casefold() for p in parts[: len(_LEDGER_PARTS)]) == _LEDGER_PARTS:
            logger.warning("Refusing a write under .kb/meta/: only the ledger writer writes there")
            raise KBLedgerDirWriteError()

    def _rel_named(self, path: str | os.PathLike[str]) -> tuple[str, ...]:
        """Components of ``path`` as a name: its parent resolved, its last
        component kept (what unlink and move act on). The target it resolves
        to must also be inside the root."""
        p = self._absolute(path)
        if not self.contains(p):
            logger.warning("Refusing %s: it resolves outside the KB root %s", path, self.root)
            raise KBFileOutsideRootError()
        parts = _parts_below(self.real_root, os.path.realpath(p.parent))
        if parts is None or p.name in ("", ".", ".."):
            logger.warning("Refusing %s: its folder resolves outside the KB root", path)
            raise KBFileOutsideRootError()
        return (*parts, p.name)

    # -- opening beneath the root ---------------------------------------------

    def _open_dir(
        self,
        parts: tuple[str, ...],
        *,
        create: bool = False,
        on_create: OnCreate | None = None,
    ) -> int:
        fd = os.open(self.real_root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            for i, name in enumerate(parts):
                try:
                    nfd = os.open(name, os.O_RDONLY | _DIR_FLAGS, dir_fd=fd)
                except FileNotFoundError:
                    if not create:
                        raise
                    try:
                        os.mkdir(name, 0o777, dir_fd=fd)
                    except FileExistsError:
                        pass  # made by another writer meanwhile: not this call's
                    else:
                        if on_create is not None:
                            on_create(self.root.joinpath(*parts[: i + 1]), "folder")
                    nfd = os.open(name, os.O_RDONLY | _DIR_FLAGS, dir_fd=fd)
                except OSError as e:
                    if e.errno in (errno.ELOOP, errno.ENOTDIR):
                        logger.warning("Refusing a path under %s: a folder changed", self.root)
                        raise KBFileOutsideRootError() from e
                    raise
                os.close(fd)
                fd = nfd
            return fd
        except BaseException:
            os.close(fd)
            raise

    def _make_levels(self, parts: tuple[str, ...], on_create: OnCreate | None) -> None:
        """Off POSIX: make each missing folder of ``parts`` under the real
        root, reporting each this call made (``on_create``)."""
        for i in range(len(parts)):
            try:
                Path(self.real_root, *parts[: i + 1]).mkdir()
            except FileExistsError:
                continue
            if on_create is not None:
                on_create(self.root.joinpath(*parts[: i + 1]), "folder")

    @contextlib.contextmanager
    def folder(
        self,
        path: str | os.PathLike[str],
        *,
        named: bool = False,
        create: bool = False,
        on_create: OnCreate | None = None,
        write: bool = False,
        ledger: bool = False,
    ) -> Iterator[tuple[Folder, str]]:
        """``path``'s folder, opened beneath the root without following a
        link, and the file's name in it: the resolved file (a link inside
        written through), or with ``named`` the name itself (what a move or
        a removal acts on). ``create`` makes missing folders, beneath the
        root. ``write`` (or ``create``): the caller writes, moves or removes
        there, so a path under ``.kb/meta/`` is refused unless ``ledger``,
        which only ``storage.meta_append`` passes (a test reads the source
        for any other)."""
        parts = self._rel_named(path) if named else self._rel_resolved(path)
        if not parts:
            raise IsADirectoryError("the KB's folder itself is not a file")
        if (write or create) and not ledger:
            self._refuse_ledger_dir(parts)
        rel = parts[:-1]
        real = Path(self.real_root, *rel)
        if not _HAS_DIR_FD:
            if create:
                self._make_levels(rel, on_create)
            yield Folder(None, real, rel), parts[-1]
            return
        fd = self._open_dir(rel, create=create, on_create=on_create)
        try:
            yield Folder(fd, real, rel), parts[-1]
        finally:
            os.close(fd)

    # -- reading ------------------------------------------------------------

    def read_bytes(
        self,
        path: str | os.PathLike[str],
        *,
        within: str | None = None,
    ) -> bytes | None:
        """The bytes of ``path``, read only where it resolves inside the root,
        the way a write is placed: a link inside the KB that points out of
        it is ``KBFileOutsideRootError`` and nothing is read. The file is
        opened beneath the root without following a link. None when absent.

        When ``within`` is given (e.g. ``"_templates"``), the resolved file
        must also lie inside that subdirectory of the root; a link or parent
        traversal that resolves elsewhere in the KB raises
        ``KBFileReadOutsideRootError``.

        A file with more than one hard link is refused the same way: its
        other names may be outside the KB, and nothing on the inode says
        where, so it cannot be proven to be the KB's.

        Confine a read by comparing resolved paths (``_rel_resolved``), never
        literal folder names: a hand-maintained KB may make a folder such as
        ``_templates`` a link to another folder inside the KB, and that layout
        is supported (design principle 2).

        For every reader whose bytes may reach someone else: export, and the
        indexer and repository loads that the index-backed exports and reads
        serve from. What a link points at outside the KB is not the KB's to
        give.
        """
        try:
            with self.folder(path) as (d, name):
                if within is not None:
                    prefix = self._rel_resolved(self.root / within)
                    if not prefix or d.rel[: len(prefix)] != prefix:
                        raise KBFileReadOutsideRootError()
                return d.read(name, one_name=True)
        except FileNotFoundError:
            return None
        except KBFileReadOutsideRootError:
            raise
        except KBFileOutsideRootError as e:
            raise KBFileReadOutsideRootError() from e

    @staticmethod
    def _asset_lstat(root: Path, candidate: Path, *, last: bool) -> os.stat_result | None:
        """Pathname fallback. Refuse a changed parent before inspecting its child."""

        def checked_lstat(path: Path) -> os.stat_result:
            info = os.lstat(path)
            if getattr(info, "st_file_attributes", 0) & getattr(
                stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0
            ):
                raise KBFileOutsideRootError()
            return info

        if not candidate.is_relative_to(root):
            raise KBFileOutsideRootError()
        try:
            if candidate.parent.resolve(strict=True) != candidate.parent:
                raise KBFileOutsideRootError()
            info = checked_lstat(candidate)
            if not last or not stat.S_ISREG(info.st_mode):
                return info

            # Only resolve after inspecting every component, including the leaf.
            resolved = candidate.resolve(strict=True)
            if not resolved.is_relative_to(root) or resolved != candidate:
                raise KBFileOutsideRootError()
            return checked_lstat(resolved)
        except FileNotFoundError:
            return None
        except RuntimeError as exc:  # symlink loop during resolution
            raise KBFileOutsideRootError() from exc

    def asset_exists(self, relative: Path) -> bool:
        """Check for a regular file, inspecting links before following them.

        Without dir_fd, reject Windows reparse points and recheck containment
        before testing the resolved path directly. A directory swap during
        resolution or before lstat can still cause a probe outside the KB.
        """
        if relative.anchor or ".." in relative.parts:
            raise KBFileOutsideRootError()
        root = Path(self.real_root)
        parent = root
        pending = list(reversed(relative.parts))
        hops = 0
        while pending:
            name = pending.pop()
            if name == "..":
                if parent == root:
                    raise KBFileOutsideRootError()
                parent = parent.parent
                continue
            parts = parent.relative_to(root).parts
            fd = self._open_dir(parts) if _HAS_DIR_FD else None
            try:
                folder = Folder(fd, parent, parts)
                info = (
                    folder.lstat(name)
                    if fd is not None
                    else self._asset_lstat(root, parent / name, last=not pending)
                )
                if info is None:
                    return False
                if stat.S_ISLNK(info.st_mode):
                    hops += 1
                    if hops > 40:
                        raise KBFileOutsideRootError()
                    link = folder.readlink(name)
                    if link.anchor:
                        if not link.is_relative_to(root):
                            raise KBFileOutsideRootError()
                        parent = root
                        link = link.relative_to(root)
                    pending.extend(reversed(link.parts))
                elif not pending:
                    return stat.S_ISREG(info.st_mode)
                elif stat.S_ISDIR(info.st_mode):
                    parent /= name
                else:
                    return False
            finally:
                if fd is not None:
                    os.close(fd)
        return False

    def present(self, path: str | os.PathLike[str]) -> bool:
        """Whether ``path`` is taken, as this KB answers it: the probe for a
        caller that then reads, writes or lists through ``KBFiles``
        (ADR-0052 N1, N4).

        It answers True for a path that resolves outside the root (a link
        out, dangling or not, or a folder on the way that is one): the read
        or write that follows refuses it (``OUTSIDE_KB_ROOT``), so that
        refusal is the answer whichever way the link points, and never
        "absent" because a file outside is missing. For a path that resolves
        inside, it answers whether that path exists, which only the KB's own
        files decide. ``Path.exists`` follows a link out, and so answers what
        lies outside.

        A name no file can have (a component longer than the filesystem
        allows, ENAMETOOLONG) is absent. Where the OS will not say (a folder
        this process cannot search, an I/O error) the answer is
        ``KBPresenceUnknownError`` (code ``KB_UNREADABLE``, never retryable,
        one fixed message): each caller handles it or lets it stop the
        operation (#1542).

        Limit: where a path resolves is decided by ``os.path.realpath``,
        which follows every link on the way. A link out of the KB whose
        target outside is itself a link back into the KB resolves inside, so
        that answer depends on the outside link (the same limit applies to
        ``read_bytes`` and to every write).
        """
        if not self.contains(path):
            return True
        # ``os.stat`` itself, not ``os.path.exists`` (which answers False for
        # every error, so a folder this process cannot search would read as
        # "absent" and index health would call the file missing) and not
        # ``Path.exists`` (whose set of absent errnos changes between Python
        # versions). The answer is three-way: True, False, or
        # ``KBPresenceUnknownError``; no raw ``OSError`` leaves here.
        try:
            os.stat(self._absolute(path))
        except OSError as e:
            if e.errno in _ABSENT_ERRNOS:
                return False
            raise KBPresenceUnknownError() from e
        return True

    def not_a_folder(self, path: str | os.PathLike[str]) -> str | None:
        """The first name on ``path`` (below the root, as the KB names it)
        that is there and is not a folder, KB-relative, or None when every
        name on it is a folder or absent: what ``make_dirs(path)`` would fail
        on, decided before anything is written. A link inside the KB counts
        as what it points at, as ``make_dirs`` writes through it (a dangling
        one is absent: ``make_dirs`` makes its target). Call it on a path
        ``contains`` accepted.

        A name the OS will not resolve to anything because of what it is
        is named too: a link whose target passes through a file (ENOTDIR;
        a file standing where a folder is named on the way is caught one
        step earlier, as itself) and a link loop (ELOOP). A name no file
        can have (ENAMETOOLONG) is absent, as for ``present``. Where the OS
        will not say for any other reason (a folder this process cannot
        search, an I/O error), the answer is ``KBPresenceUnknownError``, as
        for ``present``."""
        p = Path(path)
        parts = p.relative_to(self.root).parts if p.is_absolute() else p.parts
        here = self.root
        for i, name in enumerate(parts):
            here = here / name
            try:
                st = os.stat(here)
            except OSError as e:
                if e.errno in (errno.ENOENT, errno.ENAMETOOLONG):
                    return None
                if e.errno in (errno.ENOTDIR, errno.ELOOP):
                    return "/".join(parts[: i + 1])
                raise KBPresenceUnknownError() from e
            if not stat.S_ISDIR(st.st_mode):
                return "/".join(parts[: i + 1])
        return None

    def make_dirs(self, path: str | os.PathLike[str], *, on_create: OnCreate | None = None) -> None:
        """Make the folder ``path`` and any missing folders above it,
        beneath the root, each opened without following a link
        (``_open_dir(create=True)``, as a write makes a file's folder). A
        path that resolves outside the root, or a folder on the way swapped
        for a link, is ``KBFileOutsideRootError`` and nothing is made,
        whatever lies outside.

        ``on_create(path, "folder")`` is called for each folder this call
        itself made, as soon as it is made (before anything else can fail):
        never for one already there, or made by another writer meanwhile."""
        parts = self._rel_resolved(path)
        self._refuse_ledger_dir(parts)
        if not _HAS_DIR_FD:
            self._make_levels(parts, on_create)
            return
        os.close(self._open_dir(parts, create=True, on_create=on_create))

    # -- the write rules ----------------------------------------------------

    def require_writable(self, path: str | os.PathLike[str]) -> None:
        """Refuse a write of ``path`` unless it resolves inside the root and
        is not a file with more than one hard link (``HardLinked``). A check
        for a caller's early answer; the write decides again."""
        parts = self._rel_resolved(path)
        if not parts:
            raise IsADirectoryError("the KB's folder itself is not a file")
        self._refuse_ledger_dir(parts)
        try:
            links = os.stat(self._absolute(path)).st_nlink
        except FileNotFoundError:
            return
        if links > 1:
            raise HardLinked("/".join(parts), links)

    def require_movable(self, src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        """Refuse a move of ``src`` to ``dst`` unless ``src`` is no symbolic
        link and is writable, its folder is inside the root, and ``dst`` is
        writable. A check for a caller's early answer; the move decides again."""
        self._refuse_ledger_dir(self._rel_named(src))
        try:
            if stat.S_ISLNK(os.lstat(self._absolute(src)).st_mode):
                raise KBFileIsLinkError()
        except FileNotFoundError:
            pass
        self.require_writable(src)
        self.require_writable(dst)

    def require_removable(self, path: str | os.PathLike[str]) -> None:
        """Refuse removing ``path`` unless the file it names and the folder it
        is named in resolve inside the root, and not under ``.kb/meta/``."""
        self._refuse_ledger_dir(self._rel_named(path))

    # -- the writes -----------------------------------------------------------

    @staticmethod
    def _locked(real: list[Path], folders: list[Folder], lock_timeout: float, step) -> bool:
        """Run ``step`` under the momentary lock of ``real``'s paths; outside
        git, without it. Returns whether it ran locked.

        Under the lock, first: each of ``folders`` (``real[i]``'s folder,
        opened before the lock was taken) is the directory the held key names,
        so a write goes only through a folder its lock covers. A folder
        replaced between the open and the lock is ``KBFolderChanged`` and
        ``step`` does not run."""
        try:
            with file_lock(*real, timeout=lock_timeout) as keys:
                for key, folder, path in zip(keys, folders, real, strict=True):
                    if folder.fd is None:
                        continue
                    st = os.fstat(folder.fd)
                    if key.split("/", 1)[0] != f"{st.st_dev}:{st.st_ino}":
                        raise KBFolderChanged(folder.label(path.name), None)
                step()
            return True
        except NotInGitRepository:
            step()
            return False

    def write_bytes(
        self,
        path: str | os.PathLike[str],
        data: bytes,
        *,
        expect: bytes | object | None = None,
        expect_folder: tuple[int, int] | None = None,
        in_place: bool = True,
        lock_timeout: float = LOCK_TIMEOUT,
        on_create: OnCreate | None = None,
    ) -> bool:
        """Replace (or, with ``expect=ABSENT``, create) the file at ``path``
        with ``data``, inside the root; return whether it ran under the lock.

        ``expect`` bytes: the file must still hold them (``FileChanged``
        otherwise, nothing written). ``ABSENT``: the name must be free
        (``FileExistsError``); the publish is an exclusive link, so two creates
        racing give one file and one refusal. ``None``: no compare and no lock.
        ``expect_folder``: the ``(st_dev, st_ino)`` of the folder the caller
        checked; another folder at that path is ``KBFolderChanged``.
        A file with more than one hard link is refused (``HardLinked``), so is
        one this process may not write (``PermissionError``).
        ``in_place=False``: never fall back to writing the file in place; a
        temp file that cannot be made, or given the original's owner and
        group, is a refusal (the ``OSError``, ``OwnerNotKeptError``) instead.
        ``on_create(path, kind)``: called for each folder this call made on
        the way (``"folder"``) and, with ``ABSENT``, for the file once this
        call has published it (``"file"``), before anything after can fail;
        never for a name the exclusive create found taken.
        """
        if (
            expect is not None
            and expect is not ABSENT
            and not isinstance(expect, (bytes, bytearray, memoryview))
        ):
            raise TypeError(
                f"expect must be bytes-like, ABSENT or None, not {type(expect).__name__}"
            )
        if expect is not None:
            check_timeout(lock_timeout)
        creating = expect is ABSENT
        with self.folder(path, create=creating, on_create=on_create, write=True) as (d, name):
            if expect_folder is not None and d.fd is not None:
                here = os.fstat(d.fd)
                if (here.st_dev, here.st_ino) != expect_folder:
                    raise KBFolderChanged(d.label(name), None)
            like = d.lstat(name)
            if like is not None and not creating:
                self._refuse_unwritable(d, name, like)
            tmp = d.write_temp(name, data, None if creating else like, in_place=in_place)
            real = d.real / name

            def step() -> None:
                st = d.lstat(name)
                if creating:
                    if st is not None:
                        raise FileExistsError(d.label(name))
                    assert tmp is not None  # a new file: write_temp raises rather than None
                    d.link_exclusive(tmp, d, name)
                    if on_create is not None:
                        on_create(self.root.joinpath(*d.rel, name), "file")
                    return
                if st is not None:
                    self._refuse_unwritable(d, name, st)
                if tmp is None:
                    # In place: the compare and the write go through one
                    # descriptor, so the file compared is the file written.
                    if st is None:
                        raise FileChanged(real, None)
                    d.write_in_place(
                        name,
                        data,
                        "the folder takes no new file, or the owner",
                        checked=st,
                        # ABSENT returned above; any bytes-like value is compared.
                        expect=expect,  # type: ignore[arg-type]
                    )
                    return
                if expect is not None:
                    on_disk = d.read(name)
                    if on_disk != expect:
                        raise FileChanged(real, on_disk)
                d.rename(tmp, name)

            try:
                if expect is None:
                    step()
                    locked = False
                else:
                    locked = self._locked([real], [d], lock_timeout, step)
            except BaseException:
                if tmp is not None:
                    d.remove(tmp)
                raise
            d.fsync()
            return locked

    @staticmethod
    def _refuse_unwritable(d: Folder, name: str, st: os.stat_result) -> None:
        if stat.S_ISLNK(st.st_mode):  # swapped in after the resolve
            raise KBFileOutsideRootError()
        if not stat.S_ISREG(st.st_mode):
            raise IsADirectoryError(f"{d.label(name)} is not a regular file")
        if st.st_nlink > 1:
            raise HardLinked(d.label(name), st.st_nlink)
        if not d.writable(name):
            raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), d.label(name))

    def move_bytes(
        self,
        src: str | os.PathLike[str],
        expect: bytes,
        dst: str | os.PathLike[str],
        data: bytes,
        *,
        lock_timeout: float = LOCK_TIMEOUT,
    ) -> bool:
        """Publish ``data`` at ``dst`` (never over a file there:
        ``FileExistsError``) and remove ``src``, which must still hold
        ``expect`` (``FileChanged``), as one write under one lock for both
        paths; return whether it ran locked. ``src`` is the name itself: a
        link there is refused (``KBFileIsLinkError``), never followed to its
        target. ``dst``'s folders are made beneath the root."""
        check_timeout(lock_timeout)
        self.require_movable(src, dst)
        with (
            self.folder(src, named=True, write=True) as (s, sname),
            self.folder(dst, create=True) as (t, tname),
        ):
            tmp = t.write_temp(tname, data, None)
            assert tmp is not None  # a new file: write_temp raises rather than None

            def step() -> None:
                st = s.lstat(sname)
                if st is None:
                    raise FileChanged(s.real / sname, None)
                if stat.S_ISLNK(st.st_mode):
                    raise KBFileIsLinkError()
                self._refuse_unwritable(s, sname, st)
                on_disk = s.read(sname)
                if on_disk != expect:
                    raise FileChanged(s.real / sname, on_disk)
                t.link_exclusive(tmp, t, tname)
                s.unlink(sname)

            try:
                locked = self._locked([s.real / sname, t.real / tname], [s, t], lock_timeout, step)
            except BaseException:
                t.remove(tmp)
                raise
            t.fsync()
            s.fsync()
            return locked

    def move(self, src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        """Rename ``src`` to ``dst`` as it is (same inode), both inside the
        root, never replacing an existing ``dst`` (``FileExistsError``) and
        never moving a link as its target. ``dst``'s folders are made."""
        self.require_movable(src, dst)
        with (
            self.folder(src, named=True, write=True) as (s, sname),
            self.folder(dst, create=True) as (t, tname),
        ):
            st = s.lstat(sname)
            if st is not None and stat.S_ISLNK(st.st_mode):
                raise KBFileIsLinkError()
            if t.fd is not None:
                os.link(sname, tname, src_dir_fd=s.fd, dst_dir_fd=t.fd, follow_symlinks=False)
            else:
                os.link(s.real / sname, t.real / tname)
            try:
                s.unlink(sname)
            except BaseException:
                t.unlink(tname)  # one name, not two
                raise

    def removal_state(self, path: str | os.PathLike[str]) -> RemovalState:
        """What removing the name ``path`` would remove, read now: the bytes
        of a regular file with one name (the bytes a load reads), else the
        name's identity, never what a link points at. The state
        :meth:`unlink_unchanged` compares."""
        self.require_removable(path)
        with self.folder(path, named=True) as (d, name):
            return _removal_state(d, name)

    def unlink_unchanged(
        self,
        expected: Sequence[tuple[str | os.PathLike[str], RemovalState]],
        *,
        lock_timeout: float = LOCK_TIMEOUT,
    ) -> bool:
        """Remove every name in ``expected`` as one write under the momentary
        lock of all of them, only if each still is the state given
        (:meth:`removal_state`); return whether it ran locked. One that
        changed is ``FileChanged`` and nothing is removed. A name expected
        absent (None) must still be absent. Each comparison and unlink goes
        through the folder opened beneath the root; outside git, without the
        lock, as every write there. A link name is compared but not locked:
        the lock is its target's, whose bytes a removal of the link keeps."""
        check_timeout(lock_timeout)
        for path, _state in expected:
            self.require_removable(path)
        if not expected:
            return False  # nothing to remove, nothing to lock
        with contextlib.ExitStack() as stack:
            opened = [
                (*stack.enter_context(self.folder(path, named=True, write=True)), state)
                for path, state in expected
            ]

            def step() -> None:
                for d, name, state in opened:
                    if _removal_state(d, name) != state:
                        raise FileChanged(d.real / name, None)
                for d, name, state in opened:
                    if state is not None:
                        # Two names in ``expected`` can reach one file (a
                        # folder link inside the KB): the second finds it gone.
                        d.remove(name)

            # The lock is a file's (``lock_key`` follows a link to its
            # target), and a link is removed as a name, never the bytes it
            # points at: a link name is compared, not locked.
            held = [
                (d, name)
                for d, name, state in opened
                if not (state is not None and state[0] == "name" and stat.S_ISLNK(state[3]))
            ]
            if held:
                locked = self._locked(
                    [d.real / name for d, name in held], [d for d, _ in held], lock_timeout, step
                )
            else:
                step()
                locked = False
            for d, _, _ in opened:
                d.fsync()
            return locked

    def remove_empty_folder(self, path: str | os.PathLike[str]) -> bool:
        """Remove the folder named ``path`` if it is still an empty folder,
        beneath the root, opened without following a link; whether it was
        removed. A name that is gone, holds anything, or is not a folder (a
        link to one included) is left as it is: the undo of a folder this
        process made, which takes nothing that arrived since."""
        try:
            with self.folder(path, named=True, write=True) as (d, name):
                d.rmdir(name)
        except OSError as e:
            if e.errno in (errno.ENOENT, errno.ENOTEMPTY, errno.EEXIST, errno.ENOTDIR):
                return False
            raise
        return True

    def unlink(self, path: str | os.PathLike[str], *, missing_ok: bool = True) -> None:
        """Remove the name ``path`` (a link as a link), inside the root."""
        with self.folder(path, named=True, write=True) as (d, name):
            try:
                d.unlink(name)
            except FileNotFoundError:
                if not missing_ok:
                    raise
