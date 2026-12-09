# Spool tag holder

![Tag holder for a 52 mm hole](preview.png)

A clip-in holder that puts an NFC tag on the side of any spool, so the AMS can read it like a genuine Bambu
spool. Use two per spool, one on each side, with the two tags the app writes for it.

- It clips into the spool's centre hole with flexible fingers (±1 mm), and the flange lies flat against the side.
- The tag sits at a fixed distance from the **spool centre** (`tag_center_r`), whatever the hole size. On spools
  with a big hole, the holder bridges across it, which is fine because the AMS turns spools on rollers, not a spindle.
- The tag faces the spool and is covered by 0.6 mm of plastic on the AMS side. It is about 1.8 mm thick overall.

## Before printing: check the tag position

The AMS reads the tag as the spool turns past its reader, so the tag must sit at the same distance from the centre
as on a genuine Bambu spool. The STLs use **36 mm**. Measure one of your Bambu spools first: from the centre of
the spool to the centre of its round tag (you can see or feel it near the hub). If it's different, re-export
(see below) with your value, e.g. `./export.sh -D tag_center_r=38`.

Print one first and check that the AMS reads it before printing a batch.

## Which file

Measure the spool's centre hole across (inside diameter) and pick the closest file in `stl/`:
`tag_holder_hole50mm.stl` … `tag_holder_hole80mm.stl` (2 mm steps). Between two sizes, take the smaller one.

## Printing

- Flange down, no supports. PETG or PLA, 0.2 mm layers, 3 walls.
- One holder is about 4.5–6.5 g of PLA, depending on the hole size.
- Defaults are for a 25 mm round tag up to 1 mm thick. Other tags: set `tag_d`, `tag_t` and `tag_shape` ("round"
  or "square").

## Using it

1. Write the spool's tags in the app (New spool → write tag 1 and tag 2).
2. Press a tag into each holder's pocket (the notch helps to push it out again later).
3. Clip one holder into each side of the spool, pockets facing the spool.

## Changing it

`tag_holder.scad` is parametric: open it in OpenSCAD (the Customizer shows the settings), or re-export every size with
`./export.sh` (needs Docker), passing `-D name=value` for any setting.
