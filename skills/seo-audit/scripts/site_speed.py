"""Keep saved Lighthouse runs and CrUX field measurements separate."""

import math


def number(value):
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError
    value = float(value)
    if not math.isfinite(value) or value < 0:
        raise ValueError
    return value


def field(record):
    key = record["key"]
    if ("url" in key) == ("origin" in key):
        raise ValueError
    scope = "url" if "url" in key else "origin"
    metrics = record["metrics"]
    names = {"lcp_ms": "largest_contentful_paint", "inp_ms": "interaction_to_next_paint",
             "cls": "cumulative_layout_shift"}
    limits = {"lcp_ms": 2500, "inp_ms": 200, "cls": 0.1}
    p75 = {k: number(metrics.get(name, {}).get("percentiles", {}).get("p75"))
           for k, name in names.items()}
    over = [k for k, value in p75.items() if value is not None and value > limits[k]]
    return {"source": "crux", "scope": scope, scope: key[scope], "device": key.get("formFactor"),
            "period": record.get("collectionPeriod"), "p75": p75, "over_good_threshold": over,
            "all_good": None if None in p75.values() else not over}


def read_speed(data):
    if "record" in data:
        return field(data["record"])
    lab = data.get("lighthouseResult", data)
    audits = lab["audits"]
    score = number(lab["categories"]["performance"].get("score"))
    if score is not None and score > 1:
        raise ValueError
    config = lab.get("configSettings", {})
    url = lab.get("finalDisplayedUrl") or lab.get("finalUrl") or lab["requestedUrl"]
    report = {"source": "lighthouse", "scope": "url", "url": url, "date": lab.get("fetchTime"),
              "device": config.get("formFactor") or config.get("emulatedFormFactor"),
              "performance": round(score * 100) if score is not None else None,
              "psi_field_not_imported": "loadingExperience" in data or "originLoadingExperience" in data}
    for key, name in (("lcp_ms", "largest-contentful-paint"), ("cls", "cumulative-layout-shift"),
                      ("tbt_ms", "total-blocking-time"), ("fcp_ms", "first-contentful-paint")):
        report[key] = number(audits.get(name, {}).get("numericValue"))
    return report
