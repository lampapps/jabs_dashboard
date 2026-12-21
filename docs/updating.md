# Updating

An install follows release tags. Updates are never installed on their own, and the web UI cannot install anything: once a day the tick looks for newer tags (see [Update notices](update-notices.md)) and the Service tab and the Overview mention it. You decide when to install it:

```bash
jabs-dashboard update --check      # what is installed, what is the latest release
jabs-dashboard update              # asks, then installs the newest release
```

or press `v` (Update) in the console's Service tab, which runs the same command in the terminal. An update runs as root (`sudo jabs-dashboard update`; the console and the command already are) because the code tree is root-owned. It:

1. refuses if a tracked file has local changes, or if the clone is on a branch (a development copy; `--force` overrides the second);
2. fetches the tags (never with `--force`, so git refuses to move a tag it already has; the commit of every tag seen is also remembered in `data/seen_tags.json` and a tag that now points elsewhere is refused), stops the web service and the timer, and checks out the newest tag, printing the commit messages in between (each starts with its version);
3. runs `setup.sh` again (dependencies, missing config files, the database schema) and validates your configuration with the new code, then fixes file ownership (config `root:jabs-dashboard` 0640, `data/` owned by the service account);
4. goes back to the previous version if step 3 fails, so a bad release leaves the code as it was. The update does not take a backup; the tick makes [scheduled ones](backup.md), or run `jabs-dashboard backup` first if you want a fresh copy;
5. reinstalls the systemd units and the command through `deploy/install.sh` when files under `deploy/` changed, keeping the user already in use (`--no-units` skips this), and starts the services again, also when the update failed.

A console that is open keeps running the old version until you reopen it. `update --to vX.Y.Z` installs a specific release, including an older one to go back (a database written by a newer release is refused by an older one; restore a backup if you need that). Your `config/`, `.env` and `data/` are untracked and never touched.

| Option | Meaning |
| --- | --- |
| `--check` | Only report whether a newer release exists |
| `--to TAG` | Install this release instead of the newest |
| `--yes` | Do not ask for confirmation |
| `--force` | Also update a clone that is on a branch |
| `--no-units` | Do not stop, reinstall or start the systemd units |

`update` works even when `config.yaml` is broken, and does not need the dashboard to be running.
