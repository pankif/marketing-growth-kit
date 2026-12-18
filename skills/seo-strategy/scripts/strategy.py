"""Group search evidence, prioritize pages and review saved reports offline."""

import argparse
from collections import Counter
from datetime import date
import json
import math
from pathlib import Path
from statistics import median
import sys
from urllib.parse import urlsplit


METRICS = ("impressions", "clicks", "ctr_pct", "position")


class InputError(ValueError):
    """A validation message safe to display without echoing private input."""


def read(path):
    if path == "-":
        return json.load(sys.stdin.buffer)
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def phrase(value):
    if not isinstance(value, str) or not value.strip():
        raise InputError("Expected a non-empty phrase.")
    return " ".join(value.split())


def check_day(value):
    try:
        if date.fromisoformat(value).isoformat() == value:
            return
    except (ValueError, TypeError):
        pass
    raise InputError("Expected a valid date YYYY-MM-DD.")


def totals(days):
    for key, day in days.items():
        check_day(key)
        for field in ("impressions", "clicks", "position"):
            n = day.get(field)
            if n is not None and (type(n) not in (int, float) or not math.isfinite(n) or n < 0):
                raise InputError(f"Invalid Webmaster {field}.")

    def complete_sum(key):
        values = [day.get(key) for day in days.values()]
        return sum(values) if values and None not in values else None

    impressions = complete_sum("impressions")
    clicks = complete_sum("clicks")
    visible = [d for d in days.values() if d.get("impressions")]
    position = None
    if impressions and all((d.get("position") or 0) >= 1 for d in visible):
        position = round(sum(d["position"] * d["impressions"] for d in visible) / impressions, 4)
    return {
        "dates": sorted(days), "impressions": impressions, "clicks": clicks,
        "ctr_pct": round(100 * clicks / impressions, 4) if impressions and clicks is not None else None,
        "position": position,
    }


def collect(seeds, reports):
    queries = {}
    partial = []
    skipped = 0

    def add(text, evidence):
        text = phrase(text)
        row = queries.setdefault(text.casefold(), {"query": text, "evidence": []})
        if evidence not in row["evidence"]:
            row["evidence"].append(evidence)

    for seed in seeds:
        add(seed, {"source": "seed"})
    for index, report in enumerate(reports, 1):
        if report.get("service") == "webmaster":
            rows = snapshot(report)
            if report["partial"]:
                partial.append(index)
            for row in rows.values():
                if row["type"] == "URL":
                    skipped += 1
                    continue
                add(row["value"], {"source": "webmaster", "report": index, "partial": report["partial"],
                                   "dates": row["dates"], **{k: row[k] for k in METRICS}})
            continue
        if report.get("service") != "wordstat":
            raise InputError("Pass normalized reports from yandex.py webmaster or wordstat.")
        for field, kind in (("results", "wordstat"), ("associations", "association")):
            for item in report[field]:
                if type(item["count"]) is not int or item["count"] < 0:
                    raise InputError("Expected a non-negative Wordstat count.")
                add(item["phrase"], {"source": kind, "report": index, "count": item["count"]})
    return {"queries": list(queries.values()), "partial_reports": partial, "skipped_url_rows": skipped}


def require_text(row, *fields):
    for field in fields:
        if not isinstance(row.get(field), str) or not row[field].strip():
            raise InputError(f"Expected non-empty text in {field}.")


def web_url(value):
    url = urlsplit(value)
    if (url.scheme not in {"https", "http"} or not url.hostname or url.username is not None
            or any(c.isspace() for c in value) or url.port == 0):
        raise InputError("Expected an absolute HTTP(S) URL.")


def rating(row, field):
    if type(row.get(field)) is not int or row[field] not in range(4):
        raise InputError(f"Expected an integer 0..3 in {field}.")
    return row[field]


def check_topic(topic):
    require_text(topic, "reader", "format", "next_step", "metric")
    for item in topic.get("evidence", []):
        require_text(item, "kind", "finding")
        if item["kind"] != "hypothesis":
            require_text(item, "source")
    for item in topic.get("serp", []):
        require_text(item, "url", "finding")
        web_url(item["url"])
    demand = topic.get("demand")
    if demand is not None:
        rating(demand, "score")
        require_text(demand, "source", "finding")


