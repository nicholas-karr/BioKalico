# Bioprinter heads and toolheads

BioKalico describes a bioprinter's dispensing hardware as data, so Mainsail
(`HEADS_PANEL`, `bio_config/heads_ui.cfg`), the lab hub's machine page and
the lab's agents all show and drive the same thing.

## Words

- **Head**: one thing that dispenses: a syringe (a plunger on an extruder or
  a manual stepper), a pneumatic head (air pressure), a valve (a solenoid
  pulse), an FDM extruder. One `[bio_head <name>]` section each.
- **Toolhead**: what one carriage or lift carries. A toolhead can carry
  several heads. One `[bio_toolhead <name>]` section each; every head names
  its `toolhead:`.

| Printer | Toolheads | Heads |
|---|---|---|
| Printess (bp1) | Left lift (carriage 0), Right lift (carriage 1) | left syringe T0 and solenoid valve T2 on the left lift, right syringe T1 on the right lift |
| BioTrident (bp2) | NHK, Syringe, Microfluidic solenoid, (Four-valve head, template) | one toolhead on the carriage at a time, changed by hand; the four-valve head carries four valve heads |

## Several heads at once

Heads print together (`HEADS_GROUP HEADS=a,b,...`, or every head of one
toolhead with `HEADS_GROUP TOOLHEAD=<t>`) where the hardware allows it:

- heads on the same toolhead always can (the BioTrident's solenoid toolhead
  with four valves: `HEADS_GROUP TOOLHEAD=solenoid`, then `HEAD_PULSE
  GROUP=1`; a valve group is fired, not primed, so `HEAD_PRIME GROUP=1` is
  refused);
- heads on different toolheads only if every one of those toolheads is on
  the printer and each has its own carriage. The Printess's two lifts can
  (`HEADS_COPY ON=1` prints with both syringes); the BioTrident's toolheads
  share one carriage, so they can't.

A group is all valves, or all syringes and pneumatic heads. `HEAD_SET
HEAD=<h> ENABLE=0` switches one head off inside a group, `FLOW=` changes its
flow.

## Config

```
[bio_toolhead left_lift]
display_name: Left lift
carriage: 0            # heads on toolheads with different carriages can print together
#unit: <toolhead_unit>  # a toolhead changed by hand: its heads are usable only while it is on

[bio_head left]
type: syringe          # syringe | pneumatic | valve | mixing | uv | fdm | camera
toolhead: left_lift
tool: T0
extruder: extruder
barrel_ml: 3
```

A head without `toolhead:` goes on its `toolhead_unit:`'s toolhead, or on
one toolhead called `main`.

## Status (`printer.bio_heads`)

`order`, `heads` (each head: type, toolhead, mounted, active, state, volume
left, ...), `toolhead_order`, `toolheads` (each: display_name, carriage,
unit, mounted, heads, active_heads, active), `active`, `group`, `lead`,
`mode` (single, copy, valves, mix).

## Tool changes on the Printess

`T0`/`T1`/`T2` work out the whole change before anything moves. If the new
needle can't reach the spot under the current one (for example `T1` straight
after `G28`, which leaves the stage at X 2 while the right needle is 30.5 mm
to the side), the stage goes as near as it can and the needle stays raised;
during a print the change is refused with an error and nothing changes. The
stage moves before the new head's offsets are applied, so a failed move
leaves the old head selected as it was.

## Mixing ratio and gradients

`MIX_RATIO` drives a mixing head (two or more syringes feeding one nozzle):
the ratio between them, the impeller speed, and the ratio leaving the tip
after the nozzle's dead volume (`scripts/mix_lag_shift.py` moves sliced ratio
changes ahead by it). The software is kept for a printer that has such a
nozzle.

**The lab's printers have no mixing nozzle, and none is being built.
Gradients on our hardware are dithered**: the slicer lays the two materials
in alternating lines or dots from separate heads, in proportions that change
across the part, and the materials blend only where they touch.
