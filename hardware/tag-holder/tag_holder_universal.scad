// Universal spool tag holder: one print fits spools with a centre hole of about 50-82 mm.
//
// Two parts, both printed flat without supports:
//  - hub:   three spiral spring arms grip the inside of the spool's centre hole and centre it
//  - plate: holds the NFC tag on the side of the spool; it pushes onto the hub's hex peg
//
// The tag sits at tag_center_r from the spool centre, whatever the hole size, because the hub
// centres itself in the hole. Use one holder per side (two tags per spool).
// All sizes in mm.

/* [What to export] */
// "both" (side by side for printing), "hub" or "plate"
part = "both";

/* [Spool] */
// Relaxed reach of the arms: a bit more than the largest hole, so they still grip there
max_hole_d = 88;
// Smallest hole the arms can be squeezed into (needs room for the folded spirals)
min_hole_d = 50;
// How far the arms reach into the hole
arm_h = 6;

/* [Tag] */
// Distance from spool centre to tag centre. Measure it on a genuine Bambu spool!
tag_center_r = 36;
// Round tag diameter (or side length of a square tag)
tag_d = 25;
// Tag thickness (stickers ~0.3-0.6, coin tags ~1.0)
tag_t = 1.0;
// "round" or "square"
tag_shape = "round";
// Clearance around the tag in its pocket (small = the tag stays in by friction)
tag_clear = 0.3;
// Plastic over the tag, facing the AMS (keep >= 0.4)
cover_t = 0.6;

/* [Springs] */
// Arm thickness: thicker = grips harder (1.6-2.2 for PETG/PLA)
arm_w = 1.8;
// How far each arm winds around (degrees); more = softer and more travel
arm_sweep = 230;

/* [Fit] */
// Hex peg size across flats
hex_af = 9;
// Clearance of the hex hole in the plate
hex_clear = 0.1;

$fn = 96;

plate_t = cover_t + tag_t + 0.2;
pocket_d = tag_d + 2 * tag_clear;
lobe_d = pocket_d + 2 * 1.6;
hub_r = 9;
pad_t = 2.4;      // pad thickness (radial)
pad_len = 12;     // pad length along the hole wall
r_free = max_hole_d / 2;

module pocket_shape(d) {
    if (tag_shape == "square") square([d, d], center = true);
    else circle(d = d);
}

module hex(af) {
    circle(d = af / cos(30), $fn = 6);
}

// --- hub ------------------------------------------------------------------------------------
function spiral_pt(a0, t, r0, r1, sweep, off) =
    let(a = a0 + sweep * t, r = r0 + (r1 - r0) * t + off) [r * cos(a), r * sin(a)];

module arm2d(a0) {
    steps = 60;
    r0 = hub_r - 0.5;
    r1 = r_free - pad_t - arm_w / 2;
    polygon(concat(
        [for (i = [0 : steps]) spiral_pt(a0, i / steps, r0, r1, arm_sweep, arm_w / 2)],
        [for (i = [steps : -1 : 0]) spiral_pt(a0, i / steps, r0, r1, arm_sweep, -arm_w / 2)]
    ));
    // pad at the tip, lying along the hole wall
    a_end = a0 + arm_sweep;
    pad_a = pad_len / r_free * 180 / PI;
    intersection() {
        difference() {
            circle(r = r_free);
            circle(r = r_free - pad_t - arm_w / 2);
        }
        polygon([[0, 0],
                 [2 * r_free * cos(a_end - pad_a), 2 * r_free * sin(a_end - pad_a)],
                 [2 * r_free * cos(a_end - pad_a / 2), 2 * r_free * sin(a_end - pad_a / 2)],
                 [2 * r_free * cos(a_end + 2), 2 * r_free * sin(a_end + 2)]]);
    }
}

module hub() {
    // arms with a lead-in chamfer on the pads' top edge (the side that goes into the hole first)
    for (i = [0 : 2]) {
        linear_extrude(arm_h - 1) arm2d(i * 120);
        translate([0, 0, arm_h - 1]) linear_extrude(1, scale = 1 - 1.2 / r_free) arm2d(i * 120);
    }
    cylinder(r = hub_r, h = arm_h);
    // hex peg that the plate pushes onto (points out of the hole, towards the plate)
    translate([0, 0, arm_h]) linear_extrude(plate_t) hex(hex_af);
}

// --- plate ----------------------------------------------------------------------------------
module plate() {
    difference() {
        linear_extrude(plate_t)
            hull() {
                circle(r = hub_r + 3);
                translate([tag_center_r, 0]) pocket_shape(lobe_d);
            }
        // tag pocket, open towards the spool (up when printing), cover layer on the bed
        translate([tag_center_r, 0, cover_t]) linear_extrude(plate_t) pocket_shape(pocket_d);
        // notch to push the tag out again
        translate([tag_center_r + pocket_d / 2 - 1, -3, cover_t]) cube([4, 6, plate_t]);
        // hex hole for the hub's peg
        translate([0, 0, -1]) linear_extrude(plate_t + 2) hex(hex_af + 2 * hex_clear);
    }
}

if (part == "hub") hub();
else if (part == "plate") plate();
else {
    hub();
    translate([r_free + 6 + hub_r + 3, -(r_free + lobe_d / 2 + 4), 0]) plate();
}

// Check while editing: the arms squeezed into the smallest hole must not overlap. With the
// defaults, adjacent spiral turns are ~(min_hole_d/2 - hub_r) * 120 / arm_sweep mm apart.
echo(str("turn spacing at min hole: ", (min_hole_d / 2 - hub_r) * 120 / arm_sweep, " mm (arm ", arm_w, " mm)"));
