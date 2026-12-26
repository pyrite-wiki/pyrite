"""The one writer for files Pyrite writes into a folder the operator chose.

An export (collection, site, KB) and ``pyrite init`` write into a folder the
operator named. Everything they create there must land inside that folder,
whatever was already in it: a folder that is a cloned repository, a previous
export or a downloaded site can hold links that Pyrite did not make.

:class:`NoFollowWriter` is given the chosen folder once. That folder is
resolved (the operator may have chosen a link, and it is followed: the choice
is theirs); every name beneath it is created and opened without following a
link:

* each folder between the chosen folder and the file is made if missing and
  then opened ``O_NOFOLLOW | O_DIRECTORY`` beneath the previous one (``dir_fd``);
* the file is opened ``O_NOFOLLOW`` through its folder's descriptor, and must
  be a regular file with one link before it is truncated and written.

An existing symbolic link (dangling or not) at the file or at any folder on
the way, a file with more than one hard link (its other names may be outside
the folder), or anything that is not a regular file at the file's name is
refused with :class:`~pyrite.exceptions.UnsafeDestinationError`
(``UNSAFE_DESTINATION``) before that file is written. Files an export wrote
before the refusal stay; nothing outside the chosen folder changes.

Limits, stated:

* off POSIX (no ``dir_fd`` / ``O_NOFOLLOW``) each path is checked by resolving
  it and comparing, then written by path, which leaves a swap window there;
* the chosen folder itself is resolved once per writer and opened by that
  path: a folder replaced meanwhile is not detected (it is the operator's);
* a hard link made to the file after the ``fstat`` sees the write.
"""

from __future__ import annotations

import errno
import os
import stat
from pathlib import Path, PurePath

from ..exceptions import UnsafeDestinationError

__all__ = ["DIR_FLAGS", "NoFollowWriter", "no_link"]

_HAS_DIR_FD = (
    os.open in os.supports_dir_fd
    and os.mkdir in os.supports_dir_fd
    and os.stat in os.supports_dir_fd
    and hasattr(os, "O_DIRECTORY")
    and hasattr(os, "O_NOFOLLOW")
)
DIR_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
_FILE_FLAGS = (
    os.O_WRONLY
    | os.O_CREAT
    | getattr(os, "O_NOFOLLOW", 0)
    # A FIFO at the name must not block the open; it is refused below.
    | getattr(os, "O_NONBLOCK", 0)
    | getattr(os, "O_CLOEXEC", 0)
    | getattr(os, "O_BINARY", 0)
)
# What an O_NOFOLLOW open of a symbolic link fails with (Linux and macOS:
# ELOOP; FreeBSD: EMLINK).
_LINK_ERRNOS = {errno.ELOOP, errno.EMLINK}

_MESSAGE = (
    "The destination contains a link where Pyrite writes (a symbolic link, or a "
    "file with more than one hard link); that file was not written"
)


def _refuse() -> UnsafeDestinationError:
    return UnsafeDestinationError(_MESSAGE)


def no_link(path: Path) -> Path:
    """Return `path` if nothing in it is a link, else raise.

    `path` is built from an already-resolved root plus sanitised components,
    so its real path differs from it only when an existing component (the
    last one included, even a dangling one) is a link. A check, not a write:
    :class:`NoFollowWriter` is the writer, and uses this only off POSIX.
    """
    if os.path.realpath(path) != str(path):
        raise _refuse()
    return path


def _parts(rel: str | PurePath) -> tuple[str, ...]:
    """The components of a path relative to the chosen folder.

    The callers build these from sanitised names; an absolute path, ``..`` or
    an empty name is refused rather than trusted.
    """
    p = PurePath(rel)
    if p.is_absolute() or p.anchor:
        raise _refuse()
    parts = tuple(x for x in p.parts if x not in ("", "."))
    if any(x == ".." for x in parts):
        raise _refuse()
    return parts


