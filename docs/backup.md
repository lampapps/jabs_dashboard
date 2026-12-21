# Backup and restore

A backup is one `.tar.gz` bundle holding:

| File in the bundle | What it is |
| --- | --- |
| `jabs.sqlite` | A consistent copy of the database (taken with SQLite's online backup, safe while the dashboard runs) |
| `config/config.yaml`, `config/agents.yaml` | The settings and the agent registry (agent ids and API key hashes) |
| `.env` | SMTP and AWS credentials. **Only when asked for** (`--secrets`, or `backup.include_secrets: true`) |
| `manifest.json` | App and schema version, creation time and a SHA-256 of every file; checked before every restore |

Without `agents.yaml` the history of every agent would be orphaned after a rebuild, so the bundle keeps it. A bundle with `.env` is as sensitive as `.env` itself: bundles are created mode 0600 and stay readable only by the service account and root, but keep them off shared storage.

## Scheduled backups

The tick (every 5 minutes, as the service account) takes a bundle named `jabs-auto-<time>.tar.gz` in `data/backups/` when the `backup.schedule` cron expression has fired since the last one (the first tick after install takes one), then keeps the newest `backup.keep` of them. Backups you take by hand (`jabs-backup-*`, `jabs-*.sqlite`) are never pruned.

```yaml
backup:
  enabled: true
  schedule: "0 3 * * *"
  keep: 14
  include_secrets: false
  copy_to: "/mnt/nas/jabs-backups"   # optional off-box copy
```

### Off-box copy

`copy_to` is an absolute path of a directory that is **already mounted** (NFS, SMB, ...); mounting it is up to you (for example in `/etc/fstab`). After each scheduled backup the tick copies every `jabs-auto-*` bundle the directory lacks and keeps the newest `keep` there. A directory that does not exist is never created, so an unmounted share is not replaced by a local folder; the failure is logged and the next backup copies what was missed. The directory must be writable by the service account. The tick unit is hardened (`ProtectSystem=strict`), so it may only write to `data/` and to `copy_to`: after changing `copy_to`, reinstall the units once (Service tab, `i`, or `sudo deploy/install.sh` in the install directory) so the unit is rendered with the path.

## By hand

```bash
sudo jabs-dashboard backup                    # data/backups/jabs-backup-<time>.tar.gz, without .env
sudo jabs-dashboard backup --secrets          # also .env
sudo jabs-dashboard backup --db-only          # database copy only, data/backups/jabs-<time>.sqlite
sudo jabs-dashboard restore FILE --yes        # everything in the bundle
sudo jabs-dashboard restore FILE --db-only --yes
```

The admin console's Database tab does the same (`b` and `o`): Restore lists the files in `data/backups/`, shows what a bundle holds and asks whether to restore everything or only the database.

## Restoring

`restore` accepts a bundle or a plain `.sqlite` file. It first checks everything: the manifest and checksums, that the database is intact and not from a newer schema than this code, and that the bundled `config.yaml` and `agents.yaml` validate. Nothing is changed when a check fails. Then it:

1. saves the current state as `pre-restore-<time>.tar.gz` (with `.env`; a plain `.sqlite` restore saves `pre-restore-<time>.sqlite`) and keeps only the newest 3 of these;
2. replaces the config files (each by atomic rename; they are read without a restart) and then the database, which a running dashboard sees at once;
3. puts the config files back if the database restore fails, and restores ownership (`root:jabs-dashboard` 0640 for config, the service account for `data/`).

`.env` is read at start-up, so restart the service after restoring one. Restore runs as root, because the service account cannot write the config files.
