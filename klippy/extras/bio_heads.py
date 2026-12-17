# Bioprinter heads as data: what each head is, what it holds, how much is
# left, and which heads print together.
#
# One [bio_head <name>] section per head. The heads are read by Mainsail,
# the lab hub and agents through the `bio_heads` status object, and driven
# with the commands below, so nobody needs the console:
#
#   HEADS                                   list the heads (also in status)
#   HEAD_LOAD HEAD= VOLUME=<uL> [MATERIAL=] a syringe was loaded (no motion)
#   HEAD_SET HEAD= [VOLUME=] [FLOW=] [PRESSURE=<kPa>] [ENABLE=0|1]
#   HEAD_PRIME / HEAD_PURGE HEAD=<h>|GROUP=1 [VOLUME=<uL>] [SPEED=<uL/s>]
#   HEAD_PULSE HEAD=<valve> [COUNT=] [WIDTH_US=]
#   HEAD_STOP HEAD=<h>|ALL=1               pressure off, leaves the group
#   HEADS_GROUP HEADS=a,b,c [LEAD=a]        print with several heads at once
#   HEADS_GROUP CLEAR=1                     back to one head
#   HEADS_Z_CHECK HEAD=<h>                  warn (refuse in a print) if a head on
#                                           the same lift sits lower than <h>
#   MIX_RATIO HEAD=<mixing> RATIO=a:b [RPM=] [PURGE=1]
#   HEADS_GROUP TOOLHEAD=<t>                every head of one toolhead at once
#   HEADS_SET_ACTIVE HEAD=<h>               (the tool-change macros call it)
#   HEAD_SET_MOUNTED HEAD=<h> MOUNTED=0|1   a person took the head off its lift
#                                           (or put it back); kept across restarts
#
# Mounted: `mounted:` in a head's config says the hardware exists (False: a
# template). A head that exists can still be off the printer: a syringe taken
# off its lift and left on the bench. HEAD_SET_MOUNTED records that (no
# motion) in the state file (`state_file:` in [bio_heads], default
# ~/printer_data/config/bio_heads_state.cfg), so it survives a restart. A head
# that is not mounted, for either reason, is refused everywhere a head is used:
# picking it (T0/T1/T2), prime, purge, pulse, a group, copy printing, a print.
#
# Toolheads: a toolhead is what one carriage or lift carries, and it can
# carry several heads ([bio_toolhead <name>] sections; each head names its
# `toolhead:`). The Printess has two (the left lift: left syringe and the
# solenoid valve; the right lift: right syringe); the BioTrident's toolheads
# are changed by hand, one on the carriage at a time (`unit:` names its
# [toolhead_unit]). Heads on different toolheads print together only where
# the hardware can: every one of those toolheads is on the printer and each
# has its own carriage (`carriage:`). The status and HEADS show the heads
# grouped by toolhead.
#
# A group ("copy" printing): every other head's plunger follows the lead
# head's extrusion, scaled by its FLOW, so each head lays the same path at
# its own place (its copy_offset from the lead). A head can be switched off
# inside a group (ENABLE=0) without stopping the others.
# A mixing head: two or more plungers feed one nozzle. The ratio scales each
# plunger against the commanded extrusion. A new ratio only reaches the tip
# after the nozzle's dead volume has been pushed through, which the status
# shows (ratio_at_tip) and PURGE=1 or the slicer's lead shift
# (scripts/mix_lag_shift.py) compensates. The lab's printers have no mixing
# nozzle: gradients on our hardware are dithered from separate heads (see
# docs/Bio_Heads.md); this is kept for a printer that has one.
#
# Copyright (C) 2026 Nicholas Karr <nick@karrmedia.com>
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import configparser
import logging
import math
import os

from . import materials as materials_mod

TYPES = ("syringe", "pneumatic", "valve", "mixing", "uv", "fdm", "camera")
DISPENSING = ("syringe", "pneumatic", "valve", "mixing")


class PlungerCounter:
    """Physical plunger travel of one extruder stepper (mm). Steps times the
    stepper's own step distance from start-up, so a flow factor or a mix
    ratio (which change the rotation distance) doesn't change the count."""

    def __init__(self, ext_stepper):
        self.es = ext_stepper
        st = ext_stepper.stepper
        self.step_dist = st.get_step_dist()
        self.ref = st.get_mcu_position()

    def mm(self):
        return (self.es.stepper.get_mcu_position() - self.ref) * self.step_dist

    def bank(self):
        pass


class ManualPlungerCounter:
    """Plunger travel of a [manual_stepper] syringe (mm, dispensing
    positive), from its commanded position."""

    def __init__(self, manual_stepper, direction):
        self.ms = manual_stepper
        self.dir = direction
        self.ref = self.position()

    def position(self):
        return self.ms.get_status(0.0)["position"]

    def mm(self):
        return (self.position() - self.ref) * self.dir

    def bank(self):
        pass


class BioToolhead:
    """What one carriage or lift carries: one or more heads."""

    def __init__(self, printer, name, display_name=None, carriage=None, unit=None, note="",
                 z_tolerance=0.1):
        self.printer = printer
        self.name = name
        self.display_name = display_name or name
        self.carriage = carriage
        self.unit = unit
        self.note = note
        # all heads on a toolhead move up and down together (one Z): tips
        # further apart in height than this are reported and refused
        self.z_tolerance = z_tolerance
        self.heads = []

    @classmethod
    def from_config(cls, config):
        name = config.get_name().split()[-1].lower()
        return cls(config.get_printer(), name,
                   config.get("display_name", name),
                   config.get("carriage", None),
                   config.get("unit", None),
                   config.get("note", ""),
                   config.getfloat("z_tolerance", 0.1, minval=0.0))

    def unit_state(self):
        if not self.unit:
            return None
        th = self.printer.lookup_object("toolheads", None)
        unit = getattr(th, "heads", {}).get(self.unit) if th else None
        return getattr(unit, "state", None) if unit is not None else "missing"

    def is_mounted(self):
        """On the printer now (a hand-changed toolhead: on the carriage)."""
        return self.unit is None or self.unit_state() == "mounted"

    def status(self, heads):
        active = [n for n in self.heads if n in heads.group or n == heads.active]
        return {
            "name": self.name,
            "display_name": self.display_name,
            "carriage": self.carriage,
            "unit": self.unit,
            "unit_state": self.unit_state(),
            "mounted": self.is_mounted(),
            "heads": list(self.heads),
            "active_heads": active,
            "active": bool(active),
            "note": self.note,
            # every head on it moves with it: one Z for all of them
            "shares_z": len(self.heads) > 1,
            "z_tolerance": self.z_tolerance,
            "z_notes": heads.z_notes(self.name),
        }


