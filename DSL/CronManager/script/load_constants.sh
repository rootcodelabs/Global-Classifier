#!/bin/bash
# Exports KEY=value pairs from constants.ini so cron scripts use the same endpoints as Ruuter.
# Service keys (*_SERVICE_KEY) are set as plain shell variables, not exported, so child processes don't get them.
# Usage (at the top of a script): source /app/scripts/load_constants.sh

CONSTANTS_FILE="${CONSTANTS_FILE:-/app/constants.ini}"

if [ ! -f "$CONSTANTS_FILE" ]; then
  echo "[ERROR] Constants file not found: $CONSTANTS_FILE"
  exit 1
fi

while IFS='=' read -r key value || [ -n "$key" ]; do
  key="${key//[[:space:]]/}"
  [[ "$key" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || continue   # skip [DSL] header and blank lines
  if [[ "$key" == *_SERVICE_KEY ]]; then
    printf -v "$key" '%s' "${value%$'\r'}"
  else
    export "$key=${value%$'\r'}"
  fi
done < "$CONSTANTS_FILE"
