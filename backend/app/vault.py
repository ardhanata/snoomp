"""
Encryption of the stored credentials of monitored systems.

A master key (a file on the server, outside the database) wraps the data keys in `vault_keys`. A
data key encrypts each value with AES-256-GCM, bound to its table, row and field: a value that is
copied to another monitor does not open there. A database dump alone opens nothing.

Writing is automatic: `protect` seals the secret fields of a model at every insert and update.
Reading is explicit: `config_json_raw()` and `HcpTenant.password`.

    python -m app.vault --help
"""
import base64
import binascii
import json
import logging
import os
import threading
from typing import Any, Callable, Dict, Optional

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import event, text

from app.redaction import TARGET_SECRET_KEYS, is_channel_secret

logger = logging.getLogger(__name__)

PREFIX = "enc:1:"  # the number is the version of this format
_NONCE = 12
_KEY_BYTES = 32
#: Secrets in the settings table
SETTING_SECRETS = {"discord": ("webhook_critical", "webhook_warning")}


#: What people see when a stored credential does not open
UNREADABLE = "Snoomp cannot read the stored credentials of this monitor. Enter them again"


class VaultError(RuntimeError):
    """The text is safe for logs and pages: it never has a key or a value in it."""
    #: For the people who use Snoomp
    public = UNREADABLE


class CredentialRefused(VaultError):
    """A shared credential must not go to this address, or it is missing."""

    def __init__(self, message: str):
        super().__init__(message)
        self.public = message


# -- keys --------------------------------------------------------------------------------------
def parse_key(content: bytes) -> bytes:
    try:
        key = base64.b64decode(content.strip(), validate=True)
    except (binascii.Error, ValueError):
        key = b""
    if len(key) != _KEY_BYTES:
        raise VaultError("The master key must be 32 bytes in base64")
    return key


def read_master_key() -> bytes:
    path = os.getenv("SNOOMP_KEK_FILE") or "/run/secrets/snoomp_kek"
    try:
        with open(path, "rb") as file:
            return parse_key(file.read())
    except OSError as exc:
        raise VaultError(
            f"The master key file {path} cannot be read ({exc.strerror}). Make it with scripts/create-key.sh") from None


def _encrypt(key: bytes, plain: bytes, where: str) -> bytes:
    nonce = os.urandom(_NONCE)
    return nonce + AESGCM(key).encrypt(nonce, plain, where.encode())


def _decrypt(key: bytes, blob: bytes, where: str) -> bytes:
    try:
        return AESGCM(key).decrypt(blob[:_NONCE], blob[_NONCE:], where.encode())
    except (InvalidTag, ValueError):
        raise VaultError("The value does not open: wrong key, or the value was changed or moved") from None


def new_data_key(master: bytes, version: int) -> bytes:
    """A new data key, already wrapped."""
    return _encrypt(master, os.urandom(_KEY_BYTES), f"dek:{version}")


class Vault:
    def __init__(self, master: bytes, wrapped: Dict[int, bytes], active: int):
        try:
            self._keys = {v: _decrypt(master, bytes(w), f"dek:{v}") for v, w in wrapped.items()}
        except VaultError:
            raise VaultError("The master key does not belong to this database. Put back the key file of this database") from None
        self.active = active

    def __repr__(self) -> str:
        return f"<Vault keys={sorted(self._keys)} active={self.active}>"

    def has(self, version: int) -> bool:
        return version in self._keys

    def seal(self, value: Any, where: str) -> str:
        blob = _encrypt(self._keys[self.active], json.dumps(value).encode(), where)
        return f"{PREFIX}{self.active}:{base64.b64encode(blob).decode()}"

    def open(self, stored: str, where: str) -> Any:
        if not isinstance(stored, str):
            raise VaultError("The stored value is damaged")
        parts = stored.split(":")
        if len(parts) != 4 or parts[0] != "enc" or parts[1] != "1" or not parts[2].isdigit() or not parts[3]:
            raise VaultError("The stored value is damaged")
        version = int(parts[2])
        if version not in self._keys:
            raise VaultError(f"Data key {version} does not exist")
        try:
            blob = base64.b64decode(parts[3], validate=True)
        except (binascii.Error, ValueError):
            raise VaultError("The stored value is damaged") from None
        return json.loads(_decrypt(self._keys[version], blob, where))

    def rewrap(self, master: bytes) -> Dict[int, bytes]:
        return {v: _encrypt(master, key, f"dek:{v}") for v, key in self._keys.items()}


