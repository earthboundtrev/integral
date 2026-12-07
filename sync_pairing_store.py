"""Desktop sync pairing identity and pinned peers (#387). No Tk imports.

Machine-local sidecar ``sync_pairing.json`` (under ``user_data_dir()``) holds
encrypted desktop TLS keys and pinned phone certs. It is intentionally **not**
included in profile zip / journal export — re-pair after restore on a new machine.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

import paths
from vault import CRYPTO_AVAILABLE

PAIRING_STORE_VERSION = 1
PAIRING_STORE_BASENAME = "sync_pairing.json"
_KEY_SALT_BYTES = 16

PAIRING_EXPIRED_MSG = (
    "This code expired. On your computer, start again to get a new one. Nothing was connected."
)
TOO_MANY_TRIES_MSG = (
    "Too many tries. On your computer, press Cancel and start again to get a new code. "
    "Nothing was connected."
)
CONNECTION_DROPPED_MSG = (
    "The connection dropped, so nothing was changed on either device. "
    "Check the Wi-Fi and press Sync now to try again."
)
GUEST_WIFI_MSG = (
    "Can't reach the other device. If this is a guest or hotel Wi-Fi, devices may be blocked "
    "from talking to each other. Use the same home Wi-Fi, or use Export file / Import file "
    "instead. Nothing was changed."
)
CANT_FIND_COMPUTER_MSG = (
    "Can't find your computer. Check that both are on the same Wi-Fi and that Sync is open on "
    "the computer, then try again."
)


def wrong_token_message(tries_left: int) -> str:
    if tries_left <= 0:
        return TOO_MANY_TRIES_MSG
    return (
        f"That didn't match. Check the code on your computer and try again. ({tries_left} tries left)"
    )


class PairingStoreError(Exception):
    """Pairing store could not be read or written."""


class VaultRequiredError(PairingStoreError):
    """Vault passphrase required to access device keys."""


@dataclass(frozen=True)
class DesktopIdentity:
    cert_pem: str
    key_pem: str
    fingerprint_hex: str


@dataclass(frozen=True)
class PairedPeer:
    device_id: str
    display_name: str
    cert_fingerprint: str
    cert_pem: str
    pinned_at: str


def pairing_store_path() -> str:
    return os.path.join(paths.user_data_dir(), PAIRING_STORE_BASENAME)


def cert_fingerprint_hex(cert_pem: str) -> str:
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization

    cert = x509.load_pem_x509_certificate(cert_pem.encode("utf-8"))
    der = cert.public_bytes(serialization.Encoding.DER)
    return hashlib.sha256(der).hexdigest().lower()


def format_short_fingerprint(fingerprint_hex: str) -> str:
    text = str(fingerprint_hex or "").strip().lower()
    if len(text) < 8:
        return "????-????"
    chunk = text[:8].upper()
    return f"{chunk[0:4]}-{chunk[4:8]}"


def pairing_match_code(desktop_fp: str, peer_fp: str, token: str) -> str:
    payload = f"{desktop_fp}:{peer_fp}:{token}".encode("utf-8")
    digest = hashlib.sha256(payload).hexdigest()
    return format_short_fingerprint(digest)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _derive_store_key(passphrase: str, salt: bytes) -> bytes:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=390_000,
    )
    return base64.urlsafe_b64encode(kdf.derive(passphrase.encode("utf-8")))


def _encrypt_blob(passphrase: str, salt: bytes, plaintext: bytes) -> str:
    from cryptography.fernet import Fernet

    key = _derive_store_key(passphrase, salt)
    return Fernet(key).encrypt(plaintext).decode("ascii")


def _decrypt_blob(passphrase: str, salt: bytes, token: str) -> bytes:
    from cryptography.fernet import Fernet

    key = _derive_store_key(passphrase, salt)
    return Fernet(key).decrypt(token.encode("ascii"))


def _generate_tls_identity() -> tuple[str, str]:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name(
        [
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Integral"),
            x509.NameAttribute(NameOID.COMMON_NAME, "Integral Desktop Sync"),
        ]
    )
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(datetime.now(timezone.utc))
        .not_valid_after(datetime.now(timezone.utc) + timedelta(days=3650))
        .sign(key, hashes.SHA256())
    )
    cert_pem = cert.public_bytes(serialization.Encoding.PEM).decode("ascii")
    key_pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.TraditionalOpenSSL,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")
    return cert_pem, key_pem


def _empty_store_document() -> dict[str, Any]:
    return {
        "format_version": PAIRING_STORE_VERSION,
        "key_salt_b64": base64.b64encode(os.urandom(_KEY_SALT_BYTES)).decode("ascii"),
        "desktop_cert_pem": "",
        "desktop_key_pem_encrypted": "",
        "desktop_fingerprint": "",
        "peers": [],
    }


def _load_document() -> dict[str, Any]:
    path = pairing_store_path()
    if not os.path.isfile(path):
        return _empty_store_document()
    try:
        with open(path, encoding="utf-8") as handle:
            loaded = json.load(handle)
    except (OSError, json.JSONDecodeError, TypeError) as exc:
        raise PairingStoreError("Pairing store is unreadable.") from exc
    if not isinstance(loaded, dict):
        raise PairingStoreError("Pairing store is invalid.")
    if int(loaded.get("format_version", 0) or 0) != PAIRING_STORE_VERSION:
        raise PairingStoreError("Unsupported pairing store version.")
    return loaded


def _save_document(doc: dict[str, Any]) -> None:
    os.makedirs(paths.user_data_dir(), exist_ok=True)
    path = pairing_store_path()
    temp = f"{path}.tmp"
    payload = json.dumps(doc, indent=2, ensure_ascii=False)
    with open(temp, "w", encoding="utf-8") as handle:
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temp, path)


def ensure_desktop_identity(passphrase: str) -> DesktopIdentity:
    if not CRYPTO_AVAILABLE:
        raise PairingStoreError("Install cryptography to use device pairing.")
    if not (passphrase or "").strip():
        raise VaultRequiredError("Unlock the vault before pairing.")
    doc = _load_document()
    salt = base64.b64decode(str(doc.get("key_salt_b64") or ""))
    if len(salt) != _KEY_SALT_BYTES:
        doc = _empty_store_document()
        salt = base64.b64decode(doc["key_salt_b64"])
    cert_pem = str(doc.get("desktop_cert_pem") or "").strip()
    enc_key = str(doc.get("desktop_key_pem_encrypted") or "").strip()
    if not cert_pem or not enc_key:
        cert_pem, key_pem = _generate_tls_identity()
        doc["desktop_cert_pem"] = cert_pem
        doc["desktop_key_pem_encrypted"] = _encrypt_blob(
            passphrase, salt, key_pem.encode("utf-8")
        )
        doc["desktop_fingerprint"] = cert_fingerprint_hex(cert_pem)
        _save_document(doc)
    else:
        key_pem = _decrypt_blob(passphrase, salt, enc_key).decode("utf-8")
    fp = str(doc.get("desktop_fingerprint") or cert_fingerprint_hex(cert_pem))
    return DesktopIdentity(cert_pem=cert_pem, key_pem=key_pem, fingerprint_hex=fp)


def regenerate_desktop_identity(passphrase: str) -> DesktopIdentity:
    """Unpair all: new desktop TLS key and empty peer list."""
    if not (passphrase or "").strip():
        raise VaultRequiredError("Unlock the vault before unpairing.")
    doc = _empty_store_document()
    cert_pem, key_pem = _generate_tls_identity()
    salt = base64.b64decode(doc["key_salt_b64"])
    doc["desktop_cert_pem"] = cert_pem
    doc["desktop_key_pem_encrypted"] = _encrypt_blob(passphrase, salt, key_pem.encode("utf-8"))
    doc["desktop_fingerprint"] = cert_fingerprint_hex(cert_pem)
    _save_document(doc)
    return DesktopIdentity(cert_pem=cert_pem, key_pem=key_pem, fingerprint_hex=doc["desktop_fingerprint"])


def list_paired_peers() -> list[PairedPeer]:
    doc = _load_document()
    peers_raw = doc.get("peers")
    if not isinstance(peers_raw, list):
        return []
    out: list[PairedPeer] = []
    for raw in peers_raw:
        if not isinstance(raw, dict):
            continue
        device_id = str(raw.get("device_id") or "").strip()
        fp = str(raw.get("cert_fingerprint") or "").strip().lower()
        cert_pem = str(raw.get("cert_pem") or "").strip()
        if not device_id or not fp or not cert_pem:
            continue
        out.append(
            PairedPeer(
                device_id=device_id,
                display_name=str(raw.get("display_name") or "Phone").strip() or "Phone",
                cert_fingerprint=fp,
                cert_pem=cert_pem,
                pinned_at=str(raw.get("pinned_at") or "").strip(),
            )
        )
    return out


def find_peer_by_fingerprint(fingerprint_hex: str) -> PairedPeer | None:
    target = str(fingerprint_hex or "").strip().lower()
    for peer in list_paired_peers():
        if peer.cert_fingerprint == target:
            return peer
    return None


def pin_peer(
    *,
    device_id: str,
    display_name: str,
    cert_pem: str,
    cert_fingerprint: str,
) -> PairedPeer:
    doc = _load_document()
    peers_raw = doc.get("peers")
    peers: list[dict[str, Any]] = []
    if isinstance(peers_raw, list):
        for raw in peers_raw:
            if isinstance(raw, dict):
                peers.append(dict(raw))
    fp = str(cert_fingerprint or "").strip().lower() or cert_fingerprint_hex(cert_pem)
    device = str(device_id or uuid.uuid4())
    name = str(display_name or "Phone").strip() or "Phone"
    body = {
        "device_id": device,
        "display_name": name,
        "cert_fingerprint": fp,
        "cert_pem": cert_pem,
        "pinned_at": _utc_now_iso(),
    }
    peers = [p for p in peers if str(p.get("cert_fingerprint") or "").lower() != fp]
    peers.append(body)
    doc["peers"] = peers
    _save_document(doc)
    return PairedPeer(
        device_id=device,
        display_name=name,
        cert_fingerprint=fp,
        cert_pem=cert_pem,
        pinned_at=body["pinned_at"],
    )


def unpair_peer(device_id: str) -> None:
    doc = _load_document()
    peers_raw = doc.get("peers")
    if not isinstance(peers_raw, list):
        return
    target = str(device_id or "").strip()
    doc["peers"] = [
        dict(p)
        for p in peers_raw
        if isinstance(p, dict) and str(p.get("device_id") or "").strip() != target
    ]
    _save_document(doc)


def unpair_all(passphrase: str) -> DesktopIdentity:
    identity = regenerate_desktop_identity(passphrase)
    doc = _load_document()
    doc["peers"] = []
    _save_document(doc)
    return identity


def new_pairing_token() -> str:
    return secrets.token_urlsafe(32)


def encode_pairing_invite(
    *,
    host: str,
    port: int,
    desktop_fingerprint: str,
    token: str,
    expires_at_unix: int,
) -> str:
    payload = {
        "v": 1,
        "h": str(host),
        "p": int(port),
        "f": str(desktop_fingerprint).lower(),
        "t": str(token),
        "e": int(expires_at_unix),
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return "integral-pair-v1." + base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_pairing_invite(text: str) -> dict[str, Any]:
    raw_text = str(text or "").strip()
    if raw_text.lower().startswith("integral-pair-v1."):
        raw_text = raw_text.split(".", 1)[1]
    pad = "=" * (-len(raw_text) % 4)
    try:
        decoded = base64.urlsafe_b64decode(raw_text + pad)
        payload = json.loads(decoded.decode("utf-8"))
    except (ValueError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise PairingStoreError("Invalid pairing code.") from exc
    if not isinstance(payload, dict) or int(payload.get("v", 0)) != 1:
        raise PairingStoreError("Invalid pairing code.")
    return payload