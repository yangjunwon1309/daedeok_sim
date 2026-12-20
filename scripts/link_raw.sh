#!/usr/bin/env bash
# Read paths from configs/machine.yaml; raw source files are only symlinked.
set -euo pipefail
cd "$(dirname "$0")/.."
PIXI="$(sed -n 's/^  pixi: "\(.*\)"$/\1/p' configs/machine.yaml)"
if [[ -z "$PIXI" || ! -x "$PIXI" ]]; then
  PIXI="$(command -v pixi || true)"
fi
if [[ -z "$PIXI" ]]; then
  echo "pixi not found; run bash scripts/find_tools.sh" >&2
  exit 1
fi
"$PIXI" run python scripts/link_raw.py
