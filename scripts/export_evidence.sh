#!/bin/sh
# Copy the runtime evidence volume (/evidence in the app container) into the repo's evidence/runtime/ folder.
set -eu
DEST="${1:-evidence/runtime}"
mkdir -p "$DEST"
docker compose cp app:/evidence/. "$DEST/"
docker compose exec -T app sh -c 'ls /state/models' > "$DEST/models_listing.txt" || true
docker compose exec -T app cat /state/models/registry.json > "$DEST/registry.json" || true
grep -rIl -E 'Bearer [A-Za-z0-9]|hooks\.slack\.com/services/' "$DEST" && { echo "SECRET FOUND in export"; exit 1; } || true
echo "exported to $DEST"
