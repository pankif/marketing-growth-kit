"""Compare two saved gsc.py search or yandex.py webmaster reports offline."""

import argparse
from datetime import date
import json
import math
from pathlib import Path
import sys


sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    from strategy import InputError, check_day, read, require_text, snapshot, window
finally:
    sys.path.pop(0)


def metrics(item):
    clicks, impressions, position = (item[field] for field in ("clicks", "impressions", "position"))
    for number in (clicks, impressions):
        if type(number) not in (int, float) or not math.isfinite(number) or number < 0:
            raise InputError("Expected finite non-negative counts.")
    if not impressions and clicks:
        raise InputError("Clicks without impressions. Check the report.")
    if position is not None and (type(position) not in (int, float) or
                                 not math.isfinite(position) or position < 1):
        raise InputError("Invalid average position.")
    return {"clicks": clicks, "impressions": impressions, "position": position,
            "ctr_pct": round(100 * clicks / impressions, 4) if impressions else None}


def google(report):
    require_text(report, "site", "aggregation")
    request = report["request"]
    require_text(request, "scope", "type", "startDate", "endDate")
    period = [request["startDate"], request["endDate"]]
    for day in period:
        check_day(day)
    if (request.get("startRow", 0) != 0 or request.get("dataState", "final") != "final"
            or report.get("metadata") or {"offset", "incomplete"}.intersection(report["warnings"])):
        raise InputError("Use final Search Console reports starting at row zero.")
    if not isinstance(report["rows"], list) or not isinstance(report["warnings"], list):
        raise InputError("Invalid Search Console report.")
    scope, kind, dims = request["scope"], request["type"], request["dimensions"]
    if scope not in ("overall", "generativeAi") or kind not in ("web", "webMultimodal", "discover"):
        raise InputError("Invalid Search Console scope or type.")
    if scope == "generativeAi" and period[0] < "2026-05-18":
        raise InputError("Generative AI data starts on 2026-05-18.")
    allowed = {"page", "device", "country"}
    if scope == "overall" and kind == "web":
        allowed.update(("query", "brandedClassification"))
    if not isinstance(dims, list) or len(set(dims)) != len(dims) or not set(dims) <= allowed:
        raise InputError("Use supported dimensions without date. Export each period as a whole.")
    if report["aggregation"] not in ("auto", "byPage", "byProperty") or (
            report["aggregation"] == "byProperty" and ("page" in dims or kind == "discover")):
        raise InputError("Check Search Console aggregation.")
    segment = {"site": report["site"], "aggregation": report["aggregation"],
               "scope": scope, "type": kind, "dimensions": sorted(dims)}
    rows = {}
    for item in report["rows"]:
        dims = item["dimensions"]
        if sorted(dims) != segment["dimensions"]:
            raise InputError("Unexpected Search Console dimensions.")
        require_text(dims, *dims)
        key = tuple(sorted(dims.items()))
        if key in rows:
            raise InputError("Duplicate Search Console row.")
        rows[key] = metrics(item)
        if (scope == "generativeAi" or kind == "discover") != (item["position"] is None):
            raise InputError("Unexpected or missing average position for this report.")
    warnings = list(report["warnings"])
    if report["aggregation"] == "auto":
        warnings.append("verify_auto_aggregation")
    return segment, period, rows, warnings


def webmaster(report):
    source = snapshot(report)
    if report["partial"]:
        raise InputError("Use complete Webmaster reports without offsets.")
    days = window(source)
    if not days:
        raise InputError("Expected continuous Webmaster dates.")
    request = report.get("request", {})
    kinds = {kind.lower() for kind, _ in source}
    if len(kinds) != 1 or request.get("group", next(iter(kinds))) not in kinds:
        raise InputError("Use a single matching Webmaster grouping.")
    segment = {field: request.get(field) for field in ("host_id", "region", "device")}
    segment["group"] = next(iter(kinds))
    warnings = [] if segment["host_id"] and segment["device"] else ["verify_webmaster_settings"]
    rows = {}
    for (kind, value), item in source.items():
        field = "page" if kind == "URL" else "query"
        complete = (item["dates"] == days and item["clicks"] is not None
                    and item["impressions"] is not None)
        rows[((field, value),)] = metrics(item) if complete else None
    return segment, [days[0], days[-1]], rows, warnings


