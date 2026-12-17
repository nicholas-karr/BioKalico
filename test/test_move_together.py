"""MOVE_TOGETHER (Printess heads): ticked lifts/plungers move in one G1 at the same instant (12-17, Mainsail's Lifts
and plungers panel). The macro is rendered the way Klipper renders it; `h.copy` must not be read with a dot (a dict's
.copy method is always truthy)."""

from pathlib import Path

import jinja2
import pytest

CFG = Path(__file__).resolve().parents[1] / "bio_config" / "printess_heads.cfg"
STEP = {
    "rotation_distance": 1.0,
    "microsteps": 16,
    "full_steps_per_rotation": 200,
}


def macro():
    s = CFG.read_text()
    i = s.index("[gcode_macro MOVE_TOGETHER]")
    body = s[i : s.index("#####", i)].split("gcode:\n", 1)[1]
    g = "\n".join(
        l[4:] if l.startswith("    ") else l for l in body.splitlines()
    )
    return jinja2.Environment("{%", "%}", "{", "}").from_string(g)


def run(params, copy=False, active="left"):
    heads = {
        "carriage": {"left": 0, "right": 1, "solenoid": 0},
        "copy": copy,
        "active": active,
        "lift_speed": 5,
        "extruder": {
            "left": "extruder",
            "right": "extruder1",
            "solenoid": "extruder",
        },
    }
    printer = {
        "gcode_macro _HEADS": heads,
        "toolhead": {"homed_axes": "xyz"},
        "configfile": {
            "settings": {
                "stepper_z": STEP,
                "extruder": dict(STEP, filament_diameter=8.66),
            }
        },
        "gcode_move": {"absolute_coordinates": True, "absolute_extrude": True},
    }

    def err(m):
        raise ValueError(m)

    out = macro().render(printer=printer, params=params, action_raise_error=err)
    return [l.strip() for l in out.splitlines() if l.strip()]


def test_two_lifts_one_copy_move_then_back_to_the_active_lift():
    lines = run({"LIFTS": "left,right", "DISTANCE": "-0.05"}, active="right")
    assert lines[:3] == [
        "SET_DUAL_CARRIAGE CARRIAGE=0",
        "SET_DUAL_CARRIAGE CARRIAGE=1 MODE=COPY",
        "G91",
    ]
    assert lines[3].startswith("G1 Z-0.050000 ")
    assert (
        "SET_DUAL_CARRIAGE CARRIAGE=1" in lines[4:]
    )  # the right head was in use: its lift again


def test_two_plungers_synced_then_unsynced():
    lines = run({"PLUNGERS": "left,right", "DISTANCE": "0.01"})
    assert (
        "SYNC_EXTRUDER_MOTION EXTRUDER=extruder1 MOTION_QUEUE=extruder" in lines
    )
    assert (
        "SYNC_EXTRUDER_MOTION EXTRUDER=extruder1 MOTION_QUEUE=extruder1"
        in lines
    )
    assert (
        any(l.startswith("G1 E0.010000") for l in lines)
        and "0.59 µL each" in lines[-1]
    )


def test_distance_rounds_to_whole_microsteps():
    lines = run({"LIFTS": "right", "PLUNGERS": "left", "DISTANCE": "0.0123"})
    assert (
        any(l.startswith("G1 Z0.012188 E0.012188") for l in lines)
        and "39 microsteps" in lines[-1]
    )
    with pytest.raises(ValueError, match="less than one microstep"):
        run({"LIFTS": "left", "DISTANCE": "0.0001"})


def test_copy_printing_moves_only_everything_together():
    assert any(
        l.startswith("G1 Z1.000000 E1.000000")
        for l in run(
            {"LIFTS": "left,right", "PLUNGERS": "left,right", "DISTANCE": "1"},
            copy=True,
        )
    )
    with pytest.raises(ValueError, match="Copy printing is on"):
        run({"LIFTS": "left", "DISTANCE": "1"}, copy=True)
