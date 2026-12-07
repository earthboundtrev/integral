"""Wi-Fi pairing listener and sync transport (#387). Sole socket listener module."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import socket
import ssl
import tempfile
import threading
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable

import sync_pairing_store as pairing_store

logger = logging.getLogger(__name__)

PROTOCOL_VERSION = 1
PAIRING_TTL_SECONDS = 120
MAX_PAIRING_FAILURES = 3
LISTEN_BACKLOG = 1
READ_TIMEOUT_SEC = 30.0
MAX_SYNC_PAYLOAD_BYTES = 512 * 1024 * 1024
_APPLIED_TRANSFER_CACHE: dict[str, float] = {}
PayloadHandler = Callable[[bytes, pairing_store.PairedPeer], bool]
_SYNC_PAYLOAD_HANDLER: PayloadHandler | None = None


class SyncNetError(Exception):
    def __init__(self, reason: str, user_message: str) -> None:
        self.reason = reason
        self.user_message = user_message
        super().__init__(user_message)


class ListenerState(str, Enum):
    IDLE = "idle"
    PAIRING = "pairing"
    SYNC = "sync"
    CONFIRM = "confirm"


@dataclass
class PendingPairing:
    device_id: str
    display_name: str
    cert_pem: str
    cert_fingerprint: str
    match_code: str


@dataclass
class ListenerStatus:
    state: ListenerState = ListenerState.IDLE
    bind_host: str = ""
    port: int = 0
    invite_string: str = ""
    expires_at_unix: float = 0.0
    failures_remaining: int = MAX_PAIRING_FAILURES
    pending: PendingPairing | None = None
    listener_active: bool = False
    last_error_user: str = ""


@dataclass
class _PairingSession:
    token: str
    expires_at_unix: float
    failures_remaining: int = MAX_PAIRING_FAILURES
    consumed: bool = False


@dataclass
class _TransferRecord:
    sha256_hex: str
    applied_at_unix: float


def pick_local_bind_host() -> str:
    """Prefer a private LAN IPv4 address; fall back to loopback."""
    override = __import__("os").environ.get("INTEGRAL_SYNC_BIND_HOST", "").strip()
    if override:
        return override
    candidates: list[str] = []
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            addr = info[4][0]
            if addr.startswith("127."):
                continue
            candidates.append(addr)
    except OSError:
        pass
    for addr in candidates:
        if addr.startswith(("10.", "192.168.", "172.")):
            return addr
    if candidates:
        return candidates[0]
    return "127.0.0.1"


def discover_local_ipv4_addresses() -> list[str]:
    hosts: set[str] = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            addr = info[4][0]
            if not addr.startswith("127."):
                hosts.add(addr)
    except OSError:
        pass
    bind = pick_local_bind_host()
    if bind:
        hosts.add(bind)
    return sorted(hosts)


def _temp_identity_for_client() -> pairing_store.DesktopIdentity:
    cert_pem, key_pem = pairing_store._generate_tls_identity()  # noqa: SLF001
    fp = pairing_store.cert_fingerprint_hex(cert_pem)
    return pairing_store.DesktopIdentity(cert_pem=cert_pem, key_pem=key_pem, fingerprint_hex=fp)


def set_sync_payload_handler(handler: PayloadHandler | None) -> None:
    global _SYNC_PAYLOAD_HANDLER
    _SYNC_PAYLOAD_HANDLER = handler


def _pem_temp_paths(cert_pem: str, key_pem: str) -> tuple[str, str]:
    cert_file = tempfile.NamedTemporaryFile(mode="w", suffix=".pem", delete=False)
    key_file = tempfile.NamedTemporaryFile(mode="w", suffix=".pem", delete=False)
    cert_path = cert_file.name
    key_path = key_file.name
    try:
        cert_file.write(cert_pem)
        cert_file.flush()
        key_file.write(key_pem)
        key_file.flush()
    finally:
        cert_file.close()
        key_file.close()
    return cert_path, key_path


def _write_ca_bundle(pem_certs: list[str]) -> str:
    fd, path = tempfile.mkstemp(suffix=".pem")
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        for pem in pem_certs:
            handle.write(str(pem).strip())
            handle.write("\n")
    return path


def _ssl_server_context(
    identity: pairing_store.DesktopIdentity,
    *,
    trusted_client_pems: list[str] | None = None,
) -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    cert_path, key_path = _pem_temp_paths(identity.cert_pem, identity.key_pem)
    ca_path: str | None = None
    try:
        ctx.load_cert_chain(certfile=cert_path, keyfile=key_path)
        clients = [p.strip() for p in (trusted_client_pems or []) if str(p).strip()]
        if clients:
            ca_path = _write_ca_bundle(clients)
            ctx.load_verify_locations(cafile=ca_path)
            ctx.verify_mode = ssl.CERT_REQUIRED
        else:
            ctx.verify_mode = ssl.CERT_NONE
    finally:
        for path in (cert_path, key_path):
            try:
                os.remove(path)
            except OSError:
                pass
        if ca_path:
            try:
                os.remove(ca_path)
            except OSError:
                pass
    return ctx


def _ssl_client_context(*, identity: pairing_store.DesktopIdentity) -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    cert_path, key_path = _pem_temp_paths(identity.cert_pem, identity.key_pem)
    try:
        ctx.load_cert_chain(certfile=cert_path, keyfile=key_path)
    finally:
        for path in (cert_path, key_path):
            try:
                os.remove(path)
            except OSError:
                pass
    return ctx


def _assert_peer_fingerprint(ssl_sock: ssl.SSLSocket, expected_fp: str) -> None:
    der = ssl_sock.getpeercert(binary_form=True)
    if not der:
        raise SyncNetError("protocol", pairing_store.CANT_FIND_COMPUTER_MSG)
    fp = hashlib.sha256(der).hexdigest().lower()
    if fp != str(expected_fp or "").strip().lower():
        raise SyncNetError("fingerprint", pairing_store.wrong_token_message(2))


def _read_line(sock: ssl.SSLSocket, *, limit: int = 65536) -> str | None:
    buf = bytearray()
    while True:
        chunk = sock.recv(1)
        if not chunk:
            return None
        if chunk == b"\n":
            break
        buf.extend(chunk)
        if len(buf) > limit:
            raise SyncNetError("protocol", "Sync protocol error.")
    return bytes(buf).decode("utf-8")


def _write_line(sock: ssl.SSLSocket, obj: dict[str, Any]) -> None:
    line = json.dumps(obj, separators=(",", ":"), ensure_ascii=False) + "\n"
    sock.sendall(line.encode("utf-8"))


def _read_exact(sock: ssl.SSLSocket, nbytes: int) -> bytes:
    out = bytearray()
    while len(out) < nbytes:
        chunk = sock.recv(min(65536, nbytes - len(out)))
        if not chunk:
            break
        out.extend(chunk)
    return bytes(out)


class SyncNetListener:
    """Time-boxed desktop listener for pairing and paired sync."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._server_sock: socket.socket | None = None
        self._identity: pairing_store.DesktopIdentity | None = None
        self._pairing: _PairingSession | None = None
        self._status = ListenerStatus()
        self._applied_transfers: dict[str, _TransferRecord] = {}
        self._on_pending_confirm: Callable[[PendingPairing], None] | None = None
        self._passphrase: str = ""

    @property
    def status(self) -> ListenerStatus:
        with self._lock:
            return ListenerStatus(
                state=self._status.state,
                bind_host=self._status.bind_host,
                port=self._status.port,
                invite_string=self._status.invite_string,
                expires_at_unix=self._status.expires_at_unix,
                failures_remaining=self._status.failures_remaining,
                pending=self._status.pending,
                listener_active=self._status.listener_active,
                last_error_user=self._status.last_error_user,
            )

    def set_confirm_callback(self, cb: Callable[[PendingPairing], None] | None) -> None:
        self._on_pending_confirm = cb

    def start_pairing(self, passphrase: str) -> ListenerStatus:
        with self._lock:
            self.stop()
            self._passphrase = passphrase
            self._identity = pairing_store.ensure_desktop_identity(passphrase)
            token = pairing_store.new_pairing_token()
            expires = time.time() + PAIRING_TTL_SECONDS
            self._pairing = _PairingSession(token=token, expires_at_unix=expires)
            bind_host = pick_local_bind_host()
            self._server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self._server_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self._server_sock.bind((bind_host, 0))
            self._server_sock.listen(LISTEN_BACKLOG)
            port = int(self._server_sock.getsockname()[1])
            invite = pairing_store.encode_pairing_invite(
                host=bind_host,
                port=port,
                desktop_fingerprint=self._identity.fingerprint_hex,
                token=token,
                expires_at_unix=int(expires),
            )
            self._status = ListenerStatus(
                state=ListenerState.PAIRING,
                bind_host=bind_host,
                port=port,
                invite_string=invite,
                expires_at_unix=expires,
                failures_remaining=MAX_PAIRING_FAILURES,
                listener_active=True,
            )
            self._stop.clear()
            self._thread = threading.Thread(target=self._accept_loop, daemon=True)
            self._thread.start()
            return self.status

    def start_sync(self, passphrase: str) -> ListenerStatus:
        with self._lock:
            if not pairing_store.list_paired_peers():
                raise SyncNetError("not_paired", "Connect a phone before using Sync now.")
            self.stop()
            self._passphrase = passphrase
            self._identity = pairing_store.ensure_desktop_identity(passphrase)
            bind_host = pick_local_bind_host()
            self._server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self._server_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self._server_sock.bind((bind_host, 0))
            self._server_sock.listen(LISTEN_BACKLOG)
            port = int(self._server_sock.getsockname()[1])
            expires = time.time() + PAIRING_TTL_SECONDS
            self._status = ListenerStatus(
                state=ListenerState.SYNC,
                bind_host=bind_host,
                port=port,
                expires_at_unix=expires,
                listener_active=True,
            )
            self._stop.clear()
            self._thread = threading.Thread(target=self._accept_loop, daemon=True)
            self._thread.start()
            return self.status

    def confirm_pending(self, *, accept: bool) -> pairing_store.PairedPeer | None:
        with self._lock:
            pending = self._status.pending
            if pending is None:
                return None
            self._status.pending = None
            if not accept:
                self._status.state = ListenerState.PAIRING
                return None
            peer = pairing_store.pin_peer(
                device_id=pending.device_id,
                display_name=pending.display_name,
                cert_pem=pending.cert_pem,
                cert_fingerprint=pending.cert_fingerprint,
            )
            if self._pairing is not None:
                self._pairing.consumed = True
            self._status.state = ListenerState.IDLE
            self.stop()
            return peer

    def stop(self) -> None:
        self._stop.set()
        sock = self._server_sock
        self._server_sock = None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        thread = self._thread
        self._thread = None
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        with self._lock:
            self._status.listener_active = False
            if self._status.state != ListenerState.CONFIRM:
                self._status.state = ListenerState.IDLE
            self._pairing = None
            self._status.invite_string = ""
            self._status.pending = None

    def seconds_remaining(self) -> int:
        with self._lock:
            rem = int(self._status.expires_at_unix - time.time())
        return max(0, rem)

    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            with self._lock:
                sock = self._server_sock
                identity = self._identity
                state = self._status.state
            if sock is None or identity is None:
                break
            try:
                sock.settimeout(1.0)
                conn, _addr = sock.accept()
            except (TimeoutError, socket.timeout):
                with self._lock:
                    if self._status.expires_at_unix and time.time() > self._status.expires_at_unix:
                        self._status.last_error_user = (
                            "This code expired. On your computer, start again to get a new one. "
                            "Nothing was connected."
                        )
                        self.stop()
                        break
                continue
            except OSError:
                break
            try:
                if state == ListenerState.PAIRING:
                    self._handle_pairing_connection(conn, identity)
                elif state == ListenerState.SYNC:
                    self._handle_sync_connection(conn, identity)
            except Exception:  # noqa: BLE001
                logger.exception("sync_net connection handler failed")
            finally:
                try:
                    conn.close()
                except OSError:
                    pass
            if state == ListenerState.PAIRING:
                with self._lock:
                    if self._pairing and self._pairing.consumed:
                        break

    def _handle_pairing_connection(
        self, conn: socket.socket, identity: pairing_store.DesktopIdentity
    ) -> None:
        ctx = _ssl_server_context(identity)
        ssl_sock = ctx.wrap_socket(conn, server_side=True)
        ssl_sock.settimeout(READ_TIMEOUT_SEC)
        line = _read_line(ssl_sock)
        if not line:
            return
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            self._register_pairing_failure()
            return
        if not isinstance(msg, dict) or msg.get("type") != "pair_hello":
            self._register_pairing_failure()
            return
        with self._lock:
            session = self._pairing
            if session is None or time.time() > session.expires_at_unix:
                _write_line(
                    ssl_sock,
                    {
                        "type": "pair_refused",
                        "reason": "expired",
                        "message": pairing_store.PAIRING_EXPIRED_MSG,
                    },
                )
                return
            if msg.get("token") != session.token:
                self._register_pairing_failure()
                _write_line(
                    ssl_sock,
                    {
                        "type": "pair_refused",
                        "reason": "bad_token",
                        "message": pairing_store.wrong_token_message(session.failures_remaining),
                    },
                )
                return
            cert_pem = str(msg.get("cert_pem") or "").strip()
            if not cert_pem:
                self._register_pairing_failure()
                return
            peer_fp = pairing_store.cert_fingerprint_hex(cert_pem)
            match_code = pairing_store.pairing_match_code(
                identity.fingerprint_hex, peer_fp, session.token
            )
            pending = PendingPairing(
                device_id=str(msg.get("device_id") or "").strip() or __import__("uuid").uuid4().hex,
                display_name=str(msg.get("device_name") or "Phone").strip() or "Phone",
                cert_pem=cert_pem,
                cert_fingerprint=peer_fp,
                match_code=match_code,
            )
            self._status.pending = pending
            self._status.state = ListenerState.CONFIRM
            _write_line(
                ssl_sock,
                {
                    "type": "pair_pending",
                    "match_code": match_code,
                    "desktop_fp": pairing_store.format_short_fingerprint(identity.fingerprint_hex),
                },
            )
            if self._on_pending_confirm:
                try:
                    self._on_pending_confirm(pending)
                except Exception:  # noqa: BLE001
                    logger.exception("confirm callback failed")

    def _register_pairing_failure(self) -> None:
        with self._lock:
            if self._pairing is None:
                return
            self._pairing.failures_remaining -= 1
            self._status.failures_remaining = self._pairing.failures_remaining
            if self._pairing.failures_remaining <= 0:
                self._status.last_error_user = pairing_store.TOO_MANY_TRIES_MSG
                self.stop()

    def _handle_sync_connection(
        self, conn: socket.socket, identity: pairing_store.DesktopIdentity
    ) -> None:
        peers = {p.cert_fingerprint: p for p in pairing_store.list_paired_peers()}
        ctx = _ssl_server_context(
            identity,
            trusted_client_pems=[p.cert_pem for p in peers.values()],
        )
        try:
            ssl_sock = ctx.wrap_socket(conn, server_side=True)
        except ssl.SSLError:
            return
        ssl_sock.settimeout(READ_TIMEOUT_SEC)
        peer_fp = self._peer_fp_from_socket(ssl_sock)
        line = _read_line(ssl_sock)
        if not line:
            return
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            return
        if msg.get("type") != "sync_push":
            _write_line(ssl_sock, {"type": "sync_refused", "reason": "protocol"})
            return
        length = int(msg.get("length") or 0)
        digest = str(msg.get("sha256") or "").strip().lower()
        if peer_fp not in peers:
            if length > 0:
                _read_exact(ssl_sock, min(length, MAX_SYNC_PAYLOAD_BYTES))
            _read_line(ssl_sock)
            _write_line(ssl_sock, {"type": "sync_refused", "reason": "unpaired"})
            return
        if length <= 0 or length > MAX_SYNC_PAYLOAD_BYTES or len(digest) != 64:
            _write_line(ssl_sock, {"type": "sync_refused", "reason": "invalid"})
            return
        peer = peers[peer_fp]
        replay_key = f"{peer.device_id}:{digest}"
        with self._lock:
            if replay_key in self._applied_transfers or replay_key in _APPLIED_TRANSFER_CACHE:
                _write_line(ssl_sock, {"type": "sync_ok", "replay": True})
                if length > 0:
                    _read_exact(ssl_sock, length)
                _read_line(ssl_sock)
                return
        payload = _read_exact(ssl_sock, length)
        if len(payload) != length:
            _write_line(
                ssl_sock,
                {
                    "type": "sync_refused",
                    "reason": "truncated",
                    "message": pairing_store.CONNECTION_DROPPED_MSG,
                },
            )
            return
        if hashlib.sha256(payload).hexdigest() != digest:
            _write_line(ssl_sock, {"type": "sync_refused", "reason": "hash"})
            return
        end_line = _read_line(ssl_sock)
        if not end_line:
            _write_line(ssl_sock, {"type": "sync_refused", "reason": "truncated"})
            return
        try:
            end_msg = json.loads(end_line)
        except json.JSONDecodeError:
            _write_line(ssl_sock, {"type": "sync_refused", "reason": "truncated"})
            return
        if end_msg.get("type") != "sync_end":
            _write_line(ssl_sock, {"type": "sync_refused", "reason": "protocol"})
            return
        handler = _SYNC_PAYLOAD_HANDLER
        if handler is None or not handler(payload, peer):
            _write_line(
                ssl_sock,
                {
                    "type": "sync_refused",
                    "reason": "not_applied",
                    "message": pairing_store.CONNECTION_DROPPED_MSG,
                },
            )
            return
        with self._lock:
            record = _TransferRecord(sha256_hex=digest, applied_at_unix=time.time())
            self._applied_transfers[replay_key] = record
            _APPLIED_TRANSFER_CACHE[replay_key] = record.applied_at_unix
        _write_line(ssl_sock, {"type": "sync_ok", "replay": False, "bytes": length})
        self.stop()

    @staticmethod
    def _peer_fp_from_socket(ssl_sock: ssl.SSLSocket) -> str:
        cert_bin = ssl_sock.getpeercert(binary_form=True)
        if not cert_bin:
            return ""
        return hashlib.sha256(cert_bin).hexdigest().lower()


