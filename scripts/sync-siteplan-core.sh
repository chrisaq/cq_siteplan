#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SRC="$ROOT/web/src/siteplan"
for target in \
  "$ROOT/../cq_homenet/web/src/siteplan" \
  "$ROOT/../chains-automation/web/src/siteplan" \
  "$ROOT/../cq_storage/web/src/siteplan"
do
  if [[ -d "$(dirname "$target")" ]]; then
    mkdir -p "$target"
    cp "$SRC/schema.ts" "$SRC/geometry.ts" "$SRC/overlays.ts" "$SRC/svg.ts" "$SRC/siteplan.test.ts" "$target/"
    echo "Synced siteplan core -> $target"
  fi
done
