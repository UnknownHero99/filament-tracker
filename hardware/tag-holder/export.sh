#!/bin/sh
# Exports tag_holder.scad for centre holes of 50-80 mm (2 mm steps) into stl/, as binary STL.
# Needs Docker. Pass -D overrides to change other settings, e.g.: ./export.sh -D tag_center_r=38
set -e
cd "$(dirname "$0")"
mkdir -p stl
docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp -v "$PWD":/w -w /w openscad/openscad:2021.01 sh -c '
  for d in $(seq 50 2 80); do
    openscad -o stl/tag_holder_hole${d}mm.stl -D hole_d=$d '"$*"' tag_holder.scad >/dev/null 2>&1 && echo "hole ${d} mm"
  done'
python3 - <<'PY'
import glob, struct
for p in sorted(glob.glob("stl/*.stl")):
    data = open(p, "rb").read()
    if not data.startswith(b"solid"):
        continue  # already binary
    tris, cur = [], []
    for line in data.decode().splitlines():
        w = line.split()
        if w[:2] == ["facet", "normal"]:
            n = tuple(map(float, w[2:5])); cur = []
        elif w[:1] == ["vertex"]:
            cur.append(tuple(map(float, w[1:4])))
        elif w[:1] == ["endfacet"]:
            tris.append((n, cur))
    with open(p, "wb") as f:
        f.write(b"Filament Tracker spool tag holder".ljust(80, b" ") + struct.pack("<I", len(tris)))
        for n, vs in tris:
            f.write(struct.pack("<12fH", *n, *vs[0], *vs[1], *vs[2], 0))
PY
