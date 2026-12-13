"""Queueing theory (M/M/c, Erlang-C) to turn predicted arrivals into waiting times.

ML predicts *how many people arrive*; queueing theory converts that into *how long they wait*
for a given number of counters. The pairing is more accurate and more explainable than
asking a model to predict wait time directly.
"""
import math


def erlang_c(c: int, a: float) -> float:
    """Probability an arriving customer has to wait. a = offered load (lambda/mu) in Erlangs."""
    if c <= 0:
        return 1.0
    if a <= 0:
        return 0.0
    if a >= c:
        return 1.0
    # numerically stable iterative Erlang-B, then convert to Erlang-C
    b = 1.0
    for k in range(1, c + 1):
        b = a * b / (k + a * b)
    rho = a / c
    return b / (1 - rho + rho * b)


def wait_stats(arrivals_per_hour: float, service_minutes: float, counters: int,
               queue_len_now: int = 0) -> dict:
    """Mean and 80th-percentile wait (minutes) for a stationary M/M/c queue.

    When the queue is overloaded (utilisation >= 1) the steady-state formula breaks down,
    so we fall back to a fluid approximation: people ahead / service rate, growing over the hour.
    """
    counters = max(int(counters), 1)
    lam = max(arrivals_per_hour, 0.0) / 60.0           # per minute
    mu = 1.0 / max(service_minutes, 0.1)               # per minute per counter
    a = lam / mu
    rho = a / counters
    if rho < 0.97:
        pw = erlang_c(counters, a)
        rate = counters * mu - lam
        mean = pw / rate
        # P(W > t) = pw * exp(-rate t)  ->  80th percentile
        p80 = 0.0 if pw <= 0.2 else math.log(pw / 0.2) / rate
        backlog = queue_len_now * service_minutes / counters
        return {
            "mean": round(mean + backlog * 0.5, 1),
            "low": round(max(mean * 0.6, 0) + backlog * 0.4, 1),
            "high": round(max(p80, mean * 1.3) + backlog * 0.6, 1),
            "utilisation": round(rho, 2),
            "overloaded": False,
        }
    # overloaded: queue grows at (lam - c*mu) per minute over the hour
    growth = (lam - counters * mu) * 30  # average extra people over the hour
    ahead = queue_len_now + max(growth, 0)
    mean = ahead * service_minutes / counters + service_minutes
    return {
        "mean": round(mean, 1),
        "low": round(mean * 0.75, 1),
        "high": round(mean * 1.35, 1),
        "utilisation": round(rho, 2),
        "overloaded": True,
    }


def counters_needed(arrivals_per_hour: float, service_minutes: float, target_wait: float,
                    max_counters: int) -> int:
    """Smallest number of counters that keeps the mean wait under target."""
    for c in range(1, max_counters + 1):
        if wait_stats(arrivals_per_hour, service_minutes, c)["mean"] <= target_wait:
            return c
    return max_counters


def crowd_level(people_in_hall: float, capacity: int) -> str:
    ratio = people_in_hall / max(capacity, 1)
    if ratio < 0.35:
        return "Low"
    if ratio < 0.65:
        return "Moderate"
    if ratio < 0.9:
        return "High"
    return "Critical"