def recommendation(topic, urls, shared_queries, shared_url):
    """Keep every reason, even when a higher-priority decision overrides it."""
    missing = []
    demand = topic.get("demand")
    if demand is None:
        missing.append("unknown_demand")
    if not any(item["kind"] == "product" for item in topic.get("evidence", [])):
        missing.append("no_product_evidence")
    if not topic.get("serp"):
        missing.append("no_serp")
    for field in ("gap", "deliverable"):
        if not isinstance(topic.get(field), str) or not topic[field].strip():
            missing.append("no_" + field)

    conflicts = []
    if shared_queries:
        conflicts.append("shared_query")
    if len(urls) > 1:
        conflicts.append("multiple_urls")
    if shared_url:
        conflicts.append("shared_url")

    hold = []
    if topic["fit"] == 0:
        hold.append("no_fit")
    if demand and demand["score"] == 0:
        hold.append("weak_demand")

    if hold:
        return "hold", missing + conflicts + hold
    if conflicts:
        return "review", missing + conflicts
    if missing:
        return "validate", missing
    return ("update" if urls else "create"), []


def plan(study):
    require_text(study, "market", "goal")
    check_day(study["as_of"])
    for field in ("topics", "pages", "queries"):
        if not isinstance(study.get(field), list):
            raise InputError(f"Expected an array in {field}.")
    if not study["topics"]:
        raise InputError("Expected at least one entry in topics.")
    phrases = {}
    owners = {}
    unassigned = {}
    evidence = {}
    for row in study["queries"]:
        query = phrase(row["query"])
        key = query.casefold()
        for item in row.get("evidence", []):
            require_text(item, "source")
            sources = evidence.setdefault(key, [])
            if item not in sources:
                sources.append(item)
        if not row.get("intent"):
            unassigned.setdefault(key, query)
            continue
        intent = phrase(row["intent"]).casefold()
        phrases.setdefault(intent, {}).setdefault(key, query)
        owners.setdefault(key, set()).add(intent)

    pages = {}
    url_intents = {}
    for page in study["pages"]:
        intent = phrase(page["intent"]).casefold()
        web_url(page["url"])
        pages.setdefault(intent, {})[page["url"]] = None
        url_intents.setdefault(page["url"], set()).add(intent)

    result = []
    seen = set()
    for topic in study["topics"]:
        intent = phrase(topic["intent"]).casefold()
        if intent in seen:
            raise InputError("Found duplicate topics for one intent.")
        if intent not in phrases:
            raise InputError("Every topic intent needs at least one labelled query.")
        seen.add(intent)
        urls = list(pages.get(intent, {}))
        shared = [text for key, text in phrases[intent].items() if len(owners[key]) > 1]
        check_topic(topic)
        base = rating(topic, "fit") + rating(topic, "chance") + (3 - rating(topic, "effort"))
        demand = topic.get("demand")
        score = base + demand["score"] if demand else None
        shared_url = any(len(url_intents[url]) > 1 for url in urls)
        action, reasons = recommendation(topic, urls, shared, shared_url)
        result.append({
            **topic, "queries": list(phrases[intent].values()),
            "query_evidence": {text: evidence[k] for k, text in phrases[intent].items() if k in evidence},
            "urls": urls, "shared_queries": shared, "base": base, "score": score,
            "action": action, "reasons": reasons,
        })
    if set(phrases) != seen:
        raise InputError("A query names an intent with no matching topic.")
    order = {"update": 0, "create": 0, "validate": 1, "review": 2, "hold": 3}
    result.sort(key=lambda t: (order[t["action"]], -(t["base"] if t["score"] is None else t["score"])))
    return {"market": study["market"], "as_of": study["as_of"], "goal": study["goal"],
            "plan": result, "unassigned": [v for k, v in unassigned.items() if k not in owners]}


def signals(row):
    seen, pos, ctr = row["impressions"], row["position"], row["ctr_pct"]
    if not seen or not pos:
        return []
    found = []
    if seen >= 30 and 8 <= pos <= 20:
        found.append("near_top")
    if seen >= 300 and pos <= 10 and ctr is not None and ctr < 1:
        found.append("low_ctr")
    if row["type"] == "QUERY" and seen >= 30 and pos > 10:
        found.append("check_coverage")
    return found


