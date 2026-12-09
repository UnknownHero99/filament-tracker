# Spool tag holder

Holders that put an NFC tag on the side of a spool, so the AMS reads it like a genuine Bambu spool. Use two per
spool, one on each side, with the two tags the app writes for it.

## Universal holder (one print fits 50–82 mm centre holes)

`stl/universal_both.stl`: print it, push the plate onto the hub, done. It's also available as separate parts
(`universal_hub.stl`, `universal_plate.stl`).

- **Hub:** three spiral spring arms. Squeeze them, push the hub into the spool's centre hole and let go. The pads
  press on the hole wall and centre the hub, whatever the hole size.
- **Plate:** holds the tag and pushes onto the hub's hex peg (a drop of glue makes it permanent). The tag always
  sits at `tag_center_r` from the spool centre. On spools with a big hole the plate bridges over it, which is
  fine because the AMS turns spools on rollers, not a spindle.
- The tag faces the spool behind 0.6 mm of plastic, and the plate is 1.8 mm thick.
- About 9 g of PLA per holder (hub ~7 g, plate ~2.5 g).

**Print:** flat as exported, no supports, 0.2 mm layers. PETG is best for the springs because it's tougher and
creeps less. PLA works, but don't leave the arms squeezed into a small hole in a hot room.

**Untested.** This hasn't been printed yet. Two things to check on the first print:
- **Grip:** the arms should hold firmly in your smallest and largest holes. If it's too loose, set `arm_w` to
  2.0–2.2 (stiffer). If it's too hard to squeeze, set it to 1.6.
- **Hex fit:** the plate should press on firmly. Adjust `hex_clear` if needed.

## Before printing: check the tag position

The AMS reads the tag as the spool turns past its reader, so the tag must sit at the same distance from the centre
as on a genuine Bambu spool. The files use **36 mm**. Measure one of your Bambu spools: from the centre of the spool
to the centre of its round tag (you can see or feel it near the hub). If it's different, change `tag_center_r` and
re-export. Check that the AMS reads the first one before printing a batch.

Defaults are for a 25 mm round tag up to 1 mm thick. For other tags, set `tag_d`, `tag_t` and `tag_shape`.

## Fixed-size holder (alternative)

`tag_holder.scad` is a single-piece clip for one hole size, with a snugger fit and no assembly.
`stl/tag_holder_holeNNmm.stl` covers 50–80 mm in 2 mm steps: measure the hole and take the closest (or next
smaller) size.

## Changing the models

Both `.scad` files are parametric. Open them in OpenSCAD (the Customizer shows the settings) and export, or run
OpenSCAD in Docker:

```bash
docker run --rm --user "$(id -u):$(id -g)" -v "$PWD":/w -w /w openscad/openscad:2021.01 \
  openscad -o stl/universal_both.stl -D tag_center_r=38 tag_holder_universal.scad
```

`./export.sh` re-exports every fixed-size file, for example `./export.sh -D tag_center_r=38`.
