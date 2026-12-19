"""Read a saved Yandex report or request one page of data with --live."""

import argparse
from datetime import date
import http.client
import json
import math
import os
from pathlib import Path
import re
import sys
from urllib.parse import quote, urlencode

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    from wordstat_keys import credentials
finally:
    sys.path.pop(0)


def array(value):
    if not isinstance(value, list):
        raise ValueError
    return value


def count(value):
    # GetTop represents int64 counts as decimal strings.
    if not re.fullmatch(r"[0-9]+", str(value)):
        raise ValueError
    return int(value)


def measure(value):
    if value is not None and (type(value) not in (int, float) or not math.isfinite(value)):
        raise ValueError
    return value


def webmaster(data):
    rows = []
    for item in array(data["text_indicator_to_statistics"]):
        indicator = item["text_indicator"]
        days = {}
        for point in array(item["statistics"]):
            day = days.setdefault(point["date"], {})
            key = point["field"].lower()
            if key == "ctr":
                key = "ctr_pct"
            if key in day:
                raise ValueError
            day[key] = measure(point["value"])
        for day in days.values():
            if day.get("impressions") and day.get("clicks") is not None:
                day.setdefault("ctr_pct", round(100 * day["clicks"] / day["impressions"], 4))
        rows.append({
            "type": indicator["type"], "value": indicator["value"],
            "related": item.get("popular_complementary_indicator"), "days": days,
        })
    total = count(data["count"])
    return {"total_rows": total, "partial": total > len(rows), "rows": rows}


def metrika(data):
    query = data["query"]
    query_fields = ("ids", "dimensions", "metrics", "date1", "date2", "timezone", "filters",
                    "sort", "limit", "offset", "attribution", "accuracy", "preset", "group")
    dimensions = array(query["dimensions"])
    columns = array(query["metrics"])
    if not columns or len(set(columns)) != len(columns) or len(set(dimensions)) != len(dimensions):
        raise ValueError

    def measures(values):
        metrics = dict(zip(columns, map(measure, array(values)), strict=True))
        visits = metrics.get("ym:s:visits")
        rates = {}
        for key, value in metrics.items():
            goal = re.fullmatch(r"ym:s:goal(\d+)visits", key)
            if goal:
                rates[goal[1]] = round(100 * value / visits, 4) if visits and value is not None else None
        return {"metrics": metrics, "goal_conversion_pct": rates}

    rows = []
    for row in array(data["data"]):
        dims = {
            key: (value.get("name") or value.get("id")) if value else None
            for key, value in zip(dimensions, array(row["dimensions"]), strict=True)
        }
        rows.append({"dimensions": dims, **measures(row["metrics"])})
    total = count(data["total_rows"])
    return {
        "query": {key: query[key] for key in query_fields if key in query},
        "total_rows": total,
        "partial": query.get("offset", 1) > 1 or total > len(rows),
        "total_rows_rounded": data.get("total_rows_rounded"),
        "data_lag": data.get("data_lag"),
        "contains_sensitive_data": data.get("contains_sensitive_data"),
        "sampled": data.get("sampled"), "sample_share": data.get("sample_share"),
        "totals": measures(data["totals"]) if data.get("totals") else None,
        "rows": rows,
    }


def wordstat(data):
    def phrases(key):
        return [{"phrase": item["phrase"], "count": count(item["count"])}
                for item in array(data.get(key, []))]

    return {
        "total_count": count(data["totalCount"]),
        "results": phrases("results"),
        "associations": phrases("associations"),
    }


def sites(data):
    return {"rows": [{"host_id": item["host_id"], "verified": item["verified"]}
                     for item in array(data["hosts"])]}


def counters(data):
    rows = [{"id": item["id"], "name": item["name"], "site": item.get("site")}
            for item in array(data["counters"])]
    total = count(data["rows"])
    return {"total_rows": total, "partial": total > len(rows), "rows": rows}


def goals(data):
    rows = []
    for item in array(data["goals"]):
        goal = {key: item[key] for key in ("id", "name", "type")}
        for key in ("status", "conditions"):
            if key in item:
                goal[key] = item[key]
        rows.append(goal)
    return {"rows": rows}


