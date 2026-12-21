"""Backups and restores of the dashboard's state.

A bundle is a `.tar.gz` holding a consistent copy of the database (`jabs.sqlite`), `config/config.yaml`,
`config/agents.yaml`, optionally `.env`, and a `manifest.json` with the versions and a SHA-256 of every file. A plain
`.sqlite` file (database only) is also accepted by `restore`. The tick takes scheduled bundles as the service account
(it can read the config); restores run as root through the CLI or the console.
"""

import hashlib
import io
import json
import logging
import os
import shutil
import sqlite3
import tarfile
import tempfile
from datetime import datetime
from pathlib import Path
from typing import BinaryIO, Optional, Union
from zoneinfo import ZoneInfo

from croniter import croniter

from . import config, db, maintenance, settings

logger = logging.getLogger(__name__)

PathLike = Union[str, Path]

FORMAT = 1
BUNDLE_SUFFIX = ".tar.gz"
MANIFEST = "manifest.json"
DB_MEMBER = "jabs.sqlite"
CONFIG_MEMBER = "config/config.yaml"
AGENTS_MEMBER = "config/agents.yaml"
ENV_MEMBER = ".env"
ALLOWED = (DB_MEMBER, CONFIG_MEMBER, AGENTS_MEMBER, ENV_MEMBER)

MANUAL_PREFIX = "jabs-backup-"
AUTO_PREFIX = "jabs-auto-"
SAFETY_PREFIX = "pre-restore-"
SAFETY_KEEP = 3
LAST_BACKUP = "backup_last_ts"
MAX_MANIFEST_BYTES = 1_000_000
CONFIG_FILE_MODE = 0o640


def _paths() -> dict:
    return {CONFIG_MEMBER: settings.CONFIG_PATH, AGENTS_MEMBER: settings.AGENTS_PATH, ENV_MEMBER: settings.ENV_PATH}


def is_bundle(path: PathLike) -> bool:
    return str(path).endswith((BUNDLE_SUFFIX, ".tgz"))


def _stamp(when: Optional[float] = None) -> str:
    return f"{datetime.fromtimestamp(when) if when else datetime.now():%Y%m%d-%H%M%S}"


def default_name(db_only: bool = False) -> str:
    """File name for a backup taken by hand."""
    return f"jabs-{_stamp()}.sqlite" if db_only else f"{MANUAL_PREFIX}{_stamp()}{BUNDLE_SUFFIX}"


class _Hashing:
    """File-like reader that feeds everything read through it to a hash."""

    def __init__(self, handle: BinaryIO) -> None:
        self._handle = handle
        self.digest = hashlib.sha256()

    def read(self, size: int = -1) -> bytes:
        chunk = self._handle.read(size)
        self.digest.update(chunk)
        return chunk


def _add(tar: tarfile.TarFile, name: str, handle: BinaryIO, size: int, hashes: dict) -> None:
    info = tarfile.TarInfo(name)
    info.size, info.mode, info.mtime = size, 0o600, int(datetime.now().timestamp())
    reader = _Hashing(handle)
    tar.addfile(info, reader)
    hashes[name] = reader.digest.hexdigest()


