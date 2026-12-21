import hashlib
import io
import json
import os
import tarfile
from datetime import datetime, timedelta

import pytest

from app import backup, config, db, settings, tick

from ..seed import add_run as seed_run


@pytest.fixture
def conn(home):
    db.init_db()
    (home / ".env").write_text("JABS_SMTP_PASSWORD=hunter2\n")
    connection = db.connect()
    yield connection
    connection.close()


def add_run(conn, job):
    return seed_run(conn, agent="a", job=job, started=100, runtime=1, events=[])


def jobs():
    fresh = db.connect()
    try:
        return [r["job_name"] for r in fresh.execute("SELECT job_name FROM run_view")]
    finally:
        fresh.close()


def members(path):
    with tarfile.open(path) as tar:
        return set(tar.getnames())


def rewrite(path, replace):
    """Copy a bundle with `replace` ({name: bytes or None to drop}) applied."""
    out = path.with_name(f"edited-{path.name}")
    with tarfile.open(path) as src, tarfile.open(out, "w:gz") as dst:
        for member in src.getmembers():
            data = replace.get(member.name, src.extractfile(member).read())
            if data is None:
                continue
            member.size = len(data)
            dst.addfile(member, io.BytesIO(data))
    return out


class TestBundle:
    def test_secrets_are_left_out_unless_asked(self, conn, home):
        plain = backup.manual_backup(settings.BACKUP_DIR / "a.tar.gz")
        full = backup.manual_backup(settings.BACKUP_DIR / "b.tar.gz", secrets=True)
        assert members(plain) == {"manifest.json", "jabs.sqlite", "config/config.yaml"}
        assert ".env" in members(full)
        assert json.loads(tarfile.open(full).extractfile("manifest.json").read())["secrets"] is True
        assert (plain.stat().st_mode & 0o777) == 0o600

    def test_database_only_and_option_conflicts(self, conn, home):
        copy = backup.manual_backup(db_only=True)
        assert copy.suffix == ".sqlite" and backup.check(copy)["kind"] == "database"
        with pytest.raises(db.DbError, match="no secrets"):
            backup.manual_backup(db_only=True, secrets=True)
        with pytest.raises(db.DbError, match="already exists"):
            backup.manual_backup(copy.with_suffix(".sqlite"), db_only=True)

    def test_damage_is_detected(self, conn, home):
        bundle = backup.manual_backup()
        bad = rewrite(bundle, {"config/config.yaml": b"timezone: Mars/Base\n"})
        with pytest.raises(db.DbError, match="checksum"):
            backup.check(bad)

    def test_foreign_members_and_junk_are_refused(self, conn, home):
        bundle = backup.manual_backup()
        manifest = json.loads(tarfile.open(bundle).extractfile("manifest.json").read())
        manifest["files"]["../../etc/passwd"] = "0" * 64
        evil = rewrite(bundle, {"manifest.json": json.dumps(manifest).encode()})
        with pytest.raises(db.DbError, match="unexpected"):
            backup.check(evil)
        junk = home / "junk.tar.gz"
        junk.write_text("nope")
        with pytest.raises(db.DbError, match="not a readable"):
            backup.check(junk)

    def test_a_newer_schema_is_refused(self, conn, home):
        bundle = backup.manual_backup()
        manifest = json.loads(tarfile.open(bundle).extractfile("manifest.json").read())
        manifest["schema_version"] = 99
        newer = rewrite(bundle, {"manifest.json": json.dumps(manifest).encode()})
        with pytest.raises(db.DbError, match="newer"):
            backup.check(newer)


class TestRestoreBundle:
    def test_restores_the_database_and_config_and_saves_a_safety_bundle(self, conn, home):
        add_run(conn, "before")
        bundle = backup.manual_backup()
        original = settings.CONFIG_PATH.read_text()
        add_run(conn, "after")
        settings.CONFIG_PATH.write_text(original + "\n# edited\n")
        conn.close()

        result = backup.restore(bundle)
        assert jobs() == ["before"]
        assert settings.CONFIG_PATH.read_text() == original
        assert result["restored"] == ["config/config.yaml", "jabs.sqlite"]
        safety = result["safety_copy"]
        assert safety.name.startswith("pre-restore-") and ".env" in members(safety)

    def test_db_only_leaves_the_config_alone(self, conn, home):
        add_run(conn, "before")
        bundle = backup.manual_backup()
        settings.CONFIG_PATH.write_text(settings.CONFIG_PATH.read_text() + "\n# edited\n")
        conn.close()
        assert backup.restore(bundle, db_only=True)["restored"] == ["jabs.sqlite"]
        assert settings.CONFIG_PATH.read_text().endswith("# edited\n")

    def test_an_invalid_config_in_the_bundle_changes_nothing(self, conn, home):
        add_run(conn, "before")
        bundle = backup.manual_backup()
        broken = rewrite(bundle, {"config/config.yaml": b"timezone: Mars/Base\n"})
        manifest = json.loads(tarfile.open(broken).extractfile("manifest.json").read())
        manifest["files"]["config/config.yaml"] = hashlib.sha256(b"timezone: Mars/Base\n").hexdigest()
        broken = rewrite(broken, {"manifest.json": json.dumps(manifest).encode()})
        add_run(conn, "after")
        before = settings.CONFIG_PATH.read_text()
        with pytest.raises(config.ConfigError):
            backup.restore(broken)
        assert settings.CONFIG_PATH.read_text() == before
        assert sorted(jobs()) == ["after", "before"]
        assert not list(settings.BACKUP_DIR.glob("pre-restore-*"))

    def test_only_the_newest_three_safety_copies_are_kept(self, conn, home):
        bundle = backup.manual_backup()
        settings.BACKUP_DIR.mkdir(exist_ok=True)
        for age in range(4):
            old = settings.BACKUP_DIR / f"pre-restore-2020010{age}-000000.sqlite"
            old.write_text("x")
            os.utime(old, (1000 + age, 1000 + age))
        backup.restore(bundle)
        kept = sorted(p.name for p in settings.BACKUP_DIR.glob("pre-restore-*"))
        assert len(kept) == backup.SAFETY_KEEP
        assert "pre-restore-20200100-000000.sqlite" not in kept and "pre-restore-20200101-000000.sqlite" not in kept


