"""Compare complete twelve-month windows of saved Wordstat GetDynamics responses."""

from calendar import monthrange
from datetime import date, datetime, timedelta
import math
from statistics import median

import yandex


def calendar(start, end):
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    size = 12 * (last.year - first.year) + last.month - first.month + 1
    if first.day != 1 or last.day != monthrange(last.year, last.month)[1] or not 1 <= size <= 60:
        raise ValueError
    days = {}
    while first <= last:
        length = monthrange(first.year, first.month)[1]
        days[first.isoformat()[:7]] = length
        first += timedelta(days=length)
    return days


def observations(raw, days):
    points = {}
    for item in yandex.array(raw["results"]):
        stamp = datetime.fromisoformat(item["date"])
        key = stamp.date().isoformat()[:7]
        if stamp.tzinfo is None or stamp.day != 1 or key not in days or key in points:
            raise ValueError
        share = item.get("share")
        if share is not None:
            if isinstance(share, bool):
                raise ValueError
            share = float(share)
            if not math.isfinite(share) or share < 0:
                raise ValueError
        points[key] = {"month": key, "count": yandex.count(item["count"]), "share": share}
    return points


def seasonality(raw, days):
    points = observations(raw, days)
    missing = [key for key in days if key not in points]
    result = {
        "observations": [points[key] for key in days if key in points],
        "missing_months": missing, "cycles": [], "months": [],
        "peak_months": [], "year_over_year_pct": None,
    }
    if missing or len(days) < 24 or len(days) % 12:
        result["status"] = "incomplete" if missing else "insufficient_history"
        return result

    # Normalize for month length and for different demand levels across years.
    keys = list(days)
    indices = {month: [] for month in range(1, 13)}
    peaks = set(indices)
    for offset in range(0, len(keys), 12):
        cycle = keys[offset:offset+12]
        total = sum(points[k]["count"] for k in cycle)
        length = sum(days[k] for k in cycle)
        result["cycles"].append({"first": cycle[0], "last": cycle[-1], "count": total})
        if not total:
            continue
        scores = {}
        for key in cycle:
            month = int(key[-2:])
            score = 100 * points[key]["count"] * length / (days[key] * total)
            indices[month].append(score)
            scores[month] = score
        highest = max(scores.values())
        peaks.intersection_update(m for m, score in scores.items() if score == highest and score > 100)

    before, after = result["cycles"][-2:]
    if before["count"]:
        result["year_over_year_pct"] = round(100 * (after["count"] - before["count"]) / before["count"], 2)
    if any(not cycle["count"] for cycle in result["cycles"]):
        result["status"] = "zero_volume_cycle"
        return result
    result.update(status="complete", peak_months=sorted(peaks))
    result["months"] = [
        {"month": month, "index_pct": round(median(values), 2),
         "above_average_cycles": sum(x > 100 for x in values)}
        for month, values in indices.items()
    ]
    return result
