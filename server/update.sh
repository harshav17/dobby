#!/usr/bin/env bash
# Puts the latest merged version of Dobby live. With --back, returns to the version that ran before.
# Run as your normal user; it asks for your password when it installs.
set -euo pipefail
cd "$(dirname "$0")/.."
[ "$(id -u)" != 0 ] || { echo "Run this without sudo."; exit 1; }
[ -z "$(git status --porcelain)" ] || { echo "This folder has unsaved changes, so I stopped: $PWD"; exit 1; }

git fetch -q origin main
if [ "${1:-}" = --back ]; then
  target=$(cat "${LIVE:-/opt/issue-agent}/PREVIOUS" 2>/dev/null) || { echo "There is no earlier version to go back to."; exit 1; }
else
  target=origin/main
fi
git checkout -q --detach "$target"
echo "Installing: $(git log -1 --format='%h %s')"
sudo bash server/install.sh