def create_bundle(dest: PathLike, include_secrets: bool = False) -> Path:
    """Write a bundle to `dest` (mode 0600, never overwriting); the database copy is consistent while the app runs."""
    dest = Path(dest)
    if dest.exists():
        raise db.DbError(f"{dest} already exists")
    dest.parent.mkdir(parents=True, exist_ok=True)
    settings.DATA_DIR.mkdir(parents=True, exist_ok=True)
    hashes: dict = {}
    schema = None
    fd, tmp_name = tempfile.mkstemp(prefix=".jabs-bundle-", suffix=".part", dir=dest.parent)
    try:
        with os.fdopen(fd, "wb") as raw, tarfile.open(fileobj=raw, mode="w:gz") as tar, \
                tempfile.TemporaryDirectory(dir=settings.DATA_DIR) as scratch:
            if settings.DB_PATH.exists():
                copy = db.backup(Path(scratch) / DB_MEMBER)
                schema = maintenance.check_backup_file(copy)
                with open(copy, "rb") as handle:
                    _add(tar, DB_MEMBER, handle, copy.stat().st_size, hashes)
            for name, path in _paths().items():
                if name == ENV_MEMBER and not include_secrets:
                    continue
                if path.is_file():
                    data = path.read_bytes()
                    _add(tar, name, io.BytesIO(data), len(data), hashes)
            manifest = json.dumps({
                "format": FORMAT, "app_version": settings.VERSION, "schema_version": schema,
                "created": datetime.now().astimezone().isoformat(timespec="seconds"),
                "secrets": ENV_MEMBER in hashes, "files": hashes}, indent=2).encode("utf-8")
            info = tarfile.TarInfo(MANIFEST)
            info.size, info.mode = len(manifest), 0o600
            tar.addfile(info, io.BytesIO(manifest))
        os.replace(tmp_name, dest)
    except (OSError, tarfile.TarError, sqlite3.Error, db.DbError) as exc:
        Path(tmp_name).unlink(missing_ok=True)
        raise db.DbError(f"backup failed: {exc}") from exc
    return dest


def manual_backup(dest: Optional[PathLike] = None, db_only: bool = False, secrets: bool = False) -> Path:
    """The backup the CLI and the console take; a `.sqlite` destination means database only."""
    db_only = db_only or (dest is not None and not is_bundle(dest))
    if db_only and secrets:
        raise db.DbError("a database-only backup holds no secrets; drop one of the two options")
    target = Path(dest) if dest else settings.BACKUP_DIR / default_name(db_only)
    return db.backup(target) if db_only else create_bundle(target, secrets)


def _hash_stream(handle: BinaryIO) -> str:
    digest = hashlib.sha256()
    for chunk in iter(lambda: handle.read(1 << 20), b""):
        digest.update(chunk)
    return digest.hexdigest()


def _open(path: Path) -> tarfile.TarFile:
    try:
        return tarfile.open(path, "r:gz")
    except (OSError, tarfile.TarError) as exc:
        raise db.DbError(f"{path} is not a readable backup bundle: {exc}") from exc


def _file(tar: tarfile.TarFile, name: str) -> BinaryIO:
    try:
        member = tar.getmember(name)
    except KeyError as exc:
        raise db.DbError(f"the bundle has no {name}") from exc
    handle = tar.extractfile(member) if member.isfile() else None
    if handle is None:
        raise db.DbError(f"{name} in the bundle is not a regular file")
    return handle


def inspect(path: PathLike) -> dict:
    """Check a bundle's manifest and the checksum of every file, and return the manifest."""
    path = Path(path)
    if not path.is_file():
        raise db.DbError(f"{path} not found")
    with _open(path) as tar:
        try:
            member = tar.getmember(MANIFEST)
            if member.size > MAX_MANIFEST_BYTES:
                raise db.DbError(f"{path} has an oversized manifest")
            manifest = json.loads(_file(tar, MANIFEST).read())
        except (KeyError, ValueError) as exc:
            raise db.DbError(f"{path} is not a JABS backup bundle (no valid manifest)") from exc
        files = manifest.get("files") if isinstance(manifest, dict) else None
        if not isinstance(files, dict) or manifest.get("format") != FORMAT:
            raise db.DbError(f"{path} is a bundle format this version does not know")
        unknown = [name for name in files if name not in ALLOWED]
        if unknown:
            raise db.DbError(f"{path} lists unexpected files: {', '.join(sorted(map(str, unknown)))}")
        for name, digest in files.items():
            if _hash_stream(_file(tar, name)) != digest:
                raise db.DbError(f"{path}: {name} does not match its checksum; the bundle is damaged")
        if isinstance(manifest.get("schema_version"), int) and manifest["schema_version"] > db.SCHEMA_VERSION:
            raise db.DbError(f"{path} has schema version {manifest['schema_version']}, newer than this code "
                             f"supports ({db.SCHEMA_VERSION})")
    return manifest