def snapshot(report):
    if report.get("service") != "webmaster":
        raise InputError("Pass normalized data from yandex.py webmaster.")
    if not isinstance(report.get("rows"), list) or type(report.get("partial")) is not bool:
        raise InputError("Expected Webmaster rows and a boolean partial flag.")
    size = len(report["rows"])
    total = report.get("total_rows", size)
    if type(total) is not int or total < size:
        raise InputError("Invalid Webmaster total_rows.")
    if not report["partial"] and (total != size or report.get("request", {}).get("offset", 0)):
        raise InputError("A partial Webmaster report was marked complete.")
    rows = {}
    for item in report["rows"]:
        if item.get("type") not in ("QUERY", "URL"):
            raise InputError("Expected Webmaster QUERY or URL rows.")
        require_text(item, "value")
        key = item["type"], item["value"]
        if key in rows:
            raise InputError("Found duplicate Webmaster rows.")
        rows[key] = {"type": item["type"], "value": item["value"], **totals(item["days"])}
    return rows


def window(rows):
    days = sorted({d for row in rows.values() for d in row["dates"]})
    if not days:
        return []
    span = (date.fromisoformat(days[-1]) - date.fromisoformat(days[0])).days + 1
    return days if span == len(days) else []


def compare_peers(rows, days):
    groups = {}
    for row in rows:
        pos = row["position"]
        if (row["dates"] != days or (row["impressions"] or 0) < 30 or
                not pos or pos > 10 or row["ctr_pct"] is None):
            continue
        band = 3 if pos <= 3 else 6 if pos <= 6 else 10
        groups.setdefault((row["type"], band), []).append(row)
    for group in groups.values():
        if len(group) < 4:
            continue
        for row in group:
            typical = median(other["ctr_pct"] for other in group if other is not row)
            row["peer_ctr_pct"] = typical
            if row["ctr_pct"] < typical / 2:
                row["signals"].append("below_peers")


def improve(report, previous, same_segment):
    rows = snapshot(report)
    old = snapshot(previous) if previous is not None else {}
    if previous is not None and not same_segment:
        raise InputError("Confirm comparable search settings with --same-segment.")
    if same_segment and previous is None:
        raise InputError("Use --same-segment only together with --previous.")
    warnings = ["partial"] if report["partial"] else []
    now_days, old_days = window(rows), window(old)
    if not now_days or any(row["dates"] != now_days for row in rows.values()):
        warnings.append("incomplete_dates")
    compare = False
    if previous is not None:
        if report.get("request") and previous.get("request"):
            for name in ("host_id", "region", "device", "group"):
                if report["request"].get(name) != previous["request"].get(name):
                    raise InputError(f"Different Webmaster {name} settings.")
        compare = (not report["partial"] and not previous["partial"]
                   and {kind for kind, _ in rows} == {kind for kind, _ in old}
                   and bool(now_days) and len(now_days) == len(old_days)
                   and old_days[-1] < now_days[0])
        if not compare:
            warnings.append("comparison_skipped")
        elif any(row["dates"] != old_days for row in old.values()):
            warnings.append("incomplete_previous_dates")
    for key, row in rows.items():
        row["signals"] = signals(row) if now_days and row["dates"] == now_days else []
        baseline = {}
        if compare and key in old and row["dates"] == now_days and old[key]["dates"] == old_days:
            baseline = old[key]
        for field in METRICS:
            row["previous_" + field] = baseline.get(field)
        before = row["previous_clicks"]
        row["click_change_pct"] = None
        if before and row["clicks"] is not None:
            row["click_change_pct"] = round(100 * (row["clicks"] - before) / before, 2)
            if before >= 10 and 10 * row["clicks"] <= 7 * before:
                row["signals"].append("decline")
    if not report["partial"] and now_days:
        compare_peers(rows.values(), now_days)
    missing = [{"type": t, "value": v} for t, v in old if compare and (t, v) not in rows]
    return {"warnings": warnings, "dates": now_days, "previous_dates": old_days,
            "rows": list(rows.values()), "missing_now": missing}


