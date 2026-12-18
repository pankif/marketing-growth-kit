"""Practice the CLI offline and mock only network endpoints."""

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


ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "examples/ceramics"
SCRIPT = ROOT / "skills/google-search-console/scripts/gsc.py"


class ConsoleTest(unittest.TestCase):
    def request(self, args, data=None, status=200, token="demo-access", error=False):
        main = runpy.run_path(str(SCRIPT))["main"]
        stdout, stderr = StringIO(), StringIO()
        with (
            patch.dict(os.environ, {"GSC_ACCESS_TOKEN": token}, clear=True),
            patch("http.client.HTTPSConnection") as https,
            patch("socket.create_connection", side_effect=AssertionError("network disabled")),
            redirect_stdout(stdout), redirect_stderr(stderr),
        ):
            https.return_value.getresponse.return_value = Mock(
                status=status, read=Mock(return_value=json.dumps(data).encode()))
            if error:
                with self.assertRaises(SystemExit) as exc:
                    main(args)
                self.assertEqual(exc.exception.code, 2)
            else:
                main(args)
        self.https = https
        self.calls = https.return_value.request.call_args_list
        self.assertNotIn("demo-access", stdout.getvalue() + stderr.getvalue())
        if error:
            self.assertFalse(stdout.getvalue())
            return stderr.getvalue()
        return json.loads(stdout.getvalue())

    def offline(self, service, document, *args, error=False):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "ответ Google.json"
            path.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8-sig")
            result = subprocess.run(
                [sys.executable, "-I", "-S", "-X", "utf8", "-B", str(SCRIPT), service,
                 "--input", str(path), *args],
                capture_output=True, encoding="utf-8", cwd=work, timeout=10,
            )
        if error:
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertFalse(result.stdout)
            self.assertNotIn("Traceback", result.stderr)
            return result.stderr
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_sites_preserves_domain_and_url_prefix_properties(self):
        sites = [{"siteUrl": "sc-domain:studio.example", "permissionLevel": "siteOwner"},
                 {"siteUrl": "https://studio.example/", "permissionLevel": "siteRestrictedUser"}]
        report = self.offline("sites", {"siteEntry": sites})
        self.assertEqual(report["service"], "sites")
        self.assertEqual(report["source"], "file")
        self.assertEqual(report["rows"], sites)

    def test_search_maps_dimension_order_and_converts_fractional_ctr_once(self):
        data = {"responseAggregationType": "byPage", "rows": [{
            "keys": ["урок", "https://studio.example/a"], "clicks": 3,
            "impressions": 40, "ctr": 0.075, "position": 8.3}]}
        report = self.offline("search", data, "--dimensions", "query", "page", "--scope", "overall")
        self.assertEqual(report["aggregation"], "byPage")
        self.assertEqual(report["request"]["scope"], "overall")
        self.assertEqual(report["request"]["type"], "web")
        self.assertEqual(report["rows"], [{
            "dimensions": {"query": "урок", "page": "https://studio.example/a"},
            "clicks": 3, "impressions": 40, "ctr_pct": 7.5, "position": 8.3}])
        self.assertIn("top_rows_only", report["warnings"])

    def test_ai_search_has_no_rank_or_query_and_is_not_additive(self):
        data = {"rows": [{"keys": ["2026-07-12"], "clicks": 2, "impressions": 25, "ctr": 0.08}]}
        report = self.offline("search", data, "--scope", "generativeAi", "--dimensions", "date")
        self.assertIsNone(report["rows"][0]["position"])
        self.assertEqual(report["rows"][0]["ctr_pct"], 8)
        self.assertIn("included_in_overall", report["warnings"])
        self.assertIn("dimensions", self.offline("search", data, "--scope", "generativeAi",
                                                  "--dimensions", "query", error=True))

    def test_request_context_and_partial_rows_survive_replay(self):
        data = {"rows": [{"keys": ["2026-07-10"], "impressions": 70, "ctr": 0.1, "clicks": 7}],
                "metadata": {"first_incomplete_date": "2026-07-10"}}
        report = self.offline("search", data, "--dimensions", "date", "--scope", "generativeAi",
                              "--date-from", "2026-07-10", "--date-to", "2026-07-10",
                              "--type", "webMultimodal", "--limit", "1", "--offset", "4")
        self.assertEqual(report["metadata"], data["metadata"])
        self.assertEqual(report["request"]["startDate"], "2026-07-10")
        self.assertEqual(report["request"]["endDate"], "2026-07-10")
        self.assertEqual(report["request"]["startRow"], 4)
        self.assertEqual(report["request"]["type"], "webMultimodal")
        for code in ("offset", "row_limit", "incomplete"):
            self.assertIn(code, report["warnings"])

    def test_totals_do_not_require_keys_and_no_data_is_not_a_zero_total(self):
        args = ["--dimensions", "total", "--scope", "overall"]
        report = self.offline("search", {"responseAggregationType": "byProperty"}, *args)
        self.assertIn("no_rows", report["warnings"])
        self.assertEqual(report["rows"], [])
        item = {"impressions": 125, "ctr": 0.04, "clicks": 5, "position": 6.2}
        total = self.offline("search", {"rows": [item]}, *args)
        self.assertEqual(total["request"]["dimensions"], [])
        self.assertEqual(total["rows"][0]["dimensions"], {})
        self.assertEqual(total["rows"][0]["ctr_pct"], 4)
        self.assertNotIn("top_rows_only", total["warnings"])

    def test_bad_rows_do_not_create_plausible_percentages_or_reveal_input(self):
        item = {"keys": ["чай"], "impressions": 125, "ctr": 0.04, "clicks": 5, "position": 6.2}
        args = ["--dimensions", "query", "--scope", "overall"]
        for bad in ({"error": {"message": "secret_text"}}, {"service": "webmaster", "rows": []},
                    {"rows": [item, item]}, {"rows": {}},
                    *({"rows": [{**item, **change}]} for change in (
                        {"keys": []}, {"keys": "а"}, {"ctr": 4}, {"clicks": -1},
                        {"clicks": True}, {"position": 0}, {"impressions": None}))):
            with self.subTest(data=bad):
                self.assertNotIn("secret_text", self.offline("search", bad, *args, error=True))

    def test_discover_and_ai_do_not_accept_web_ranks(self):
        item = {"keys": ["DEU"], "impressions": 125, "ctr": 0.04, "clicks": 5}
        args = ["--dimensions", "country", "--type", "discover", "--scope", "overall"]
        report = self.offline("search", {"rows": [item]}, *args)
        self.assertIsNone(report["rows"][0]["position"])
        self.offline("search", {"rows": [{**item, "position": 12}]},
                     "--dimensions", "country", "--scope", "generativeAi", error=True)

    def test_inspection_keeps_canonical_and_index_evidence_separate_from_live_state(self):
        item = {"verdict": "FAIL", "robotsTxtState": "ALLOWED", "indexingState": "BLOCKED_BY_META_TAG",
                "lastCrawlTime": "2026-06-03T08:32:11Z", "pageFetchState": "SUCCESSFUL",
                "userCanonical": "https://studio.example/a", "coverageState": "Excluded"}
        report = self.offline("inspect", {"inspectionResult": {"indexStatusResult": item}})
        self.assertEqual(report["index"]["verdict"], "FAIL")
        self.assertEqual(report["index"]["lastCrawlTime"], item["lastCrawlTime"])
        self.assertEqual(report["index"]["userCanonical"], item["userCanonical"])
        self.assertIsNone(report["index"]["googleCanonical"])
        self.assertIn("indexed_version_only", report["warnings"])
        empty = self.offline("inspect", {"inspectionResult": {}})
        self.assertIn("no_index_data", empty["warnings"])
        self.assertIsNone(empty["index"]["verdict"])

    def test_sites_requires_explicit_live_flag_and_separate_access_token(self):
        for args in (["sites"], ["sites", "--live", "--input", "a.json"]):
            self.request(args, error=True)
            self.https.assert_not_called()
        self.assertIn("GSC_ACCESS_TOKEN", self.request(["sites", "--live"], token="", error=True))
        self.https.assert_not_called()
        report = self.request(["sites", "--live"], {"siteEntry": []})
        self.assertEqual(report["source"], "api")
        self.assertEqual(self.https.call_args.args[0], "www.googleapis.com")
        call, = self.calls
        self.assertEqual(call.args[:2], ("GET", "/webmasters/v3/sites"))
        self.assertEqual(call.kwargs["headers"]["Authorization"], "Bearer demo-access")

    def test_one_live_search_call_for_encoded_property_ai_scope_and_row_offset(self):
        args = ["search", "--live", "--site", "https://studio.example/catalog/",
                "--scope", "generativeAi", "--dimensions", "page", "date",
                "--date-from", "2026-07-01", "--date-to", "2026-07-07",
                "--limit", "80", "--offset", "20"]
        report = self.request(args, {"responseAggregationType": "byPage"})
        call, = self.calls
        self.assertEqual(call.args[:2], ("POST", "/webmasters/v3/sites/"
                                         "https%3A%2F%2Fstudio.example%2Fcatalog%2F/searchAnalytics/query"))
        self.assertEqual(self.https.call_args.args[0], "www.googleapis.com")
        expected = {"startDate": "2026-07-01", "endDate": "2026-07-07", "dimensions": ["page", "date"],
                    "type": "web", "scope": "generativeAi", "rowLimit": 80, "startRow": 20, "dataState": "final"}
        self.assertEqual(json.loads(call.kwargs["body"]), expected)
        self.assertEqual(report["request"], expected)
        self.assertEqual(report["site"], "https://studio.example/catalog/")

    def test_bad_scope_dates_and_bounds_never_consume_quota(self):
        default = ["search", "--live", "--site", "sc-domain:studio.example",
                   "--dimensions", "page", "--scope", "generativeAi"]
        window = ["--date-from", "2026-07-01", "--date-to", "2026-07-31"]
        for flags in ([], window[:2], window[::-1], window + ["--limit", "25001"],
                      window + ["--offset", "-1"], window + ["--limit", "0"],
                      window + ["--dimensions", "page", "page"], window + ["--dimensions", "unknown"],
                      window + ["--dimensions", "query"], window + ["--dimensions", "total", "page"],
                      window + ["--dimensions", "brandedClassification"], window + ["--site", "studio.example"],
                      window + ["--date-to", "2026-06-30"], window + ["--date-from", "2026-03-01"],
                      window + ["--date-to", "2026-13-01"]):
            with self.subTest(flags=flags):
                self.request(default + flags, {"rows": []}, error=True)
                self.https.assert_not_called()

    def test_domain_and_prefix_inspections_use_only_google_inspection_endpoint(self):
        for site in ("sc-domain:studio.example", "https://shop.studio.example/classes/"):
            url = "https://shop.studio.example/classes/wheel"
            result = self.request(["inspect", "--live", "--site", site, "--url", url],
                                  {"inspectionResult": {"indexStatusResult": {"verdict": "PASS"}}})
            call, = self.calls
            self.assertEqual(call.args[:2], ("POST", "/v1/urlInspection/index:inspect"))
            self.assertEqual(self.https.call_args.args[0], "searchconsole.googleapis.com")
            self.assertEqual(json.loads(call.kwargs["body"]), {"inspectionUrl": url, "siteUrl": site})
            self.assertEqual(result["url"], url)
            self.assertEqual(result["index"]["verdict"], "PASS")
        for site, url in [("sc-domain:studio.example", "https://notstudio.example/"),
                          ("sc-domain:studio.example", "https://studio.example.other.example/"),
                          ("https://studio.example/a/", "https://studio.example/b/"),
                          ("https://studio.example/", "http://studio.example/"),
                          ("sc-domain:studio.example", "https://name:pw@studio.example/")]:
            self.request(["inspect", "--live", "--site", site, "--url", url], error=True)
            self.https.assert_not_called()

    def test_domain_query_raw_can_be_replayed_without_refetching(self):
        raw = {"rows": [{"keys": ["белая глина"], "impressions": 125,
                         "ctr": 0.04, "clicks": 5, "position": 6.2}], "futureField": 123}
        args = ["--dimensions", "query", "--scope", "overall"]
        saved = self.request(["search", "--live", "--site", "sc-domain:studio.example",
                              "--date-from", "2026-06-08", "--date-to", "2026-06-10",
                              "--raw", *args], raw)
        call, = self.calls
        self.assertIn("sc-domain%3Astudio.example/searchAnalytics/query", call.args[1])
        self.assertEqual(raw, saved)
        self.assertEqual(self.offline("search", saved, *args)["rows"][0]["clicks"], 5)
        self.offline("search", saved, "--raw", *args, error=True)

    def test_api_errors_and_redirects_do_not_leak_secrets_or_retry(self):
        for status in (301, 401, 403, 429, 500):
            message = self.request(["sites", "--live"], {"error": "secret_text"}, status=status, error=True)
            self.assertNotIn("secret_text", message)
            self.assertIn(str(status), message)
            self.assertEqual(len(self.calls), 1)
        message = self.request(["sites", "--live"], token="demo-access\r\nOther", error=True)
        self.assertIn("GSC_ACCESS_TOKEN", message)
        self.https.assert_not_called()

    def test_property_validation_never_sends_ambiguous_properties(self):
        for site in ("sc-domain:bad:0", "sc-domain:.", "sc-domain:studio..example",
                     "https://studio.example:99999/", "sc-domain:foobar\\example",
                     "https://studio.example/a/../", "sc-domain:user@studio.example"):
            with self.subTest(site=site):
                self.request(["search", "--live", "--site", site, "--dimensions", "page",
                              "--scope", "overall", "--date-from", "2026-07-01",
                              "--date-to", "2026-07-07"], {"rows": []}, error=True)
                self.https.assert_not_called()

    def test_workshop_examples_separate_overall_generative_and_index_state(self):
        def read(name, service, *extra):
            return json.loads(subprocess.check_output(
                [sys.executable, "-B", "-I", "-S", str(SCRIPT), service, "--input",
                 str(DEMO / "google" / f"{name}.json"), *extra]))
        base = read("web", "search", "--dimensions", "page", "--scope", "overall")
        ai = read("ai", "search", "--dimensions", "page", "--scope", "generativeAi")
        check = read("inspection", "inspect")
        self.assertEqual(base["rows"][0]["dimensions"], ai["rows"][0]["dimensions"])
        self.assertEqual((base["rows"][0]["clicks"], ai["rows"][0]["clicks"]), (35, 4))
        self.assertEqual(check["index"]["indexingState"], "BLOCKED_BY_META_TAG")

    def test_saved_rows_cannot_be_attributed_to_another_site_or_period(self):
        def read(page, day, error):
            item = {"keys": [page, day], "clicks": 2, "impressions": 25, "ctr": 0.08}
            return self.offline("search", {"rows": [item]}, "--site", "sc-domain:studio.example",
                                "--dimensions", "page", "date", "--scope", "generativeAi",
                                "--date-from", "2026-07-01", "--date-to", "2026-07-07", error=error)

        url = "https://shop.studio.example/classes/wheel"
        self.assertIn("property", read("https://other.example/", "2026-07-01", True))
        self.assertIn("date", read(url, "2026-07-08", True))
        read("2026-07-02", url, True)
        self.assertEqual(read(url, "2026-07-07", False)["rows"][0]["dimensions"]["page"], url)

    def test_domain_properties_match_russian_page_hosts_in_both_encodings(self):
        for domain, page in (("xn--e1afmkfd.xn--p1ai", "магазин.пример.рф"),
                             ("пример.рф", "shop.xn--e1afmkfd.xn--p1ai")):
            url = f"https://{page}/"
            row = {"keys": [url], "clicks": 2, "impressions": 25, "ctr": 0.08, "position": 2}
            report = self.offline("search", {"rows": [row]}, "--site", "sc-domain:" + domain,
                                  "--scope", "overall", "--dimensions", "page")
            self.assertEqual(report["rows"][0]["dimensions"]["page"], url)


if __name__ == "__main__":
    unittest.main()
