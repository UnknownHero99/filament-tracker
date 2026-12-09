#!/usr/bin/env bash
# Sets up Filament Tracker on TrueNAS: data folders, config and the Arcane project. Run it as the user
# that owns /mnt/Apps/arcane/projects (jakob), after creating the dataset Apps/filament-tracker.
# The app itself is the image ghcr.io/unknownhero99/filament-tracker (built by GitHub Actions).
# Safe to run again: it never overwrites config.yaml or existing data.
set -euo pipefail
KIT="$(cd "$(dirname "$0")" && pwd)"
DEST=/mnt/Apps/filament-tracker
PROJ=/mnt/Apps/arcane/projects/filament-tracker

if [ ! -d "$DEST" ] || [ ! -w "$DEST" ]; then
  echo "First create the dataset Apps/filament-tracker in TrueNAS (Datasets > Apps > Add Dataset)"
  echo "and give $(id -un) write access to it, then run this again." >&2
  exit 1
fi
mkdir -p "$DEST/dumps" "$DEST/data" "$PROJ"
[ -f "$DEST/config.yaml" ] || cp "$KIT/config.yaml" "$DEST/config.yaml"
[ -f "$DEST/data/state.json" ] || { [ -f "$KIT/state.json" ] && cp "$KIT/state.json" "$DEST/data/state.json"; } || true
cp "$KIT/compose.yaml" "$PROJ/compose.yaml"
cp "$KIT/bunkerweb-site.env" "$PROJ/bunkerweb-site.env"

echo "Installed:"
echo "  config + data   $DEST"
echo "  Arcane project  $PROJ"
echo
echo "Next:"
echo "  1. Put your printer's IP / serial / access code into $DEST/config.yaml"
echo "  2. Arcane: open the project 'filament-tracker' and Deploy (pulls ghcr.io/unknownhero99/filament-tracker)"
echo "  3. BunkerWeb: add filament.bajta.net to SITES in tools/bunkerweb-gen.py (see bunkerweb-site.env), regenerate"
echo "  4. Phone app: server https://filament.bajta.net"