REPORTS = {
    "webmaster": webmaster, "metrika": metrika, "wordstat": wordstat,
    "sites": sites, "counters": counters, "goals": goals,
}
SERVICES = {
    "metrika": ("api-metrika.yandex.net", "OAuth", "YANDEX_METRIKA_TOKEN"),
    "webmaster": ("api.webmaster.yandex.net", "OAuth", "YANDEX_WEBMASTER_TOKEN"),
    "wordstat": ("searchapi.api.cloud.yandex.net", "Api-Key", "YANDEX_SEARCH_API_KEY"),
}
LIVE_DEFAULTS = {
    "counters": {"offset": 1, "limit": 1000},
    "metrika": {"offset": 1, "limit": 100},
    "webmaster": {"offset": 0, "limit": 50, "group": "query", "device": "all"},
    "wordstat": {"limit": 50, "device": "all"},
}


def setting(key):
    value = os.environ.get(key, "").strip()
    if not value:
        raise RuntimeError(f"Set {key} in the process environment")
    return value


def fetch(service, path, payload=None, *, api_key=None):
    host, scheme, token_key = SERVICES[service]
    token = api_key if api_key is not None else setting(token_key)
    headers = {"Authorization": f"{scheme} {token}", "Accept": "application/json"}
    body = None
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    # One direct HTTPS request. Never forward credentials through a redirect.
    connection = http.client.HTTPSConnection(host, timeout=30)
    try:
        connection.request("POST" if body else "GET", path, body=body, headers=headers)
        response = connection.getresponse()
        if response.status != 200:
            raise RuntimeError(f"{service}: HTTP {response.status}")
        data = json.loads(response.read())
        if service == "wordstat":
            # A reflected header or request body must never become part of a raw export.
            encoded = json.dumps(data, ensure_ascii=False)
            if token in encoded or payload["folderId"] in encoded:
                raise RuntimeError("Wordstat returned credential data. Response discarded.")
        return data
    finally:
        connection.close()


def webmaster_hosts():
    user = int(fetch("webmaster", "/v4/user")["user_id"])
    return f"/v4/user/{user}/hosts"


def live_report(args):
    if args.service == "sites":
        return fetch("webmaster", webmaster_hosts())
    if args.service == "counters":
        if not 1 <= args.limit <= 10000 or not 1 <= args.offset <= 100000:
            raise RuntimeError("Expected --limit 1..10000 and --offset 1..100000")
        params = {"per_page": args.limit, "offset": args.offset}
        return fetch("metrika", "/management/v1/counters?" + urlencode(params))
    if args.service in ("metrika", "goals"):
        if not args.counter_id or args.counter_id < 1:
            raise RuntimeError("Expected positive --counter-id")
        if args.service == "goals":
            return fetch("metrika", f"/management/v1/counter/{args.counter_id}/goals")
        if not args.date_from or not args.date_to or args.date_from > args.date_to:
            raise RuntimeError("Expected --date-from and --date-to in chronological order")
        if not 1 <= args.limit <= 100000 or args.offset < 1:
            raise RuntimeError("Expected --limit 1..100000 and --offset >= 1")
        metrics = "ym:s:visits"
        if args.goal_id is not None:
            if args.goal_id < 1:
                raise RuntimeError("Expected positive --goal-id")
            metrics += f",ym:s:goal{args.goal_id}visits"
        params = {
            "ids": args.counter_id, "date1": args.date_from, "date2": args.date_to,
            "dimensions": "ym:s:startURLDomain,ym:s:startURLPath,ym:s:lastSearchEngineRoot",
            "metrics": metrics, "filters": "ym:s:lastTrafficSource=='organic'",
            "accuracy": "full", "sort": "-ym:s:visits",
            "offset": args.offset, "limit": args.limit,
        }
        return fetch("metrika", "/stat/v1/data?" + urlencode(params))
    if args.service == "webmaster":
        if not re.fullmatch(r"https?:[^:/\s?#]+:\d+", args.host_id or ""):
            raise RuntimeError("Expected --host-id from Webmaster, e.g. https:studio.example:443")
        if not 1 <= args.limit <= 500 or args.offset < 0:
            raise RuntimeError("Expected --limit 1..500 and --offset >= 0")
        body = {
            "text_indicator": args.group.upper(), "search_location": "WEB_LOCATION",
            "device_type_indicator": args.device.upper(),
            "offset": args.offset, "limit": args.limit,
        }
        if args.region is not None:
            if args.region < 1:
                raise RuntimeError("Expected a positive --region")
            body["region_ids"] = [args.region]
        host = quote(args.host_id, safe="")
        return fetch("webmaster", f"{webmaster_hosts()}/{host}/query-analytics/list", body)
    if args.service == "wordstat":
        if not args.allow_paid:
            raise RuntimeError("Live Wordstat requires --allow-paid")
        if not args.phrase or not args.phrase.strip() or len(args.phrase) > 400:
            raise RuntimeError("Expected --phrase (1 to 400 characters)")
        if not 1 <= args.limit <= 2000 or (args.region is not None and args.region < 1):
            raise RuntimeError("Expected --limit 1..2000 and a positive region ID")
        folder_id, key = credentials()
        body = {
            "folderId": folder_id,
            "phrase": args.phrase, "numPhrases": args.limit,
            "devices": ["DEVICE_" + args.device.upper()],
        }
        if args.region:
            body["regions"] = [str(args.region)]
        return fetch("wordstat", "/v2/wordstat/topRequests", body, api_key=key)
    raise RuntimeError("Live request is not configured")


