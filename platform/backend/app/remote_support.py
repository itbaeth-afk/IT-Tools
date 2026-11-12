"""Remote Support (RustDesk) -- our own RustDesk server plus one shared permanent password.

The web stores the server address, its public key and the password (Settings -> Endpoint).
Every Endpoint Smart Guard dashboard receives them over its websocket as a `remote_config`
frame and hands the frame to the local Windows Service (LocalSystem), which is the only
process allowed to change RustDesk's options. The frame is signed with the server-authenticity
private key so the service can refuse a config that did not come from this server -- the hand-off
folder is writable by every local user, and an unsigned config there would let anyone point
RustDesk at a server and password of their choosing.

Devices report their RustDesk ID back (`remote_info` frame, and RemoteID on /exec submit);
it lands in Asset.remote_id, which /remote-support turns into rustdesk:// links.
"""
import base64
import json
import time

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from sqlalchemy.orm import Session

from . import endpoint_control, runtime_config
from .config import get_settings
from .models import Asset, User, UserRole

# RustDesk IDs are 9-10 digits by default but can be set to custom strings; keep the column
# clean of anything that could break a rustdesk:// URL.
MAX_ID_LEN = 50


def sign_with_server_key(data: bytes) -> str:
    """Base64 RSA PKCS1v15/SHA256 signature with SERVER_SIGNING_PRIVATE_KEY_B64, or "" when no
    key is configured (local dev) -- a device's service then refuses the config, which is the
    safe failure."""
    key_b64 = get_settings().server_signing_private_key_b64
    if not key_b64:
        return ""
    private_key = serialization.load_pem_private_key(base64.b64decode(key_b64), password=None)
    return base64.b64encode(private_key.sign(data, padding.PKCS1v15(), hashes.SHA256())).decode("ascii")


def get_config(db: Session) -> dict:
    return {
        "host": runtime_config.get_value(db, runtime_config.KEY_RUSTDESK_HOST),
        "key": runtime_config.get_value(db, runtime_config.KEY_RUSTDESK_KEY),
        "password": runtime_config.get_value(db, runtime_config.KEY_RUSTDESK_PASSWORD),
        "version": int(runtime_config.get_value(db, runtime_config.KEY_RUSTDESK_CONFIG_VERSION) or 0),
    }


def is_configured(db: Session) -> bool:
    cfg = get_config(db)
    return bool(cfg["host"] and cfg["key"] and cfg["password"])


def save_config(db: Session, host: str, key: str, password: str | None) -> None:
    """password=None keeps the stored one (the form never echoes it back)."""
    runtime_config.set_value(db, runtime_config.KEY_RUSTDESK_HOST, host)
    runtime_config.set_value(db, runtime_config.KEY_RUSTDESK_KEY, key)
    if password is not None:
        runtime_config.set_value(db, runtime_config.KEY_RUSTDESK_PASSWORD, password)
    # Devices only accept a version newer than the one they applied (an old signed config, e.g.
    # one carrying a since-changed password, can't be replayed). Seconds since epoch keep it
    # moving forward even if this table is restored from an older backup.
    version = max(get_config(db)["version"] + 1, int(time.time()))
    runtime_config.set_value(db, runtime_config.KEY_RUSTDESK_CONFIG_VERSION, str(version))


def config_frame(db: Session) -> dict | None:
    """The websocket frame a device forwards verbatim to its Windows Service. `config` is a JSON
    string (not an object) so the signature covers exact bytes, with no re-serialisation in
    between."""
    if not is_configured(db):
        return None
    payload = json.dumps(get_config(db), ensure_ascii=False, separators=(",", ":"))
    return {"type": "remote_config", "config": payload,
            "signature": sign_with_server_key(payload.encode("utf-8"))}


async def push_config_to_all(db: Session) -> int:
    """Sends the current config to every connected device; returns how many received it.
    Offline devices get it on their next connect (routers/endpoint.py)."""
    frame = config_frame(db)
    if not frame:
        return 0
    sent = 0
    for serial in endpoint_control.connected_serials():
        if await endpoint_control.send_frame(serial, frame):
            sent += 1
    return sent


def clean_remote_id(value) -> str:
    text = str(value or "").strip()
    if not text or len(text) > MAX_ID_LEN:
        return ""
    return text if all(c.isalnum() or c in "-_." for c in text) else ""


def set_remote_id(db: Session, asset: Asset, value) -> bool:
    """Stores a device-reported RustDesk ID. An empty/invalid report never clears an existing
    value (RustDesk may not be installed yet, or an admin typed the ID by hand)."""
    rid = clean_remote_id(value)
    if not rid or asset.remote_id == rid:
        return False
    asset.remote_id = rid
    return True


def can_use(user: User | None) -> bool:
    if not user or not user.is_active:
        return False
    if user.role == UserRole.SUPERVISOR:
        return True
    return user.role == UserRole.ADMIN and bool(user.can_remote_support)
