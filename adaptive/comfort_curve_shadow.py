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



# Shadow sensitivity only. These are research bounds, not active freshness
# thresholds or proof that a silent battery sensor is still connected.
EVENT_AGE_LIMITS_S = (7200, 21600)
EVENT_REPORT_BASES = ("ha_last_reported", "recorder_state_change")


def _event_row(row, limit):
    if row.get("room_confirmed") is True:
        return dict(row), False, None
    if row.get("room_event_driven") is not True:
        return None, False, "event_reporting_unconfirmed"
    if row.get("room_available") is not True or row.get("room_source_continuous") is not True:
        return None, False, "room_availability_or_continuity_unconfirmed"
    if row.get("room_report_basis") not in EVENT_REPORT_BASES:
        return None, False, "original_report_unconfirmed"
    stamp, value, at, room = (row.get(k) for k in
                              ("room_report_at", "room_report_value", "at", "room"))
    if not all(numeric(v) for v in (stamp, value, at, room)):
        return None, False, "invalid_event_evidence"
    if not 0 <= at-stamp <= limit or abs(value-room) > 0.1:
        return None, False, "event_too_old_or_inconsistent"
    # Private copy for a counterfactual evaluator only. This never updates
    # upstream quality flags, the actual comfort guard, or the input rows.
    copy = dict(row, room_confirmed=True)
    return copy, True, None


def evaluate_event_sensitivity(rows, now, upper_limit_c):
    """Report strict and explicitly provisional held-state comparisons.

    The caller must supply real, non-restored report/state-change timestamps
    with the corresponding temperature, and positively establish continuity
    of the sensor source. HA polling, sibling reports and repeated statistics
    do not reset the temperature timestamp. Unchanged temperatures alone
    establish neither disconnection nor continued availability.
    """
    strict = evaluate(rows, now, upper_limit_c)
    variants = []
    for limit in EVENT_AGE_LIMITS_S:
        item = dict(max_report_age_s=limit, status="hold",
                    reason="insufficient_history", provisional_windows=0,
                    hypothetical_curve_c=None, candidate_curve_c=None,
                    diagnostic_only=True, write_authorized=False)
        if isinstance(rows, (list, tuple)) and len(rows) >= WINDOWS:
            w = rows[-WINDOWS:]
            if not all(isinstance(r, dict) for r in w):
                item["reason"] = "invalid_window"
            else:
                copies = []
                for row in w:
                    copy, provisional, error = _event_row(row, limit)
                    if error:
                        item["reason"] = error
                        break
                    copies.append(copy)
                    item["provisional_windows"] += int(provisional)
                else:
                    outcome = evaluate(copies, now, upper_limit_c)
                    item["reason"] = outcome["reason"]
                    if outcome["status"] == "review_only":
                        item.update(
                            status=("provisional_review" if item["provisional_windows"]
                                    else "strict_review"),
                            hypothetical_curve_c=outcome["candidate_curve_c"])
        variants.append(item)
    return dict(version="0.2", diagnostic_only=True, write_authorized=False,
                strict=strict, event_variants=variants)
