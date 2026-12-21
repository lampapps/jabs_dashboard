# JABS Dashboard v2

Read-only web dashboard and ingest API for the JABS agents on a home lab LAN. Agents post job events, heartbeats and storage samples; the dashboard shows them, emails a digest, alerts when an agent goes quiet, and tells you when the dashboard or an agent has a newer release.

Version 1.0.0 is the first stable agent API: everything is under `/api/v2/` and every agent, job and target is identified by an id that never changes, so renaming one never splits its history.

- The UI has no login and cannot change anything. The only writes are agent posts, authenticated with an API key.
- All configuration is YAML plus `.env` for secrets. There are no settings pages.
- Installed from a release tag with one script, and updated with `jabs-dashboard update`.
- The web service runs as an unprivileged account (`jabs-dashboard`) on `127.0.0.1` by default; the code and config are root-owned and the admin console runs as root.

## Requirements

- Linux with systemd (the install script uses `apt`, so Debian or Ubuntu)
- Python 3.11 or newer with `python3-venv`
- `git`, to install and update, and to look up new releases

## Install

On a Debian or Ubuntu host, download the script, read it, and run it as root. It asks before it installs anything:

```bash
curl -fsSLO https://raw.githubusercontent.com/lampapps/jabs_dashboard/main/deploy/bootstrap.sh
less bootstrap.sh
sudo bash bootstrap.sh
```

It installs the prerequisites, creates the system account `jabs-dashboard` (no login, no password, not in `sudo`), clones the newest release into the root-owned `/opt/jabs-dashboard`, sets up the virtual environment and installs the `jabs-dashboard` command. Then, from any administrator account:

```bash
jabs-dashboard
```

opens the admin console as root (through `sudo`): edit `config.yaml` and `.env` (Config tab), register your agents (Agents tab) and install the services (Service tab, `i`). [Installing](docs/install.md) has the steps, the script's options and a manual install.

To move to a newer release later: `jabs-dashboard update` (see [Updating](docs/updating.md)).

## Documentation

| Topic | What it covers |
| --- | --- |
| [Installing](docs/install.md) | The bootstrap script, configure and start, reverse proxy, manual install, `deploy/install.sh` |
| [Updating](docs/updating.md) | Release tags, the `update` command, what an update checks |
| [Update notices](docs/update-notices.md) | How the dashboard learns about new releases of itself and the agents, and where it shows them |
| [Configuration](docs/configuration.md) | Config files, secrets, agents |
| [Backup and restore](docs/backup.md) | Bundles, the scheduled backup, the off-box copy, restoring |
| [Usage](docs/usage.md) | Web pages, every command, periodic tasks |
| [Admin console](docs/admin-console.md) | The seven tabs; it runs as root |
| [Email alerts](docs/email-alerts.md) | Offline alerts and the digest |
| [How it works](docs/how-it-works.md) | Agent API summary, identity, hosts, up and down, file layout |
| [Agent API guide](docs/AGENTS_API_GUIDE.md) | The reference for writing or changing an agent client |

## Security

- The UI has no login: keep the dashboard on a trusted network. It listens on `127.0.0.1` unless `server.host` says otherwise; put a reverse proxy (for example Caddy) in front for TLS and other machines, see [Installing](docs/install.md#reaching-the-dashboard).
- Agents authenticate with an API key stored only as a SHA-256 hash; repeated rejected keys are logged (never the key).
- The services run unprivileged under a hardened systemd unit and can write only `data/`. Responses carry a Content-Security-Policy and the usual security headers.
- Agent input is capped (jobs, targets, events per run, purge ids) and rendered as text.

## Development

```bash
./setup.sh --dev      # also installs the test dependencies
.venv/bin/python -m pytest -q
```

- `tests/unit`: isolated tests, including the console (about a minute and a half).
- `tests/contract`: a black-box agent-API suite that starts the real app on a throwaway home and talks to it over HTTP like an agent.
- `tests/js`: `node --test` for the pure helpers in `static/js/ui.js`; pytest runs them when `node` is installed.

See [AGENTS.md](AGENTS.md) for the layout and conventions.

## License

MIT, see [LICENSE.md](LICENSE.md).
