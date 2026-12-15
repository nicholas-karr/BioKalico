#!/usr/bin/env python3
"""Shift each mix-ratio change earlier in a G-code file by the mixing
nozzle's dead volume, so the new ratio reaches the tip where the slicer
meant it to.

    scripts/mix_lag_shift.py in.gcode out.gcode --dead-ul 120 [--ul-per-mm 58.9]

A ratio set with MIX_RATIO ... RATIO=a:b only leaves the tip after the dead
volume (the nozzle and impeller chamber between the syringes and the tip)
has been pushed out. This moves each such line back along the extrusion by
that volume, splitting the extruding move it lands in, so the change starts
early by exactly the dead volume. A change that would have to start before
the first extrusion is put before it and flagged with a comment: give it a
purge (MIX_RATIO ... PURGE=1) or a purge line in the slicer.

Only lines with RATIO= move; RPM-only lines stay where they are.
ul_per_mm: plunger volume per mm of E (3 mL BD barrel: 58.9).
"""
import argparse
import re
import sys

MOVE = re.compile(r"^\s*G[01]\b", re.I)
WORD = re.compile(r"([A-Z])\s*(-?[0-9.]+)", re.I)


def words(line):
    code = line.split(";", 1)[0]
    return {k.upper(): float(v) for k, v in WORD.findall(code[2:] if MOVE.match(code) else "")}


def fmt_move(cmd, vals, comment=""):
    parts = [cmd] + ["%s%.5f" % (k, v) for k, v in vals.items()]
    return " ".join(parts) + (" ; " + comment if comment else "") + "\n"


def shift(lines, dead_ul, ul_per_mm):
    # pass 1: cumulative extruded volume at the end of each line
    abs_e = True
    e_pos = 0.0
    vol = 0.0
    cum = []          # volume after line i
    seg = []          # (volume before, volume after) for extruding moves
    pos = {"X": 0.0, "Y": 0.0, "Z": 0.0}
    abs_xyz = True
    starts = []       # xyz position before each line
    e_before = []     # E position and E mode before each line
    for line in lines:
        starts.append(dict(pos))
        e_before.append((e_pos, abs_e))
        code = line.split(";", 1)[0].strip().upper()
        before = vol
        if code.startswith("M82"):
            abs_e = True
        elif code.startswith("M83"):
            abs_e = False
        elif code.startswith("G90"):
            abs_xyz = True
            abs_e = True
        elif code.startswith("G91"):
            abs_xyz = False
            abs_e = False
        elif code.startswith("G92"):
            w = {k.upper(): float(v) for k, v in WORD.findall(code[3:])}
            if "E" in w:
                e_pos = w["E"]
        elif MOVE.match(code):
            w = words(line)
            for k in "XYZ":
                if k in w:
                    pos[k] = w[k] if abs_xyz else pos[k] + w[k]
            if "E" in w:
                de = w["E"] - e_pos if abs_e else w["E"]
                e_pos = w["E"] if abs_e else e_pos + w["E"]
                if de > 0:
                    vol += de * ul_per_mm
        cum.append(vol)
        seg.append((before, vol))
    # pass 2: where each RATIO change has to start
    moves = {}        # line index -> list of (volume to insert at, the line)
    out_skip = set()
    notes = []
    for i, line in enumerate(lines):
        code = line.split(";", 1)[0].upper()
        if "MIX_RATIO" in code and "RATIO=" in code:
            v_at = seg[i][0]
            target = v_at - dead_ul
            out_skip.add(i)
            j = 0
            while j < i and seg[j][1] <= target:
                j += 1
            if target <= 0:
                notes.append("line %d starts before the first extrusion; purge it" % (i + 1))
                moves.setdefault(j, []).append((None, line.rstrip("\n") +
                                                " ; mix_lag_shift: needs a purge (dead volume not printed yet)\n"))
            else:
                moves.setdefault(j, []).append((target, line))
    out = []
    for i, line in enumerate(lines):
        if i in out_skip:
            continue
        code = line.split(";", 1)[0].strip().upper()
        e_pos, abs_e = e_before[i]
        ins = sorted(moves.get(i, []), key=lambda t: -1 if t[0] is None else t[0])
        if not ins:
            out.append(line)
            continue
        v0, v1 = seg[i]
        w = words(line) if MOVE.match(code) else {}
        if not (MOVE.match(code) and v1 > v0) or all(t[0] is None or t[0] <= v0 for t in ins):
            for _, l in ins:
                out.append(l)
            out.append(line)
            continue
        # split this extruding move at each insert point
        cmd = code.split()[0]
        st = starts[i]
        e_start = e_pos
        de_total = (w["E"] - e_pos) if abs_e else w["E"]
        prev_f = 0.0
        for v, l in ins:
            f = 0.0 if v is None else max(0.0, min(1.0, (v - v0) / (v1 - v0)))
            if f > prev_f:
                part = {}
                for k in "XYZ":
                    if k in w:
                        part[k] = st[k] + (w[k] - st[k]) * f
                part["E"] = (e_start + de_total * f) if abs_e else de_total * (f - prev_f)
                if "F" in w:
                    part["F"] = w["F"]
                out.append(fmt_move(cmd, part, "split by mix_lag_shift"))
                prev_f = f
            out.append(l)
        rest = {}
        for k in "XYZ":
            if k in w:
                rest[k] = w[k]
        rest["E"] = w["E"] if abs_e else de_total * (1.0 - prev_f)
        if "F" in w:
            rest["F"] = w["F"]
        out.append(fmt_move(cmd, rest))
    return out, notes


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("src")
    ap.add_argument("dst")
    ap.add_argument("--dead-ul", type=float, required=True)
    ap.add_argument("--ul-per-mm", type=float, default=58.9)
    a = ap.parse_args()
    with open(a.src) as f:
        lines = f.readlines()
    out, notes = shift(lines, a.dead_ul, a.ul_per_mm)
    with open(a.dst, "w") as f:
        f.write("; mix_lag_shift: MIX_RATIO changes moved %.1f uL earlier\n" % a.dead_ul)
        f.writelines(out)
    for n in notes:
        print("note:", n, file=sys.stderr)


if __name__ == "__main__":
    main()
