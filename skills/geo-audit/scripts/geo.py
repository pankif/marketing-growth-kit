"""Summarize a locally labelled sample of AI answers without querying providers."""

import argparse
from collections import Counter
from datetime import date
import json
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit


def normalize(value):
    return " ".join(value.casefold().split())


def matches(text, brand, *, question=False):
    text = normalize(text)
    names = [brand["name"], *brand.get("aliases", [])]
    if question:
        names.extend(brand["domains"])
    else:
        text = re.sub(r"https?://\S+", " ", text)
    return any(re.search(r"(?<!\w)" + re.escape(normalize(name)) + r"(?!\w)", text) for name in names)


def share(count, coverage, total):
    return round(100 * count / total, 2) if total and coverage == total else None


def host(value):
    domain = value.rstrip(".").encode("idna").decode("ascii").lower()
    if not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", domain):
        raise ValueError
    return "." + domain


def check_brands(definitions):
    if not isinstance(definitions, list) or not definitions:
        raise ValueError
    labels, domains = set(), set()
    for brand in definitions:
        require_text(brand, "name")
        if not isinstance(brand.get("aliases", []), list) or not isinstance(brand["domains"], list):
            raise ValueError
        for value in [brand["name"], *brand.get("aliases", [])]:
            key = normalize(value)
            if not key or key in labels:
                raise ValueError
            labels.add(key)
        if not brand["domains"]:
            raise ValueError
        for value in brand["domains"]:
            domain = host(value)
            if any(domain.endswith(d) or d.endswith(domain) for d in domains):
                raise ValueError
            domains.add(domain)


def cited(item, brand):
    domains = tuple(host(d) for d in brand["domains"])
    return any(host(urlsplit(url).hostname).endswith(domains)
               for url in item.get("sources", []))


def summarize(items, definitions):
    skipped = Counter(item["status"] for item in items if item["status"] != "ok")
    valid = [item for item in items if item["status"] == "ok"]
    brands = {}
    source_coverage = sum("sources" in item for item in valid)
    for brand in definitions:
        name = brand["name"]
        count = sum(matches(item["answer"], brand) for item in valid)
        linked = sum(cited(item, brand) for item in valid)
        verdicts = {item["id"]: item.get("reviews", {}).get(name, {}).get("verdict") for item in valid}
        pending = [key for key, value in verdicts.items() if value in (None, "unclear")]
        recommended = [key for key, value in verdicts.items() if value == "recommend"]
        counts = Counter(verdicts.values())
        reviewed = len(valid) - len(pending)
        mentions = reviewed - counts["absent"]
        brands[name] = {
            "name_hits": count, "reviewed": reviewed, "needs_review": pending,
            "mentions": mentions, "mention_pct": share(mentions, reviewed, len(valid)),
            "against": counts["against"], "recommendations": len(recommended),
            "recommendation_ids": recommended,
            "recommendation_pct": share(len(recommended), reviewed, len(valid)),
            "source_coverage": source_coverage, "linked_answers": linked,
            "link_pct": share(linked, source_coverage, len(valid)),
        }
    return {"attempts": len(items), "answers": len(valid), "skipped": skipped,
            "unique_questions": len({normalize(item["question"]) for item in valid}), "brands": brands}


def require_text(row, *fields):
    for field in fields:
        if not isinstance(row.get(field), str) or not row[field].strip():
            raise ValueError


def check_item(item, brands):
    require_text(item, "id", "engine", "model", "mode", "date", "question")
    if date.fromisoformat(item["date"]).isoformat() != item["date"]:
        raise ValueError
    if type(item.get("prompted", False)) is not bool:
        raise ValueError
    if item["status"] in ("missing", "refused", "error"):
        if item.get("reviews") or item.get("sources"):
            raise ValueError
        return
    if item["status"] != "ok" or not isinstance(item.get("sources", []), list):
        raise ValueError
    require_text(item, "answer")
    for url in item.get("sources", []):
        link = urlsplit(url)
        if (link.scheme not in ("http", "https") or not link.hostname or link.username is not None
                or link.port == 0 or any(c.isspace() for c in url)):
            raise ValueError
    for name, review in item.get("reviews", {}).items():
        brand = brands[name]
        verdict = review["verdict"]
        if verdict in ("recommend", "neutral", "against"):
            quote = review["quote"]
            if not isinstance(quote, str) or quote not in item["answer"] or not matches(quote, brand):
                raise ValueError
        elif verdict == "absent":
            if matches(item["answer"], brand) and not review.get("reason", "").strip():
                raise ValueError
        elif verdict != "unclear":
            raise ValueError


def report(data):
    require_text(data, "market", "language")
    if not isinstance(data["observations"], list) or not data["observations"]:
        raise ValueError
    definitions = data["brands"]
    check_brands(definitions)
    brands = {brand["name"]: brand for brand in definitions}
    fields = ("engine", "model", "mode", "date")
    groups = {}
    seen = set()
    for item in data["observations"]:
        check_item(item, brands)
        if item["id"] in seen:
            raise ValueError
        seen.add(item["id"])
        prompted = item.get("prompted", False) or any(
            matches(item["question"], b, question=True) for b in definitions)
        key = tuple(item[field] for field in fields) + (prompted,)
        groups.setdefault(key, []).append(item)
    return {
        "market": data["market"], "language": data["language"],
        "groups": [{**dict(zip((*fields, "prompted"), key, strict=True)),
                    "ids": [item["id"] for item in rows], **summarize(rows, definitions)}
                   for key, rows in groups.items()],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("sample", type=Path)
    args = parser.parse_args()
    try:
        data = json.loads(args.sample.read_text(encoding="utf-8-sig"))
        print(json.dumps(report(data), ensure_ascii=False, indent=2, allow_nan=False))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        parser.error("Invalid sample. Check brands, observations and review evidence.")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
