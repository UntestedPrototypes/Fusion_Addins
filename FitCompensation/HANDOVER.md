# Fit Compensation handover

Fusion add-in (Python) that offsets holes and faces for a chosen fit, corrected for each body's print direction and, optionally, the kerf of a laser-cut mating part. Formerly called PrintFit.
**Status, 16 Dec 2026: v0.1 written, compiles, never run as an add-in.**

## Install
1. Unzip so you get `%AppData%\Autodesk\Autodesk Fusion 360\API\AddIns\FitCompensation\FitCompensation.py`.
2. In Fusion press Shift+S, open Add-Ins, select FitCompensation and press Run.
3. A Fit Compensation panel should appear on the Solid tab.

## Use
| Button | What it does |
|---|---|
| Print Direction | Pick the face of each body that lies on the bed. Do this first. The dialog lists every body that already has a direction |
| Add Fit | Pick features (timeline) or faces, then press / slide / loose. **Chain selection** (off by default) also picks the faces tangent to a picked face. **Features: inside faces only** keeps only holes, slots, windows and pockets of a picked feature (any shape, found by a ray test), not the outside of the part. The dialog starts with the settings of the last fit added in the design |
| Fits On/Off | Suppresses or enables every fit in the design |
| Update Fits | Finds the faces again after model changes |
| Fit Values | All fits, compensation and kerf, also saved as default for new designs |
| Test Part | New document with a calibration part |

Offset = fit + compensation + extra (− kerf / 2), all **per side**. Put the fit on one of the two mating parts, not both. Compensation goes on every printed part.

**Extra fits:** add a user parameter named `fc_fit_yourname` and it appears in the list. A negative value gives interference.

**Laser-cut mating part:** tick **Mates with a laser-cut part** when the laser part is drawn without kerf compensation. The laser makes its holes kerf/2 too big and its outlines kerf/2 too small per side, so the printed faces get `fc_kerf / 2` less clearance. Apply it only to faces whose size depends on the laser's cut outline: not to slot faces that only touch the sheet's surface, which follow the measured sheet thickness instead. If the laser part is already kerf-compensated (for example with FusionLaserJoints), leave it off.

| Mating part | Printed part gets |
|---|---|
| Printed | compensation + fit on one part, compensation only (fit *none*) on the other |
| Known size (bearing, pin) | compensation + fit, drawn around the measured size |
| Laser-cut, not compensated | compensation + fit + **Mates with a laser-cut part** |

## Calibrate
**Test Part** opens a new document with one component, **Fit Compensation test**, that holds two sub-components:

- **Fit Compensation test part**: a bar of 84 × 20 × 20 mm, printed lying flat on its largest bottom face. Its print direction is already set. Every feature has a 10 mm size.
- **Kerf test (laser cut)**: a 3 mm plate with a 20 mm square hole and a Ø20 hole. Export its top face as DXF and cut it.

Print the bar with your normal slicer settings and measure, **in this order** (fc_z_under needs fc_z_top):

| # | Measure | Parameter | Value |
|---|---|---|---|
| 1 | Block height (20 mm), away from the peg | `fc_z_top` | measured - 20 |
| 2 | Vertical hole (left end, through the top) | `fc_hole_v` | (10 - measured) / 2 |
| 3 | Horizontal hole, smallest (vertical) diameter | `fc_hole_h` | (10 - measured) / 2 |
| 4 | Square window, width | `fc_wall` | (10 - measured) / 2 |
| 5 | Square window, height | `fc_z_under` | 10 - measured - `fc_z_top` |
| 6 | Diamond window, across both pairs of flats, averaged | `fc_slope` | (10 - measured) / 2 |
| 7 | Hole in the 45° end, across its round opening | `fc_hole_a` | (10 - measured) / 2 |
| 8 | Peg on top | `fc_shaft` | (measured - 10) / 2 |
| 9 | Laser plate: square hole width and round hole diameter, averaged | `fc_kerf` | measured - 20 |

Check: the bar's depth (20 mm) shows how flat outside walls come out. (measured - 20) / 2 should be close to `fc_wall`. If it isn't, outside walls need their own value, which the add-in doesn't have yet.

All default values are estimates. If the slicer already compensates holes or contours, keep that setting on while calibrating, so nothing is corrected twice.

## What is known
Checked with loose scripts in Fusion 2707.1.23:

| Item | Result |
|---|---|
| `offsetFacesFeatures` with a user parameter expression | Works (10 mm hole became 10.3 mm at 0.15 per side) |
| Hole axis and face normal from the API | Correct for a vertical and a horizontal hole |
| Finding a face again by token after another offset | Works |
| `customFeatures.add` | **Fails: "make params invalid"**, even when empty and inside a command |

The likely cause of the failure is that custom features need an installed add-in. This is not proven. The API is still in preview.

## Test in this order
1. **Single timeline feature.** Add one fit. If it shows as a collapsed group instead of a feature, the fallback ran. The reason is in the Text Commands window.
2. **Edit** by double-clicking it. This only works on a real custom feature, not on the fallback group.
3. **On/Off** with at least two fits.
4. **Change the print direction** of a body that already has a fit.
5. **Update** after changing a hole size and a pattern count.
6. Save, close and reopen, then repeat 2 and 3.
7. A body inside a component, and one selection across two components.

## Known limits
- The selected features or faces can't be changed later. Delete the fit and add a new one.
- A changed direction or face count rebuilds the fit. Later features that use its faces may lose their reference.
- Fusion is assumed not to accept a 0 offset (not tested), so faces with a total of 0 are skipped. Run Update after changing such a value.
- Picking one face through two different features is not detected and offsets it twice.
- Tangent faces share one value, the highest in the `COMPS` priority order.
- Horizontal holes only get larger. There is no teardrop option.

## Code map (`FitCompensation.py`)
| Part | Role |
|---|---|
| `FITS`, `COMPS` | Default values and face types |
| `classify` | Face + print direction to face type |
| `resolve`, `group_faces` | Stored selection to faces, grouped per type |
| `make` | Creates the offsets and wraps them (custom feature, else group) |
| `refresh` | Updates expressions or rebuilds |
| `Fit` | One fit feature: settings, suppress, delete |
| `*_created` | Command dialogs |

Data is stored as Fusion attributes in group `FitCompensation`: `up` on bodies, `member` on each offset, `data` (JSON) on the first offset. The feature ID `UntestedPrototypes_FitCompensation` must not change, or existing designs lose the link.
