// Spool tag holder: clips into the centre hole of (almost) any spool and holds one NFC tag
// on the side of the spool, near the hub - where genuine Bambu spools carry theirs, so the
// AMS reads it as the spool turns. Use one per side (two tags per spool).
//
// Print flat, flange down, no supports. PETG or PLA; 3 walls.
// All sizes in mm. Measure your spool's centre hole and your tags, then adjust below.

/* [Spool] */
// Diameter of the spool's centre hole
hole_d = 55;
// How far the clip reaches into the hole
plug_depth = 7;
// Extra diameter for a snug fit (the fingers flex inwards)
interference = 0.8;

/* [Tag] */
// Round tag diameter (25 mm stickers/coins are common); for square tags use the side length
tag_d = 25;
// Tag thickness (stickers ~0.3-0.6, coin tags ~1.0)
tag_t = 1.0;
// "round" or "square"
tag_shape = "round";
// Distance from spool centre to tag centre. Must match where your AMS reads tags: measure it on a
// genuine Bambu spool (centre of its round tag to the centre of the spool) and set it here.
tag_center_r = 36;

/* [Holder] */
// Plastic over the tag, facing the AMS (thin = better reading, keep >= 0.4)
cover_t = 0.6;
// Width of the ring outside the hole (besides the tag lobe)
ring_w = 3;
// Clearance around the tag in its pocket
tag_clear = 0.4;
// Number of flexible fingers
fingers = 8;
// Finger wall thickness
finger_t = 1.6;
// Gap between fingers
finger_gap = 2.2;

$fn = 96;

pocket_d = tag_d + 2 * tag_clear;
flange_t = cover_t + tag_t + 0.2;          // tag sits flush with the face against the spool
tag_r = tag_center_r;
lobe_d = pocket_d + 2 * 1.6;
// Area kept solid around the tag; where it overlaps the hole, the holder bridges across it.
keep_d = lobe_d + 2;

module pocket_shape(d) {
    if (tag_shape == "square") square([d, d], center = true);
    else circle(d = d);
}

module flange() {
    difference() {
        linear_extrude(flange_t)
            hull() {
                circle(d = hole_d + 2 * ring_w);
                translate([tag_r, 0]) pocket_shape(lobe_d);
            }
        // tag pocket, open towards the spool (top when printing), cover layer underneath
        translate([tag_r, 0, cover_t]) linear_extrude(flange_t) pocket_shape(pocket_d);
        // finger notch so the tag can be pushed out from the side
        translate([tag_r + pocket_d / 2 - 1, -3, cover_t]) cube([4, 6, flange_t]);
        // centre opening, except where the tag carrier crosses the hole
        translate([0, 0, -1]) linear_extrude(flange_t + 2)
            difference() {
                circle(d = hole_d - 2 * finger_t - 2);
                hull() {
                    translate([tag_r, 0]) pocket_shape(keep_d);
                    translate([hole_d, 0]) pocket_shape(keep_d);
                }
            }
    }
}

module fingers_ring() {
    od = hole_d + interference;
    difference() {
        union() {
            cylinder(d = od, h = flange_t + plug_depth - 1.2);
            // lead-in chamfer at the tip
            translate([0, 0, flange_t + plug_depth - 1.2])
                cylinder(d1 = od, d2 = od - 1.6, h = 1.2);
        }
        translate([0, 0, -1]) cylinder(d = od - 2 * finger_t, h = flange_t + plug_depth + 2);
        // no fingers where the tag sits over the hole
        if (tag_r - keep_d / 2 < od / 2)
            translate([0, 0, cover_t]) linear_extrude(flange_t + plug_depth + 2)
                hull() {
                    translate([tag_r, 0]) pocket_shape(keep_d + 2 * finger_gap);
                    translate([hole_d, 0]) pocket_shape(keep_d + 2 * finger_gap);
                }
        // slots between fingers, from just above the flange to the tip
        for (i = [0 : fingers - 1])
            rotate([0, 0, (i + 0.5) * 360 / fingers])
                translate([0, -finger_gap / 2, flange_t + 1])
                    cube([od, finger_gap, plug_depth + 2]);
    }
}

// Flange lies against the spool side; fingers go into the hole.
flange();
fingers_ring();