class NoFollowWriter:
    """Create folders and write files beneath one chosen folder, following no
    link beneath it. See the module docstring."""

    def __init__(self, chosen: Path | str):
        self.root = Path(os.path.realpath(chosen))

    # -- public --------------------------------------------------------------

    def make_dir(self, rel: str | PurePath = "") -> Path:
        """Make the folder `rel` beneath the chosen folder (and any folder on
        the way). Returns its path."""
        parts = _parts(rel)
        if _HAS_DIR_FD:
            fd = self._open_dirs(parts)
            os.close(fd)
        else:
            self._mkdirs_by_path(parts)
        return self.root.joinpath(*parts)

    def put_bytes(self, rel: str | PurePath, data: bytes) -> Path:
        """Write `data` to the file `rel` beneath the chosen folder, making the
        folders on the way. Returns its path."""
        parts = _parts(rel)
        if not parts:
            raise _refuse()
        *dirs, name = parts
        if _HAS_DIR_FD:
            dfd = self._open_dirs(tuple(dirs))
            try:
                self._write_at(dfd, name, data)
            finally:
                os.close(dfd)
        else:
            folder = self._mkdirs_by_path(tuple(dirs))
            self._write_by_path(folder / name, data)
        return self.root.joinpath(*parts)

    def put_text(self, rel: str | PurePath, text: str, encoding: str = "utf-8") -> Path:
        """`put_bytes` of `text` encoded (no newline translation)."""
        return self.put_bytes(rel, text.encode(encoding))

    # -- POSIX: through descriptors -----------------------------------------

    def _open_dirs(self, parts: tuple[str, ...]) -> int:
        self.root.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            for name in parts:
                try:
                    os.mkdir(name, 0o777, dir_fd=fd)
                except FileExistsError:
                    pass  # an existing name (a link included) is judged by the open
                try:
                    nfd = os.open(name, DIR_FLAGS, dir_fd=fd)
                except OSError as e:
                    if e.errno in _LINK_ERRNOS or _is_link_at(fd, name):
                        raise _refuse() from None
                    raise
                os.close(fd)
                fd = nfd
        except BaseException:
            os.close(fd)
            raise
        return fd

    @staticmethod
    def _write_at(dfd: int, name: str, data: bytes) -> None:
        try:
            ffd = os.open(name, _FILE_FLAGS, 0o666, dir_fd=dfd)
        except OSError as e:
            if e.errno in _LINK_ERRNOS or _not_a_file_or_folder_at(dfd, name):
                raise _refuse() from None
            raise
        try:
            _check_and_write(ffd, data)
        finally:
            os.close(ffd)

    # -- off POSIX: by path ---------------------------------------------------

    def _mkdirs_by_path(self, parts: tuple[str, ...]) -> Path:
        self.root.mkdir(parents=True, exist_ok=True)
        cur = self.root
        for name in parts:
            cur = no_link(cur / name)
            cur.mkdir(exist_ok=True)
        return cur

    @staticmethod
    def _write_by_path(path: Path, data: bytes) -> None:
        no_link(path)
        ffd = os.open(path, _FILE_FLAGS, 0o666)
        try:
            _check_and_write(ffd, data)
        finally:
            os.close(ffd)


def _is_link_at(dfd: int, name: str) -> bool:
    try:
        return stat.S_ISLNK(os.stat(name, dir_fd=dfd, follow_symlinks=False).st_mode)
    except OSError:
        return False


def _not_a_file_or_folder_at(dfd: int, name: str) -> bool:
    """A link, FIFO, socket or device at `name` (the open failed on it: a FIFO
    with no reader fails ENXIO under O_NONBLOCK)."""
    try:
        mode = os.stat(name, dir_fd=dfd, follow_symlinks=False).st_mode
    except OSError:
        return False
    return not (stat.S_ISREG(mode) or stat.S_ISDIR(mode))


def _check_and_write(ffd: int, data: bytes) -> None:
    st = os.fstat(ffd)
    if not stat.S_ISREG(st.st_mode) or st.st_nlink > 1:
        raise _refuse()
    if hasattr(os, "set_blocking"):
        os.set_blocking(ffd, True)
    os.ftruncate(ffd, 0)
    view = memoryview(data)
    while view:
        n = os.write(ffd, view)
        view = view[n:]