class BioHead:
    def __init__(self, config, heads):
        self.printer = config.get_printer()
        self.heads = heads
        self.name = config.get_name().split()[-1]
        self.type = config.getchoice("type", {t: t for t in TYPES})
        self.display_name = config.get("display_name", self.name)
        self.tool = config.get("tool", "")
        self.extruder_name = config.get("extruder", None)
        # or a plunger on a [manual_stepper] (BioTrident's syringe toolhead):
        # prime/purge move it, its position counts the volume; it can't
        # follow printing moves, so it can't print in a group
        self.manual_stepper = config.get("manual_stepper", None)
        self.dispense_direction = config.getchoice(
            "dispense_direction", {"+": 1.0, "-": -1.0}, "+")
        self.move_macro = config.get("move_macro", None)
        self.mix_steppers = [
            s.strip() for s in config.get("steppers", "").split(",") if s.strip()
        ]
        self.barrel_ml = config.getfloat("barrel_ml", 0.0, minval=0.0)
        self.barrel_diameter = config.getfloat("barrel_diameter", None, above=0.0)
        self.prime_ul = config.getfloat("prime_ul", 5.0, minval=0.0)
        self.purge_ul = config.getfloat("purge_ul", 20.0, minval=0.0)
        self.max_speed_ul_s = config.getfloat("max_speed_ul_s", 5.0, above=0.0)
        self.pressure_pin = config.get("pressure_pin", None)
        self.pressure_max_kpa = config.getfloat("pressure_max_kpa", 600.0, above=0.0)
        self.valve_pin = config.get("valve_pin", None)
        self.impeller = config.get("impeller", None)
        self.impeller_max_rpm = config.getfloat("impeller_max_rpm", 3000.0, above=0.0)
        self.dead_volume_ul = config.getfloat("dead_volume_ul", 0.0, minval=0.0)
        self.material_group = config.get("material_group", None)
        self.material_slot = config.getint("material_slot", 1, minval=1)
        self.copy_offset = config.getfloatlist("copy_offset", (0.0, 0.0), count=2)
        # height of this head's tip against the other heads on its toolhead
        # (mm, + = higher). Heads on one toolhead share its Z, so their tips
        # must be level to print together. Not set: the Printess's touch-off
        # offsets (_HEADS macro) are used where they name this head.
        self.tip_z = config.getfloat("tip_z", None)
        self.camera_crop = config.getfloatlist("camera_crop", None, count=4)
        self.mounted = config.getboolean("mounted", True)
        # a toolhead changed by hand ([toolhead_unit <name>]): usable only
        # while that toolhead is on the carriage
        self.toolhead_unit = config.get("toolhead_unit", None)
        # the toolhead (carriage or lift) that carries this head; default:
        # its toolhead_unit, or the printer's one toolhead
        self.toolhead = config.get("toolhead", None)
        if self.toolhead:
            self.toolhead = self.toolhead.lower()
        self.note = config.get("note", "")
        if self.type in ("syringe",) and not (self.extruder_name or self.manual_stepper):
            raise config.error("[%s]: a syringe head needs extruder: or manual_stepper:" % config.get_name())
        if self.type == "pneumatic" and not self.pressure_pin:
            raise config.error("[%s]: a pneumatic head needs pressure_pin:" % config.get_name())
        if self.type == "valve" and not self.valve_pin:
            raise config.error("[%s]: a valve head needs valve_pin:" % config.get_name())
        if self.type == "mixing" and len(self.mix_steppers) < 2:
            raise config.error("[%s]: a mixing head needs steppers: (two or more)" % config.get_name())
        # state
        self.volume_ul = None        # left in the syringe, None = unknown
        self.loaded_at_mm = 0.0
        self.flow = 1.0
        self.pressure_kpa = 0.0
        self.enabled = True
        self.state = "idle"
        self.ratio = [1.0 / max(1, len(self.mix_steppers))] * len(self.mix_steppers)
        self.rpm = 0.0
        self.ratio_log = []          # (total_ul at change, ratio)
        self.counter = None
        # a person took it off its lift (HEAD_SET_MOUNTED MOUNTED=0): the
        # hardware exists but is not on the printer now
        self.removed = False

    def is_mounted(self):
        """Hardware exists (mounted:), nobody took it off (HEAD_SET_MOUNTED)
        and, for a hand-changed toolhead, it is on the carriage now."""
        if not self.mounted or self.removed:
            return False
        if self.toolhead_unit:
            th = self.printer.lookup_object("toolheads", None)
            unit = getattr(th, "heads", {}).get(self.toolhead_unit) if th else None
            return unit is not None and getattr(unit, "state", None) == "mounted"
        t = self.heads.toolheads.get(self.toolhead)
        return t.is_mounted() if t is not None else True

    def not_mounted_error(self):
        """Why this head can't be used now, as one sentence."""
        if self.removed:
            return ("%s is not mounted: it was taken off (when it is back on: "
                    "HEAD_SET_MOUNTED HEAD=%s MOUNTED=1)" % (self.display_name, self.name))
        if not self.mounted:
            return "%s is not mounted (its config is a template until the hardware exists)" % self.display_name
        return "%s is not mounted (its toolhead is not on the printer)" % self.display_name

    # -- wiring (klippy:connect) --
    def connect(self):
        if self.type == "syringe" and self.mounted and self.manual_stepper:
            self.counter = ManualPlungerCounter(
                self.printer.lookup_object("manual_stepper " + self.manual_stepper),
                self.dispense_direction)
            if self.barrel_diameter is None:
                self.barrel_diameter = 8.66
        elif self.type == "syringe" and self.mounted:
            ext = self.printer.lookup_object(self.extruder_name)
            self.counter = PlungerCounter(self.heads.ext_stepper(self.extruder_name))
            if self.barrel_diameter is None:
                area = getattr(ext, "filament_area", None)
                self.barrel_diameter = 2.0 * math.sqrt(area / math.pi) if area else 8.66
        if self.barrel_diameter is None:
            self.barrel_diameter = 8.66
        if self.barrel_ml and self.volume_ul is None and self.type == "syringe":
            self.volume_ul = None

    def get_status(self, eventtime):
        return self.status(eventtime)

    def ul_per_mm(self):
        return math.pi * ((self.barrel_diameter or 8.66) / 2.0) ** 2  # 12-17: a status query before the ready handler crashed Klipper

    def dispensed_ul(self):
        if self.counter is None:
            return 0.0
        return (self.counter.mm() - self.loaded_at_mm) * self.ul_per_mm()

    def left_ul(self):
        if self.volume_ul is None:
            return None
        return max(0.0, self.volume_ul - self.dispensed_ul())

    def material(self, eventtime):
        if not self.material_group:
            return None
        mats = self.printer.lookup_object("materials", None)
        if mats is None:
            return None
        try:
            grp = mats.get_status(eventtime)["slot_groups"].get(self.material_group)
            return grp["slots"][self.material_slot - 1].get("material")
        except (KeyError, IndexError, TypeError, AttributeError):
            return None

    def ratio_at_tip(self, total_ul):
        """The ratio now leaving the tip: the newest one whose start has had
        the dead volume pushed through behind it."""
        if not self.ratio_log:
            return self.ratio
        # before any change has reached the tip, it gives the ratio the
        # nozzle was first filled with (the last one set before mixing began)
        first = self.ratio_log[0][0]
        at_tip = [r for s, r in self.ratio_log if s <= first + 1e-6][-1]
        for start, r in self.ratio_log:
            if total_ul - start >= self.dead_volume_ul:
                at_tip = r
        return at_tip

    def status(self, eventtime):
        g = self.heads
        st = {
            "name": self.name,
            "display_name": self.display_name,
            "type": self.type,
            "tool": self.tool,
            "mounted": self.is_mounted(),
            "removed": self.removed,
            "toolhead": self.toolhead,
            "toolhead_unit": self.toolhead_unit,
            "material": self.material(eventtime),
            "active": self.name in g.group or self.name == g.active_name(),
            "lead": self.name == g.lead,
            "enabled": self.enabled,
            "state": self.state,
            "flow": round(self.flow, 4),
            "copy_offset": list(self.copy_offset),
            "tip_z": g.tip_z(self),
            "camera_crop": list(self.camera_crop) if self.camera_crop else None,
            "note": self.note,
        }
        if self.type == "syringe":
            left = self.left_ul()
            st.update({
                "extruder": self.extruder_name,
                "barrel_ml": self.barrel_ml,
                "volume_left_ul": None if left is None else round(left, 1),
                "dispensed_ul": round(self.dispensed_ul(), 1),
                "ul_per_mm": round(self.ul_per_mm(), 2),
            })
        if self.type == "pneumatic":
            st.update({"pressure_kpa": self.pressure_kpa,
                       "pressure_max_kpa": self.pressure_max_kpa})
        if self.type == "valve":
            st["valve_pin"] = self.valve_pin
        if self.type == "mixing":
            total = g.mix_total_ul(self)
            st.update({
                "steppers": self.mix_steppers,
                "ratio": [round(r, 4) for r in self.ratio],
                "ratio_at_tip": [round(r, 4) for r in self.ratio_at_tip(total)],
                "dead_volume_ul": self.dead_volume_ul,
                "mixed_ul": round(total, 1),
                "impeller_rpm": self.rpm,
                "impeller_max_rpm": self.impeller_max_rpm,
            })
        return st