def change(key, before, after):
    a, b = before["impressions"], after["impressions"]
    x, y = before["clicks"], after["clicks"]
    parts = ctr_change = None
    if a and b:
        # Hold the previous CTR fixed, then apply the rate change at current impressions.
        volume = round((b - a) * x / a, 4)
        parts = {"impressions": volume, "ctr": round(y - x - volume, 4)}
        ctr_change = round(100 * (y / b - x / a), 4)
    return {
        "dimensions": dict(key), "previous": before, "current": after,
        "click_change": y - x, "impression_change": b - a,
        "ctr_change_pp": ctr_change, "click_components": parts,
    }


def page_groups(old, new, limited):
    """Compare visible leaders by impressions within a query and its other dimensions."""
    groups = {}
    for period, rows in enumerate((old, new)):
        for key, row in rows.items():
            fields = dict(key)
            if "page" not in fields or "query" not in fields:
                continue
            page = fields.pop("page")
            pair = groups.setdefault(tuple(fields.items()), ({}, {}))
            pair[period][page] = row["impressions"]

    def leader(pages):
        highest = max(pages.values(), default=0)
        candidates = [url for url, count in pages.items() if count == highest]
        return candidates[0] if highest and len(candidates) == 1 else None

    result = []
    for key, (before, after) in sorted(groups.items()):
        if len(before.keys() | after.keys()) < 2:
            continue
        first, last = leader(before), leader(after)
        if limited:
            status = "limited"
        elif before.keys() != after.keys():
            status = "different_pages"
        elif not first or not last:
            status = "tie"
        else:
            status = "same_leader" if first == last else "different_leader"
        result.append({"dimensions": dict(key), "previous_leader": first,
                       "current_leader": last, "status": status})
    return result


def compare(previous, current):
    readers = {"search": google, "webmaster": webmaster}
    if previous["service"] not in readers or current["service"] != previous["service"]:
        raise InputError("Use two reports from the same supported service.")
    reader = readers[previous["service"]]
    segment, earlier, old, old_warnings = reader(previous)
    latest, later, new, new_warnings = reader(current)
    if segment != latest:
        raise InputError("Sites, report settings and segments must match in both files.")
    if previous["service"] == "search" and (
            previous["request"].get("dimensionFilterGroups", []) !=
            current["request"].get("dimensionFilterGroups", [])):
        raise InputError("The recorded Search Console filters must match.")
    start, end = map(date.fromisoformat, earlier)
    first, last = map(date.fromisoformat, later)
    if not start <= end < first <= last or end - start != last - first:
        raise InputError("Use equally long, non-overlapping periods in chronological order.")
    rows, incomplete = [], []
    for key in sorted(old.keys() & new.keys()):
        if old[key] is None or new[key] is None:
            incomplete.append(dict(key))
            continue
        rows.append(change(key, old[key], new[key]))
    warnings = set(old_warnings + new_warnings)
    if not rows:
        warnings.add("no_comparable_rows")
    return {
        "service": previous["service"], "periods": [earlier, later], "segment": segment,
        "warnings": sorted(warnings), "page_groups": page_groups(old, new, "row_limit" in warnings),
        "rows": sorted(rows, key=lambda row: row["click_change"]),
        "incomplete": incomplete,
        "only_previous": [dict(k) for k in sorted(old.keys() - new.keys())],
        "only_current": [dict(k) for k in sorted(new.keys() - old.keys())],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--previous", required=True, type=Path)
    parser.add_argument("--current", required=True, type=Path)
    parser.add_argument("--same-segment", action="store_true", required=True,
                        help="Confirm matching site, filters, audience and complete date windows")
    args = parser.parse_args()
    try:
        result = compare(read(args.previous), read(args.current))
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    except InputError as error:
        parser.error(str(error))
    except OSError:
        parser.error("Cannot read the input files.")
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
        parser.error("Invalid search report. Use saved gsc.py search or yandex.py webmaster output.")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
