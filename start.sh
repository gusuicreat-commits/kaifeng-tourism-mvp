#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
exec zsh scripts/start_v2.sh "$@"
