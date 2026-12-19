#!/bin/bash
cd "$(dirname "$0")"

# Load environment variables from .env as fallback only so PM2-injected
# variables (including empty-string overrides) are never clobbered.
if [ -f .env ]; then
  while IFS= read -r _line || [ -n "$_line" ]; do
    case "$_line" in ''|\#*) continue;; esac
    _key=${_line%%=*}
    if [ -z "${!_key+x}" ]; then export "$_line"; fi
  done < .env
fi

export PYTHONPATH="${PYTHONPATH}:$(pwd)/src"
./venv/bin/uvicorn src.main:app --host 0.0.0.0 --port 3020