class TestScheduled:
    def run_task(self, conn, now):
        backup.tick_task(conn, config.load_config(), now)

    def test_the_first_tick_takes_one_then_waits_for_the_schedule(self, conn, home):
        now = datetime(2026, 3, 1, 12, 0).timestamp()
        self.run_task(conn, now)
        self.run_task(conn, now + 300)
        assert len(list(settings.BACKUP_DIR.glob("jabs-auto-*"))) == 1
        self.run_task(conn, (datetime(2026, 3, 2, 3, 5)).timestamp())
        assert len(list(settings.BACKUP_DIR.glob("jabs-auto-*"))) == 2

    def test_old_scheduled_backups_are_pruned_but_manual_ones_stay(self, conn, home, monkeypatch):
        manual = backup.manual_backup()
        settings.CONFIG_PATH.write_text(settings.CONFIG_PATH.read_text() + "\nbackup:\n  keep: 2\n")
        start = datetime(2026, 3, 1, 12, 0)
        for day in range(4):
            self.run_task(conn, (start + timedelta(days=day)).timestamp())
        assert len(list(settings.BACKUP_DIR.glob("jabs-auto-*"))) == 2
        assert manual.exists()

    def test_disabled_does_nothing(self, conn, home):
        settings.CONFIG_PATH.write_text(settings.CONFIG_PATH.read_text() + "\nbackup:\n  enabled: false\n")
        self.run_task(conn, 1.0)
        assert not settings.BACKUP_DIR.exists()

    def test_it_is_a_tick_task_and_keeps_secrets_out_by_default(self, conn, home):
        assert "backup" in [name for name, _ in tick.TASKS]
        self.run_task(conn, datetime(2026, 3, 1).timestamp())
        (bundle,) = settings.BACKUP_DIR.glob("jabs-auto-*")
        assert ".env" not in members(bundle)

    def test_the_off_box_copy_follows_the_local_set_and_needs_a_mount(self, conn, home):
        share = home / "share"
        text = settings.CONFIG_PATH.read_text() + f"\nbackup:\n  keep: 2\n  copy_to: {share}\n"
        settings.CONFIG_PATH.write_text(text)
        start = datetime(2026, 3, 1, 12, 0)
        self.run_task(conn, start.timestamp())
        assert not share.exists()  # a missing mount point is never created
        share.mkdir()
        for day in range(1, 4):
            self.run_task(conn, (start + timedelta(days=day)).timestamp())
        assert sorted(p.name for p in share.iterdir()) == sorted(p.name for p in settings.BACKUP_DIR.glob("jabs-auto-*"))
        assert len(list(share.iterdir())) == 2

    @pytest.mark.parametrize("value", ["relative/dir", "/mnt/a b", "/mnt/x;rm"])
    def test_copy_to_must_be_a_plain_absolute_path(self, home, value):
        settings.CONFIG_PATH.write_text(settings.CONFIG_PATH.read_text() + f'\nbackup:\n  copy_to: "{value}"\n')
        with pytest.raises(config.ConfigError):
            config.load_config()


class TestCli:
    def run(self, capsys, *argv):
        from app import __main__ as cli
        code = cli.main(list(argv))
        out = capsys.readouterr()
        return code, out.out, out.err

    def test_backup_then_restore_a_bundle(self, conn, home, capsys):
        add_run(conn, "before")
        assert self.run(capsys, "backup")[0] == 0
        (bundle,) = settings.BACKUP_DIR.glob("jabs-backup-*.tar.gz")
        add_run(conn, "after")
        conn.close()
        assert self.run(capsys, "restore", str(bundle))[0] == 2 and len(jobs()) == 2
        code, out, _ = self.run(capsys, "restore", str(bundle), "--yes")
        assert code == 0 and "config/config.yaml" in out and jobs() == ["before"]
