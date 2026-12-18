"""Audit saved HTML or explicitly crawl a small sample of your own HTTPS site."""

import argparse
from collections import Counter, deque
import json
from pathlib import Path
import re
import sys
from urllib.parse import urljoin, urlsplit, urlunsplit
from xml.etree import ElementTree

# Keep the skill portable, including when Python's isolated mode omits the script directory.
sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    from audit_html import audit
    from site_fetch import Client, eligible
    from site_robots import BOT, Robots
    from site_speed import read_speed
finally:
    sys.path.pop(0)


def address(value):
    url = urlsplit(value)
    if (url.scheme not in ("http", "https") or not url.hostname or url.username is not None
            or any(c.isspace() for c in value) or "\\" in value or url.port == 0):
        raise ValueError
    host = url.hostname.encode("idna").decode("ascii").lower()
    if ":" in host:
        host = f"[{host}]"
    if url.port is not None and url.port != (443 if url.scheme == "https" else 80):
        host += f":{url.port}"
    return urlunsplit((url.scheme, host, url.path or "/", url.query, ""))


def local_file(root, name):
    relative = Path(name)
    if relative.anchor or ".." in relative.parts or ":" in name:
        raise ValueError
    root = root.resolve()
    path = (root / relative).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError
    return path.read_text(encoding="utf-8-sig")


def header_flags(headers):
    flags = []
    for header in headers:
        bot = "robots"
        for value in header.lower().split(","):
            rule = value.strip()
            match = re.match(r"^([\w-]+):\s*(.*)$", rule)
            if match:
                if match[1] in {"max-snippet", "max-image-preview", "max-video-preview", "unavailable_after"}:
                    continue
                bot, rule = match.groups()
            if set(rule.split()) & {"noindex", "none"}:
                flags.append("header_noindex:" + bot)
    return list(dict.fromkeys(flags))


def page(url, item, source):
    status = item.get("status")
    content_type = item.get("content_type", "").partition(";")[0].strip().lower()
    headers = item.get("x_robots_tag", [])
    if isinstance(headers, str):
        headers = [headers]
    if not isinstance(headers, list):
        raise ValueError
    flags = header_flags(headers)
    html = location = None
    if status in (301, 302, 303, 307, 308):
        flags.append("redirect")
        if item.get("location"):
            try:
                location = address(urljoin(url, item["location"]))
            except ValueError:
                flags.append("invalid_location")
        else:
            flags.append("missing_location")
    elif status and not 200 <= status < 300:
        flags.append("http_error" if status >= 400 else "unexpected_status")
    elif content_type and content_type not in {"text/html", "application/xhtml+xml"}:
        flags.append("non_html")
    elif source is None:
        flags.append("missing_snapshot")
    else:
        try:
            html = audit(source, url)
        except (ValueError, AssertionError, RecursionError):
            flags.append("invalid_html")
    return {"url": url, "status": status, "location": location, "content_type": content_type or None,
            "x_robots_tag": headers, "flags": flags, "html": html}


def saved(path):
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    start = address(data["start_url"])
    known = set()
    pages = []
    for item in data["pages"]:
        url = address(item["url"])
        if url in known or urlsplit(url)[:2] != urlsplit(start)[:2]:
            raise ValueError
        known.add(url)
        status = item.get("status")
        if status is not None and (type(status) is not int or not 100 <= status <= 599):
            raise ValueError
        source = local_file(path.parent, item["html"]) if "html" in item else None
        pages.append(page(url, item, source))
    if start not in known:
        raise ValueError
    return {"start_url": start, "source": "file", "pages": pages}


def links(row):
    if row["html"]:
        for link in row["html"]["internal_links"]:
            try:
                yield address(link["url"])
            except ValueError:
                continue


def check_targets(row, pages):
    seen = {row["url"]}
    target = row["location"]
    while target:
        if target in seen:
            row["flags"].append("redirect_loop")
            return
        seen.add(target)
        if target not in pages or pages[target]["status"] is None:
            row["flags"].append("redirect_unverified")
            return
        if pages[target]["status"] >= 400:
            row["flags"].append("redirect_http_error")
        target = pages[target]["location"]
    if len(seen) > 2:
        row["flags"].append("redirect_chain")
    values = row["html"]["canonicals"] if row["html"] else []
    if len(values) != 1 or not values[0]:
        return
    try:
        target = address(values[0])
    except ValueError:
        row["flags"].append("invalid_canonical")
        return
    if target == row["url"]:
        return
    row["flags"].append("canonical_elsewhere")
    other = pages.get(target)
    if not other or other["status"] is None:
        row["flags"].append("canonical_unverified")
    elif other["status"] >= 400:
        row["flags"].append("canonical_http_error")
    elif other["location"]:
        row["flags"].append("canonical_redirect")
    elif ("header_noindex:robots" in other["flags"] or
          (other["html"] and "noindex:robots" in other["html"]["flags"])):
        row["flags"].append("canonical_noindex")


