"""One rule for undoing a partial operation.

A multi-step operation that creates things owns one ``UndoLog``. It records
each thing the moment a create proves this call made it (an exclusive mkdir,
an insert-only claim, a ``KBFiles`` ``on_create`` callback), never "it was
absent when I looked". If the operation is refused or fails, the log undoes
exactly what it recorded, in reverse order, and nothing else: something that
existed before the call is never removed, renamed or rewritten.

- ``record(label, undo)``: ``undo`` removes the thing. It returns normally
  when the thing is removed or already gone, raises ``UndoKept`` when the
  thing has changed since this call made it (bytes differ, a folder is no
  longer empty) and so is no longer only this call's, and raises anything
  else when it fails.
- ``record_host(label)``: a resource on a host (a GitHub fork). It has no
  undo step at all, so nothing can delete it through the log. It is never a
  local remain: it is reported in ``UndoReport.on_host`` and readable at any
  time from ``on_host``, never in ``left_behind`` and never in ``unit``'s
  error, so it never makes an operation incomplete or asks for its removal.
  The operation names it to its caller itself (the fork entry point names
  the fork in every answer after the host call).
- ``undo()``: runs every step, each independently, and returns an
  ``UndoReport``. A failed step is logged with its traceback and named in
  ``left_behind``. It never raises an ``Exception``.
- ``unit(name)``: on an ``Exception``, undo, then raise the caller's error
  class (``RegistrationIncompleteError`` by default) chained from the
  original when a local undo step did not complete (its ``left_behind``,
  local remains only), else re-raise the original. On any other
  ``BaseException`` (an interrupt), undo and re-raise it unchanged.

Labels reach callers, network callers included, so a label never names a
server path. A label that looks like one (a word that is an absolute or
home-relative path) is replaced by ``WITHHELD_LABEL`` and logged: the step is
still recorded and undone, and the call is not refused for it (a caller may
choose a repository name that looks like a path).

The structural test ``tests/test_undo_is_one_rule.py`` fails when an undo is
written by hand in a handler anywhere else.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field

from ..exceptions import RegistrationIncompleteError

logger = logging.getLogger(__name__)

WITHHELD_LABEL = "a step whose name was withheld"

_DRIVE = re.compile(r"^[A-Za-z]:[\\/]")


class UndoKept(Exception):  # noqa: N818 (an outcome, not an error)
    """An undo step found its thing changed since this call made it: it is no
    longer only this call's, so it is kept (logged, not reported)."""


@dataclass(frozen=True)
class UndoReport:
    """What an undo could not remove (``left_behind``: local remains, the
    only thing that makes an operation incomplete) and the host resources it
    never removes (``on_host``: named to the caller, never listed for
    removal), each by its caller-safe label."""

    left_behind: list[str] = field(default_factory=list)
    on_host: list[str] = field(default_factory=list)


def _names_a_path(label: str) -> bool:
    return any(
        os.path.isabs(word) or word.startswith(("~", "\\\\")) or _DRIVE.match(word)
        for word in label.split()
    )


def _caller_safe(label: str) -> str:
    if _names_a_path(label):
        logger.error("Undo: a label that looks like a server path was withheld: %r", label)
        return WITHHELD_LABEL
    return label


class UndoLog:
    """What one operation has created so far, and how to undo each thing."""

    def __init__(self, before_undo: tuple[str, Callable[[], object]] | None = None):
        """``before_undo``: a ``(label, step)`` that runs first on undo, before
        the recorded steps (a database session rollback), reported like them."""
        self._before = before_undo
        self._steps: list[tuple[str, Callable[[], object]]] = []
        self._on_host: list[str] = []

    def record(self, label: str, undo: Callable[[], object]) -> None:
        """Record a thing this call has just proved it created."""
        if not callable(undo):
            raise TypeError("an undo step is a callable")
        self._steps.append((_caller_safe(label), undo))

    def record_host(self, label: str) -> None:
        """Name a resource on a host. It is never removed."""
        self._on_host.append(_caller_safe(label))

    @property
    def on_host(self) -> list[str]:
        """The host resources named so far, without undoing anything."""
        return list(self._on_host)

    def undo(self) -> UndoReport:
        """Undo every recorded step, the latest first, each once."""
        steps = list(reversed(self._steps))
        self._steps = []
        if self._before is not None:
            steps.insert(0, self._before)
            self._before = None
        left_behind = []
        for label, step in steps:
            try:
                step()
            except UndoKept as kept:
                logger.info("Undo: kept %s, changed since it was made (%s)", label, kept)
            except Exception:
                logger.exception("Undo: could not undo %s", label)
                left_behind.append(label)
        return UndoReport(left_behind=left_behind, on_host=list(self._on_host))

    @contextmanager
    def unit(
        self,
        name: str,
        error: type[RegistrationIncompleteError] = RegistrationIncompleteError,
    ) -> Iterator[UndoLog]:
        """All or nothing: a fault inside undoes what was recorded."""
        try:
            yield self
        except Exception as exc:
            report = self.undo()
            if report.left_behind:
                logger.error("%s failed and was not fully undone", name, exc_info=exc)
                raise error(name, report.left_behind) from exc
            raise
        except BaseException:
            self.undo()
            raise