def is_sealed(value: Any) -> bool:
    return isinstance(value, str) and value.startswith(PREFIX)


def has_vault_prefix(value: Any) -> bool:
    if isinstance(value, str):
        return value.startswith(PREFIX)
    if isinstance(value, dict):
        return any(has_vault_prefix(v) for v in value.values())
    if isinstance(value, (list, tuple)):
        return any(has_vault_prefix(v) for v in value)
    return False


def version_of(stored: str) -> Optional[int]:
    if not isinstance(stored, str):
        return None
    parts = stored.split(":")
    if len(parts) != 4 or parts[0] != "enc" or parts[1] != "1" or not parts[2].isdigit() or not parts[3]:
        return None
    return int(parts[2])


# -- the vault of this process -------------------------------------------------------------------
_vault: Optional[Vault] = None
_lock = threading.RLock()


def install(vault: Optional[Vault]) -> None:
    global _vault
    with _lock:
        _vault = vault


def load(db) -> Vault:
    """Open the data keys, and make the first one in a new installation. Raises VaultError."""
    from app.models.vault_key import VaultKey

    master = read_master_key()
    rows = db.query(VaultKey).all()
    if not rows:
        if db.get_bind().dialect.name == "postgresql":
            # The API and the worker can start at the same time.
            db.execute(text("SELECT pg_advisory_xact_lock(727274)"))
            rows = db.query(VaultKey).all()
        if not rows:
            if any(count["sealed"] for count in survey(db, None).values()):
                raise VaultError("The database has encrypted credentials but no data keys. Restore the full database backup")
            rows = [VaultKey(version=1, wrapped=new_data_key(master, 1), active=True)]
            db.add(rows[0])
        db.commit()
        rows = db.query(VaultKey).all()
    active_version = next((r.version for r in rows if r.active), None)
    if active_version is None:
        raise VaultError("No active data key exists in the database.")
    vault = Vault(master, {r.version: r.wrapped for r in rows}, active_version)
    install(vault)
    return vault


def _load_own_session() -> Vault:
    from app.database import SessionLocal

    db = SessionLocal()
    try:
        return load(db)
    finally:
        db.close()


def current() -> Vault:
    if _vault is None:
        with _lock:
            if _vault is None:
                _load_own_session()
    return _vault


def seal(value: Any, where: str) -> Any:
    """Encrypted form of a value. Empty and already encrypted values stay as they are."""
    return value if not value or is_sealed(value) else current().seal(value, where)


def unseal(value: Any, where: str) -> Any:
    """Plain form of a stored value. Values from before the encryption are still readable."""
    if not is_sealed(value):
        return value
    vault = current()
    version = version_of(value)
    if version is not None and not vault.has(version):
        with _lock:
            if _vault is None or not _vault.has(version):
                vault = _load_own_session()  # the data key was changed while this process ran
            else:
                vault = _vault
    return vault.open(value, where)


# -- where the secrets are -------------------------------------------------------------------------
Change = Callable[[Any, str], Any]


def map_target(cfg: Optional[dict], row_id: str, change: Change) -> dict:
    """Copy of a monitor's config_json with `change(value, where)` applied to each secret."""
    where = f"targets/{row_id}/config_json"
    out = {k: change(v, f"{where}.{k}") if k in TARGET_SECRET_KEYS else v for k, v in (cfg or {}).items()}
    if isinstance(out.get("headers"), dict):
        out["headers"] = {k: change(v, f"{where}.headers.{k}") for k, v in out["headers"].items()}
    if isinstance(out.get("notifications"), list):
        # Without the position: the others move when one is deleted.
        out["notifications"] = [
            {**n, "apprise_uri": change(n["apprise_uri"], f"{where}.notifications.apprise_uri")}
            if isinstance(n, dict) and n.get("apprise_uri") else n
            for n in out["notifications"]
        ]
    return out


