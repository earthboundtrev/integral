"""Deliver work from background threads to the Tk main thread via a queue."""

from __future__ import annotations

import logging
import queue
import threading
import weakref
from collections.abc import Callable
from typing import Any, TypeVar

import tkinter as tk

TK_WORKER_POLL_MS = 30

T = TypeVar("T")

_BRIDGE_LOCK = threading.RLock()
_BRIDGES: weakref.WeakKeyDictionary[tk.Misc, TkWorkerBridge] = weakref.WeakKeyDictionary()
_DESTROY_BOUND: weakref.WeakSet[tk.Misc] = weakref.WeakSet()


class TkWorkerBridge:
    """Workers call :meth:`post` only; the Tk thread drains via ``after`` polling."""

    __slots__ = ("_root_ref", "_queue", "_poll_after_id", "_started", "_closed")

    def __init__(self, root: tk.Misc) -> None:
        self._root_ref = weakref.ref(root)
        self._queue: queue.Queue[Callable[[], None]] = queue.Queue()
        self._poll_after_id: str | None = None
        self._started = False
        self._closed = False

    @property
    def poll_after_id(self) -> str | None:
        return self._poll_after_id

    @property
    def closed(self) -> bool:
        return self._closed

    def start(self) -> None:
        if self._started or self._closed:
            return
        self._started = True
        self._schedule_poll()

    def post(self, callback: Callable[[], None]) -> None:
        """Enqueue a callback for the Tk thread (no Tk calls here)."""
        if self._closed:
            return
        self._queue.put(callback)

    def cancel_pending(self) -> None:
        """Drop queued callbacks that have not run yet."""
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break

    def close(self) -> None:
        """Stop polling; safe if the root is being destroyed."""
        if self._closed:
            return
        self._closed = True
        root = self._root_ref()
        if root is not None and self._poll_after_id is not None:
            try:
                root.after_cancel(self._poll_after_id)
            except tk.TclError:
                pass
        self._poll_after_id = None
        self.cancel_pending()

    def _alive(self) -> bool:
        if self._closed:
            return False
        root = self._root_ref()
        if root is None:
            return False
        try:
            return bool(root.winfo_exists())
        except tk.TclError:
            return False

    def _schedule_poll(self) -> None:
        if self._closed or not self._alive():
            self._closed = True
            return
        root = self._root_ref()
        if root is None:
            self._closed = True
            return
        try:
            self._poll_after_id = root.after(TK_WORKER_POLL_MS, self._poll)
        except tk.TclError:
            self._closed = True
            self._poll_after_id = None

    def _poll(self) -> None:
        self._poll_after_id = None
        if not self._alive():
            self._closed = True
            return

        while True:
            try:
                callback = self._queue.get_nowait()
            except queue.Empty:
                break
            try:
                callback()
            except Exception:  # noqa: BLE001
                logging.exception("Tk worker callback failed")

        if self._alive() and not self._closed:
            self._schedule_poll()
        else:
            self._closed = True


def _bind_destroy_cleanup(root: tk.Misc) -> None:
    with _BRIDGE_LOCK:
        if root in _DESTROY_BOUND:
            return
        _DESTROY_BOUND.add(root)

    def _on_destroy(event: tk.Event) -> None:
        if event.widget is root:
            close_bridge(root)

    root.bind("<Destroy>", _on_destroy, add="+")


def get_bridge(root: tk.Misc) -> TkWorkerBridge:
    """Return a polling bridge for ``root`` (Tk thread only)."""
    with _BRIDGE_LOCK:
        bridge = _BRIDGES.get(root)
        if bridge is None or bridge.closed:
            bridge = TkWorkerBridge(root)
            _BRIDGES[root] = bridge
            _bind_destroy_cleanup(root)
            bridge.start()
        return bridge


def ui_bridge_active(root: tk.Misc) -> bool:
    """True when *root* has a worker bridge that can accept ``post_to_ui``."""
    with _BRIDGE_LOCK:
        bridge = _BRIDGES.get(root)
    return bridge is not None and not bridge.closed


def post_to_ui(root: tk.Misc, callback: Callable[[], None]) -> None:
    """Enqueue on an existing bridge; workers must not create bridges."""
    with _BRIDGE_LOCK:
        bridge = _BRIDGES.get(root)
    if bridge is None or bridge.closed:
        return
    bridge.post(callback)


def close_bridge(root: tk.Misc) -> None:
    """Tear down polling for ``root`` (tests / shutdown)."""
    with _BRIDGE_LOCK:
        bridge = _BRIDGES.pop(root, None)
    if bridge is not None:
        bridge.close()


class AsyncWork:
    """Handle for a background job; :meth:`cancel` suppresses UI delivery."""

    __slots__ = ("thread", "_gate")

    def __init__(self, thread: threading.Thread, gate: _DeliveryGate) -> None:
        self.thread = thread
        self._gate = gate

    def cancel(self) -> None:
        self._gate.cancel()


class DeliveryGate:
    """Suppresses UI callbacks after :meth:`cancel` (#237 insight stop)."""

    __slots__ = ("_cancelled",)

    def __init__(self) -> None:
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    @property
    def cancelled(self) -> bool:
        return self._cancelled

    def deliver(self, callback: Callable[[], None]) -> None:
        if not self._cancelled:
            callback()


class _DeliveryGate(DeliveryGate):
    """Backward-compatible alias for :class:`DeliveryGate`."""


def run_async(
    root: tk.Misc,
    worker: Callable[[], T],
    *,
    on_success: Callable[[T], None] | None = None,
    on_error: Callable[[BaseException], None] | None = None,
) -> AsyncWork:
    """Run ``worker`` on a daemon thread; invoke callbacks on the Tk thread."""
    bridge = get_bridge(root)
    gate = _DeliveryGate()

    def _worker() -> None:
        try:
            result = worker()
        except Exception as exc:
            if on_error is not None:
                captured_exc = exc

                def deliver_err() -> None:
                    gate.deliver(lambda: on_error(captured_exc))

                bridge.post(deliver_err)
            return
        if on_success is not None:

            def deliver_ok() -> None:
                gate.deliver(lambda: on_success(result))

            bridge.post(deliver_ok)

    thread = threading.Thread(target=_worker, daemon=True)
    thread.start()
    return AsyncWork(thread, gate)