def analyze(report, robots=None):
    if robots is not None:
        report["robots"] = {"sitemaps": robots.sitemaps, "crawl_delay": robots.delay}
    pages = {p["url"]: p for p in report["pages"]}
    graph = {}
    issues = []
    titles = {"title": {}, "description": {}, "h1": {}}
    for url, row in pages.items():
        row["blocked_for"] = robots.blocked(url) if robots is not None else None
        check_targets(row, pages)
        graph[url] = list(dict.fromkeys(links(row)))
        for target in graph[url]:
            status = pages.get(target, {}).get("status")
            if status is not None and 200 <= status < 300:
                continue
            if status is not None and status >= 400:
                kind = "http_error"
            elif status is not None and "redirect" in pages[target]["flags"]:
                kind = "redirect"
            else:
                kind = "unverified"
            issues.append({"from": url, "to": target, "status": status, "kind": kind})
        if row["location"]:
            graph[url].append(row["location"])
        if row["html"]:
            for name, field in (("title", "titles"), ("h1", "h1"), ("description", "descriptions")):
                values = row["html"][field]
                if len(values) == 1 and values[0]:
                    key = " ".join(values[0].casefold().split())
                    titles[name].setdefault(key, []).append(url)

    depths = {report["start_url"]: 0}
    queue = deque(depths)
    while queue:
        parent = queue.popleft()
        for target in graph.get(parent, []):
            if target in pages and target not in depths:
                depths[target] = depths[parent] + 1
                queue.append(target)
    for url, row in pages.items():
        row["depth"] = depths.get(url)
    report["link_issues"] = issues
    report["unreachable_in_sample"] = [url for url in pages if url not in depths]
    report["duplicates"] = {name: [urls for urls in groups.values() if len(urls) > 1]
                            for name, groups in titles.items()}


def sitemap_info(source, start):
    if "<!DOCTYPE" in source.upper():
        raise ValueError
    try:
        root = ElementTree.fromstring(source)
    except ElementTree.ParseError as exc:
        raise ValueError from exc
    kind = root.tag.split("}")[-1]
    if kind not in {"urlset", "sitemapindex"}:
        raise ValueError
    tag = "url" if kind == "urlset" else "sitemap"
    entries = {}
    outside = 0
    for node in root.findall("{*}" + tag):
        url = address(node.findtext("{*}loc", "").strip())
        if urlsplit(url)[:2] != urlsplit(start)[:2]:
            outside += 1
            continue
        entries[url] = entries.get(url, 0) + 1
    key = "urls" if kind == "urlset" else "children"
    return {key: list(entries), "duplicates": [url for url, n in entries.items() if n > 1],
            "outside_origin": outside}


def check_sitemap(report):
    sitemap = report["sitemap"]
    if "children" in sitemap:
        return
    listed = set(sitemap["urls"])
    pages = {p["url"]: p for p in report["pages"]}
    sitemap["unchecked"] = [url for url in sitemap["urls"] if url not in pages or pages[url]["status"] is None]
    sitemap["not_listed"] = [url for url, row in pages.items() if row["html"] and url not in listed]
    for url, row in pages.items():
        if url not in listed:
            continue
        flags = row["flags"] + (row["html"]["flags"] if row["html"] else [])
        for flag in flags:
            if flag in {"redirect", "http_error"} or flag.startswith(("header_noindex:", "noindex:")):
                marker = "sitemap_" + flag.removeprefix("header_")
                if marker not in row["flags"]:
                    row["flags"].append(marker)


class CrawlError(Exception):
    pass


