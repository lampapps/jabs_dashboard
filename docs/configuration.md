# Configuration

| File | What it holds |
| --- | --- |
| `config/config.yaml` | Timezone, server (`host` is `127.0.0.1`; see [reaching the dashboard](install.md#reaching-the-dashboard)), `runs.stale_minutes` (default 360: a run still `running` with no update for that long is marked failed), status badges, storage drives and S3 buckets, email, retention, [backups](backup.md), [update notices](update-notices.md). Every key is documented in `config.example.yaml`. Read at start-up, so restart the service after editing |
| `config/agents.yaml` | The agent registry. Keys are stored only as SHA-256 hashes. Managed with the `agent` commands or the console; edits take effect without a restart |
| `.env` | Secrets: `JABS_SMTP_USERNAME`, `JABS_SMTP_PASSWORD`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`. `ENV_MODE=development` raises logging to DEBUG and prefixes email subjects with `[DEV]` |

The config files are `root:jabs-dashboard` mode 0640 (the service reads them but cannot change them); the console and the CLI restore that after every write. The files are untracked and have an `*.example.*` template beside them (`.env.example`), so [updates](updating.md) never touch them. Check them with `jabs-dashboard config` or the console's Config tab.

## Agents

Every agent in `agents.yaml` has an `id` (a UUID that `agent add` writes); the API key, the history and every link use it, so the name is only a label you can change by hand or with `agent rename`. Never edit or copy an `id`. After upgrading from a file without ids, run `agent adopt`. If `agents.yaml` becomes invalid the dashboard logs why and keeps the last good copy while running; with none it rejects every key.

Register an agent with `agent add NAME [--host HOST]` (or the console's Agents tab), then put the two lines it prints in that agent's `.env`:

```text
JABS_DASHBOARD_URL=http://<this host>:5002
JABS_AGENT_KEY=<the key>
```

## Update notices

The `updates:` section of `config.yaml` turns the daily release look-up on or off, adds repositories and decides whether the digest lists what is out of date; see [Update notices](update-notices.md).
