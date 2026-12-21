"""File ownership for the privilege split: the code and the config are root's, the web service and the tick run as a
dedicated account that can read the config and write only data/. The admin console, the CLI and the install scripts
run as root and can leave root-owned files behind (SQLite WAL files, backups, a new config), so every one of them
calls fix_permissions() when it is done."""

import logging
import os
import pwd
from pathlib import Path
from typing import Optional

from . import settings

logger = logging.getLogger(__name__)

UNIT_DIR = Path(os.environ.get("JABS_UNIT_DIR") or "/etc/systemd/system")
CONFIG_FILE_MODE = 0o640
DATA_DIR_MODE = 0o750
DATA_FILE_MODE = 0o640


def installed_user() -> str:
    """The User= of the installed web unit whose WorkingDirectory is this install, or an empty string."""
    try:
        units = sorted(UNIT_DIR.glob("jabs-dashboard*.service"))
    except OSError:
        return ""
    for unit in units:
        try:
            lines = unit.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        fields = {line.partition("=")[0]: line.partition("=")[2].strip() for line in lines if "=" in line}
        if fields.get("WorkingDirectory") == str(settings.BASE_DIR) and fields.get("User"):
            return fields["User"]
    return ""


def service_user() -> str:
    """The account the service runs as: the installed unit's User=, else the default."""
    return installed_user() or settings.SERVICE_USER


def _chown(path: Path, uid: int, gid: int, mode: int) -> None:
    if path.is_symlink():
        return
    os.chown(path, uid, gid)
    os.chmod(path, mode)


def fix_permissions(user: Optional[str] = None) -> list:
    """Give the config files to root (readable by the service account) and data/ to the service account.

    Returns the problems found (empty when all is well). Does nothing unless running as root, so tests and
    development runs as a normal user are unaffected.
    """
    if os.geteuid() != 0:
        return []
    name = user or service_user()
    try:
        account = pwd.getpwnam(name)
    except KeyError:
        logger.warning("service account %s does not exist; file ownership left as it is", name)
        return [f"account {name} does not exist"]
    uid, gid = account.pw_uid, account.pw_gid
    problems = []

    def apply(path: Path, owner: int, group: int, mode: int) -> None:
        try:
            _chown(path, owner, group, mode)
        except OSError as exc:
            problems.append(f"{path}: {exc}")

    if settings.CONFIG_DIR.is_dir():
        apply(settings.CONFIG_DIR, 0, gid, 0o750)
    for path in (settings.CONFIG_PATH, settings.AGENTS_PATH, settings.ENV_PATH):
        if path.is_file():
            apply(path, 0, gid, CONFIG_FILE_MODE)
    if settings.DATA_DIR.is_dir():
        apply(settings.DATA_DIR, uid, gid, DATA_DIR_MODE)
        for root, dirs, files in os.walk(settings.DATA_DIR):
            for entry in dirs:
                apply(Path(root) / entry, uid, gid, DATA_DIR_MODE)
            for entry in files:
                in_backups = settings.BACKUP_DIR in (Path(root) / entry).parents
                apply(Path(root) / entry, uid, gid, 0o600 if in_backups else DATA_FILE_MODE)
    for problem in problems:
        logger.warning("fix_permissions: %s", problem)
    return problems