def crawl(raw, limit):
    start = address(raw)
    if "?" in raw or "#" in raw or not eligible(start, start):
        raise CrawlError("Expected a public HTTPS page on your own host without credentials, port or query.")
    try:
        client = Client(start)
    except (OSError, ValueError) as exc:
        raise CrawlError("Cannot resolve a public site address. Check the hostname and DNS.") from exc
    rules = client.get(urljoin(start, "/robots.txt"))
    if rules.get("error") or rules["status"] not in (200, 404, 410):
        detail = rules.get("error") or rules["status"]
        raise CrawlError(f"Cannot verify robots.txt ({detail}). Stopped before fetching pages.")
    source = rules.get("body", "")
    lines = [line.partition("#")[0].strip().lower() for line in source.splitlines()]
    if ("\x00" in source or any(line.startswith("<") for line in lines)
            or (any(lines) and not any(re.match(r"^(user-agent|sitemap)\s*:\s*\S+", line)
                                        for line in lines))):
        raise CrawlError("Invalid robots.txt response.")
    robots = Robots(source)
    if robots.delay > 10:
        raise CrawlError("Crawl-delay exceeds 10 seconds. Use saved files.")
    client.delay = max(client.delay, robots.delay)
    if BOT in robots.blocked(start):
        raise CrawlError("The start page is disallowed by robots.txt.")

    skipped = Counter()
    stats = {"max_pages": limit, "robots_status": rules["status"], "sitemap_status": None,
             "skipped": skipped, "warnings": []}
    report = {"start_url": start, "source": "live", "pages": [], "crawl": stats}
    maps = robots.sitemaps or [urljoin(start, "/sitemap.xml")]
    for candidate in maps:
        try:
            target = address(candidate)
        except ValueError:
            continue
        if target == start or not eligible(target, start, sitemap=True) or BOT in robots.blocked(target):
            continue
        reply = client.get(target)
        stats.update(sitemap_status=reply["status"], sitemap_url=target)
        if reply["status"] in (429, 503):
            raise CrawlError("Site busy during sitemap request. Stopped before fetching pages.")
        if "body" in reply:
            try:
                report["sitemap"] = sitemap_info(reply["body"], start)
            except ValueError:
                stats["warnings"].append("invalid_sitemap")
        elif reply.get("error"):
            stats["warnings"].append("sitemap_" + reply["error"])
        break

    seen = {start}
    queue = deque([start])
    extra = report.get("sitemap", {}).get("urls", [])
    while (queue or extra) and len(report["pages"]) < limit:
        if not queue:
            queue.extend(url for url in extra if url not in seen)
            seen.update(queue)
            extra = []
            if not queue:
                break
        url = queue.popleft()
        if not eligible(url, start):
            skipped["outside_or_filtered"] += 1
            continue
        if BOT in robots.blocked(url):
            skipped["robots"] += 1
            continue
        reply = client.get(url)
        row = page(url, reply, reply.get("body"))
        report["pages"].append(row)
        if reply.get("error"):
            row["flags"].append(reply["error"])
        if row["status"] in (429, 503):
            stats["warnings"].append("stopped_busy")
            break
        children = [row["location"]] if row["location"] else links(row)
        for child in children:
            if child not in seen:
                seen.add(child)
                queue.append(child)
    stats.update(requests=client.requests, limit_reached=len(report["pages"]) == limit)
    return report, robots


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--input", type=Path, help="Local JSON manifest, offline")
    mode.add_argument("--live", help="Explicit consent to GET public pages of your own HTTPS host")
    parser.add_argument("--max-pages", type=int, help="1–50, default 10, plus robots.txt and up to one sitemap")
    parser.add_argument("--sitemap", type=Path)
    parser.add_argument("--robots", type=Path)
    parser.add_argument("--speed", action="append", default=[], type=Path)
    args = parser.parse_args(argv)
    try:
        if args.live is not None:
            if args.robots or args.sitemap or args.speed:
                parser.error("Use --input for local files.")
            if args.max_pages is not None and not 1 <= args.max_pages <= 50:
                parser.error("--max-pages must be between 1 and 50.")
            report, robots = crawl(args.live, args.max_pages or 10)
        else:
            if args.max_pages is not None:
                parser.error("--max-pages requires --live.")
            report = saved(args.input)
            robots = Robots(args.robots.read_text(encoding="utf-8-sig")) if args.robots else None
        analyze(report, robots)
        if args.sitemap:
            report["sitemap"] = sitemap_info(args.sitemap.read_text(encoding="utf-8-sig"), report["start_url"])
        if "sitemap" in report:
            check_sitemap(report)
        report["speed"] = []
        for path in args.speed:
            row = read_speed(json.loads(path.read_text(encoding="utf-8-sig")))
            target = urlsplit(address(row[row["scope"]]))
            if target[:2] != urlsplit(report["start_url"])[:2]:
                raise ValueError
            if row["scope"] == "origin" and (target.path != "/" or target.query):
                raise ValueError
            report["speed"].append(row)
        print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
    except CrawlError as exc:
        parser.error(str(exc))
    except (ValueError, KeyError, TypeError, OSError, AttributeError, OverflowError, RecursionError):
        parser.error("Invalid site data. Check the manifest, paths and files.")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
