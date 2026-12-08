#!/usr/bin/env sh
set -eu
PORT="${1:-8863}"
exec python "$(dirname "$0")/design_crane/serve.py" --port "$PORT"
