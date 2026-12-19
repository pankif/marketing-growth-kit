"""Compare two locally labelled waves of AI answers in the geo.py input format."""

import argparse
import json
from pathlib import Path
from statistics import mean
import sys
from urllib.parse import urlsplit


sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    from geo import host, normalize, report, summarize
finally:
    sys.path.pop(0)


FIELDS = ("engine", "model", "mode", "prompted")


class ComparisonError(ValueError):
    """A message safe to display without echoing private answers."""


def definitions(data):
    return {brand["name"]: (sorted(map(normalize, brand.get("aliases", []))),
                            sorted(map(host, brand["domains"]))) for brand in data["brands"]}


def wave(data):
    checked = report(data)
    if len({g["date"] for g in checked["groups"]}) != 1:
        raise ComparisonError("Use one observation date per file.")
    items = {item["id"]: item for item in data["observations"]}
    groups = {}
    for group in checked["groups"]:
        key = tuple(group[field] for field in FIELDS)
        questions = groups.setdefault(key, {})
        for item_id in group["ids"]:
            item = items[item_id]
            questions.setdefault(normalize(item["question"]), []).append(item)
    return checked["groups"][0]["date"], groups


def source_hosts(before, after, brands):
    domains = [(host(d), b["name"]) for b in brands for d in b["domains"]]
    sources = {}
    for field, items in (("previous_ids", before), ("current_ids", after)):
        for item in items:
            if item["status"] != "ok":
                continue
            for name in {host(urlsplit(url).hostname) for url in item.get("sources", [])}:
                brand = next((b for d, b in domains if name.endswith(d)), None)
                entry = sources.setdefault(name, {"host": name[1:], "brand": brand,
                                                  "previous_ids": [], "current_ids": []})
                entry[field].append(item["id"])
    return [sources[key] for key in sorted(sources)]


def question(before, after, brands):
    old, new = summarize(before, brands), summarize(after, brands)
    old["ids"] = [row["id"] for row in before]
    new["ids"] = [row["id"] for row in after]
    if old["skipped"] or new["skipped"]:
        status = "skipped_attempts"
    elif old["answers"] != new["answers"]:
        status = "different_repeats"
    else:
        status = "comparable"
    complete_sources = (status == "comparable" and
                        all("sources" in item for item in before + after))
    changes = {}
    for name in old["brands"]:
        a, b = old["brands"][name], new["brands"][name]
        state = status
        if state == "comparable" and (a["needs_review"] or b["needs_review"]):
            state = "needs_review"
        changes[name] = {"status": state}
        for label, field in (("recommendation", "recommendations"), ("mention", "mentions"),
                             ("against", "against")):
            diff = None
            if state == "comparable":
                diff = round(100 * (b[field] - a[field]) / old["answers"], 2)
            changes[name][label + "_change_pp"] = diff
        changes[name]["link_change_pp"] = (
            round(100 * (b["linked_answers"] - a["linked_answers"]) / old["answers"], 2)
            if complete_sources else None)
    return {"question": before[0]["question"], "previous": old, "current": new, "changes": changes,
            "single_run": min(old["answers"], new["answers"]) == 1,
            "sources_comparable": complete_sources, "source_hosts": source_hosts(before, after, brands)}


def recommendations(rows, name, same_questions):
    """Only average a fully matched panel. Weight each question equally."""
    usable = [r for r in rows if r["changes"][name]["status"] == "comparable"]
    result = {"comparable_questions": len(usable), "previous_pct": None,
              "current_pct": None, "change_pp": None}
    if not same_questions or not usable or len(usable) != len(rows):
        return result

    def rate(period):
        return 100 * mean(r[period]["brands"][name]["recommendations"] / r[period]["answers"]
                          for r in usable)

    before, after = rate("previous"), rate("current")
    result.update(previous_pct=round(before, 2), current_pct=round(after, 2),
                  change_pp=round(after - before, 2))
    return result


def compare(previous, current):
    start, old = wave(previous)
    end, new = wave(current)
    if start >= end:
        raise ComparisonError("Use two distinct dates in chronological order.")
    if (previous["language"] != current["language"] or previous["market"] != current["market"]
            or definitions(previous) != definitions(current)):
        raise ComparisonError("Market, language, brands, aliases and domains must match.")
    groups = []
    for key in sorted(old.keys() | new.keys()):
        before, after = old.get(key, {}), new.get(key, {})
        rows = [question(before[q], after[q], previous["brands"])
                for q in sorted(before.keys() & after.keys())]
        groups.append({
            **dict(zip(FIELDS, key, strict=True)),
            "questions": rows,
            "recommendations": {
                b["name"]: recommendations(rows, b["name"], before.keys() == after.keys())
                for b in previous["brands"]
            },
            "only_previous": [before[q][0]["question"] for q in sorted(before.keys() - after.keys())],
            "only_current": [after[q][0]["question"] for q in sorted(after.keys() - before.keys())],
        })
    return {"market": previous["market"], "language": previous["language"],
            "dates": [start, end], "groups": groups}


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--previous", required=True, type=Path)
    parser.add_argument("--current", required=True, type=Path)
    args = parser.parse_args()
    try:
        previous = json.loads(args.previous.read_text(encoding="utf-8-sig"))
        current = json.loads(args.current.read_text(encoding="utf-8-sig"))
        print(json.dumps(compare(previous, current), ensure_ascii=False, indent=2, allow_nan=False))
    except ComparisonError as error:
        parser.error(str(error))
    except OSError:
        parser.error("Cannot read the input files.")
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
        parser.error("Invalid sample. Check brands, observations and review evidence.")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