def iso_day(value):
    return date.fromisoformat(value).isoformat()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="service", required=True)
    for service in REPORTS:
        command = commands.add_parser(service, allow_abbrev=False)
        source = command.add_mutually_exclusive_group(required=True)
        source.add_argument("--input", type=Path, help="Local UTF-8 API response")
        source.add_argument("--live", action="store_true", help="Request a fresh report")
        if service in SERVICES:
            command.add_argument("--raw", action="store_true", default=None, help="Output API JSON for later --input")
        if service == "counters":
            command.add_argument("--offset", type=int)
            command.add_argument("--limit", type=int)
        if service in ("metrika", "goals"):
            command.add_argument("--counter-id", type=int)
        if service == "metrika":
            command.add_argument("--goal-id", type=int)
            command.add_argument("--date-from", type=iso_day)
            command.add_argument("--date-to", type=iso_day)
            command.add_argument("--offset", type=int)
            command.add_argument("--limit", type=int)
        if service == "webmaster":
            command.add_argument("--host-id")
            command.add_argument("--group", choices=["query", "url"])
            command.add_argument("--offset", type=int)
            command.add_argument("--limit", type=int)
            command.add_argument("--region", type=int)
            command.add_argument("--device", choices=["all", "desktop", "mobile", "tablet"])
        if service == "wordstat":
            command.add_argument("--phrase")
            command.add_argument("--limit", type=int)
            command.add_argument("--region", type=int)
            command.add_argument("--device", choices=["all", "phone", "tablet", "desktop"])
            command.add_argument("--allow-paid", action="store_true", default=None,
                                 help="Allow one billed GetTop request")
    args = parser.parse_args(argv)
    options = {k: v for k, v in vars(args).items()
               if k not in {"service", "input", "live"} and v is not None}
    if not args.live and options:
        parser.error("Request options require --live. Use --input alone to replay a response.")
    if args.live:
        for key, default in LIVE_DEFAULTS.get(args.service, {}).items():
            options.setdefault(key, default)
            setattr(args, key, options[key])
    try:
        data = live_report(args) if args.live else json.loads(args.input.read_text(encoding="utf-8-sig"))
        if options.pop("raw", False):
            # Keep even a changed response schema without paying for a second request.
            output = data
        else:
            output = {"service": args.service, "source": "api" if args.live else "file"}
            if args.live:
                options.pop("allow_paid", None)
                output["request"] = options
            output.update(REPORTS[args.service](data))
        result = json.dumps(output, ensure_ascii=False, indent=2, allow_nan=False)
    except RuntimeError as error:
        parser.error(str(error))
    except (OSError, http.client.HTTPException):
        parser.error("Connection failed" if args.live else "Cannot read the input file")
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
        parser.error(f"Invalid JSON response for {args.service}. Check the method and fields.")
    print(result)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
