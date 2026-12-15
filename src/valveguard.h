#ifndef __VALVEGUARD_H
#define __VALVEGUARD_H
// Solenoid valve guard hooks

#include "autoconf.h" // CONFIG_VALVE_GUARD
#include <stdint.h> // uint32_t

#if CONFIG_VALVE_GUARD
int valve_guard_is_valve_pin(uint32_t pin);
void valve_guard_check_pin(uint32_t pin);
void valve_guard_unlock(int on);
#else
static inline int valve_guard_is_valve_pin(uint32_t pin) { return 0; }
static inline void valve_guard_check_pin(uint32_t pin) { }
static inline void valve_guard_unlock(int on) { }
#endif

#endif // valveguard.h