def check(path: PathLike) -> dict:
    """Validate a backup of either kind before restoring; returns {'kind', 'schema_version', 'files', 'created',
    'app_version'}."""
    path = Path(path)
    if not is_bundle(path):
        return {"kind": "database", "schema_version": maintenance.check_backup_file(path),
                "files": [DB_MEMBER], "created": None, "app_version": None}
    manifest = inspect(path)
    return {"kind": "bundle", "schema_version": manifest.get("schema_version"), "files": sorted(manifest["files"]),
            "created": manifest.get("created"), "app_version": manifest.get("app_version")}


def list_backups() -> list:
    """Backup files in the backup directory, newest first, as (path, bytes, mtime)."""
    if not settings.BACKUP_DIR.is_dir():
        return []
    files = [p for p in settings.BACKUP_DIR.iterdir() if p.is_file() and (p.suffix == ".sqlite" or is_bundle(p))]
    return [(p, p.stat().st_size, p.stat().st_mtime) for p in sorted(files, key=lambda p: p.stat().st_mtime, reverse=True)]


def prune(directory: Path, prefix: str, keep: int) -> list:
    """Delete all but the newest `keep` backups in `directory` whose name starts with `prefix`; returns the deleted."""
    if not directory.is_dir():
        return []
    files = [p for p in directory.iterdir()
             if p.is_file() and p.name.startswith(prefix) and (p.suffix == ".sqlite" or is_bundle(p))]
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    removed = []
    for old in files[keep:]:
        try:
            old.unlink()
            removed.append(old)
        except OSError as exc:
            logger.warning("backup prune: cannot delete %s: %s", old, exc)
    return removed


def _restore_database(source: Path) -> int:
    reader = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    target = db.connect()
    try:
        reader.backup(target)
    except sqlite3.Error as exc:
        raise db.DbError(f"restore failed: {exc}") from exc
    finally:
        target.close()
        reader.close()
    return db.init_db()


