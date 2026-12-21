# Usage

## Web pages

| Page | What it shows |
| --- | --- |
| Overview (`/`) | Metrics, Job Activity chart, jobs table (host, job with its restic or rsync type, last, next and previous run; grouped by host by default, collapsible, filter by text or type, sort by any column; press `/` to filter), storage over time (the drives and S3 buckets set in `config.yaml`), status badges, top-bar badges when something is [out of date](update-notices.md) |
| Agents (`/agents`) | One card per agent, grouped by host with a jump list: up/down history, uptime, each job with its type, last result and next run, read-only configuration; filter by text or problems (`/agents?host=NAME` opens it filtered to one host, which the Host links use) |
| Agent (`/agents/<agent id>`) | That agent's jobs, activity and history |
| Job (`/agents/<agent id>/jobs/<job id>`) | Run history with filters and paging, duration and size trend, a run's events |

Light and dark themes follow the toggle in the top bar. `/healthz` returns `{"status": "ok", ...}` for monitors.

## Commands

Run as `jabs-dashboard <command>` (it runs as root through `sudo`; commands that write leave the config files `root:jabs-dashboard` 0640 and `data/` owned by the service account) (or `.venv/bin/python -m app <command>` in the install directory). The [admin console](admin-console.md) can do everything below; destructive commands here need `--yes`.

| Command | Purpose |
| --- | --- |
| `initdb` | Create or upgrade the database schema (safe to repeat) |
| `config` | Validate `config.yaml` and `agents.yaml` |
| `admin [--unit NAME]` | Open the interactive [administration console](admin-console.md) |
| `web [--dev]` | Serve the UI and API (gunicorn, or Flask's server with `--dev`) |
| `tick [-v]` | Run the periodic tasks once (the timer does this); `-v` prints each task's time and result |
| `update [--check] [--to TAG] [--yes] [--force] [--no-units]` | Install the newest release; see [Updating](updating.md) |
| `releases [--refresh]` | Show the newest release of each component and what is out of date; `--refresh` looks them up now |
| `testmail` | Send a test message with the email settings |
| `agent add NAME [--host HOST] [--grace-minutes N] [--notes TEXT]` | Register an agent and print its key once |
| `agent list`, `agent enable NAME`, `agent disable NAME` | Manage the registry; a disabled agent's key is rejected |
| `agent set NAME [--host H] [--grace-minutes N] [--notes T] [--alerts/--no-alerts]` | Change an agent's settings |
| `agent rename NAME NEW_NAME` | Change an agent's name; only the label changes, its id, key, settings and history stay and the agent needs no change. Refused when `NEW_NAME` is registered |
| `agent adopt` | Give an id to every agent in `agents.yaml` that lacks one (for an `agents.yaml` written by hand without ids) |
| `agent rekey NAME` | Issue a new API key for an agent (printed once); the old key stops working at once, the id, name and history stay |
| `agent check-key` | Find which agent an API key belongs to, and whether it would be accepted; the key is read from a hidden prompt, or from stdin when piped (`echo "$KEY" \| ... agent check-key`) |
| `agent remove NAME --yes [--purge-history]` | Delete an agent from the registry; `--purge-history` also deletes its runs, status and storage samples |
| `orphans` | List stored history that nothing configures any more: agents removed from `agents.yaml`, and jobs an agent no longer reports |
| `backup [--dest FILE] [--db-only] [--secrets]` | Bundle of the database and the config files (add `.env` with `--secrets`), safe while running; see [Backup and restore](backup.md) |
| `restore FILE --yes [--db-only]` | Restore a bundle or a `.sqlite` backup; the current state is first saved as `pre-restore-<time>` (the newest 3 are kept) |
| `vacuum` | Reclaim free space in the database file |
| `check-db` | Integrity check, size and row counts (exit status 1 when problems are found) |
| `meta` | Show internal state such as the last tick and digest times |
| `runs list --agent NAME [--job JOB] [--limit N]` | List an agent's stored runs with their ids, newest first; `JOB` is a job id or a unique job name |
| `runs delete --id ID [--id ID ...] --yes` | Delete specific runs (and their events) by id |
| `runs delete --agent NAME [--job JOB] --yes` | Delete all of an agent's stored runs, or one job's |
| `storage purge [--source S] [--name N] --yes` | Delete stored storage samples, all or for one source or name |
| `reset --yes` | Delete the database and all history |

## Periodic tasks

The timer runs `python -m app tick` every 5 minutes: failing runs that have gone quiet (a run still `running` with no update for `runs.stale_minutes`, default 360, becomes `failed` with "No updates from the agent (interrupted?)"), daily rollup, agent status changes, the scheduled [backup](backup.md), alerts, digest, drive and S3 sampling, the daily release look-up, and deleting runs and events older than `retention.runs_days` (their per-day counts stay for `rollup_days`) and old status and storage data. A failing task is logged and does not stop the others.
