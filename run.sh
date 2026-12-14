#!/usr/bin/env bash
# Daily entrypoint used by cron. Logs append to logs/scan.log.
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p logs
exec /usr/bin/python3 scan.py >> logs/scan.log 2>&1