def _replace_file(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.chmod(tmp_name, CONFIG_FILE_MODE)
        try:
            old = path.stat()
            os.chown(tmp_name, old.st_uid, old.st_gid)
        except OSError:
            pass  # a new file, or not root: fix_permissions covers it
        os.replace(tmp_name, path)
    except OSError:
        Path(tmp_name).unlink(missing_ok=True)
        raise


def restore(source: PathLike, db_only: bool = False) -> dict:
    """Replace the live database (and, from a bundle, the config files it holds) with a backup.

    The current state is saved first as pre-restore-<time> (a bundle with .env when restoring a bundle, else a
    database copy) and only the newest SAFETY_KEEP of those are kept. Everything is checked before anything is
    changed, and the config files are put back if the database restore fails. Returns {'safety_copy',
    'schema_version', 'restored'}.
    """
    source = Path(source)
    info = check(source)
    stamp = _stamp()
    if info["kind"] == "database":
        safety = None
        if settings.DB_PATH.exists():
            safety = db.backup(settings.BACKUP_DIR / f"{SAFETY_PREFIX}{stamp}.sqlite")
        version = _restore_database(source)
        prune(settings.BACKUP_DIR, SAFETY_PREFIX, SAFETY_KEEP)
        return {"safety_copy": safety, "schema_version": version, "restored": [DB_MEMBER]}

    wanted = [name for name in info["files"] if not (db_only and name != DB_MEMBER)]
    with tempfile.TemporaryDirectory(dir=_scratch_dir()) as scratch, _open(source) as tar:
        staged = {}
        for name in wanted:
            staged[name] = Path(scratch) / name.replace("/", "_")
            with open(staged[name], "wb") as out:
                shutil.copyfileobj(_file(tar, name), out)
        if DB_MEMBER in staged:
            maintenance.check_backup_file(staged[DB_MEMBER])
        if CONFIG_MEMBER in staged:
            config.load_config(staged[CONFIG_MEMBER])
        if AGENTS_MEMBER in staged:
            config.load_agents(staged[AGENTS_MEMBER])

        safety = None
        if settings.DB_PATH.exists() or any(path.is_file() for path in _paths().values()):
            safety = create_bundle(settings.BACKUP_DIR / f"{SAFETY_PREFIX}{stamp}{BUNDLE_SUFFIX}", include_secrets=True)
        previous = {name: (path.read_bytes() if path.is_file() else None)
                    for name, path in _paths().items() if name in staged}
        version = None
        try:
            for name in staged:
                if name != DB_MEMBER:
                    _replace_file(_paths()[name], staged[name].read_bytes())
            if DB_MEMBER in staged:
                version = _restore_database(staged[DB_MEMBER])
        except (OSError, db.DbError) as exc:
            for name, old in previous.items():
                if old is not None:
                    _replace_file(_paths()[name], old)
            if isinstance(exc, db.DbError):
                raise
            raise db.DbError(f"restore failed, the config files were put back: {exc}") from exc
    prune(settings.BACKUP_DIR, SAFETY_PREFIX, SAFETY_KEEP)
    return {"safety_copy": safety, "schema_version": version if version is not None else db.SCHEMA_VERSION,
            "restored": sorted(staged)}


def _scratch_dir() -> Path:
    settings.DATA_DIR.mkdir(parents=True, exist_ok=True)
    return settings.DATA_DIR


def copy_off_box(options: config.BackupConfig) -> int:
    """Copy the scheduled bundles the mounted `copy_to` directory lacks, and keep its newest `keep`; returns the
    number copied. The directory must already exist, so an unmounted share is never replaced by a local folder."""
    target = Path(options.copy_to)
    if not target.is_dir():
        raise db.DbError(f"{target} is not a directory (is the share mounted?)")
    copied = 0
    for path, _size, _mtime in reversed(list_backups()):
        if not path.name.startswith(AUTO_PREFIX) or (target / path.name).exists():
            continue
        part = target / f".{path.name}.part"
        try:
            shutil.copyfile(path, part)
            os.chmod(part, 0o600)
            os.replace(part, target / path.name)
        except OSError as exc:
            part.unlink(missing_ok=True)
            raise db.DbError(f"cannot copy {path.name} to {target}: {exc}") from exc
        copied += 1
    prune(target, AUTO_PREFIX, options.keep)
    return copied


def tick_task(conn, cfg: config.Config, now: float) -> None:
    """Take a scheduled bundle once the cron schedule has fired since the last one, keep the newest `keep`, and copy
    new ones off the box. The first tick after enabling it takes one."""
    options = cfg.backup
    if not options.enabled:
        return
    last = db.get_meta(conn, LAST_BACKUP)
    if last is not None:
        fire = croniter(options.schedule, datetime.fromtimestamp(float(last), ZoneInfo(cfg.timezone))).get_next(datetime)
        if fire.timestamp() > now:
            return
    try:
        path = create_bundle(settings.BACKUP_DIR / f"{AUTO_PREFIX}{_stamp(now)}{BUNDLE_SUFFIX}", options.include_secrets)
    except db.DbError as exc:
        logger.error("scheduled backup failed (retrying at the next tick): %s", exc)
        return
    with db.transaction(conn):
        db.set_meta(conn, LAST_BACKUP, repr(now))
    logger.info("scheduled backup written to %s", path)
    prune(settings.BACKUP_DIR, AUTO_PREFIX, options.keep)
    if options.copy_to:
        try:
            copy_off_box(options)
        except db.DbError as exc:
            logger.error("off-box backup copy failed: %s", exc)
