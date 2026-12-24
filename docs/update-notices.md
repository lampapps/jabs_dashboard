# Update notices

The dashboard tells you when the dashboard itself or an agent is behind the newest release on GitHub. It only shows the result: nothing is installed, and no command is sent to an agent. Update each component on its own host (`jabs-dashboard update`, `jabs-agent update`, and so on).

## How it works

About once a day the tick runs `git ls-remote --tags` for the dashboard and for each agent type's repository (so the host needs `git` and internet access) and keeps the newest `vMAJOR.MINOR.PATCH` tag in the `releases` table. It then compares that with the `version` each agent reports in its heartbeat and with the dashboard's own `VERSION`.

| Component | Repository | Matched by |
| --- | --- | --- |
| Dashboard | `lampapps/jabs_dashboard` | its own `VERSION` |
| JABS agent | `lampapps/jabs-agent` | heartbeat `agent_type` `Backup` |
| DNS backup agent | `lampapps/jabs-dns-backup-agent` | heartbeat `agent_type` `DNS Backup` |

A component is flagged only when its repository has release tags and the reported version is an exact `MAJOR.MINOR.PATCH` lower than the newest tag. A repository without tags, an install made from a branch, or an agent that reports no or an unrecognised version is never flagged.

## Where it shows

- The top bar of every page shows one small download icon when the dashboard or any agent has an update pending. It links to the Agents page, where each card names its own pending update, and its tooltip gives the details.
- Each agent card and agent page shows "update vX.Y.Z available".
- `GET /api/heartbeat` and `/healthz` carry `latest_version` and `update_available` for the dashboard, so a monitor such as Uptime Kuma can alert on it.
- The digest email lists what is behind (`updates.in_digest`).
- The console's Agents tab has an Update column, and Diagnostics has a Releases action (`u`) that looks the tags up now. On the command line: `jabs-dashboard releases [--refresh]`.

## Configuration

```yaml
updates:
  check: true            # false turns the look-up off
  in_digest: true        # list what is out of date in the digest email
  repos:
    - name: "agent"      # a built-in name (dashboard, agent, dns) replaces its URL (for example a fork)
      url: "https://github.com/example/jabs-agent.git"
    - name: "myagent"    # any other name adds your own agent
      url: "https://github.com/example/my-agent.git"
      agent_type: "My Agent"   # the agent_type it reports in its heartbeat
```

Only `https://` repository URLs are used. A failed look-up (no network, a missing repository) is logged and keeps the last known tag.
