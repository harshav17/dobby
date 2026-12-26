#!/usr/bin/env bash
# Runs inside the container. /job/in is read-only (repo.bundle, prompt.md); results go to /job/out.
# No GitHub credentials exist in here.
set -euo pipefail
export HOME=/tmp/home PI_CODING_AGENT_DIR=/tmp/home/pi PI_OFFLINE=1
mkdir -p "$PI_CODING_AGENT_DIR"
cp /opt/pi/models.json "$PI_CODING_AGENT_DIR/"
git config --global user.name agent
git config --global user.email agent@localhost
git config --global advice.detachedHead false

# A later attempt finds the earlier one's work here and carries on
if [ ! -d /work/repo ]; then
  git clone -q /job/in/repo.bundle /work/repo
  cd /work/repo
  git checkout -q -B work "$BASE_SHA"
  git remote remove origin
fi
cd /work/repo

status=0
pi --print --no-session --no-approve --provider home --model "$MODEL" --thinking "$THINKING" \
  "$(cat /job/in/prompt.md)" </dev/null >/job/out/summary.md 2>/job/out/stderr.log || status=$?

git add -A
git diff --cached --binary "$BASE_SHA" >/job/out/change.patch
[ "$status" = 0 ] || exit "$status"

# Run the checks the model named, so their result is measured and not just reported
if [ -s /job/out/change.patch ] && [ -s /job/out/checks.sh ]; then
  status=0
  timeout -k 10 900 bash -e -o pipefail /job/out/checks.sh </dev/null >/job/out/checks.log 2>&1 || status=$?
  [ "$status" != 124 ] || echo "Stopped after 15 minutes." >>/job/out/checks.log
  echo "$status" >/job/out/checks.status
fi
