#!/usr/bin/env bash
# One reviewed, deterministic payload for all registries, independent of cwd.
set -eu
exec python3 "$(dirname "$0")/package_skill.py" "$@"
