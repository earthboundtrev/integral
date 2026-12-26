"""Synchronous threading.Thread stand-in for backup dialog worker tests."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any


class ImmediateThread:
    """Run ``threading.Thread`` targets on ``start()`` in the caller thread.

    Backup dialog tests patch ``threading.Thread`` (via ``backup_dialog_ui.threading``).
    Journal saves use kwargs; callers must forward ``args``/``kwargs`` (#97).
    """

    def __init__(
        self,
        target: Callable[..., Any] | None = None,
        daemon: bool | None = None,
        args: tuple[Any, ...] = (),
        kwargs: dict[str, Any] | None = None,
    ) -> None:
        self._target = target
        self._args = args
        self._kwargs = kwargs if kwargs is not None else {}

    def start(self) -> None:
        if self._target is not None:
            self._target(*self._args, **self._kwargs)

    def join(self, timeout: float | None = None) -> None:
        return None

    def is_alive(self) -> bool:
        return False