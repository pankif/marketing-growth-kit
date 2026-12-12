"""Inspect a saved HTML response. The page URL is metadata, never fetched."""

import argparse
from collections import Counter
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import sys
from urllib.parse import urldefrag, urljoin, urlsplit


def schema_types(value):
    """Top-level and @graph declarations only. This is not schema validation."""
    if isinstance(value, list):
        for item in value:
            yield from schema_types(item)
    elif isinstance(value, dict):
        types = value.get("@type", [])
        for item in types if isinstance(types, list) else [types]:
            if isinstance(item, str):
                yield item
        yield from schema_types(value.get("@graph"))


class Page(HTMLParser):
    SKIP = {"svg", "template", "script", "style", "textarea", "noscript"}
    AREAS = {"main", "header", "nav", "footer", "aside", "article"}

    def __init__(self):
        super().__init__()
        self.skipped = []
        self.has_html = False
        self.language = None
        self.base = None
        self.canonicals = []
        self.descriptions = []
        self.robots = {}
        self.texts = {"title": [], "h1": []}
        self.open_text = {}
        self.areas = []
        self.links = []
        self.ld_blocks = []
        self.in_ld = False

    def handle_starttag(self, tag, attrs):
        if tag in {"html", "head", "body", "title", "meta", "link", "h1", "main", "script"}:
            self.has_html = True
        attr = {name: value or "" for name, value in attrs}
        if tag == "script" and not self.skipped:
            self.in_ld = attr.get("type", "").split(";")[0].strip().lower() == "application/ld+json"
            if self.in_ld:
                self.ld_blocks.append([])
        if tag in self.SKIP:
            self.skipped.append(tag)
        if self.skipped:
            return
        if tag in self.AREAS:
            self.areas.append(tag)
        if tag == "a" and "href" in attr:
            area = self.areas[-1] if self.areas else "body"
            self.links.append({"href": attr["href"].strip(), "area": area, "text": ""})
            self.open_text["a"] = []
        if tag == "html":
            self.language = attr.get("lang", "").strip() or None
        if tag == "base" and "href" in attr and self.base is None:
            self.base = attr["href"].strip()
        if tag == "link" and "canonical" in attr.get("rel", "").lower().split():
            self.canonicals.append(attr.get("href", "").strip())
        if tag == "meta":
            name = attr.get("name", "").strip().lower()
            content = attr.get("content", "").strip()
            if name == "description":
                self.descriptions.append(content)
            if name in {"robots", "googlebot", "yandex", "bingbot"}:
                self.robots.setdefault(name, []).append(content)
        if tag in self.texts:
            self.open_text[tag] = []
        elif tag == "br":
            self.handle_data(" ")

    def handle_data(self, data):
        if self.in_ld:
            self.ld_blocks[-1].append(data)
        if not self.skipped:
            for parts in self.open_text.values():
                parts.append(data)

    def handle_endtag(self, tag):
        if tag == "script":
            self.in_ld = False
        if self.skipped:
            if self.skipped[-1] == tag:
                self.skipped.pop()
            return
        if self.areas and self.areas[-1] == tag:
            self.areas.pop()
        if tag in self.open_text:
            text = " ".join("".join(self.open_text.pop(tag)).split())
            if tag == "a":
                self.links[-1]["text"] = text
            else:
                self.texts[tag].append(text)


def canonical_key(value):
    parts = urlsplit(value)
    default_port = {"http": 80, "https": 443}.get(parts.scheme)
    if default_port and (not parts.hostname or parts.username is not None):
        raise ValueError("Invalid host or credentials in URL")
    port = parts.port if parts.port is not None else default_port
    return parts.scheme, parts.hostname, port, parts.path or "/", parts.query, parts.fragment


def resolve_canonical(value, base):
    if not value:
        return ""
    try:
        target = urljoin(base, value)
        if canonical_key(target)[0] in {"http", "https"}:
            return target
    except ValueError:
        pass
    return None


def summarize_links(links, url, base):
    internal = []
    other_hosts = Counter()
    invalid = 0
    current = canonical_key(urldefrag(url).url)
    for link in links:
        try:
            target = urldefrag(urljoin(base, link["href"])).url
            key = canonical_key(target)
        except ValueError:
            invalid += 1
            continue
        if key[:3] == current[:3]:
            if key != current:
                internal.append({"url": target, "text": link["text"], "area": link["area"]})
        elif key[0] in {"http", "https"} and key[1]:
            other_hosts[key[1]] += 1
    return internal, other_hosts, invalid


def audit(source, url):
    address = urlsplit(url)
    if (address.scheme not in {"https", "http"} or not address.hostname
            or address.username is not None or address.port == 0
            or any(c.isspace() for c in url)):
        raise ValueError("Expected an absolute HTTP(S) page URL without credentials")
    page = Page()
    page.feed(source)
    page.close()
    if not page.has_html:
        raise ValueError("No recognizable HTML page in the input")
    base = urljoin(url, page.base or "")
    internal, other_hosts, invalid = summarize_links(page.links, url, base)
    canonicals = [resolve_canonical(value, base) for value in page.canonicals]
    flags = []
    if invalid:
        flags.append("invalid_link")
    types = set()
    for parts in page.ld_blocks:
        try:
            types.update(schema_types(json.loads("".join(parts))))
        except (ValueError, RecursionError):
            if "invalid_json_ld" not in flags:
                flags.append("invalid_json_ld")
    for name, values in [
        ("title", page.texts["title"]), ("description", page.descriptions),
        ("h1", page.texts["h1"]), ("canonical", canonicals),
    ]:
        if not values:
            flags.append("missing_" + name)
        elif "" in values:
            flags.append("empty_" + name)
    if len(page.texts["title"]) > 1:
        flags.append("multiple_titles")
    if len(page.descriptions) > 1:
        flags.append("multiple_descriptions")
    if len(canonicals) > 1:
        flags.append("multiple_canonicals")
    if None in canonicals:
        flags.append("invalid_canonical")
    if len({canonical_key(c) for c in canonicals if c}) > 1:
        flags.append("conflicting_canonicals")
    for name, contents in page.robots.items():
        # "max-image-preview: none" has a value, not a standalone "none" rule.
        rules = re.sub(r":\s+", ":", " ".join(contents).lower())
        directives = rules.replace(",", " ").split()
        if "noindex" in directives or "none" in directives:
            flags.append("noindex:" + name)
    return {
        "url": url,
        "language": page.language,
        "titles": page.texts["title"],
        "descriptions": page.descriptions,
        "h1": page.texts["h1"],
        "canonicals": canonicals,
        "robots": page.robots,
        "json_ld_types": sorted(types),
        "internal_links": internal,
        "invalid_links": invalid,
        "other_hosts": other_hosts,
        "flags": flags,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("html", type=Path, help="Local UTF-8 HTML file")
    parser.add_argument("--url", required=True, help="Original page URL")
    args = parser.parse_args()
    try:
        source = args.html.read_text(encoding="utf-8-sig")
        report = audit(source, args.url)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
