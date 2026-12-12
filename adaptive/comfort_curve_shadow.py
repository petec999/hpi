"""Read-only comfort curve shadow evaluator.

Consumes externally qualified, complete 5-minute windows. No HA connection,
runtime hooks, configuration changes or actuator interfaces. A result is a
candidate for review, never a setpoint command. Unknown evidence fails closed.
"""
from math import isfinite

STEP_S = 300
WINDOWS = 12
ROOM_TARGET_C = 20.0
ROOM_FLOOR_C = 19.5
MAX_CORRECTION_K = 1.0
REQUIRED = (
    "room_confirmed", "hardware_confirmed", "energy_confirmed",
    "aux_clear", "gains_screened", "defrost_recovered",
    "active_co", "native_target_confirmed",
)


def numeric(value):
    return type(value) in (int, float) and isfinite(value)


def evaluate(rows, now, upper_limit_c):
    """Evaluate the last 60 minutes; all times are UTC epoch seconds.

    Each row describes a closed interval ending at 'at'. room is the last
    confirmed room reading; room_max is the maximum confirmed value in the
    interval. two and twi are water temperature means. native is the confirmed
    native curve target, not a previously proposed target. outdoor is the
    validated external curve sensor (TAO is not interchangeable).
    'room_confirmed' requires actual device evidence of availability, not
    simply a successful HA read of a cached state; a long unchanged value is
    not itself a fault. 'gains_screened' means the interval passed the caller's
    screen for known gains and auxiliary heating, not proof of no occupants.
    The caller must qualify every window and discard restarts and gaps.
    Wind/PV are context only until independently validated.
    """
    def result(reason, candidate=None, **extra):
        return dict(version="0.1", diagnostic_only=True,
                    write_authorized=False,
                    status="review_only" if candidate is not None else "hold",
                    reason=reason, candidate_curve_c=candidate, **extra)

    if not numeric(now) or not numeric(upper_limit_c):
        return result("invalid_limits")
    if not isinstance(rows, (list, tuple)) or len(rows) < WINDOWS:
        return result("insufficient_history")
    w = rows[-WINDOWS:]
    fields = ("at", "room", "room_max", "two", "twi", "native", "outdoor")
    if any(not isinstance(r, dict) or any(not numeric(r.get(k)) for k in fields)
           for r in w):
        return result("missing_or_invalid_measurement")
    if any(abs((b["at"] - a["at"]) - STEP_S) > 0.001
           for a, b in zip(w, w[1:])) or not 0 <= now-w[-1]["at"] <= 600:
        return result("gap_or_stale_window")
    for flag in REQUIRED:
        if any(r.get(flag) is not True for r in w):
            return result("unconfirmed_" + flag)
    if any(r.get("owner") != "auto" for r in w):
        return result("wrong_owner")
    if any(not (-10 <= r["room"] <= r["room_max"] <= 45 and
                6 <= r["native"] <= 65 and
                -10 <= r["two"] <= 80 and -10 <= r["twi"] <= 80 and
                -50 <= r["outdoor"] <= 50) for r in w):
        return result("measurement_out_of_range")
    base = w[-1]["native"]
    band = w[-1].get("band")
    if (not isinstance(band, str) or not band or
            any(r.get("band") != band or abs(r["native"]-base) > 0.1
                for r in w) or
            max(r["outdoor"] for r in w)-min(r["outdoor"] for r in w) > 1):
        return result("changing_curve_context")
    if max(r["room_max"] for r in w) > ROOM_FLOOR_C:
        return result("comfort_deficit_not_persistent")
    trend = (w[-1]["room"]-w[0]["room"])*3600/(w[-1]["at"]-w[0]["at"])
    if trend > 0.15:
        return result("room_already_recovering", trend_k_h=round(trend, 3))
    reached = sum(r["two"] >= r["native"]-0.5 for r in w)
    if reached < 10 or w[-1]["two"] < base-0.5:
        return result("water_target_not_sustained", reached_windows=reached)
    proposed = base + MAX_CORRECTION_K
    if not 25 <= base <= 45 or proposed > min(45, upper_limit_c):
        return result("curve_bound")
    return result("persistent_comfort_deficit_with_water_target_met",
                  candidate=proposed, base_curve_c=base,
                  offset_k=MAX_CORRECTION_K, windows=WINDOWS,
                  trend_k_h=round(trend, 3), reached_windows=reached,
                  weather_compensation_calibrated=False)
