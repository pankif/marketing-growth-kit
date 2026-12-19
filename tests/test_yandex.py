"""The Yandex skill must be testable with no accounts or paid calls."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit


SCRIPT = Path(__file__).resolve().parents[1] / "skills/yandex-analytics/scripts/yandex.py"
MAIN = runpy.run_path(str(SCRIPT))["main"]
DEMO_ENV = {
    "YANDEX_SEARCH_API_KEY": "example-search",
    "YANDEX_FOLDER_ID": "example-folder",
    "YANDEX_METRIKA_TOKEN": "example-metrika",
    "YANDEX_WEBMASTER_TOKEN": "example-webmaster",
}


class YandexTest(unittest.TestCase):
    def request(self, args, responses=(), env=None, status=200):
        stdout, stderr = StringIO(), StringIO()
        with (
            patch.dict(os.environ, DEMO_ENV if env is None else env, clear=True),
            patch("http.client.HTTPSConnection") as https,
            patch("socket.create_connection", side_effect=AssertionError("network disabled")),
            redirect_stdout(stdout), redirect_stderr(stderr),
        ):
            http = https.return_value
            http.getresponse.side_effect = [
                Mock(status=status, read=Mock(return_value=json.dumps(body).encode()))
                for body in responses
            ]
            try:
                MAIN(args)
            except SystemExit as exc:
                self.assertEqual(exc.code, 2)
        self.https = https
        self.calls = http.request.call_args_list
        self.error = stderr.getvalue()
        return json.loads(stdout.getvalue()) if stdout.getvalue() else None

    def offline(self, service, document, *extra):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "учебный ответ.json"
            path.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8-sig")
            return subprocess.run(
                [sys.executable, "-I", "-S", "-B", "-X", "utf8", str(SCRIPT), service,
                 "--input", str(path), *extra],
                cwd=work, capture_output=True, encoding="utf-8", timeout=10,
            )

    def read_report(self, service, document):
        result = self.offline(service, document)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_webmaster_stats_belong_to_page_and_day(self):
        report = self.read_report("webmaster", {
            "count": 20,
            "text_indicator_to_statistics": [{
                "text_indicator": {"type": "URL", "value": "/class"},
                "popular_complementary_indicator": {"type": "QUERY", "value": "гончарный круг"},
                "statistics": [
                    {"date": "2026-03-10", "field": "IMPRESSIONS", "value": 50},
                    {"date": "2026-03-10", "field": "CLICKS", "value": 2},
                    {"date": "2026-03-11", "field": "IMPRESSIONS", "value": 0},
                ],
            }],
        })
        self.assertTrue(report["partial"])
        row = report["rows"][0]
        self.assertEqual(row["type"], "URL")
        self.assertEqual(row["value"], "/class")
        self.assertEqual(row["related"]["value"], "гончарный круг")
        self.assertEqual(row["days"]["2026-03-10"]["ctr_pct"], 4)
        self.assertNotIn("position", row["days"]["2026-03-10"])
        self.assertNotIn("clicks", row["days"]["2026-03-11"])
        self.assertNotIn("ctr_pct", row["days"]["2026-03-11"])

    def test_metrika_keeps_host_sampling_and_distinct_goal_visits(self):
        report = self.read_report("metrika", {
            "query": {
                "dimensions": ["ym:s:startURLPath", "ym:s:startURLDomain"],
                "metrics": ["ym:s:goal25visits", "ym:s:visits", "ym:s:goal25reaches"],
                "date1": "2026-03-10", "date2": "2026-03-11", "timezone": "+03:00",
            },
            "data": [
                {"dimensions": [{"name": "/"}, {"name": "studio.example"}], "metrics": [2, 8, 3]},
                {"dimensions": [{"name": "/"}, {"name": "book.studio.example"}], "metrics": [0, 0, 0]},
            ],
            "total_rows": 2, "sampled": True, "sample_share": 0.6, "totals": [2, 8, 3],
        })
        first, second = report["rows"]
        self.assertEqual(first["dimensions"]["ym:s:startURLDomain"], "studio.example")
        self.assertEqual(second["dimensions"]["ym:s:startURLDomain"], "book.studio.example")
        self.assertEqual(first["goal_conversion_pct"], {"25": 25})
        self.assertIsNone(second["goal_conversion_pct"]["25"])
        self.assertEqual(report["totals"]["metrics"]["ym:s:visits"], 8)
        self.assertTrue(report["sampled"])
        self.assertEqual(report["sample_share"], 0.6)
        self.assertFalse(report["partial"])
        self.assertEqual(report["query"]["timezone"], "+03:00")

    def test_wordstat_keeps_associations_separate_from_request_volume(self):
        report = self.read_report("wordstat", {
            "totalCount": "120",
            "results": [{"phrase": "уроки керамики", "count": "100"},
                        {"phrase": "уроки керамики детям", "count": "50"}],
            "associations": [{"phrase": "запись в студию", "count": "345"}],
        })
        self.assertEqual(report["total_count"], 120)
        self.assertEqual(report["results"][0]["count"], 100)
        self.assertEqual(report["associations"], [{"phrase": "запись в студию", "count": 345}])

    def test_bad_responses_fail_without_echoing_content(self):
        for service, data in [
            ("webmaster", {"error_code": "INVALID_USER_ID", "error_message": "PRIVATE"}),
            ("metrika", {"query": {"dimensions": [], "metrics": ["ym:s:visits"]},
                         "data": [{"dimensions": [], "metrics": []}], "total_rows": 1}),
            ("wordstat", {"totalCount": "PRIVATE"}),
        ]:
            with self.subTest(service=service):
                error = self.offline(service, data)
                self.assertEqual(error.returncode, 2)
                self.assertFalse(error.stdout)
                self.assertIn("JSON", error.stderr)
                self.assertNotIn("PRIVATE", error.stderr)
                self.assertNotIn("Traceback", error.stderr)

    def test_partial_coverage_and_rounded_totals_are_not_treated_as_complete(self):
        report = self.read_report("metrika", {
            "query": {"dimensions": [], "metrics": ["ym:s:visits"], "offset": 101},
            "total_rows": 1, "total_rows_rounded": True, "data_lag": 75,
            "data": [{"dimensions": [], "metrics": [5]}],
        })
        self.assertTrue(report["partial"])
        self.assertTrue(report["total_rows_rounded"])
        self.assertIsNone(report["sample_share"])
        self.assertEqual(report["data_lag"], 75)
        self.assertIsNone(report["totals"])

    def test_wordstat_requires_explicit_spend_permission_before_credentials(self):
        for env in ({}, DEMO_ENV):
            with self.subTest(configured=bool(env)):
                self.assertIsNone(self.request(["wordstat", "--live", "--phrase", "ceramics"], env=env))
                self.assertIn("requires --allow-paid", self.error)
                self.https.assert_not_called()

    def test_single_phrase_can_use_the_native_pair_only_after_spend_approval(self):
        vault = json.dumps(["demo-folder", "example-secret"]).encode()
        with (
            patch.object(sys, "platform", "win32"),
            patch("wordstat_keys.windows", return_value=vault) as native,
        ):
            self.assertIsNone(self.request(["wordstat", "--live", "--phrase", "студия"], env={}))
            native.assert_not_called()
            self.https.assert_not_called()
            result = self.request(["wordstat", "--live", "--allow-paid", "--phrase", "студия"],
                                  [{"totalCount": "4"}], env={})
            self.assertEqual(result["total_count"], 4)
            self.assertEqual(self.calls[0].kwargs["headers"]["Authorization"], "Api-Key example-secret")
            self.assertEqual(json.loads(self.calls[0].kwargs["body"])["folderId"], "demo-folder")
            self.assertNotIn("example-secret", json.dumps(result))

    def test_paid_mode_has_one_gettop_request_and_a_separate_key(self):
        report = self.request(
            ["wordstat", "--live", "--allow-paid", "--phrase", "студия", "--limit", "3",
             "--device", "phone", "--region", "213"],
            [{"totalCount": "18", "results": [], "associations": []}],
        )
        self.assertFalse(self.error, self.error)
        self.assertEqual(self.https.call_args.args[0], "searchapi.api.cloud.yandex.net")
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0].args, ("POST", "/v2/wordstat/topRequests"))
        params = self.calls[0].kwargs
        self.assertEqual(params["headers"]["Authorization"], "Api-Key example-search")
        self.assertEqual(json.loads(params["body"]), {
            "folderId": "example-folder", "phrase": "студия", "regions": ["213"],
            "devices": ["DEVICE_PHONE"], "numPhrases": 3,
        })
        self.assertEqual(report["total_count"], 18)
        self.assertEqual(report["request"]["region"], 213)
        self.assertNotIn("example-", json.dumps(report))

    def test_webmaster_scopes_the_query_to_selected_property_and_organic_results(self):
        report = self.request(
            ["webmaster", "--live", "--host-id", "https:studio.example:443",
             "--group", "url", "--offset", "500", "--limit", "25", "--region", "2"],
            [{"user_id": 7}, {"count": 500, "text_indicator_to_statistics": []}],
        )
        self.assertFalse(self.error, self.error)
        self.assertEqual(self.https.call_args.args[0], "api.webmaster.yandex.net")
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.calls[0].args, ("GET", "/v4/user"))
        post = self.calls[1]
        self.assertEqual(post.args, (
            "POST", "/v4/user/7/hosts/https%3Astudio.example%3A443/query-analytics/list"
        ))
        self.assertEqual(post.kwargs["headers"]["Authorization"], "OAuth example-webmaster")
        self.assertEqual(json.loads(post.kwargs["body"]), {
            "limit": 25, "offset": 500, "text_indicator": "URL",
            "device_type_indicator": "ALL", "search_location": "WEB_LOCATION", "region_ids": [2],
        })
        self.assertEqual(report["rows"], [])
        self.assertTrue(report["partial"])

    def test_metrika_requests_organic_visits_by_domain_path_and_engine(self):
        report = self.request(
            ["metrika", "--live", "--counter-id", "123", "--goal-id", "25",
             "--date-from", "2026-03-10", "--date-to", "2026-03-11"],
            [{"query": {"dimensions": [], "metrics": ["ym:s:visits", "ym:s:goal25visits"]},
              "data": [], "total_rows": 0, "totals": [0, 0]}],
        )
        self.assertFalse(self.error, self.error)
        self.assertEqual(self.https.call_args.args[0], "api-metrika.yandex.net")
        self.assertEqual(len(self.calls), 1)
        get = self.calls[0]
        self.assertEqual(get.kwargs["headers"]["Authorization"], "OAuth example-metrika")
        self.assertEqual(get.args[0], "GET")
        url = urlsplit(get.args[1])
        self.assertEqual(url.path, "/stat/v1/data")
        params = parse_qs(url.query)
        self.assertEqual(params["ids"], ["123"])
        self.assertEqual(params["date1"], ["2026-03-10"])
        self.assertEqual(params["date2"], ["2026-03-11"])
        self.assertEqual(params["offset"], ["1"])
        self.assertEqual(params["filters"], ["ym:s:lastTrafficSource=='organic'"])
        self.assertEqual(params["dimensions"],
                         ["ym:s:startURLDomain,ym:s:startURLPath,ym:s:lastSearchEngineRoot"])
        self.assertEqual(params["metrics"], ["ym:s:visits,ym:s:goal25visits"])
        self.assertEqual(report["rows"], [])
        self.assertIsNone(report["totals"]["goal_conversion_pct"]["25"])

    def test_sites_expose_identifiers_and_verification_without_choosing_an_account(self):
        report = self.request(["sites", "--live"], [
            {"user_id": 7},
            {"hosts": [{"host_id": "https:studio.example:443", "verified": True, "extra": "private"},
                       {"host_id": "https:example.org:443", "verified": False}]},
        ])
        self.assertFalse(self.error, self.error)
        self.assertEqual(self.calls[-1].args, ("GET", "/v4/user/7/hosts"))
        self.assertEqual(report["rows"], [
            {"host_id": "https:studio.example:443", "verified": True},
            {"host_id": "https:example.org:443", "verified": False},
        ])

    def test_counter_listing_excludes_account_details(self):
        report = self.request(["counters", "--live"], [{
            "rows": 15, "counters": [
                {"id": 123, "name": "Студия", "site": "studio.example", "owner_login": "private"}
            ],
        }])
        self.assertFalse(self.error, self.error)
        self.assertEqual(self.calls[0].args[0], "GET")
        self.assertEqual(urlsplit(self.calls[0].args[1]).path, "/management/v1/counters")
        self.assertEqual(report["rows"][0], {"id": 123, "name": "Студия", "site": "studio.example"})
        self.assertTrue(report["partial"])

    def test_goal_lookup_keeps_conditions_for_verifying_the_outcome(self):
        goal = {"id": 25, "name": "Клик", "type": "action", "status": "Active",
                "conditions": [{"type": "exact", "url": "button_click"}]}
        report = self.request(["goals", "--live", "--counter-id", "123"], [
            {"goals": [{**goal, "default_price": 123}]},
        ])
        self.assertFalse(self.error, self.error)
        self.assertEqual(self.calls[0].args, ("GET", "/management/v1/counter/123/goals"))
        self.assertEqual(report["rows"], [goal])

    def test_raw_export_is_a_reusable_api_response_without_a_second_request(self):
        for command, response in [
            (["metrika", "--counter-id", "123", "--date-from", "2026-03-10", "--date-to", "2026-03-11"],
             {"query": {"dimensions": [], "metrics": ["ym:s:visits"]}, "data": [], "total_rows": 0}),
            (["webmaster", "--host-id", "https:studio.example:443"], {"count": 0, "text_indicator_to_statistics": []}),
            (["wordstat", "--allow-paid", "--phrase", "студия"], {"totalCount": "4"}),
        ]:
            with self.subTest(service=command[0]):
                api = ([{"user_id": 7}] if command[0] == "webmaster" else []) + [response]
                raw = self.request(command + ["--live", "--raw"], api)
                self.assertEqual(raw, response, self.error)
                self.assertEqual(len(self.calls), len(api))
                self.assertEqual(self.read_report(command[0], raw)["source"], "file")

    def test_local_replay_rejects_live_options_instead_of_inventing_a_segment(self):
        for service, options in [
            ("webmaster", ["--group", "query"]), ("metrika", ["--goal-id", "25"]),
            ("sites", ["--live"]), ("wordstat", ["--allow-paid"]),
            ("wordstat", ["--raw"]), ("wordstat", ["--limit", "50"]),
        ]:
            with self.subTest(service=service, options=options):
                result = self.request([service, "--input", "absent.json", *options])
                self.assertIsNone(result)
                self.assertIn("--live", self.error)
                self.https.assert_not_called()

    def test_bad_shapes_and_counts_are_never_reported_as_real_traffic(self):
        for service, body in [
            ("wordstat", {"totalCount": 1.7}),
            ("wordstat", {"totalCount": "-2"}),
            ("wordstat", {"totalCount": "4", "results": [{"phrase": "test", "count": True}]}),
            ("wordstat", {"totalCount": "4", "results": {}}),
            ("webmaster", {"count": 0, "text_indicator_to_statistics": {}}),
            ("webmaster", {"count": 1, "text_indicator_to_statistics": [{
                "text_indicator": {"type": "URL", "value": "/class"},
                "statistics": [{"date": "2026-03-10", "field": "CLICKS", "value": 2},
                               {"date": "2026-03-10", "field": "CLICKS", "value": 5}],
            }]}),
            ("metrika", {"query": {"dimensions": [], "metrics": ["ym:s:visits"]},
                         "data": [{"dimensions": [], "metrics": [float("nan")]}], "total_rows": 1}),
            ("metrika", {"query": {}, "data": [], "total_rows": 0}),
        ]:
            with self.subTest(service=service, data=body):
                with tempfile.TemporaryDirectory() as work:
                    path = Path(work) / "input.json"
                    path.write_text(json.dumps(body), encoding="utf-8")
                    self.assertIsNone(self.request([service, "--input", str(path)]))
                self.assertIn("Invalid JSON", self.error)
                self.https.assert_not_called()

    def test_api_errors_never_retry_redirect_or_print_secrets(self):
        for status in (301, 307, 400, 401, 403, 429, 500, 503):
            with self.subTest(status=status):
                report = self.request(
                    ["wordstat", "--live", "--allow-paid", "--phrase", "PRIVATE"],
                    [{"error": "PRIVATE example-search"}], status=status,
                )
                self.assertIsNone(report)
                self.assertEqual(len(self.calls), 1)
                self.assertIn(f"HTTP {status}", self.error)
                self.assertNotIn("PRIVATE", self.error)
                self.assertNotIn("example-", self.error)
                self.assertNotIn("Traceback", self.error)
                self.https.return_value.close.assert_called_once()

    def test_a_missing_setting_never_uses_another_services_credentials(self):
        for missing, args in [
            ("YANDEX_WEBMASTER_TOKEN", ["sites"]),
            ("YANDEX_METRIKA_TOKEN", ["counters"]),
            ("YANDEX_FOLDER_ID", ["wordstat", "--allow-paid", "--phrase", "test"]),
            ("YANDEX_SEARCH_API_KEY", ["wordstat", "--allow-paid", "--phrase", "test"]),
        ]:
            with self.subTest(missing=missing):
                env = {k: v for k, v in DEMO_ENV.items() if k != missing}
                self.assertIsNone(self.request(args + ["--live"], env=env))
                self.assertIn(missing, self.error)
                self.assertNotIn("example-", self.error)
                self.https.assert_not_called()

    def test_invalid_or_ambiguous_live_arguments_fail_before_network_access(self):
        dates = ["metrika", "--live", "--counter-id", "123", "--date-from", "2026-03-11"]
        host = ["webmaster", "--live", "--host-id", "https:studio.example:443"]
        phrase = ["wordstat", "--live", "--allow-paid", "--phrase"]
        for args in [
            ["sites"], ["wordstat", "--allow-paid", "--phrase", "x"],
            ["wordstat", "--live", "--allow-p", "--phrase", "x"],
            ["webmaster", "--live", "--host-id", "https://studio.example/"],
            ["goals", "--live", "--counter-id", "0"], ["counters", "--live", "--offset", "0"],
            host + ["--limit", "501"], host + ["--region", "-1"],
            dates, dates + ["--date-to", "2026-02-31"], dates + ["--date-to", "2026-03-09"],
            dates + ["--date-to", "2026-03-11", "--goal-id", "0"],
            phrase + ["  "], phrase + ["x" * 401], phrase + [" " + "x" * 400],
            phrase + ["x", "--region", "0"], phrase + ["x", "--limit", "2001"],
        ]:
            with self.subTest(args=args):
                self.assertIsNone(self.request(args))
                self.assertTrue(self.error)
                self.https.assert_not_called()

    def test_published_examples_work_without_any_settings_or_connection(self):
        folder = Path(__file__).resolve().parents[1] / "examples/ceramics/yandex"
        reports = {}
        for service in ("webmaster", "metrika", "wordstat"):
            reports[service] = self.request([service, "--input", str(folder / f"{service}.json")], env={})
            self.assertFalse(self.error, self.error)
            self.https.assert_not_called()
        days = reports["webmaster"]["rows"][0]["days"].values()
        clicks = sum(day["clicks"] for day in days)
        impressions = sum(day["impressions"] for day in days)
        self.assertEqual((clicks, impressions), (25, 400))
        page = reports["metrika"]["rows"][0]
        self.assertEqual(page["dimensions"]["ym:s:startURLDomain"], "studio.example")
        self.assertEqual(page["dimensions"]["ym:s:lastSearchEngineRoot"], "Яндекс")
        self.assertEqual(page["goal_conversion_pct"], {"25": 15})
        self.assertEqual(reports["wordstat"]["total_count"], 1200)

    def test_raw_export_preserves_a_new_response_shape_for_offline_analysis(self):
        changed = {"new_api_field": "example", "results": []}
        raw = self.request(["wordstat", "--live", "--allow-paid", "--phrase", "студия", "--raw"],
                           [changed])
        self.assertEqual(raw, changed, self.error)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.offline("wordstat", raw).returncode, 2)

    def test_normalized_report_keeps_the_segment_without_echoing_unrelated_metadata(self):
        report = self.read_report("metrika", {
            "query": {"ids": [123], "metrics": ["ym:s:visits"],
                      "dimensions": ["ym:s:lastSearchEngineRoot"],
                      "filters": "ym:s:lastTrafficSource=='organic'", "debug": "PRIVATE"},
            "data": [{"dimensions": [{"name": None, "id": "yandex"}], "metrics": [20]}],
            "total_rows": 1, "contains_sensitive_data": True,
        })
        self.assertNotIn("PRIVATE", json.dumps(report))
        self.assertEqual(report["query"]["ids"], [123])
        self.assertEqual(report["query"]["filters"], "ym:s:lastTrafficSource=='organic'")
        self.assertTrue(report["contains_sensitive_data"])
        self.assertEqual(report["rows"][0]["dimensions"]["ym:s:lastSearchEngineRoot"], "yandex")


if __name__ == "__main__":
    unittest.main()