class BioHeads:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.heads = {}
        self.order = []
        self.toolheads = {}
        self.toolhead_order = []
        self.active = None
        self.group = []
        self.lead = None
        self.mode = "single"      # single | copy | mix
        self.orig_rd = {}         # extruder name -> rotation distance
        self.counters = {}        # extruder name -> PlungerCounter (shared)
        self.state_file = os.path.expanduser(
            config.get("state_file", "~/printer_data/config/bio_heads_state.cfg"))
        self.printer.register_event_handler("klippy:connect", self._connect)
        gcode = self.printer.lookup_object("gcode")
        self.gcode = gcode
        for cmd in ("HEADS", "HEAD_LOAD", "HEAD_SET", "HEAD_PRIME", "HEAD_PURGE",
                    "HEAD_PULSE", "HEAD_STOP", "HEADS_GROUP", "MIX_RATIO",
                    "HEADS_SET_ACTIVE", "HEADS_Z_CHECK", "HEAD_SET_MOUNTED"):
            gcode.register_command(cmd, getattr(self, "cmd_" + cmd),
                                   desc=getattr(self, "cmd_%s_help" % cmd))

    def add_head(self, config):
        h = BioHead(config, self)
        if h.name in self.heads:
            raise config.error("Duplicate head %s" % h.name)
        self.heads[h.name] = h
        self.order.append(h.name)
        return h

    def add_toolhead(self, config):
        t = BioToolhead.from_config(config)
        if t.name in self.toolheads:
            raise config.error("Duplicate toolhead %s" % t.name)
        self.toolheads[t.name] = t
        self.toolhead_order.append(t.name)
        return t

    def _link_toolheads(self):
        """Put every head on its toolhead; heads that name none go on their
        toolhead_unit's, or on the printer's one toolhead."""
        units = self.printer.lookup_object("toolheads", None)
        for name in self.order:
            h = self.heads[name]
            if h.toolhead is None:
                if h.toolhead_unit:
                    key = h.toolhead_unit.lower()
                    for t in self.toolheads.values():
                        if t.unit == h.toolhead_unit:
                            key = t.name
                            break
                else:
                    key = "main"
                h.toolhead = key
            if h.toolhead not in self.toolheads:
                if h.toolhead == "main" or h.toolhead_unit:
                    unit = h.toolhead_unit
                    u = getattr(units, "heads", {}).get(unit) if (units and unit) else None
                    disp = getattr(u, "display_name", None) or ("Toolhead" if not unit else unit)
                    self.toolheads[h.toolhead] = BioToolhead(self.printer, h.toolhead, disp, None, unit)
                    self.toolhead_order.append(h.toolhead)
                else:
                    raise self.printer.config_error(
                        "[bio_head %s]: toolhead '%s' has no [bio_toolhead %s] section"
                        % (h.name, h.toolhead, h.toolhead))
            t = self.toolheads[h.toolhead]
            if h.name not in t.heads:
                t.heads.append(h.name)

    def together_error(self, names):
        """Why these heads can't print at the same time, or None. Heads on one
        toolhead can; heads on several toolheads only if each toolhead is on
        the printer and has its own carriage."""
        ths = []
        for n in names:
            t = self.heads[n].toolhead
            if t not in ths:
                ths.append(t)
        if len(ths) <= 1:
            return self.level_error(names)
        objs = [self.toolheads[t] for t in ths]
        for t in objs:
            if not t.is_mounted():
                return "%s is not on the printer" % t.display_name
        carriages = [t.carriage for t in objs]
        if any(c is None for c in carriages) or len(set(carriages)) != len(carriages):
            return ("%s are on one carriage: only one of them can print at a time"
                    % " and ".join(t.display_name for t in objs))
        return None

    # -- heights: heads on one toolhead share its Z --
    def tip_z(self, h):
        """Height of h's tip on its toolhead (mm, + = higher), or None.
        tip_z: from the config (HEAD_SET TIP_Z= until a restart), else the
        Printess's touch-off offsets: _HEADS offsets[h][2] is the lift height
        at which h's tip touches the stage, so a bigger one is a lower tip."""
        if getattr(h, "tip_z", None) is not None:
            return round(h.tip_z, 3)
        m = self.printer.lookup_object("gcode_macro _HEADS", None)
        offs = getattr(m, "variables", {}).get("offsets") if m is not None else None
        try:
            return round(-float(offs[h.name][2]), 3)
        except (TypeError, KeyError, IndexError, ValueError, AttributeError):
            return None

    def _below(self, low, high):
        """How far low's tip is under high's (mm), None if unknown."""
        a, b = self.tip_z(low), self.tip_z(high)
        return None if a is None or b is None else round(b - a, 3)

    def _tol(self, h):
        t = self.toolheads.get(h.toolhead)
        return t.z_tolerance if t is not None else 0.1

    def z_notes(self, tname):
        """Plain sentences for heads on toolhead tname whose tips are not
        level (they move together, so one of them sits lower)."""
        t = self.toolheads.get(tname)
        if t is None:
            return []
        hs = [self.heads[n] for n in t.heads if n in self.heads and self.heads[n].is_mounted()
              and self.tip_z(self.heads[n]) is not None]
        if len(hs) < 2:
            return []
        top = max(hs, key=lambda h: self.tip_z(h))
        notes = []
        for h in hs:
            d = self._below(h, top)
            if h is not top and d is not None and d > t.z_tolerance:
                notes.append("%s tip is %.2f mm below %s; they share the %s, so they move up and down together"
                             % (h.display_name, d, top.display_name, t.display_name))
        return notes

    def level_error(self, names):
        """Heads on one toolhead print at one height: refuse tips that are
        not level."""
        hs = [self.heads[n] for n in names if self.tip_z(self.heads[n]) is not None]
        if len(hs) < 2:
            return None
        lo = min(hs, key=lambda h: self.tip_z(h))
        hi = max(hs, key=lambda h: self.tip_z(h))
        d = self._below(lo, hi)
        if d is not None and d > self._tol(lo):
            t = self.toolheads.get(lo.toolhead)
            return ("%s tip is %.2f mm above %s; they share the %s and print at one height. "
                    "Level the tips, then record it (HEAD_SET HEAD=%s TIP_Z=...)"
                    % (hi.display_name, d, lo.display_name, t.display_name if t else lo.toolhead, hi.name))
        return None

    def drag_notes(self, h):
        """Heads on h's toolhead whose tip sits lower than h's: they would
        drag through the print while h prints."""
        t = self.toolheads.get(h.toolhead)
        out = []
        for n in (t.heads if t else []):
            o = self.heads.get(n)
            if o is None or o is h or not o.is_mounted():
                continue
            d = self._below(o, h)
            if d is not None and d > t.z_tolerance:
                out.append("%s tip is %.2f mm below %s and moves with the %s: it would touch the print "
                           "while %s prints. %s, or take it off"
                           % (o.display_name, d, h.display_name, t.display_name, h.display_name, self._level_hint(o)))
        return out

    def _has_macro(self, name):
        return self.printer.lookup_object("gcode_macro " + name, None) is not None

    def _level_hint(self, o):
        # each machine names its own way to level tips (machine differences live in config)
        if self._has_macro("HEAD_OFFSETS_WIZARD"):
            return "Level the tips with HEAD_OFFSETS_WIZARD"
        return "Measure its tip and set it with HEAD_SET HEAD=%s TIP_Z=<mm>" % o.name

    def _lifts_follow(self, names):
        """A syringe group across carriages prints only while the other
        carriages copy the first one (dual_carriage COPY/MIRROR)."""
        cs = sorted(set(str(self.toolheads[self.heads[n].toolhead].carriage) for n in names))
        if len(cs) < 2:
            return True
        dc = self.printer.lookup_object("dual_carriage", None)
        if dc is None:
            return False
        st = dc.get_status()
        return all(st.get("carriage_%s" % c) in ("COPY", "MIRROR") for c in cs[1:])

    # -- helpers --
    def ext_stepper(self, name):
        obj = self.printer.lookup_object(name, None)
        if obj is None:
            obj = self.printer.lookup_object("extruder_stepper " + name)
        es = getattr(obj, "extruder_stepper", None)
        if es is None:
            raise self.printer.config_error("bio_heads: '%s' has no plunger stepper" % name)
        return es

    def counter(self, name):
        if name not in self.counters:
            self.counters[name] = PlungerCounter(self.ext_stepper(name))
        return self.counters[name]

    def _load_state(self):
        """Heads a person took off, from the state file (kept across restarts)."""
        parser = materials_mod.read_state_file(self.state_file, "bio_heads")
        if parser is None:
            return
        for section in parser.sections():
            h = self.heads.get(section.split(None, 1)[-1]) if section.startswith("head ") else None
            if h is None:
                continue
            try:
                removed = parser.getboolean(section, "removed", fallback=False)
            except ValueError:
                continue
            if removed and not h.mounted:
                logging.info("bio_heads: %s is a template (mounted: False); ignoring its removed state", h.name)
                continue
            h.removed = removed

    def _save_state(self):
        parser = configparser.ConfigParser(interpolation=None)
        for name in self.order:
            parser.add_section("head " + name)
            parser.set("head " + name, "removed", str(self.heads[name].removed))
        materials_mod.write_state_file(self.state_file, parser, "bio_heads")

    def _connect(self):
        self._link_toolheads()
        self._load_state()
        for name in self.order:
            h = self.heads[name]
            h.connect()
            if h.counter is not None and h.extruder_name:
                # heads on the same plunger share one counter
                h.counter = self.counter(h.extruder_name)
        for h in self.heads.values():
            for e in ([h.extruder_name] if h.extruder_name else []) + h.mix_steppers:
                if e not in self.orig_rd and h.mounted:
                    self.orig_rd[e] = self.ext_stepper(e).stepper.get_rotation_distance()[0]
        for h in self.heads.values():
            if h.type == "mixing" and h.mounted:
                for e in h.mix_steppers:
                    self.counter(e)
        if self.active is None and self.order:
            self.active = self.order[0]

    def _head(self, gcmd, name=None):
        name = (name or gcmd.get("HEAD", self.active or "")).lower()
        if name not in self.heads:
            raise gcmd.error("Unknown head '%s'. Heads: %s" % (name, ", ".join(self.order)))
        return self.heads[name]

    def _is_extruder(self, name):
        obj = self.printer.lookup_object(name, None)
        return obj is not None and hasattr(obj, "last_position") and hasattr(obj, "trapq")

    def _set_rd(self, ext, factor):
        """Set one plunger's rotation distance for a flow factor, banking
        its volume count first."""
        es = self.ext_stepper(ext)
        self.counter(ext).bank()
        es.stepper.set_rotation_distance(self.orig_rd[ext] / factor)

    def _sync(self, ext, to):
        es = self.ext_stepper(ext)
        self.counter(ext).bank()
        es.sync_to_extruder(to)
        self.counter(ext).bank()

    def _restore(self, ext):
        """A plunger back on its own motion queue at its own rotation distance."""
        own = ext if self._is_extruder(ext) else None
        self._set_rd(ext, 1.0)
        self._sync(ext, own)

    def mix_total_ul(self, h):
        tot = 0.0
        for e in h.mix_steppers:
            if e in self.counters:
                tot += self.counters[e].mm() * h.ul_per_mm()
        return tot

    def _clear_group(self):
        toolhead = self.printer.lookup_object("toolhead")
        toolhead.flush_step_generation()
        exts = set()
        for name in self.group:
            h = self.heads[name]
            if h.extruder_name:
                exts.add(h.extruder_name)
            exts.update(h.mix_steppers)
        for e in exts:
            self._restore(e)
        for name in self.group:
            self.heads[name].state = "idle"
        self.group = []
        self.lead = None
        self.mode = "single"

    def _lead_extruder(self, h):
        return h.extruder_name or h.mix_steppers[0]

    def _apply_group(self):
        """Point every group member's plunger at the lead's extrusion."""
        if self.lead is None:
            for name in self.group:      # a valve group: each valve on or off
                self.heads[name].state = "in group" if self.heads[name].enabled else "off"
            return
        lead = self.heads[self.lead]
        lead_ext = self._lead_extruder(lead)
        toolhead = self.printer.lookup_object("toolhead")
        toolhead.flush_step_generation()
        for name in self.group:
            h = self.heads[name]
            if h.type == "syringe":
                e = h.extruder_name
                if h.enabled and h.flow > 0:
                    self._set_rd(e, h.flow)
                    if e != lead_ext:
                        self._sync(e, lead_ext)
                elif e == lead_ext:
                    self._sync(e, None)
                else:
                    self._sync(e, None)
            elif h.type == "pneumatic":
                self._pressure(h, h.pressure_kpa if h.enabled else 0.0)
            h.state = "printing" if h.enabled else "off"

    def _apply_mix(self, h):
        toolhead = self.printer.lookup_object("toolhead")
        toolhead.flush_step_generation()
        lead_ext = h.mix_steppers[0]
        s = sum(h.ratio)
        for e, r in zip(h.mix_steppers, h.ratio):
            f = r / s if s > 0 else 0.0
            if f * h.flow > 0.001:
                self._set_rd(e, f * h.flow)
                self._sync(e, lead_ext if e != lead_ext else lead_ext)
            else:
                self._sync(e, None)

    def _pressure(self, h, kpa):
        h.pressure_kpa = kpa
        self.gcode.run_script_from_command(
            "SET_PIN PIN=%s VALUE=%.4f" % (h.pressure_pin, min(1.0, kpa / h.pressure_max_kpa)))

    def _extrude(self, h, ul, speed_ul_s, gcmd):
        """Push ul through one head (motion: the plunger moves)."""
        if h.type == "syringe" and h.manual_stepper:
            mm = ul / h.ul_per_mm()
            pos = h.counter.position() + h.dispense_direction * mm
            speed = speed_ul_s / h.ul_per_mm()
            if h.move_macro:
                cmd = "%s POS=%.4f SPEED=%.4f" % (h.move_macro, pos, speed)
            else:
                cmd = "MANUAL_STEPPER STEPPER=%s MOVE=%.4f SPEED=%.4f" % (h.manual_stepper, pos, speed)
            self.gcode.run_script_from_command(cmd)
        elif h.type == "syringe" or h.type == "mixing":
            ext = h.extruder_name or h.mix_steppers[0]
            mm = ul / h.ul_per_mm()
            f = speed_ul_s / h.ul_per_mm() * 60.0
            self.gcode.run_script_from_command(
                "SAVE_GCODE_STATE NAME=_bio_head\n"
                "ACTIVATE_EXTRUDER EXTRUDER=%s\nM83\nG1 E%.4f F%.3f\n"
                "RESTORE_GCODE_STATE NAME=_bio_head" % (ext, mm, f))
            back = self.heads[self.active].extruder_name if self.active else None
            if back and back != ext and self._is_extruder(back):
                self.gcode.run_script_from_command("ACTIVATE_EXTRUDER EXTRUDER=%s" % back)
        elif h.type == "pneumatic":
            secs = ul / max(0.001, speed_ul_s)
            kpa = h.pressure_kpa or h.pressure_max_kpa * 0.5
            self._pressure(h, kpa)
            self.gcode.run_script_from_command("G4 P%d" % int(secs * 1000))
            self._pressure(h, 0.0)
        elif h.type == "valve":
            raise gcmd.error("A valve head is primed with HEAD_PULSE")
        else:
            raise gcmd.error("Head '%s' (%s) does not dispense" % (h.name, h.type))

    def _targets(self, gcmd):
        if gcmd.get_int("GROUP", 0):
            if not self.group:
                raise gcmd.error("No group of heads is active (HEADS_GROUP)")
            return [self.heads[n] for n in self.group if self.heads[n].enabled]
        return [self._head(gcmd)]

    # -- status --
    def active_name(self):
        """The head in use: the one picked last while it is on the printer, else the first head
        of the toolhead that is on the carriage now (a toolhead was changed by hand or docked)."""
        h = self.heads.get(self.active)
        if h is not None and h.is_mounted():
            return self.active
        for t in self.toolhead_order:
            for n in self.toolheads[t].heads:
                if self.heads[n].is_mounted():
                    return n
        return self.active

    def get_status(self, eventtime):
        return {
            "order": list(self.order),
            "active": self.active_name(),
            "group": list(self.group),
            "lead": self.lead,
            "mode": self.mode,
            "heads": {n: self.heads[n].status(eventtime) for n in self.order},
            "toolhead_order": list(self.toolhead_order),
            "toolheads": {t: self.toolheads[t].status(self) for t in self.toolhead_order},
        }

    # -- commands --
    cmd_HEADS_help = "List the heads: type, material, volume left, state"

    def cmd_HEADS(self, gcmd):
        st = self.get_status(self.printer.get_reactor().monotonic())
        lines = ["Heads (active: %s, mode: %s%s)" % (
            st["active"], st["mode"],
            (", group: " + ", ".join(st["group"])) if st["group"] else "")]
        for tn in st["toolhead_order"]:
            t = st["toolheads"][tn]
            tbits = []
            if t["carriage"] is not None:
                tbits.append("carriage %s" % t["carriage"])
            if not t["mounted"]:
                tbits.append("not on the printer")
            elif t["heads"] and all(st["heads"][n].get("removed") for n in t["heads"]):
                tbits.append("nothing on it")
            if t["shares_z"]:
                tbits.append("its heads move up and down together")
            lines.append("%s%s:" % (t["display_name"], (" (" + ", ".join(tbits) + ")") if tbits else ""))
            lines.extend(self._head_lines(st, t["heads"]))
            lines.extend("  ! " + z for z in t["z_notes"])
        gcmd.respond_info("\n".join(lines))

    def _head_lines(self, st, names):
        lines = []
        for n in names:
            h = st["heads"][n]
            bits = [h["type"]]
            if h.get("tool"):
                bits.append(h["tool"])
            if h.get("material"):
                bits.append(str(h["material"]))
            if h.get("volume_left_ul") is not None:
                bits.append("%.0f uL left" % h["volume_left_ul"])
            if h["type"] == "mixing":
                bits.append("ratio " + ":".join("%.0f" % (r * 100) for r in h["ratio"]))
                bits.append("%.0f rpm" % h["impeller_rpm"])
            if h["type"] == "pneumatic":
                bits.append("%.0f kPa" % h["pressure_kpa"])
            if h.get("removed"):
                bits.append("not mounted (taken off)")
            elif not h["mounted"]:
                bits.append("not mounted")
            bits.append(h["state"])
            lines.append("  %s: %s" % (h["display_name"], ", ".join(bits)))
        return lines

    cmd_HEAD_LOAD_help = "Record a loaded syringe. HEAD=<h> VOLUME=<uL> [MATERIAL=<name>]"

    def cmd_HEAD_LOAD(self, gcmd):
        h = self._head(gcmd)
        if h.type != "syringe":
            raise gcmd.error("Only syringe heads are loaded with HEAD_LOAD")
        vol = gcmd.get_float("VOLUME", h.barrel_ml * 1000.0 or None, minval=0.0)
        if h.barrel_ml and vol > h.barrel_ml * 1000.0:
            raise gcmd.error("%.0f uL is more than the %.1f mL barrel" % (vol, h.barrel_ml))
        h.volume_ul = vol
        h.loaded_at_mm = h.counter.mm() if h.counter else 0.0
        h.state = "loaded"
        mat = gcmd.get("MATERIAL", None)
        if mat and h.material_group:
            self.gcode.run_script_from_command(
                "MATERIAL_SET_SLOT GROUP=%s SLOT=%d MATERIAL=%s"
                % (h.material_group, h.material_slot, mat))
        gcmd.respond_info("%s loaded: %.0f uL%s" % (h.display_name, vol,
                                                    (" of " + mat) if mat else ""))

    cmd_HEAD_SET_help = "Set a head's state. HEAD=<h> [VOLUME=<uL left>] [FLOW=<factor>] [PRESSURE=<kPa>] [ENABLE=0|1] [TIP_Z=<mm>]"

    def cmd_HEAD_SET(self, gcmd):
        h = self._head(gcmd)
        vol = gcmd.get_float("VOLUME", None, minval=0.0)
        if vol is not None:
            h.volume_ul = vol
            h.loaded_at_mm = h.counter.mm() if h.counter else 0.0
        flow = gcmd.get_float("FLOW", None, minval=0.0, maxval=5.0)
        if flow is not None:
            h.flow = flow
        en = gcmd.get_int("ENABLE", None, minval=0, maxval=1)
        if en is not None:
            h.enabled = bool(en)
        tip = gcmd.get_float("TIP_Z", None, minval=-50.0, maxval=50.0)
        if tip is not None:
            # measured tip height until a restart; tip_z: in the config keeps it
            h.tip_z = tip
            t = self.toolheads.get(h.toolhead)
            unknown = [self.heads[n].display_name for n in (t.heads if t else [])
                       if n != h.name and n in self.heads and self.tip_z(self.heads[n]) is None]
            if unknown:
                gcmd.respond_info(
                    "%s has no tip height yet, so it isn't compared with %s. "
                    "Set it with HEAD_SET TIP_Z= (0 for the reference tip)"
                    % (", ".join(unknown), h.display_name))
            for z in self.z_notes(h.toolhead):
                gcmd.respond_info(z)
        kpa = gcmd.get_float("PRESSURE", None, minval=0.0)
        if kpa is not None:
            if h.type != "pneumatic":
                raise gcmd.error("Only pneumatic heads have a pressure")
            if kpa > h.pressure_max_kpa:
                raise gcmd.error("%.0f kPa is over this head's %.0f kPa" % (kpa, h.pressure_max_kpa))
            h.pressure_kpa = kpa
            if h.name not in self.group:
                self._pressure(h, 0.0)
                h.pressure_kpa = kpa
        if h.name in self.group and (flow is not None or en is not None or kpa is not None):
            self._apply_group()
        if h.type == "mixing" and flow is not None and self.mode == "mix":
            self._apply_mix(h)

    cmd_HEAD_PRIME_help = "Push a little through a head (or the group) until it flows. HEAD=<h>|GROUP=1 [VOLUME=<uL>] [SPEED=<uL/s>]"

    def cmd_HEAD_PRIME(self, gcmd):
        self._push(gcmd, "prime")

    cmd_HEAD_PURGE_help = "Push old material out of a head (or the group). HEAD=<h>|GROUP=1 [VOLUME=<uL>] [SPEED=<uL/s>]"

    def cmd_HEAD_PURGE(self, gcmd):
        self._push(gcmd, "purge")

    def _push(self, gcmd, what):
        if gcmd.get_int("GROUP", 0) and self.group and self.lead is None:
            raise gcmd.error("The heads printing together are valves: fire them with HEAD_PULSE GROUP=1"
                             " (a valve is not %sd)" % what)
        targets = self._targets(gcmd)
        group_was = (list(self.group), self.lead, self.mode)
        if self.group and not gcmd.get_int("GROUP", 0):
            self._clear_group()
        for h in targets:
            if not h.is_mounted():
                raise gcmd.error(h.not_mounted_error())
        try:
            for h in targets:
                vol = gcmd.get_float("VOLUME", h.prime_ul if what == "prime" else h.purge_ul,
                                     above=0.0, maxval=1000.0)
                left = h.left_ul()
                if left is not None and vol > left:
                    raise gcmd.error("%s has %.0f uL left, less than %.0f" % (h.display_name, left, vol))
                speed = gcmd.get_float("SPEED", min(2.0, h.max_speed_ul_s), above=0.0,
                                       maxval=h.max_speed_ul_s)
                h.state = what + "ing"
                if gcmd.get_int("GROUP", 0):
                    # the group's plungers follow the lead: one push moves all
                    lead = self.heads[self.lead]
                    self._extrude(lead, vol / max(lead.flow, 0.01), speed, gcmd)
                    break
                self._extrude(h, vol, speed, gcmd)
                gcmd.respond_info("%s: %sd %.0f uL" % (h.display_name, what, vol))
        finally:
            for h in targets:
                h.state = "idle"
            if group_was[0] and not gcmd.get_int("GROUP", 0):
                self.group, self.lead, self.mode = group_was
                self._apply_group()
            elif self.group:
                for n in self.group:
                    self.heads[n].state = "printing" if self.heads[n].enabled else "off"

    cmd_HEAD_PULSE_help = "Fire a valve head. HEAD=<h> [COUNT=<n>] [WIDTH_US=<us>]"

    def cmd_HEAD_PULSE(self, gcmd):
        targets = self._targets(gcmd)
        for h in targets:
            if h.type != "valve":
                raise gcmd.error("%s is not a valve head" % h.display_name)
            if not h.is_mounted():
                raise gcmd.error(h.not_mounted_error())
        count = gcmd.get_int("COUNT", 1, minval=1, maxval=100)
        width = gcmd.get_int("WIDTH_US", None, minval=100)
        for h in targets:
            cmd = "START_PULSE_PIN PIN=%s TRIGGER_COUNT=%d" % (h.valve_pin, count)
            if width:
                cmd += " PULSE_WIDTH_US=%d" % width
            self.gcode.run_script_from_command(cmd)
        gcmd.respond_info("%s: %d pulse(s)" % (", ".join(h.display_name for h in targets), count))

    cmd_HEAD_STOP_help = "Stop a head (or ALL=1): pressure off, plunger off the group"

    def cmd_HEAD_STOP(self, gcmd):
        if gcmd.get_int("ALL", 0):
            for h in self.heads.values():
                if h.type == "pneumatic" and h.pressure_pin:
                    self._pressure(h, 0.0)
                if h.type == "mixing" and h.impeller:
                    self._impeller(h, 0.0)
            if self.group:
                self._clear_group()
            gcmd.respond_info("All heads stopped")
            return
        h = self._head(gcmd)
        if h.type == "pneumatic":
            self._pressure(h, 0.0)
        if h.type == "mixing" and h.impeller:
            self._impeller(h, 0.0)
        if h.name in self.group:
            h.enabled = False
            self._apply_group()
        h.state = "off" if h.name in self.group else "idle"
        gcmd.respond_info("%s stopped" % h.display_name)

    cmd_HEADS_GROUP_help = "Print with several heads at once. HEADS=a,b,... [LEAD=a] | TOOLHEAD=<t> | CLEAR=1"

    def _toolhead_heads(self, gcmd, tname):
        tname = tname.strip().lower()
        if tname not in self.toolheads:
            raise gcmd.error("Unknown toolhead '%s'. Toolheads: %s" % (tname, ", ".join(self.toolhead_order)))
        t = self.toolheads[tname]
        if not t.is_mounted():
            raise gcmd.error("%s is not on the printer: put it on the carriage first" % t.display_name)
        names = [n for n in t.heads
                 if self.heads[n].type in ("syringe", "pneumatic", "valve") and self.heads[n].is_mounted()
                 and not (self.heads[n].type == "syringe" and not self.heads[n].extruder_name)]
        valves = [n for n in names if self.heads[n].type == "valve"]
        if valves and len(valves) != len(names):
            # a toolhead with valves and syringes: its valves print together
            names = valves
        if len(names) < 2:
            raise gcmd.error("%s has %s head that can print in a group"
                             % (t.display_name, "one" if names else "no"))
        return names

    def cmd_HEADS_GROUP(self, gcmd):
        tname = gcmd.get("TOOLHEAD", "")
        if gcmd.get_int("CLEAR", 0) or not (gcmd.get("HEADS", "").strip() or tname.strip()):
            if self.group:
                self._clear_group()
            if not gcmd.get_int("CLEAR", 0):
                gcmd.respond_info("No group: one head prints")
            return
        if gcmd.get("HEADS", "").strip():
            names = [n.strip().lower() for n in gcmd.get("HEADS").split(",") if n.strip()]
        else:
            names = self._toolhead_heads(gcmd, tname)
        for n in names:
            if n not in self.heads:
                raise gcmd.error("Unknown head '%s'" % n)
            h = self.heads[n]
            if h.type not in ("syringe", "pneumatic", "valve"):
                raise gcmd.error("%s (%s) can't print in a group" % (h.display_name, h.type))
            if not h.is_mounted():
                raise gcmd.error(h.not_mounted_error())
            if h.type == "syringe" and not h.extruder_name:
                raise gcmd.error("%s's plunger can't follow printing moves (not an extruder)" % h.display_name)
        valves = [n for n in names if self.heads[n].type == "valve"]
        if valves and len(valves) != len(names):
            raise gcmd.error("A group is all valves or all syringes/pneumatic heads, not both")
        why = self.together_error(names)
        if why:
            raise gcmd.error("These heads can't print at the same time: %s" % why)
        if not valves and not self._lifts_follow(names):
            raise gcmd.error(
                "%s are on separate lifts: the other lifts must follow the first one, each at its own "
                "needle height, before they print together.%s"
                % (" and ".join(self.heads[n].display_name for n in names),
                   " Use HEADS_COPY ON=1" if self._has_macro("HEADS_COPY") else ""))
        if valves:
            # valves on one carriage (a multi-valve head): HEAD_PULSE GROUP=1
            # fires every enabled one, each prints at its own nozzle
            if self.group:
                self._clear_group()
            if self.mode == "mix":
                self._end_mix()
            self.group, self.lead, self.mode = names, None, "valves"
            self.active = names[0]
            for n in names:
                self.heads[n].enabled = True
                self.heads[n].state = "in group"
            gcmd.respond_info("Valve group: %s" % ", ".join(names))
            return
        exts = [self.heads[n].extruder_name for n in names if self.heads[n].extruder_name]
        if len(set(exts)) != len(exts):
            raise gcmd.error("Two heads in the group share a plunger")
        lead = gcmd.get("LEAD", names[0]).lower()
        if lead not in names:
            raise gcmd.error("LEAD must be one of the group")
        if self.heads[lead].type != "syringe":
            raise gcmd.error("The lead head must be a syringe (its plunger sets the pace)")
        if self.group:
            self._clear_group()
        if self.mode == "mix":
            self._end_mix()
        self.group, self.lead, self.mode = names, lead, "copy"
        for n in names:
            self.heads[n].enabled = True
        self._apply_group()
        self.gcode.run_script_from_command(
            "ACTIVATE_EXTRUDER EXTRUDER=%s" % self.heads[lead].extruder_name)
        self.active = lead
        gcmd.respond_info("Group: %s (lead %s)" % (", ".join(names), lead))

    def _impeller(self, h, rpm):
        h.rpm = rpm
        if h.impeller:
            self.gcode.run_script_from_command(
                "SET_FAN_SPEED FAN=%s SPEED=%.4f" % (h.impeller, min(1.0, rpm / h.impeller_max_rpm)))

    def _end_mix(self):
        for h in self.heads.values():
            if h.type == "mixing":
                for e in h.mix_steppers:
                    self._restore(e)
        self.mode = "single"

    cmd_MIX_RATIO_help = "Mixing head: RATIO=a:b[:c] between its syringes, [RPM=<impeller>] [PURGE=1: push the dead volume through at the new ratio] [OFF=1]"

    def cmd_MIX_RATIO(self, gcmd):
        h = self._head(gcmd)
        if h.type != "mixing":
            raise gcmd.error("%s is not a mixing head" % h.display_name)
        if not h.is_mounted():
            raise gcmd.error("%s is not mounted (its config is a template until the hardware exists)"
                             % h.display_name)
        if gcmd.get_int("OFF", 0):
            self._impeller(h, 0.0)
            self._end_mix()
            gcmd.respond_info("%s off" % h.display_name)
            return
        r = gcmd.get("RATIO", None)
        if r is not None:
            try:
                vals = [float(v) for v in r.replace(",", ":").split(":")]
            except ValueError:
                raise gcmd.error("RATIO is numbers like 70:30")
            if len(vals) != len(h.mix_steppers) or min(vals) < 0 or sum(vals) <= 0:
                raise gcmd.error("RATIO needs %d non-negative numbers" % len(h.mix_steppers))
            s = sum(vals)
            h.ratio = [v / s for v in vals]
        rpm = gcmd.get_float("RPM", None, minval=0.0)
        if rpm is not None:
            if rpm > h.impeller_max_rpm:
                raise gcmd.error("%.0f rpm is over the impeller's %.0f" % (rpm, h.impeller_max_rpm))
            self._impeller(h, rpm)
        if self.group:
            self._clear_group()
        self.mode = "mix"
        self.active = h.name
        self._apply_mix(h)
        self.gcode.run_script_from_command("ACTIVATE_EXTRUDER EXTRUDER=%s" % h.mix_steppers[0])
        if not h.ratio_log or h.ratio_log[-1][1] != h.ratio:
            h.ratio_log.append((self.mix_total_ul(h), list(h.ratio)))
            h.ratio_log = h.ratio_log[-50:]
        h.state = "mixing"
        if gcmd.get_int("PURGE", 0) and h.dead_volume_ul > 0:
            self._extrude(h, h.dead_volume_ul, gcmd.get_float("SPEED", 1.0, above=0.0), gcmd)
        gcmd.respond_info("%s: ratio %s, impeller %.0f rpm" % (
            h.display_name, ":".join("%.0f" % (x * 100) for x in h.ratio), h.rpm))

    cmd_HEADS_Z_CHECK_help = "Before a head prints: warn (refuse during a print) if another head on its lift sits lower. HEAD=<h>"

    def cmd_HEADS_Z_CHECK(self, gcmd):
        h = self._head(gcmd)
        notes = self.drag_notes(h)
        if not notes:
            return
        ps = self.printer.lookup_object("print_stats", None)
        state = ps.get_status(self.printer.get_reactor().monotonic()).get("state") if ps else ""
        if state in ("printing", "paused"):
            raise gcmd.error("%s can't print: %s. Nothing was changed." % (h.display_name, "; ".join(notes)))
        for n in notes:
            gcmd.respond_raw("!! Warning: %s." % n)

    cmd_HEAD_SET_MOUNTED_help = ("A person took a head off its lift (MOUNTED=0) or put it back (MOUNTED=1). "
                                 "Moves nothing; kept across restarts. HEAD=<h> MOUNTED=0|1")

    def cmd_HEAD_SET_MOUNTED(self, gcmd):
        h = self._head(gcmd)
        on = gcmd.get_int("MOUNTED", minval=0, maxval=1)
        if on and not h.mounted:
            raise gcmd.error("%s's config says its hardware isn't there (mounted: False): set mounted: True "
                             "in its [bio_head %s] section first" % (h.display_name, h.name))
        if not on and h.name in self.group:
            raise gcmd.error("%s is printing in the group: end the group first (HEADS_GROUP CLEAR=1)"
                             % h.display_name)
        ps = self.printer.lookup_object("print_stats", None)
        state = ps.get_status(self.printer.get_reactor().monotonic()).get("state") if ps else ""
        if state == "printing":
            raise gcmd.error("A print is running: mark %s %s after it" % (h.display_name,
                                                                       "mounted" if on else "removed"))
        was = h.removed
        h.removed = not on
        try:
            self._save_state()
        except OSError as e:
            h.removed = was
            raise gcmd.error("Unable to save the heads state (%s): nothing changed" % e)
        if on and not h.is_mounted():
            gcmd.respond_info("%s marked mounted, but its toolhead is not on the printer" % h.display_name)
        elif on:
            gcmd.respond_info("%s marked mounted" % h.display_name)
        else:
            gcmd.respond_info("%s marked not mounted (taken off). Nothing moved." % h.display_name)

    cmd_HEADS_SET_ACTIVE_help = "Record the head in use (the T macros call this)"

    def cmd_HEADS_SET_ACTIVE(self, gcmd):
        h = self._head(gcmd)
        if self.group:
            self._clear_group()
        if self.mode == "mix" and h.type != "mixing":
            self._end_mix()
        self.active = h.name


def load_config(config):
    return BioHeads(config)


def load_config_prefix(config):
    heads = config.get_printer().lookup_object("bio_heads", None)
    if heads is None:
        heads = config.get_printer().load_object(config, "bio_heads")
    return heads.add_head(config)


def load_toolhead_prefix(config):
    heads = config.get_printer().lookup_object("bio_heads", None)
    if heads is None:
        heads = config.get_printer().load_object(config, "bio_heads")
    return heads.add_toolhead(config)