def client_pair_hello(
    invite_text: str,
    *,
    device_id: str,
    device_name: str,
    client_identity: pairing_store.DesktopIdentity | None = None,
) -> dict[str, Any]:
    invite = pairing_store.decode_pairing_invite(invite_text)
    if int(invite.get("e") or 0) < int(time.time()):
        raise SyncNetError("expired", pairing_store.PAIRING_EXPIRED_MSG)
    host = str(invite.get("h") or "")
    port = int(invite.get("p") or 0)
    token = str(invite.get("t") or "")
    pinned_fp = str(invite.get("f") or "")
    if client_identity is None:
        client_identity = _temp_identity_for_client()
    ctx = _ssl_client_context(identity=client_identity)
    raw = socket.create_connection((host, port), timeout=READ_TIMEOUT_SEC)
    try:
        ssl_sock = ctx.wrap_socket(raw, server_hostname=host)
        ssl_sock.settimeout(READ_TIMEOUT_SEC)
        _assert_peer_fingerprint(ssl_sock, pinned_fp)
        _write_line(
            ssl_sock,
            {
                "type": "pair_hello",
                "token": token,
                "device_id": device_id,
                "device_name": device_name,
                "cert_pem": client_identity.cert_pem,
            },
        )
        line = _read_line(ssl_sock)
        if not line:
            raise SyncNetError("protocol", "Can't find your computer.")
        return json.loads(line)
    finally:
        try:
            raw.close()
        except OSError:
            pass


