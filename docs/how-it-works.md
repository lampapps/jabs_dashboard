# How it works

The dashboard is a Flask app served by gunicorn, with a SQLite database in WAL mode, plus a timer that runs the periodic tasks. It has no login and the UI cannot change anything: the only writes are agent posts and the configuration files you edit.

## Agent API

An agent sends its key in the `X-API-Key` header. The endpoints are documented in the [Agent API guide](AGENTS_API_GUIDE.md):

```text
POST /api/v2/heartbeat {"hostname"?, "version"?, "agent_type"?}
POST /api/v2/events    {"job_id", "target_id", "job_name"?, "target_label"?, "run_id", "event_type"?, ...}
POST /api/v2/purge     {"job_id", "target_id", "external_ids": [...], "message"?}
POST /api/v2/jobs      {"hostname"?: "...", "jobs": [{"job_id", "job_name"?, "schedules"?: [{"cron", "enabled"}],
                         "targets"?: [{"target_id", "target_label"?, "source"?, "destination"?}]}]}
POST /api/v2/storage   {"hostname"?: "...", "samples": [{"name", "kind": "local|cloud|repo",
                         "used_bytes", "total_bytes"?, "series"?, "timestamp"?}]}
GET  /api/heartbeat    health check for monitors such as Uptime Kuma; no key needed
```

**Identity.** The agent's id lives in `agents.yaml`; a job is its `job_id` and a target its `target_id` (a source and destination pair of the job). Names (`job_name`, `target_label`, the agent name) are display text the agent or administrator may change at any time: the stored row is renamed and its history stays. A `jobs` report replaces what the agent reported before; a job or target it no longer lists is kept as inactive with its history (see `orphans`). Stored storage samples count as contact, but the Overview charts only the drives and S3 buckets listed under `storage:` in `config.yaml`. Agent-supplied text is untrusted and always rendered as text, never as HTML.

**Hosts.** A job name alone is not unique when agents run on several machines, so every job is shown with its host. An agent reports its machine name in `hostname` (always used when present); otherwise `host` in `agents.yaml` is used (`agent add NAME --host HOST`), otherwise the agent name. A reported name that is not a plausible host name is ignored, not rejected.

**Up or down.** Any authenticated post counts as contact, including a bare heartbeat. With no contact for its `grace_minutes` an agent is logged `down`; the next contact logs it `up`. If the dashboard itself was not running, the gap is shown as "no data" and agents get a fresh grace period.

## Layout

| Path | What it holds |
| --- | --- |
| `app/` | The Flask app (`web/`), the CLI (`__main__.py`), the admin console (`admin/`), the database (`db.py`, one schema), the tick tasks, mail and the release check |
| `config/` | `config.yaml`, `agents.yaml` and their `*.example.*` templates |
| `data/` | The database and its [backups](backup.md), owned by the service account; never tracked |
| `deploy/` | `bootstrap.sh`, `install.sh`, `command.sh` and the systemd unit templates |
| `docs/` | These pages and the Agent API guide |
| `tests/` | `unit`, `contract` and `js` |

A release is a git tag `vMAJOR.MINOR.PATCH` equal to the `VERSION` file. The MAJOR number is the API version: MINOR only adds, so agents keep working across a MINOR or PATCH update.
