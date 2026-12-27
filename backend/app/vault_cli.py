"""Administration of the credential encryption: python -m app.vault <command>"""
import argparse
import sys

from sqlalchemy import text

from app import vault
from app.database import SessionLocal, engine, init_db
from app.models.vault_key import VaultKey


def _print_status(db) -> int:
    opened = vault.current()
    found = vault.survey(db, opened)
    print(f"{'Table':<16}{'Encrypted':>10}{'Plain text':>12}{'Unreadable':>12}{'Older key':>11}")
    for table, c in found.items():
        print(f"{table:<16}{c['sealed']:>10}{c['plain']:>12}{c['unreadable']:>12}{c['old_key']:>11}")
    versions = sorted(v for (v,) in db.query(VaultKey.version))
    print(f"Data keys: {', '.join(map(str, versions))}. Active: {opened.active}.")
    bad = sum(c["plain"] + c["unreadable"] for c in found.values())
    if any(c["unreadable"] for c in found.values()):
        for table, id_column, column, mapper in vault._stores():
            def check(value, where):
                if vault.is_sealed(value):
                    try:
                        opened.open(value, where)
                    except vault.VaultError:
                        print(f"Unreadable: {where}")
                return value

            for row_id, value in db.execute(table.select().with_only_columns(id_column, column)):
                mapper(value, row_id, check)
    print("All credentials are encrypted and readable." if not bad else f"{bad} credentials need attention.")
    return 1 if bad else 0


def _erase_old_versions() -> None:
    """PostgreSQL keeps the old version of a changed row in its files. Write these small tables again."""
    if engine.dialect.name != "postgresql":
        return
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        try:
            connection.execute(text("SET lock_timeout = '20s'"))
            for table in ("targets", "credentials", "notifications", "hcp_tenants", "settings", "vault_keys"):
                connection.execute(text(f"VACUUM FULL {table}"))
            try:
                connection.execute(text("CHECKPOINT"))
            except Exception as exc:  # noqa: BLE001 — user may lack pg_checkpoint
                print(f"CHECKPOINT skipped ({type(exc).__name__}).")
        except Exception as exc:  # noqa: BLE001 — the values are encrypted already
            print(f"The old row versions are still in the database files ({type(exc).__name__}). Run this command again.")
        finally:
            try:
                connection.execute(text("RESET lock_timeout"))
            except Exception:  # noqa: BLE001 — connection may already be closed
                pass


def status(db, _args) -> int:
    return _print_status(db)


def encrypt_existing(db, _args) -> int:
    opened = vault.current()

    def change(value, where):
        if not value:
            return value
        if vault.is_sealed(value):
            if vault.version_of(value) == opened.active:
                return value
            try:
                value = opened.open(value, where)
            except vault.VaultError:
                return value  # the status shows it
        return opened.seal(value, where)

    print(f"{vault.rewrite(db, change)} records changed.")
    _erase_old_versions()
    return _print_status(db)


def decrypt_all(db, _args) -> int:
    opened = vault.current()
    failed = []

    def change(value, where):
        if not vault.is_sealed(value):
            return value
        try:
            return opened.open(value, where)
        except vault.VaultError:
            failed.append(where)
            return value

    print(f"{vault.rewrite(db, change)} records changed. The credentials are plain text now.")
    for where in failed:
        print(f"Not readable: {where}")
    return 1 if failed else 0


def rotate_key(db, _args) -> int:
    """New data key. The old ones stay until no value uses them."""
    master = vault.read_master_key()
    vault.current()
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(727274)"))
    version = max((v for (v,) in db.query(VaultKey.version)), default=0) + 1
    db.query(VaultKey).update({"active": False})
    db.add(VaultKey(version=version, wrapped=vault.new_data_key(master, version), active=True))
    db.commit()
    vault.load(db)
    rc = encrypt_existing(db, None)
    if rc:
        print("Some credentials need attention before you delete the old key.")
        return rc
    print("Now restart Snoomp and delete the old key:\n"
          "  docker compose restart api worker\n"
          "  docker compose exec api python -m app.vault delete-old-keys")
    return 0


def delete_old_keys(db, _args) -> int:
    # A process that still had the old key could have written with it, so encrypt again first.
    if encrypt_existing(db, None):
        print("No key was deleted.")
        return 1
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(727274)"))
    found = vault.survey(db, vault.current())
    remaining = sum(c["old_key"] + c["plain"] + c["unreadable"] for c in found.values())
    if remaining:
        print(f"{remaining} credentials still need attention. No key was deleted.")
        return 1
    deleted = db.query(VaultKey).filter(VaultKey.active.is_(False)).delete()
    db.commit()
    print(f"{deleted} old data keys deleted.")
    return 0


def rewrap(db, _args) -> int:
    """New master key, from standard input. No credential changes."""
    new = vault.parse_key(sys.stdin.buffer.read())
    for version, wrapped in vault.current().rewrap(new).items():
        db.query(VaultKey).filter_by(version=version).update({"wrapped": wrapped})
    db.commit()
    print("The data keys belong to the new master key now. Replace the key file at once, then run:\n"
          "  docker compose up -d --force-recreate api worker")
    return 0


def forget_credentials(db, args) -> int:
    """For a lost master key: Snoomp starts again, without credentials."""
    if not args.yes:
        print("This deletes every encrypted credential. Add --yes if the master key is really lost.")
        return 1
    changed = vault.rewrite(db, lambda value, _where: "" if vault.is_sealed(value) else value)
    db.query(VaultKey).delete()
    db.commit()
    vault.load(db)
    print(f"Credentials deleted from {changed} records. Enter them again in Snoomp.")
    return 0


COMMANDS = {
    "status": (status, "number of encrypted and plain credentials"),
    "encrypt-existing": (encrypt_existing, "encrypt what is still plain text; safe to repeat"),
    "decrypt-all": (decrypt_all, "back to plain text, before a return to an older version"),
    "rotate-key": (rotate_key, "new data key, and encrypt everything again"),
    "delete-old-keys": (delete_old_keys, "after rotate-key and a restart"),
    "rewrap": (rewrap, "change to the new master key on standard input"),
    "forget-credentials": (forget_credentials, "after the loss of the master key"),
}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.vault", description="Encryption of stored credentials")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, (_, about) in COMMANDS.items():
        command = commands.add_parser(name, help=about)
        if name == "forget-credentials":
            command.add_argument("--yes", action="store_true")
    args = parser.parse_args(argv)
    if engine.dialect.name == "postgresql":
        init_db()
    db = SessionLocal()
    try:
        if args.command != "forget-credentials":
            vault.load(db)
        return COMMANDS[args.command][0](db, args)
    except vault.VaultError as exc:
        print(exc, file=sys.stderr)
        return 2
    finally:
        db.close()
