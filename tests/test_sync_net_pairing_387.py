"""Wi-Fi pairing and transport tests (#387)."""

from __future__ import annotations

import hashlib
import os
import ssl
import threading
import time
import uuid

import pytest

import sync_net
import sync_pairing_store as pairing_store


@pytest.fixture()
def pairing_env(tmp_path, monkeypatch):
    monkeypatch.setenv("INTEGRAL_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("INTEGRAL_SYNC_BIND_HOST", "127.0.0.1")
    passphrase = "test-vault-passphrase"
    pairing_store.unpair_all(passphrase)
    sync_net._APPLIED_TRANSFER_CACHE.clear()
    sync_net.set_sync_payload_handler(lambda _payload, _peer: True)
    yield {"passphrase": passphrase, "tmp": tmp_path}
    sync_net.shared_listener().stop()
    sync_net.set_sync_payload_handler(None)
    sync_net._APPLIED_TRANSFER_CACHE.clear()


def _fresh_listener() -> sync_net.SyncNetListener:
    sync_net.shared_listener().stop()
    return sync_net.SyncNetListener()


def test_wrong_token_rejected(pairing_env):
    passphrase = pairing_env["passphrase"]
    listener = _fresh_listener()
    listener.start_pairing(passphrase)
    invite = listener.status.invite_string
    client_id = _temp_client()
    msg = sync_net.client_pair_hello(
        _invite_with_token(invite, "wrong-token"),
        device_id="phone-1",
        device_name="Test Phone",
        client_identity=client_id,
    )
    assert msg["type"] == "pair_refused"
    assert msg.get("reason") == "bad_token"
    listener.stop()


def _invite_with_token(invite: str, token: str) -> str:
    payload = pairing_store.decode_pairing_invite(invite)
    payload["t"] = token
    return pairing_store.encode_pairing_invite(
        host=payload["h"],
        port=int(payload["p"]),
        desktop_fingerprint=str(payload["f"]),
        token=token,
        expires_at_unix=int(payload["e"]),
    )


def _temp_client() -> pairing_store.DesktopIdentity:
    cert_pem, key_pem = pairing_store._generate_tls_identity()  # noqa: SLF001
    return pairing_store.DesktopIdentity(
        cert_pem=cert_pem,
        key_pem=key_pem,
        fingerprint_hex=pairing_store.cert_fingerprint_hex(cert_pem),
    )


def test_pairing_loopback_confirm_and_unpair(pairing_env):
    passphrase = pairing_env["passphrase"]
    listener = _fresh_listener()
    confirmed = threading.Event()
    peer_holder: dict[str, pairing_store.PairedPeer] = {}

    def on_pending(pending: sync_net.PendingPairing) -> None:
        peer = listener.confirm_pending(accept=True)
        if peer is not None:
            peer_holder["peer"] = peer
        confirmed.set()

    listener.set_confirm_callback(on_pending)
    listener.start_pairing(passphrase)
    invite = listener.status.invite_string
    client_id = _temp_client()
    response = sync_net.client_pair_hello(
        invite,
        device_id="11111111-1111-1111-1111-111111111111",
        device_name="Loopback Phone",
        client_identity=client_id,
    )
    assert response["type"] == "pair_pending"
    assert "match_code" in response
    assert confirmed.wait(timeout=5.0)
    peers = pairing_store.list_paired_peers()
    assert len(peers) == 1
    assert peers[0].display_name == "Loopback Phone"
    pairing_store.unpair_peer(peers[0].device_id)
    assert not pairing_store.list_paired_peers()
    listener.stop()


def test_unpaired_sync_refused(pairing_env):
    passphrase = pairing_env["passphrase"]
    listener = _fresh_listener()
    desktop = pairing_store.ensure_desktop_identity(passphrase)
    pinned = _temp_client()
    pairing_store.pin_peer(
        device_id="pinned-peer",
        display_name="Pinned",
        cert_pem=pinned.cert_pem,
        cert_fingerprint=pinned.fingerprint_hex,
    )
    listener.start_sync(passphrase)
    stranger = _temp_client()
    with pytest.raises((ssl.SSLError, ConnectionResetError, sync_net.SyncNetError)):
        sync_net.client_push_sync_payload(
            host=listener.status.bind_host,
            port=listener.status.port,
            server_fingerprint=desktop.fingerprint_hex,
            client_identity=stranger,
            payload=b"fake-sync-container-bytes",
        )
    listener.stop()


def test_truncated_transfer_refused(pairing_env):
    passphrase = pairing_env["passphrase"]
    desktop = pairing_store.ensure_desktop_identity(passphrase)
    client_id = _temp_client()
    pairing_store.pin_peer(
        device_id="peer-1",
        display_name="Peer",
        cert_pem=client_id.cert_pem,
        cert_fingerprint=client_id.fingerprint_hex,
    )
    listener = _fresh_listener()
    listener.start_sync(passphrase)
    payload = b"x" * 2048
    result = sync_net.client_push_sync_payload(
        host=listener.status.bind_host,
        port=listener.status.port,
        server_fingerprint=desktop.fingerprint_hex,
        client_identity=client_id,
        payload=payload,
        truncate_at=32,
    )
    assert result["type"] == "sync_refused"
    assert result.get("reason") in ("truncated", "hash")
    listener.stop()


def test_replay_is_noop(pairing_env):
    passphrase = pairing_env["passphrase"]
    desktop = pairing_store.ensure_desktop_identity(passphrase)
    client_id = _temp_client()
    pairing_store.pin_peer(
        device_id="peer-replay",
        display_name="Peer",
        cert_pem=client_id.cert_pem,
        cert_fingerprint=client_id.fingerprint_hex,
    )
    listener = _fresh_listener()
    payload = b"replay-me-" + os.urandom(16)
    listener.start_sync(passphrase)
    first = sync_net.client_push_sync_payload(
        host=listener.status.bind_host,
        port=listener.status.port,
        server_fingerprint=desktop.fingerprint_hex,
        client_identity=client_id,
        payload=payload,
    )
    assert first["type"] == "sync_ok" and first.get("replay") is False
    listener.stop()
    listener2 = _fresh_listener()
    listener2.start_sync(passphrase)
    second = sync_net.client_push_sync_payload(
        host=listener2.status.bind_host,
        port=listener2.status.port,
        server_fingerprint=desktop.fingerprint_hex,
        client_identity=client_id,
        payload=payload,
    )
    assert second["type"] == "sync_ok" and second.get("replay") is True
    listener2.stop()


def test_revoke_unpair_blocks_sync(pairing_env):
    passphrase = pairing_env["passphrase"]
    desktop = pairing_store.ensure_desktop_identity(passphrase)
    client_id = _temp_client()
    peer = pairing_store.pin_peer(
        device_id=str(uuid.uuid4()),
        display_name="Revoke Phone",
        cert_pem=client_id.cert_pem,
        cert_fingerprint=client_id.fingerprint_hex,
    )
    listener = _fresh_listener()
    listener.start_sync(passphrase)
    pairing_store.unpair_peer(peer.device_id)
    result = sync_net.client_push_sync_payload(
        host=listener.status.bind_host,
        port=listener.status.port,
        server_fingerprint=desktop.fingerprint_hex,
        client_identity=client_id,
        payload=b"after-unpair",
    )
    assert result["type"] == "sync_refused"
    listener.stop()


def test_pairing_invite_roundtrip():
    token = pairing_store.new_pairing_token()
    invite = pairing_store.encode_pairing_invite(
        host="192.168.1.10",
        port=44000,
        desktop_fingerprint="a" * 64,
        token=token,
        expires_at_unix=int(time.time()) + 120,
    )
    decoded = pairing_store.decode_pairing_invite(invite)
    assert decoded["h"] == "192.168.1.10"
    assert int(decoded["p"]) == 44000
    assert decoded["t"] == token