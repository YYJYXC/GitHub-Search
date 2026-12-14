#!/usr/bin/env bash
# Daily entrypoint used by cron. Logs append to logs/scan.log.
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p logs

if [[ -z "${SSH_AUTH_SOCK:-}" && -S "/run/user/$(id -u)/gcr/ssh" ]]; then
  export SSH_AUTH_SOCK="/run/user/$(id -u)/gcr/ssh"
fi

{
  /usr/bin/python3 scan.py
  git add -- reports
  if ! git diff --cached --quiet; then
    report_day="$(date +%F)"
    git commit -m "Add GitHub hot-repo report for ${report_day}."
    git push origin HEAD
  fi
} >> logs/scan.log 2>&1
