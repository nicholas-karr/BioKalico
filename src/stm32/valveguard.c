// Solenoid valve guard for the SIAT 4385302A board
//
// This file may be distributed under the terms of the GNU GPLv3 license.

#include "command.h" // DECL_CONSTANT
#include "internal.h" // GPIO
#include "sched.h" // shutdown
#include "valveguard.h" // valve_guard_check_pin

// The four solenoid outputs, channel 1 to 4
static const uint32_t valve_pins[] = {
    GPIO('C', 12), GPIO('C', 11), GPIO('C', 10), GPIO('A', 15),
};
static uint8_t unlocked;

int
valve_guard_is_valve_pin(uint32_t pin)
{
    uint8_t i;
    for (i = 0; i < ARRAY_SIZE(valve_pins); i++)
        if (valve_pins[i] == pin)
            return 1;
    return 0;
}

// Only the pulse output module unlocks the pins, around its own setup
void
valve_guard_unlock(int on)
{
    unlocked = !!on;
}

void
valve_guard_check_pin(uint32_t pin)
{
    if (!unlocked && valve_guard_is_valve_pin(pin))
        shutdown("Solenoid pin is reserved for pulse_pin");
}

DECL_CONSTANT("VALVE_GUARD", 1);
DECL_CONSTANT("VALVE_GUARD_MAX_SPIKE_US", CONFIG_VALVE_GUARD_MAX_SPIKE_US);
DECL_CONSTANT("VALVE_GUARD_MAX_HOLD_PERCENT",
              CONFIG_VALVE_GUARD_MAX_HOLD_PERCENT);
DECL_CONSTANT("VALVE_GUARD_BUDGET_PERMILLE",
              CONFIG_VALVE_GUARD_BUDGET_PERMILLE);
DECL_CONSTANT("VALVE_GUARD_BUDGET_WINDOW_S",
              CONFIG_VALVE_GUARD_BUDGET_WINDOW_S);
DECL_CONSTANT("VALVE_GUARD_MAX_TRAIN_S", CONFIG_VALVE_GUARD_MAX_TRAIN_S);
