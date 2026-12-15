# Dedicated pulse train output pin handling


class MCU_pulse_pin:
    def __init__(
        self,
        pin_params,
        start_value,
        shutdown_value,
        max_triggers_per_sec,
        spike_hold=None,
        valve=False,
    ):
        self._mcu = pin_params["chip"]
        self._pin = pin_params["pin"]
        self._invert = pin_params["invert"]
        self._oid = self._mcu.create_oid()
        self._mcu.register_config_callback(self._build_config)
        self._last_clock = 0
        self._start_cmd = self._stop_cmd = None
        self._pulse_value = 1 ^ self._invert
        self._start_value = (not not start_value) ^ self._invert
        self._shutdown_value = (not not shutdown_value) ^ self._invert
        self._max_triggers_per_sec = max_triggers_per_sec
        # (spike_us, hold_duty, hold_cycle_us) or None for plain pulses
        self._spike_hold = spike_hold
        self._valve = valve
        self._guard = None
        self._cost_ticks = 0
        self._computed_max_triggers_per_sec = 0.0
        self._clock_freq = 0

    def get_mcu(self):
        return self._mcu

    def get_max_triggers_per_sec(self):
        return self._computed_max_triggers_per_sec

    def _check_valve_guard(self):
        # Refuse to run unless the MCU firmware enforces the valve limits
        # itself, then check the configuration against those limits.
        mcu = self._mcu
        error = mcu.get_printer().config_error
        consts = mcu.get_constants()
        if not consts.get("VALVE_GUARD"):
            raise error(
                "pulse_pin 'valve' requires MCU '%s' to run firmware built"
                " with the valve guard (CONFIG_VALVE_GUARD)" % (mcu.get_name(),)
            )
        self._guard = g = {
            "max_spike_us": int(consts["VALVE_GUARD_MAX_SPIKE_US"]),
            "max_hold_percent": int(consts["VALVE_GUARD_MAX_HOLD_PERCENT"]),
            "budget_permille": int(consts["VALVE_GUARD_BUDGET_PERMILLE"]),
            "budget_window_s": int(consts["VALVE_GUARD_BUDGET_WINDOW_S"]),
            "max_train_s": int(consts["VALVE_GUARD_MAX_TRAIN_S"]),
        }
        if self._invert or self._shutdown_value:
            raise error(
                "pulse_pin 'valve' requires an active high pin"
                " (no '!' and shutdown_value 0)"
            )
        spike_us, hold_duty, hold_cycle_us = self._spike_hold
        if spike_us > g["max_spike_us"]:
            raise error(
                "spike_us %d is above the MCU firmware limit of %d"
                % (spike_us, g["max_spike_us"])
            )
        if hold_duty * 100.0 > g["max_hold_percent"]:
            raise error(
                "hold_duty %.3f is above the MCU firmware limit of %.3f"
                % (hold_duty, g["max_hold_percent"] / 100.0)
            )

    def _pulse_cost_ticks(self, width_ticks):
        # Same arithmetic as pulse_cost() in the firmware
        spike_ticks, hold_on, hold_off = self._hold_ticks
        if spike_ticks >= width_ticks:
            return width_ticks
        return spike_ticks + (width_ticks - spike_ticks) * hold_on // (
            hold_on + hold_off
        )

    def _check_valve_train(self, width_ticks, period_ticks, trigger_count):
        # Mirror the firmware train and coil budget limits so a mistake is a
        # G-code error rather than an MCU shutdown.
        g = self._guard
        clk = self._clock_freq
        max_pulses = (
            min(g["max_train_s"] * clk // period_ticks, 0xFFFFFFFF) or 1
        )
        if trigger_count > max_pulses:
            raise self._mcu.get_printer().command_error(
                "TRIGGER_COUNT exceeds the MCU firmware train limit of %d"
                " pulses (%d s at this rate)" % (max_pulses, g["max_train_s"])
            )
        count = trigger_count or max_pulses
        cost = self._pulse_cost_ticks(width_ticks)
        refill = clk * g["budget_permille"] // 1000
        cap = refill * g["budget_window_s"]
        # Coil budget left over from a pulse train after count pulses
        net = max(0, cost - refill * period_ticks // clk)
        used = cost + (count - 1) * net
        if cost > cap or used > cap:
            raise self._mcu.get_printer().command_error(
                "Pulse train exceeds the coil budget of the MCU firmware"
                " (%.1f%% sustained, %d s burst); lower PULSE_WIDTH_US,"
                " TRIGGERS_PER_SEC or TRIGGER_COUNT"
                % (g["budget_permille"] / 10.0, g["budget_window_s"])
            )

    def _build_config(self):
        if self._valve:
            self._check_valve_guard()
        cmd_queue = self._mcu.alloc_command_queue()
        curtime = self._mcu.get_printer().get_reactor().monotonic()
        printtime = self._mcu.estimated_print_time(curtime)
        self._last_clock = self._mcu.print_time_to_clock(printtime + 0.200)
        self._mcu.add_config_cmd(
            "config_pulse_out oid=%d pin=%s value=%d default_value=%d"
            % (
                self._oid,
                self._pin,
                self._pulse_value,
                self._shutdown_value,
            )
        )
        if self._spike_hold is not None:
            self._add_hold_config()
        self._mcu.add_config_cmd(
            "stop_pulse_out oid=%d" % (self._oid,), on_restart=True
        )
        if not self._valve:
            # A guarded valve pin is reserved for config_pulse_out, which
            # already starts it at the off level
            self._mcu.add_config_cmd(
                "set_digital_out pin=%s value=%d"
                % (self._pin, self._start_value),
                is_init=True,
            )
        self._start_cmd = self._mcu.lookup_command(
            "start_pulse_out oid=%c clock=%u width_ticks=%u"
            " period_ticks=%u count=%u",
            cq=cmd_queue,
        )
        self._stop_cmd = self._mcu.lookup_command(
            "stop_pulse_out oid=%c", cq=cmd_queue
        )
        self._clock_freq = int(self._mcu.get_constant_float("CLOCK_FREQ") + 0.5)
        if self._valve:
            ticks = self._hold_ticks
            hold_pct = ticks[1] * 100.0 / (ticks[1] + ticks[2])
            if hold_pct > self._guard["max_hold_percent"]:
                raise self._mcu.get_printer().config_error(
                    "hold_duty rounds to %.1f%%, above the MCU firmware limit"
                    " of %d%%" % (hold_pct, self._guard["max_hold_percent"])
                )
        if self._max_triggers_per_sec is None:
            # Cap default pulse rate so low-end MCUs fail fast before jitter.
            self._computed_max_triggers_per_sec = max(
                1.0, float(self._clock_freq) / 20000.0
            )
        else:
            self._computed_max_triggers_per_sec = self._max_triggers_per_sec

    def _add_hold_config(self):
        spike_us, hold_duty, hold_cycle_us = self._spike_hold
        spike_ticks = self._mcu.seconds_to_clock(spike_us / 1000000.0)
        cycle_ticks = self._mcu.seconds_to_clock(hold_cycle_us / 1000000.0)
        hold_on_ticks = int(cycle_ticks * hold_duty + 0.5)
        hold_off_ticks = cycle_ticks - hold_on_ticks
        self._hold_ticks = (spike_ticks, hold_on_ticks, hold_off_ticks)
        if hold_on_ticks < 1 or hold_off_ticks < 1:
            raise self._mcu.get_printer().config_error(
                "hold_duty %.3f is too close to 0 or 1 for hold_cycle_us %d"
                % (hold_duty, hold_cycle_us)
            )
        self._mcu.add_config_cmd(
            "config_pulse_out_hold oid=%d spike_ticks=%d hold_on_ticks=%d"
            " hold_off_ticks=%d"
            % (self._oid, spike_ticks, hold_on_ticks, hold_off_ticks)
        )

    def start_pulses(
        self, print_time, pulse_width_us, triggers_per_sec, trigger_count
    ):
        if self._start_cmd is None:
            raise self._mcu.get_printer().command_error(
                "Pulse pin command interface is not initialized"
            )
        if pulse_width_us < 100:
            raise self._mcu.get_printer().command_error(
                "PULSE_WIDTH_US must be at least 100"
            )
        if triggers_per_sec > self._computed_max_triggers_per_sec:
            raise self._mcu.get_printer().command_error(
                "TRIGGERS_PER_SEC exceeds supported limit (%.1f)"
                % (self._computed_max_triggers_per_sec,)
            )
        width_ticks = int(
            (pulse_width_us * self._clock_freq + 999999) // 1000000
        )
        period_ticks = self._mcu.seconds_to_clock(1.0 / triggers_per_sec)
        if period_ticks <= width_ticks:
            raise self._mcu.get_printer().command_error(
                "Pulse period must be greater than pulse width"
            )
        if width_ticks > period_ticks // 10:
            raise self._mcu.get_printer().command_error(
                "Pulse duty cycle exceeds 10%"
            )
        if self._valve:
            self._check_valve_train(width_ticks, period_ticks, trigger_count)
        clock = self._mcu.print_time_to_clock(print_time)
        self._start_cmd.send(
            [self._oid, clock, width_ticks, period_ticks, trigger_count],
            minclock=self._last_clock,
            reqclock=clock,
        )
        self._last_clock = clock

    def stop_pulses(self):
        if self._stop_cmd is None:
            raise self._mcu.get_printer().command_error(
                "Pulse pin command interface is not initialized"
            )
        self._stop_cmd.send([self._oid])


class PrinterPulsePin:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.last_print_time = 0.0
        self.last_pulse_width_us = config.getint(
            "pulse_width_us", 100, minval=100
        )
        self.last_triggers_per_sec = config.getfloat(
            "triggers_per_sec", 1.0, above=0.0
        )
        self.last_trigger_count = config.getint("trigger_count", 1, minval=0)
        self.max_pulse_width_us = config.getint(
            "max_pulse_width_us", None, minval=100
        )
        self.max_trigger_count = config.getint(
            "max_trigger_count", None, minval=1
        )
        if (
            self.max_pulse_width_us is not None
            and self.last_pulse_width_us > self.max_pulse_width_us
        ):
            raise config.error("pulse_width_us is above max_pulse_width_us")
        if self.max_trigger_count is not None and not (
            1 <= self.last_trigger_count <= self.max_trigger_count
        ):
            raise config.error(
                "trigger_count must be between 1 and max_trigger_count"
            )
        start_value = config.getint("value", 0, minval=0, maxval=1)
        shutdown_value = config.getint("shutdown_value", 0, minval=0, maxval=1)
        max_triggers_per_sec = config.getfloat(
            "max_triggers_per_sec", None, above=0.0
        )
        spike_us = config.getint("spike_us", None, minval=1)
        hold_duty = config.getfloat("hold_duty", None, above=0.0, below=1.0)
        hold_cycle_us = config.getint("hold_cycle_us", 100, minval=20)
        spike_hold = None
        if spike_us is not None:
            if hold_duty is None:
                raise config.error("hold_duty must be set with spike_us")
            spike_hold = (spike_us, hold_duty, hold_cycle_us)
        elif hold_duty is not None:
            raise config.error("hold_duty requires spike_us")
        valve = config.getboolean("valve", False)
        if valve and spike_hold is None:
            raise config.error("valve requires spike_us and hold_duty")
        ppins = self.printer.lookup_object("pins")
        pin_params = ppins.lookup_pin(config.get("pin"), can_invert=True)
        self.mcu_pin = MCU_pulse_pin(
            pin_params,
            start_value,
            shutdown_value,
            max_triggers_per_sec,
            spike_hold,
            valve,
        )
        pin_name = config.get_name().split()[1]
        gcode = self.printer.lookup_object("gcode")
        gcode.register_mux_command(
            "START_PULSE_PIN",
            "PIN",
            pin_name,
            self.cmd_START_PULSE_PIN,
            desc=self.cmd_START_PULSE_PIN_help,
        )
        gcode.register_mux_command(
            "STOP_PULSE_PIN",
            "PIN",
            pin_name,
            self.cmd_STOP_PULSE_PIN,
            desc=self.cmd_STOP_PULSE_PIN_help,
        )

    def get_status(self, eventtime):
        return {
            "pulse_width_us": self.last_pulse_width_us,
            "triggers_per_sec": self.last_triggers_per_sec,
            "trigger_count": self.last_trigger_count,
            "last_print_time": self.last_print_time,
            "max_triggers_per_sec": self.mcu_pin.get_max_triggers_per_sec(),
        }

    def _start_pulse_pin(
        self, print_time, pulse_width_us, triggers_per_sec, trigger_count
    ):
        min_sched_time = self.mcu_pin.get_mcu().min_schedule_time()
        print_time = max(print_time, self.last_print_time + min_sched_time)
        self.mcu_pin.start_pulses(
            print_time, pulse_width_us, triggers_per_sec, trigger_count
        )
        self.last_print_time = print_time
        self.last_pulse_width_us = pulse_width_us
        self.last_triggers_per_sec = triggers_per_sec
        self.last_trigger_count = trigger_count

    cmd_START_PULSE_PIN_help = "Start a configurable pulse train on a pin"

    def cmd_START_PULSE_PIN(self, gcmd):
        pulse_width_us = gcmd.get_int(
            "PULSE_WIDTH_US", self.last_pulse_width_us, minval=100
        )
        triggers_per_sec = gcmd.get_float(
            "TRIGGERS_PER_SEC", self.last_triggers_per_sec, above=0.0
        )
        trigger_count = gcmd.get_int(
            "TRIGGER_COUNT", self.last_trigger_count, minval=0
        )
        if (
            self.max_pulse_width_us is not None
            and pulse_width_us > self.max_pulse_width_us
        ):
            raise gcmd.error(
                "PULSE_WIDTH_US exceeds max_pulse_width_us (%d)"
                % (self.max_pulse_width_us,)
            )
        if self.max_trigger_count is not None and not (
            1 <= trigger_count <= self.max_trigger_count
        ):
            raise gcmd.error(
                "TRIGGER_COUNT must be between 1 and max_trigger_count (%d)"
                % (self.max_trigger_count,)
            )
        toolhead = self.printer.lookup_object("toolhead")
        toolhead.register_lookahead_callback(
            lambda print_time: self._start_pulse_pin(
                print_time,
                pulse_width_us,
                triggers_per_sec,
                trigger_count,
            )
        )

    cmd_STOP_PULSE_PIN_help = "Stop an active pulse train on a pin"

    def cmd_STOP_PULSE_PIN(self, gcmd):
        self.mcu_pin.stop_pulses()
        self.last_trigger_count = 0


def load_config_prefix(config):
    return PrinterPulsePin(config)