def attach_visits(result, metrika, engine, request):
    if engine.casefold() not in ("яндекс", "yandex"):
        raise InputError("Use the Yandex engine label from Metrika for Webmaster comparisons.")
    if metrika.get("service") != "metrika":
        raise InputError("Pass normalized data from yandex.py metrika.")
    if request.get("region") or request.get("device", "all") != "all":
        raise InputError("Use Webmaster without a region or device filter for this comparison.")
    query = metrika["query"]
    if "ids" in query and (not isinstance(query["ids"], list) or len(query["ids"]) != 1):
        raise InputError("Use a report for one Metrika counter.")
    dates = result["dates"]
    if not dates or query["date1"] != dates[0] or query["date2"] != dates[-1]:
        raise InputError("Webmaster and Metrika need identical consecutive dates.")
    if query.get("filters") != "ym:s:lastTrafficSource=='organic'":
        raise InputError("Expected the organic filter from yandex.py metrika.")
    if set(query["dimensions"]) != {"ym:s:startURLDomain", "ym:s:startURLPath", "ym:s:lastSearchEngineRoot"}:
        raise InputError("Expected Metrika dimensions for domain, path and search engine.")
    result["engine"] = engine
    fields = ("partial", "sampled", "sample_share", "data_lag", "contains_sensitive_data", "total_rows_rounded")
    result["metrika"] = {key: metrika.get(key) for key in fields}
    result["metrika"]["timezone"] = query.get("timezone")
    result["metrika"]["attribution"] = query.get("attribution")
    if metrika.get("partial"):
        result["warnings"].append("metrika_partial")
    if metrika.get("sampled") or (metrika.get("sample_share") is not None and metrika["sample_share"] < 1):
        result["warnings"].append("metrika_sampled")
    visits = {}
    for row in metrika["rows"]:
        dims = row["dimensions"]
        if not all(dims.get(k) for k in query["dimensions"]):
            if "missing_dimensions" not in result["warnings"]:
                result["warnings"].append("missing_dimensions")
            continue
        if dims.get("ym:s:lastSearchEngineRoot") == engine:
            key = (dims["ym:s:startURLDomain"].casefold(), dims["ym:s:startURLPath"])
            if key in visits:
                raise InputError("An ambiguous Metrika page occurs more than once.")
            visits[key] = row
    urls = [urlsplit(page["value"]) if page["type"] == "URL" else None for page in result["rows"]]
    paths = Counter((url.hostname, url.path or "/") for url in urls if url and url.hostname)
    if any(n > 1 for n in paths.values()):
        result["warnings"].append("ambiguous_url")
    for page, url in zip(result["rows"], urls, strict=True):
        hit = None
        if (url and url.scheme in {"http", "https"} and url.hostname and not url.query and
                not url.fragment and url.username is None and url.port is None):
            key = (url.hostname, url.path or "/")
            if paths[key] == 1:
                hit = visits.get(key)
        if hit and page["dates"] == dates:
            page["visits"] = hit["metrics"]["ym:s:visits"]
            page["goal_conversion_pct"] = hit["goal_conversion_pct"]
            page["goal_visits"] = {goal: hit["metrics"][f"ym:s:goal{goal}visits"]
                                    for goal in hit["goal_conversion_pct"]}
        else:
            page.update(visits=None, goal_visits=None, goal_conversion_pct=None)
            if "unmatched" not in result["warnings"]:
                result["warnings"].append("unmatched")


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    gather = commands.add_parser("collect", help="Merge phrases and preserve evidence")
    gather.add_argument("reports", nargs="*", help="JSON from yandex.py, or - for stdin")
    gather.add_argument("--seed", action="append", default=[])
    rank = commands.add_parser("plan", help="Group labelled queries and choose pages")
    rank.add_argument("study", help="Local research JSON, or - for stdin")
    review = commands.add_parser("improve", help="Find opportunities in Webmaster data")
    review.add_argument("report", help="JSON from yandex.py webmaster, or - for stdin")
    review.add_argument("--previous", help="Earlier normalized Webmaster report")
    review.add_argument("--metrika", help="JSON from yandex.py metrika")
    review.add_argument("--engine", help="Exact search engine name in Metrika")
    review.add_argument("--same-segment", action="store_true", help="Confirm that the two reports use comparable settings")
    args = parser.parse_args()
    try:
        if args.command == "collect":
            if not args.seed and not args.reports:
                raise InputError("Pass --seed or a report from yandex.py.")
            output = collect(args.seed, map(read, args.reports))
        elif args.command == "plan":
            output = plan(read(args.study))
        else:
            current = read(args.report)
            output = improve(current, read(args.previous) if args.previous else None, args.same_segment)
            if bool(args.metrika) != bool(args.engine):
                raise InputError("Provide --metrika and --engine together.")
            if args.metrika:
                attach_visits(output, read(args.metrika), args.engine, current.get("request", {}))
        result = json.dumps(output, ensure_ascii=False, indent=2, allow_nan=False)
    except InputError as error:
        parser.error(str(error))
    except OSError:
        parser.error("Cannot read input file.")
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
        parser.error("Invalid input. Check the JSON and required fields.")
    print(result)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
