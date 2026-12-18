"""Read Search Console JSON offline or issue a single read-only request with --live."""

import argparse
from datetime import date
import http.client
import json
import math
import os
from pathlib import Path
import sys
from urllib.parse import quote, unquote, urlsplit


def sites(data):
    rows = [{"siteUrl": item["siteUrl"], "permissionLevel": item["permissionLevel"]}
            for item in data["siteEntry"]]
    return {"rows": rows}


def inspect_url(data):
    source = data["inspectionResult"].get("indexStatusResult", {})
    fields = ("verdict", "coverageState", "robotsTxtState", "indexingState", "lastCrawlTime",
              "pageFetchState", "googleCanonical", "userCanonical", "crawledAs", "sitemap")
    warnings = ["indexed_version_only"]
    if not source.get("verdict"):
        warnings.append("no_index_data")
    return {"index": {key: source.get(key) for key in fields}, "warnings": warnings}


def number(value):
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ValueError
    return value


def search(data, request, site):
    rows = []
    warnings = ["top_rows_only"] if request["dimensions"] else []
    records = data.get("rows", [])
    if ("error" in data or "service" in data or not isinstance(records, list)
            or not ("rows" in data or "responseAggregationType" in data)):
        raise ValueError
    if not records:
        warnings.append("no_rows")
    ai = request["scope"] == "generativeAi"
    if ai:
        warnings.append("included_in_overall")
    if request.get("startRow"):
        warnings.append("offset")
    if request.get("rowLimit") == len(records):
        warnings.append("row_limit")
    if data.get("metadata"):
        warnings.append("incomplete")
    seen = set()
    for row in records:
        keys = row.get("keys", [])
        if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys) or tuple(keys) in seen:
            raise ValueError
        seen.add(tuple(keys))
        dims = dict(zip(request["dimensions"], keys, strict=True))
        if "page" in dims:
            check_page(site, dims["page"].partition("#")[0])
        if "date" in dims:
            day = dims["date"]
            if date.fromisoformat(day).isoformat() != day:
                raise ValueError
            if "startDate" in request and not request["startDate"] <= day <= request["endDate"]:
                raise RuntimeError("Row date outside the specified period. Check the original request.")
        clicks, impressions, ctr = number(row["clicks"]), number(row["impressions"]), number(row["ctr"])
        if ai or request["type"] == "discover":
            if row.get("position") is not None:
                raise ValueError
            position = None
        else:
            position = number(row["position"])
        if ctr > 1 or (position is not None and position < 1):
            raise ValueError
        rows.append({"dimensions": dims, "clicks": clicks, "impressions": impressions,
                     "ctr_pct": round(ctr * 100, 4) if impressions else None, "position": position})
    return {"rows": rows, "aggregation": data.get("responseAggregationType"),
            "warnings": warnings, "request": request, "metadata": data.get("metadata")}


def fetch(host, path, payload=None):
    token = os.environ.get("GSC_ACCESS_TOKEN", "").strip()
    if not token or any(c.isspace() for c in token):
        raise RuntimeError("Set GSC_ACCESS_TOKEN in the process environment.")
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    body = None
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    connection = http.client.HTTPSConnection(host, timeout=30)
    try:
        connection.request("POST" if body else "GET", path, body=body, headers=headers)
        response = connection.getresponse()
        if response.status != 200:
            raise RuntimeError(f"Search Console HTTP {response.status}")
        return json.loads(response.read())
    finally:
        connection.close()


def validate_site(site):
    domain = site.startswith("sc-domain:")
    url = urlsplit("https://" + site.removeprefix("sc-domain:") if domain else site)
    if (url.scheme not in ("https", "http") or not url.hostname or url.username is not None
            or url.query or url.fragment or any(c.isspace() for c in site)
            or url.port == 0 or ".." in url.hostname or url.hostname.strip(".") != url.hostname
            or "\\" in site or ".." in unquote(url.path).split("/")
            or (domain and (url.path or ":" in url.netloc)) or (not domain and not site.endswith("/"))):
        raise RuntimeError("Use an exact --site property from sites (URL prefix ends with /).")


def check_page(site, value):
    page = urlsplit(value)
    if (page.scheme not in ("http", "https") or not page.hostname or page.username is not None
            or page.fragment or any(c.isspace() for c in value) or page.port == 0
            or "\\" in value or ".." in unquote(page.path).split("/")):
        raise RuntimeError("Use an absolute page URL without credentials or fragment.")
    if not site:
        return
    if site.startswith("sc-domain:"):
        host = page.hostname.encode("idna").lower()
        domain = site.removeprefix("sc-domain:").encode("idna").lower()
        belongs = host == domain or host.endswith(b"." + domain)
    else:
        belongs = value.startswith(site)
    if not belongs:
        raise RuntimeError("The page must belong to the selected property.")


