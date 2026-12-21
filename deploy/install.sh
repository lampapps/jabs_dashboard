#!/usr/bin/env bash
# Installs the systemd units for the dashboard web service and its periodic-task timer, and the command NAME in
# /usr/local/bin that opens the admin console (as root, through sudo) or runs `python -m app ARGS`.
# Run as root after ./setup.sh, from any directory:
#   sudo deploy/install.sh [--user NAME] [--name UNIT] [--no-start] [--bin-dir DIR] [--no-wrapper | --wrapper-only]
# Preview without touching the system:   deploy/install.sh --render-only DIR
#
# Run again at any time: without --user the user of the installed units is kept, so an update never drops it.
# The first install defaults to the account jabs-dashboard (made by deploy/bootstrap.sh). The service never runs as
# root; the code tree stays root's and read-only to it, and the service may write only data/.
# --wrapper-only  install only the command (deploy/bootstrap.sh does this before the config exists).
# JABS_UNIT_DIR overrides /etc/systemd/system (for tests).
set -euo pipefail

APP_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
cd "$APP_DIR"

SERVICE_USER=""
DEFAULT_USER=jabs-dashboard
NAME=jabs-dashboard
START=1
RENDER_ONLY=""
WRAPPER=1
WRAPPER_ONLY=0
BIN_DIR=/usr/local/bin
UNIT_DIR=${JABS_UNIT_DIR:-/etc/systemd/system}

usage() {
    echo "Usage: sudo $0 [--user NAME] [--name UNIT] [--no-start] [--bin-dir DIR] [--no-wrapper | --wrapper-only]   |   $0 --render-only DIR" >&2
    exit 2
}