def map_channel(cfg: Optional[dict], row_id: str, change: Change) -> dict:
    return {
        k: change(v, f"notifications/{row_id}/config_json.{k}") if is_channel_secret(k) else v
        for k, v in (cfg or {}).items()
    }


def map_password(value: Any, row_id: str, change: Change) -> Any:
    return change(value, f"hcp_tenants/{row_id}/password")


def map_credential(secrets: Optional[dict], row_id: str, change: Change) -> dict:
    return {k: change(v, f"credentials/{row_id}/{k}") for k, v in (secrets or {}).items()}


def map_setting(value: Any, section: str, change: Change) -> Any:
    secrets = SETTING_SECRETS.get(section)
    if not secrets or not isinstance(value, dict):
        return value
    return {k: change(v, f"settings/{section}/{k}") if k in secrets else v for k, v in value.items()}


def protect(model, attribute: str, mapper: Callable, key: str = "id", new_id: Optional[Callable[[], str]] = None) -> None:
    """Seal the secrets of `model` whenever a row is written, whatever code writes it."""
    def before_write(_mapper, _connection, row):
        if getattr(row, key) is None and new_id:
            setattr(row, key, new_id())  # the value is bound to the id, so the id must exist now
        value = getattr(row, attribute)
        sealed = mapper(value, getattr(row, key), seal)
        if value and sealed != value:
            setattr(row, attribute, sealed)

    event.listen(model, "before_insert", before_write)
    event.listen(model, "before_update", before_write)


# -- all stored values ---------------------------------------------------------------------------
def _stores():
    """(table, id column, value column, mapper) of everything that holds a credential."""
    from app.models.credential import Credential
    from app.models.hcp import HcpTenant
    from app.models.notification import Notification
    from app.models.setting import Setting
    from app.models.target import Target

    targets, shared, channels, hcp, settings = (
        m.__table__ for m in (Target, Credential, Notification, HcpTenant, Setting))
    return (
        (targets, targets.c.id, targets.c.config_json, map_target),
        (shared, shared.c.id, shared.c.secret_json, map_credential),
        (channels, channels.c.id, channels.c.config_json, map_channel),
        (hcp, hcp.c.id, hcp.c.password, map_password),
        (settings, settings.c.key, settings.c.value_json, map_setting),
    )


def survey(db, vault: Optional[Vault]) -> Dict[str, Dict[str, int]]:
    """Number of sealed, plain and unreadable secrets per table. Without a vault, nothing is opened."""
    found = {}
    for table, id_column, column, mapper in _stores():
        counts = found[table.name] = {"sealed": 0, "plain": 0, "unreadable": 0, "old_key": 0}

        def look(value, where):
            if is_sealed(value):
                counts["sealed"] += 1
                if vault:
                    counts["old_key"] += version_of(value) != vault.active
                    try:
                        vault.open(value, where)
                    except VaultError:
                        counts["unreadable"] += 1
            elif value:
                counts["plain"] += 1
            return value

        for row_id, value in db.execute(table.select().with_only_columns(id_column, column)):
            mapper(value, row_id, look)
    return found


def rewrite(db, change: Change) -> int:
    """
    Apply `change` to every stored secret. One transaction per row, with the row locked: people can
    edit monitors meanwhile, and a run that was cut off can simply start again.
    """
    changed = 0
    for table, id_column, column, mapper in _stores():
        ids = [row_id for (row_id,) in db.execute(table.select().with_only_columns(id_column))]
        db.commit()
        for row_id in ids:
            row = db.execute(
                table.select().with_only_columns(column).where(id_column == row_id).with_for_update()).first()
            if row is not None:
                value = mapper(row[0], row_id, change)
                if value != row[0]:
                    # updated_at keeps its value: nobody edited this row.
                    keep = {"updated_at": table.c.updated_at} if "updated_at" in table.c else {}
                    db.execute(table.update().where(id_column == row_id).values({column.name: value, **keep}))
                    changed += 1
            db.commit()
    return changed


if __name__ == "__main__":
    # Not as __main__: the models would import a second copy of this module.
    from app.vault_cli import main

    raise SystemExit(main())