def search_request(args):
    dims = [] if args.dimensions == ["total"] else args.dimensions
    valid = {"date", "country", "device", "page"}
    if args.scope == "overall" and args.type == "web":
        valid.update(("query", "brandedClassification"))
    if not set(dims) <= valid or len(set(dims)) != len(dims):
        raise RuntimeError("Unsupported or duplicate dimensions for this type and scope.")
    if args.limit is not None and not 1 <= args.limit <= 25000:
        raise RuntimeError("Use --limit 1..25000.")
    if args.offset is not None and args.offset < 0:
        raise RuntimeError("Use --offset >= 0.")
    request = {"dimensions": dims, "scope": args.scope, "type": args.type}
    if args.live or args.date_from is not None or args.date_to is not None:
        for value in (args.date_from, args.date_to):
            if not value or date.fromisoformat(value).isoformat() != value:
                raise RuntimeError("Use both --date-from and --date-to in YYYY-MM-DD format.")
        if args.date_from > args.date_to:
            raise RuntimeError("Dates must be in chronological order.")
        if args.scope == "generativeAi" and args.date_from < "2026-05-18":
            raise RuntimeError("Generative AI data starts on 2026-05-18.")
        request.update(startDate=args.date_from, endDate=args.date_to)
    for key, value in (("startRow", args.offset), ("rowLimit", args.limit)):
        if value is not None:
            request[key] = value
    return request


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="service", required=True)
    for name in ("sites", "search", "inspect"):
        command = commands.add_parser(name, allow_abbrev=False)
        source = command.add_mutually_exclusive_group(required=True)
        source.add_argument("--input", type=Path)
        source.add_argument("--live", action="store_true")
        command.add_argument("--raw", action="store_true", help="Print original API JSON for local replay")
        if name != "sites":
            command.add_argument("--site", help="Exact domain or URL-prefix property from sites")
        if name == "inspect":
            command.add_argument("--url", help="URL belonging to the selected property")
        if name == "search":
            command.add_argument("--dimensions", nargs="+", required=True)
            command.add_argument("--scope", required=True, choices=["overall", "generativeAi"])
            command.add_argument("--type", choices=["web", "webMultimodal", "discover"], default="web")
            command.add_argument("--date-from")
            command.add_argument("--date-to")
            command.add_argument("--limit", type=int)
            command.add_argument("--offset", type=int)
    args = parser.parse_args(argv)
    if args.raw and not args.live:
        parser.error("--raw requires --live.")
    try:
        data = None if args.live else json.loads(args.input.read_text(encoding="utf-8-sig"))
        if args.service != "sites":
            if args.live and not args.site:
                parser.error("Provide --site for this live request.")
            if args.site is not None:
                validate_site(args.site)
        if args.service == "search":
            request = search_request(args)
            if args.live:
                request.setdefault("rowLimit", 1000)
                request.setdefault("startRow", 0)
                request["dataState"] = "final"
                path = "/webmasters/v3/sites/" + quote(args.site, safe="") + "/searchAnalytics/query"
                data = fetch("www.googleapis.com", path, request)
            report = {} if args.raw else search(data, request, args.site)
        elif args.service == "inspect":
            if args.live and not args.url:
                parser.error("Provide --url for a live inspection.")
            if args.url is not None:
                check_page(args.site, args.url)
            if args.live:
                data = fetch("searchconsole.googleapis.com", "/v1/urlInspection/index:inspect",
                             {"inspectionUrl": args.url, "siteUrl": args.site})
            report = {} if args.raw else {"url": args.url, **inspect_url(data)}
        else:
            if args.live:
                data = fetch("www.googleapis.com", "/webmasters/v3/sites")
            report = {} if args.raw else sites(data)
        output = {"service": args.service, "source": "api" if args.live else "file", **report}
        if args.service != "sites":
            output["site"] = args.site
        result = json.dumps(data if args.raw else output, ensure_ascii=False, indent=2, allow_nan=False)
    except RuntimeError as error:
        parser.error(str(error))
    except (OSError, http.client.HTTPException):
        parser.error("Search Console connection failed." if args.live else "Cannot read input file.")
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
        parser.error("Invalid Search Console response or parameters.")
    print(result)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