def client_push_sync_payload(
    *,
    host: str,
    port: int,
    server_fingerprint: str,
    client_identity: pairing_store.DesktopIdentity,
    payload: bytes,
    truncate_at: int | None = None,
) -> dict[str, Any]:
    digest = hashlib.sha256(payload).hexdigest()
    length = len(payload)
    if truncate_at is not None:
        length = min(length, truncate_at)
    ctx = _ssl_client_context(identity=client_identity)
    raw = socket.create_connection((host, port), timeout=READ_TIMEOUT_SEC)
    try:
        ssl_sock = ctx.wrap_socket(raw, server_hostname=host)
        ssl_sock.settimeout(READ_TIMEOUT_SEC)
        _assert_peer_fingerprint(ssl_sock, server_fingerprint)
        _write_line(
            ssl_sock,
            {"type": "sync_push", "length": length, "sha256": digest, "v": PROTOCOL_VERSION},
        )
        to_send = payload[:length]
        ssl_sock.sendall(to_send)
        if truncate_at is None:
            _write_line(ssl_sock, {"type": "sync_end"})
        line = _read_line(ssl_sock)
        if not line:
            raise SyncNetError("truncated", pairing_store.CONNECTION_DROPPED_MSG)
        return json.loads(line)
    finally:
        try:
            raw.close()
        except OSError:
            pass


_GLOBAL_LISTENER = SyncNetListener()


def shared_listener() -> SyncNetListener:
    return _GLOBAL_LISTENER