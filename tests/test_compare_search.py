"""Compare saved reports through the public offline CLI in an isolated directory."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "skills/seo-strategy/scripts/compare_search.py"
EXAMPLE = ROOT / "examples/ceramics"
PYTHON = [sys.executable, "-I", "-S", "-B", "-X", "utf8"]


def run_cli(script, *args):
    with tempfile.TemporaryDirectory() as work:
        flags = []
        for i, value in enumerate(args):
            if isinstance(value, dict):
                path = Path(work) / f"отчёт {i}.json"
                path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8-sig")
                value = path
            flags.append(str(value))
        return subprocess.run([*PYTHON, str(script), *flags], encoding="utf-8", cwd=work,
                              capture_output=True, timeout=10)


def google(day, *rows):
    return {"service": "search", "site": "sc-domain:studio.example",
            "source": "file", "warnings": ["top_rows_only"], "aggregation": "byProperty",
            "request": {"startDate": day, "endDate": day, "scope": "overall",
                        "type": "web", "dimensions": ["query"]},
            "rows": [{"dimensions": {"query": term}, "clicks": clicks, "impressions": views,
                      "position": 3, "ctr_pct": 100 * clicks / views if views else None}
                     for term, clicks, views in rows]}


class CompareSearchTest(unittest.TestCase):
    def compare(self, before, after, *, error=False, same=True):
        args = ["--previous", before, "--current", after]
        if same:
            args.append("--same-segment")
        result = run_cli(SCRIPT, *args)
        if error:
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertFalse(result.stdout)
            self.assertNotIn("Traceback", result.stderr)
            return result.stderr
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_matched_terms_are_sorted_by_click_change_and_unseen_terms_are_unknown(self):
        before = google("2026-03-03", ("чашка", 1, 30), ("ваза", 20, 200), ("редкий", 50, 400))
        after = google("2026-03-10", ("чашка", 6, 60), ("ваза", 12, 150), ("другой", 2, 60))
        result = self.compare(before, after)
        self.assertEqual([(r["dimensions"]["query"], r["click_change"]) for r in result["rows"]],
                         [("ваза", -8), ("чашка", 5)])
        self.assertEqual(result["only_previous"], [{"query": "редкий"}])
        self.assertEqual(result["only_current"], [{"query": "другой"}])
        self.assertIn("top_rows_only", result["warnings"])

    def test_requires_confirmation_and_comparable_properties_windows_and_search_types(self):
        before = google("2026-03-03", ("чашка", 1, 30))
        after = google("2026-03-10", ("чашка", 6, 60))
        self.assertIn("--same-segment", self.compare(before, after, same=False, error=True))
        for field, value in (("site", None), ("site", "sc-domain:other.example"),
                             ("service", "webmaster"), ("aggregation", "byPage")):
            with self.subTest(field=field, value=value):
                self.compare(before, {**after, field: value}, error=True)
        for changes in ({"scope": "generativeAi"}, {"type": "discover"}, {"dimensions": ["page"]},
                        {"startDate": "2026-03-09"}, {"endDate": None},
                        {"startDate": "2026-03-03", "endDate": "2026-03-03"}):
            with self.subTest(changes=changes):
                self.compare(before, {**after, "request": {**after["request"], **changes}}, error=True)
        self.compare(after, before, error=True)
        result = self.compare(before, after)
        self.assertEqual(result["periods"], [["2026-03-03", "2026-03-03"], ["2026-03-10", "2026-03-10"]])
        self.assertEqual(result["service"], "search")

    def test_splits_change_at_previous_ctr_with_no_division_by_zero(self):
        before = google("2026-03-03", ("чашка", 20, 200), ("кружка", 0, 0), ("ваза", 0, 500))
        after = google("2026-03-10", ("чашка", 10, 250), ("кружка", 1, 25), ("ваза", 4, 200))
        rows = self.compare(before, after)["rows"]
        row = rows[0]
        self.assertEqual(row["click_change"], -10)
        self.assertEqual(row["impression_change"], 50)
        self.assertEqual(row["ctr_change_pp"], -6)
        self.assertEqual(row["previous"]["position"], 3)
        self.assertEqual(row["click_components"], {"impressions": 5, "ctr": -15})
        self.assertIsNone(rows[1]["click_components"])
        self.assertIsNone(rows[1]["ctr_change_pp"])
        self.assertEqual(rows[2]["click_components"], {"impressions": 0, "ctr": 4})

    def test_rejects_malformed_or_incomplete_rows_without_echoing_search_terms(self):
        before = google("2026-03-03", ("личный запрос", 4, 33))
        after = google("2026-03-10", ("личный запрос", 3, 45))
        row = after["rows"][0]
        for patch in ({"clicks": -1}, {"clicks": True}, {"position": 0}, {"impressions": float("inf")},
                      {"dimensions": {"page": "личный запрос"}}, {"impressions": 0}):
            with self.subTest(patch=patch):
                message = self.compare(before, {**after, "rows": [{**row, **patch}]}, error=True)
                self.assertNotIn("личный запрос", message)
        for patch in ({"rows": [row, row]}, {"warnings": ["incomplete"]}, {"metadata": {"first": 1}},
                      {"request": {**after["request"], "startRow": 10}}):
            with self.subTest(patch=patch):
                self.compare(before, {**after, **patch}, error=True)

    def test_reads_real_converter_output_keeps_ai_scope_and_rejects_date_grouping(self):
        def convert(day):
            proc = run_cli(ROOT / "skills/google-search-console/scripts/gsc.py", "search", "--input",
                           EXAMPLE / "google/ai.json", "--site", "sc-domain:studio.example",
                           "--scope", "generativeAi", "--dimensions", "page", "--date-from", day,
                           "--date-to", day)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            return json.loads(proc.stdout)
        before, after = convert("2026-07-01"), convert("2026-07-08")
        result = self.compare(before, after)
        self.assertEqual(result["segment"]["scope"], "generativeAi")
        self.assertIn("included_in_overall", result["warnings"])
        self.assertIsNone(result["rows"][0]["current"]["position"])
        for dimensions in (["date"], ["query"], ["page", "page"]):
            for report in (before, after):
                report["request"]["dimensions"] = dimensions
                report["rows"][0]["dimensions"] = {key: report["request"]["startDate"] for key in dimensions}
            self.compare(before, after, error=True)

    def test_webmaster_uses_weighted_days_and_keeps_a_related_query_out_of_url_statistics(self):
        proc = run_cli(ROOT / "skills/yandex-analytics/scripts/yandex.py", "webmaster", "--input",
                       EXAMPLE / "yandex/webmaster.json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        result = self.compare(EXAMPLE / "strategy/previous.json", json.loads(proc.stdout))
        self.assertEqual(result["periods"], [["2026-03-03", "2026-03-04"], ["2026-03-10", "2026-03-11"]])
        self.assertIn("verify_webmaster_settings", result["warnings"])
        row, = result["rows"]
        self.assertEqual(row["dimensions"], {"page": "https://studio.example/workshops/wheel"})
        self.assertEqual(row["click_change"], -15)
        self.assertEqual(row["current"]["position"], 4.575)
        self.assertEqual(row["click_components"], {"impressions": -15, "ctr": 0})

    def test_webmaster_refuses_partial_reports_and_conflicting_settings(self):
        def report(day):
            return {"service": "webmaster", "partial": False,
                    "request": {"host_id": "https:studio.example:443", "group": "query",
                                "region": 1, "device": "all"},
                    "rows": [{"type": "QUERY", "value": "круг",
                              "days": {day: {"clicks": 2, "impressions": 70}}}]}
        earlier, later = report("2026-03-03"), report("2026-03-10")
        self.compare(earlier, {**later, "partial": True}, error=True)
        for key, value in (("region", 2), ("group", "url"), ("device", "mobile"),
                           ("host_id", "https:other.example:443")):
            with self.subTest(key=key):
                self.compare(earlier, {**later, "request": {**later["request"], key: value}}, error=True)
        result = self.compare(earlier, later)
        self.assertEqual(result["segment"]["region"], 1)
        self.assertNotIn("verify_webmaster_settings", result["warnings"])
        self.assertEqual(result["rows"][0]["dimensions"], {"query": "круг"})

    def test_incomplete_webmaster_terms_stay_out_of_the_loss_list(self):
        def data(a, b):
            point = {"clicks": 2, "impressions": 70}
            return {"service": "webmaster", "partial": False,
                    "rows": [{"type": "QUERY", "value": name, "days": {a: point, b: point}}
                             for name in ("полный", "нет дня", "нет кликов")]}
        earlier, later = data("2026-03-03", "2026-03-04"), data("2026-03-10", "2026-03-11")
        del earlier["rows"][1]["days"]["2026-03-04"]
        later["rows"][2]["days"]["2026-03-10"] = {"impressions": 5}
        result = self.compare(earlier, later)
        self.assertEqual([r["dimensions"] for r in result["rows"]], [{"query": "полный"}])
        self.assertEqual(result["incomplete"], [{"query": "нет дня"}, {"query": "нет кликов"}])
        self.assertEqual(result["only_current"], [])
        self.assertEqual(result["only_previous"], [])

    def test_multiple_pages_are_reviewed_within_query_and_device_without_treating_ties_as_switches(self):
        def data(date, order):
            result = google(date)
            result["request"]["dimensions"] = order
            result["aggregation"] = "byPage"
            for device, views in (("mobile", [90, 10]), ("desktop", [50, 50]), ("tablet", [100, 50])):
                for path, number in zip(("a", "b"), views):
                    result["rows"].append({"dimensions": {"page": f"https://studio.example/{path}",
                                                          "device": device, "query": "занятие"},
                                           "clicks": 2, "impressions": number, "position": 3})
            return result
        old = data("2026-03-03", ["query", "page", "device"])
        new = data("2026-03-10", ["page", "device", "query"])
        new["rows"][1]["impressions"] = 110
        new["rows"][3]["impressions"] = 70
        new["rows"].pop(-2)
        result = self.compare(old, new)
        by_device = {v["dimensions"]["device"]: v for v in result["page_groups"]}
        self.assertEqual(by_device["mobile"]["status"], "different_leader")
        self.assertEqual(by_device["mobile"]["previous_leader"], "https://studio.example/a")
        self.assertEqual(by_device["mobile"]["current_leader"], "https://studio.example/b")
        self.assertEqual(by_device["desktop"]["status"], "tie")
        self.assertIsNone(by_device["desktop"]["previous_leader"])
        self.assertEqual(by_device["tablet"]["status"], "different_pages")
        self.assertNotIn("total_clicks", result)
        new["warnings"].append("row_limit")
        self.assertEqual({g["status"] for g in self.compare(old, new)["page_groups"]}, {"limited"})

    def test_empty_export_cannot_be_read_as_zero_and_property_total_is_a_separate_row(self):
        before = google("2026-03-03", ("чашка", 20, 200))
        after = google("2026-03-10")
        for data in (before, after):
            data["request"]["dimensions"] = []
            data["warnings"] = []
        before["rows"][0]["dimensions"] = {}
        after["warnings"].append("no_rows")
        empty = self.compare(before, after)
        self.assertIn("no_comparable_rows", empty["warnings"])
        self.assertEqual(empty["rows"], [])
        after.update(rows=[{**before["rows"][0], "clicks": 30}], warnings=[])
        result = self.compare(before, after)
        self.assertEqual(result["rows"][0]["click_change"], 10)
        self.assertEqual(result["rows"][0]["current"]["ctr_pct"], 15)
        self.assertFalse(result["warnings"])

    def test_auto_aggregation_is_compared_only_with_auto_and_flagged_for_review(self):
        before = google("2026-03-03", ("чашка", 20, 200))
        after = google("2026-03-10", ("чашка", 15, 170))
        for report in (before, after):
            report["aggregation"] = "auto"
        result = self.compare(before, after)
        self.assertIn("verify_auto_aggregation", result["warnings"])
        self.assertEqual(result["rows"][0]["click_change"], -5)
        self.compare(before, {**after, "aggregation": "byProperty"}, error=True)

    def test_explicit_filters_must_match_even_after_manual_confirmation(self):
        before = google("2026-03-03", ("чашка", 20, 200))
        after = google("2026-03-10", ("чашка", 15, 170))
        filters = [{"filters": [{"dimension": "device", "operator": "equals", "expression": "MOBILE"}]}]
        before["request"]["dimensionFilterGroups"] = filters
        self.compare(before, after, error=True)
        after["request"]["dimensionFilterGroups"] = filters
        self.assertEqual(self.compare(before, after)["rows"][0]["click_change"], -5)


if __name__ == "__main__":
    unittest.main()