while (($#)); do
    case "$1" in
        --user) [[ $# -ge 2 ]] || usage; SERVICE_USER=$2; shift 2 ;;
        --name) [[ $# -ge 2 ]] || usage; NAME=$2; shift 2 ;;
        --no-start) START=0; shift ;;
        --bin-dir) [[ $# -ge 2 ]] || usage; BIN_DIR=$2; shift 2 ;;
        --no-wrapper) WRAPPER=0; shift ;;
        --wrapper-only) WRAPPER_ONLY=1; shift ;;
        --render-only) [[ $# -ge 2 ]] || usage; RENDER_ONLY=$2; shift 2 ;;
        *) usage ;;
    esac
done

die() { echo "error: $*" >&2; exit 1; }

[[ $NAME =~ ^[a-z][a-z0-9-]*$ ]] || die "unit name must be lowercase letters, digits and dashes"
[[ $APP_DIR =~ ^[A-Za-z0-9_./-]+$ ]] || die "app directory path has unsupported characters: $APP_DIR"
[[ $BIN_DIR =~ ^/[A-Za-z0-9_./-]*$ ]] || die "unsupported characters in --bin-dir"
((WRAPPER_ONLY && WRAPPER == 0)) && die "--wrapper-only and --no-wrapper contradict each other"

COPY_TO=""   # the mounted directory of backup.copy_to, if any: the tick unit may write there ("-" = ignore if unmounted)

render() {  # render SRC DEST
    sed -e "s|@USER@|$SERVICE_USER|g" -e "s|@APP_DIR@|$APP_DIR|g" -e "s|@NAME@|$NAME|g" -e "s|@COPY_TO@|$COPY_TO|g" \
        "$1" > "$2"
}

# The command is ours to replace only if it points at this directory; never overwrite another program or install.
install_wrapper() {
    local target=$BIN_DIR/$NAME tmp=""
    if [[ -e $target ]] && ! grep -qF -e "# JABS wrapper for $APP_DIR (" -e "$APP_DIR/.venv/bin/python" "$target"; then
        die "$target exists and is not the command of this install; use --name, --bin-dir or --no-wrapper"
    fi
    tmp=$(mktemp)
    render "$APP_DIR/deploy/command.sh" "$tmp"
    install -m 0755 -o root -g root "$tmp" "$target"
    rm -f "$tmp"
    echo "Installed $target"
}

if ((WRAPPER_ONLY)); then
    [[ $EUID -eq 0 ]] || die "run with sudo"
    install_wrapper
    exit 0
fi

# What an earlier install chose, so running this script again (after an update) keeps it.
INSTALLED_UNIT=$UNIT_DIR/$NAME.service
if [[ -z $SERVICE_USER && -r $INSTALLED_UNIT ]]; then
    SERVICE_USER=$(sed -n 's/^User=//p' "$INSTALLED_UNIT" | head -n 1)
    [[ -z $SERVICE_USER ]] || echo "Keeping user $SERVICE_USER from the installed unit."
fi
SERVICE_USER=${SERVICE_USER:-$DEFAULT_USER}
[[ $SERVICE_USER =~ ^[a-z_][a-z0-9_-]*$ ]] || die "unusual user name: $SERVICE_USER"
[[ $SERVICE_USER != root ]] || die "do not run the service as root; use an unprivileged account (default $DEFAULT_USER)"

UNITS=("$NAME.service:dashboard.service" "$NAME-tick.service:dashboard-tick.service" "$NAME-tick.timer:dashboard-tick.timer")

if [[ -n $RENDER_ONLY ]]; then
    mkdir -p "$RENDER_ONLY"
    for pair in "${UNITS[@]}"; do
        render "$APP_DIR/deploy/${pair#*:}" "$RENDER_ONLY/${pair%%:*}"
    done
    render "$APP_DIR/deploy/command.sh" "$RENDER_ONLY/$NAME.command"
    echo "Rendered units into $RENDER_ONLY"
    exit 0
fi

# Never take over the units of another install (for example a development clone next to production).
if [[ -r $INSTALLED_UNIT ]]; then
    OTHER=$(sed -n 's/^WorkingDirectory=//p' "$INSTALLED_UNIT" | head -n 1)
    [[ -z $OTHER || $OTHER == "$APP_DIR" ]] \
        || die "$INSTALLED_UNIT belongs to the install in $OTHER, not $APP_DIR; use --name to give this install its own units"
fi

[[ $EUID -eq 0 ]] || die "run with sudo"
id "$SERVICE_USER" >/dev/null 2>&1 || die "user $SERVICE_USER does not exist"
[[ -x $APP_DIR/.venv/bin/python ]] || die "no .venv found; run ./setup.sh first"
[[ -f $APP_DIR/config/config.yaml ]] || die "config/config.yaml missing; run ./setup.sh first"

# Root made this install: the config stays root's (readable by the service), data/ is the service's.
mkdir -p "$APP_DIR/data"
.venv/bin/python -c 'import sys; from app import perms; perms.fix_permissions(sys.argv[1])' "$SERVICE_USER"
runuser -u "$SERVICE_USER" -- "$APP_DIR/.venv/bin/python" -m app config \
    || die "config check failed as $SERVICE_USER (fix the config, or check that the account exists and can read config/)"

COPY_TO=$(.venv/bin/python -c 'from app import config; print(config.load_config().backup.copy_to)' 2>/dev/null) || COPY_TO=""
[[ -z $COPY_TO ]] || COPY_TO="-$COPY_TO"

tmp=$(mktemp)
trap 'rm -f "${tmp:-}"' EXIT
for pair in "${UNITS[@]}"; do
    render "$APP_DIR/deploy/${pair#*:}" "$tmp"
    install -m 0644 -o root -g root "$tmp" "$UNIT_DIR/${pair%%:*}"
    echo "Installed $UNIT_DIR/${pair%%:*}"
done
systemctl daemon-reload

if ((START)); then
    systemctl enable --now "$NAME.service" "$NAME-tick.timer"
else
    systemctl enable "$NAME.service" "$NAME-tick.timer"
fi

((WRAPPER)) && install_wrapper

PORT=$(cd "$APP_DIR" && runuser -u "$SERVICE_USER" -- .venv/bin/python -c \
    'from app.config import load_config; print(load_config().server.port)')

cat <<EOF

Done.
  Status:  systemctl status $NAME $NAME-tick.timer
  Logs:    journalctl -u $NAME -f        (periodic tasks: journalctl -u $NAME-tick)
  Timer:   systemctl list-timers $NAME-tick.timer
  Web UI:  http://$(hostname):$PORT/
  Console: $NAME            (any command: $NAME agent list, $NAME update --check)
  Restart after editing config.yaml or .env:  sudo systemctl restart $NAME
EOF
