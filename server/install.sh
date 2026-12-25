#!/usr/bin/env bash
# Installs or updates Dobby from this checkout. Run with sudo. Running it again keeps the saved login.
# --gh uses your GitHub CLI login (gh auth login) instead of asking for a token.
set -euo pipefail
cd "$(dirname "$0")"
CONF=${CONF:-/etc/issue-agent.env}
stop() { echo "$1"; exit 1; }
[ "$(id -u)" = 0 ] || stop "Run it like this: sudo bash install.sh"
[ -x /usr/bin/python3 ] || stop "Python is missing. Install it first: sudo pacman -S python"
command -v git >/dev/null || stop "git is missing"
docker info >/dev/null 2>&1 || stop "Docker is not running: sudo systemctl enable --now docker.service"

if [ ! -s "$CONF" ]; then
  home=$(getent passwd "${SUDO_USER:-root}" | cut -d: -f6)
  model_env=${MODEL_ENV:-$home/Work/muse-glimmer-3090/.env}
  [ -r "$model_env" ] || stop "Can't find the model server's settings at $model_env"
  key=$(sed -n 's/^API_KEY=//p' "$model_env" | tail -1)
  [ -n "$key" ] || stop "There is no API_KEY in $model_env"
  if [ "${1:-}" = --gh ]; then
    user=${SUDO_USER:-root} run=/run/user/$(id -u "${SUDO_USER:-root}")
    # The login can be in the desktop keyring, so ask as that user, on their session bus
    token=$(runuser -u "$user" -- env HOME="$home" XDG_RUNTIME_DIR="$run" DBUS_SESSION_BUS_ADDRESS="unix:path=$run/bus" \
      bash -lc 'gh auth token --hostname github.com' 2>/dev/null) || stop "The GitHub CLI is not signed in. Run: gh auth login"
  else
    read -rsp "Paste the GitHub token (it stays hidden), then press Enter: " token; echo
  fi
  login=$(TOKEN=$token python3 -c '
import json, os, urllib.request
req = urllib.request.Request(os.environ.get("GITHUB_API", "https://api.github.com") + "/user",
    headers={"Authorization": "Bearer " + os.environ["TOKEN"], "User-Agent": "issue-agent"})
print(json.load(urllib.request.urlopen(req, timeout=30))["login"])' 2>/dev/null) ||
    stop "GitHub did not accept that token. Nothing was installed."
  echo "The token belongs to $login, so only issues and comments by $login are read."
  (umask 077; cat > "$CONF" <<EOF
GITHUB_TOKEN=$token
ALLOWED_USERS=$login
MODEL_API_KEY=$key
EOF
  )
fi

# Only the login and key stay in $CONF; every other setting comes from config.env
(umask 077; grep -E '^(GITHUB_TOKEN|ALLOWED_USERS|MODEL_API_KEY)=' "$CONF" > "$CONF.new")
mv "$CONF.new" "$CONF"

docker build -t issue-agent-worker worker
id issue-agent >/dev/null 2>&1 || useradd --system --user-group --groups docker --shell /usr/bin/nologin issue-agent
install -d -m 755 /opt/issue-agent
rm -f /opt/issue-agent/*.py  # a file renamed in the repo must not linger
install -m 644 dobby/*.py /opt/issue-agent/
install -m 644 config.env /opt/issue-agent/config.env
install -m 644 issue-agent.service /etc/systemd/system/issue-agent.service
# Remember this version and the one before it, for update.sh --back
version=$(git rev-parse HEAD 2>/dev/null || echo unknown)
if [ "$(cat /opt/issue-agent/VERSION 2>/dev/null)" != "$version" ]; then
  [ ! -e /opt/issue-agent/VERSION ] || mv /opt/issue-agent/VERSION /opt/issue-agent/PREVIOUS
  echo "$version" > /opt/issue-agent/VERSION
fi

systemctl daemon-reload
systemctl enable issue-agent
systemctl restart issue-agent
sleep 5
journalctl -u issue-agent -n 10 --no-pager -o cat
echo
systemctl is-active --quiet issue-agent || stop "Dobby did not start. Go back to the last version: bash server/update.sh --back"
echo "Installed. It runs in the background and starts again with the computer."
