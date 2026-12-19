"""Exercise the Wordstat CLI. Never use a real API key or a live connection."""

from contextlib import redirect_stderr, redirect_stdout
from datetime import date, datetime, timedelta, timezone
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
SCRIPT = ROOT / "skills/yandex-analytics/scripts/wordstat.py"
MAIN = runpy.run_path(str(SCRIPT))["main"]
DEMO = {"YANDEX_FOLDER_ID": "demo-folder", "YANDEX_SEARCH_API_KEY": "example-secret"}


class WordstatTest(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.work = Path(work.name)
        self.out = self.work / "результат"
        self.phrases = self.work / "мои фразы.txt"
        self.phrases.write_text(
            "  Урок керамики \n\nУРОК   керамики\nЛепка для двоих\nШкола лепки\n",
            encoding="utf-8-sig",
        )
        self.options = [str(self.phrases), "--budget-rub", "0.05",
                        "--region", "213", "--device", "phone", "--limit", "25"]

    def offline(self, *args, error=False):
        result = subprocess.run(
            [sys.executable, "-I", "-S", "-B", "-X", "utf8", str(SCRIPT), *args],
            cwd=self.work, capture_output=True, encoding="utf-8", timeout=10,
        )
        self.assertEqual(result.returncode, 2 if error else 0, result.stderr)
        if error:
            self.assertNotIn("Traceback", result.stderr)
            self.assertEqual(result.stdout, "")
            return result.stderr
        return json.loads(result.stdout)

    def test_preview_keeps_order_counts_unique_seeds_and_shows_unspent_kopecks(self):
        quote = self.offline("plan", *self.options)
        self.assertEqual(quote["selected"], ["Урок керамики", "Лепка для двоих"])
        self.assertEqual(quote["deferred"], ["Школа лепки"])
        self.assertEqual(quote["duplicates_removed"], 1)
        self.assertEqual(quote["calls"], {"GetTop": 2, "GetDynamics": 0})
        self.assertEqual(quote["estimated_rub"], "0.04")
        self.assertEqual(quote["remaining_rub"], "0.01")
        self.assertEqual(quote["full_list_rub"], "0.06")
        self.assertEqual(list(self.work.iterdir()), [self.phrases])


    def test_paired_cost_and_complete_calendar_months_are_part_of_the_quote(self):
        quote = self.offline("plan", *self.options, "--years", "2")
        self.assertEqual(quote["selected"], ["Урок керамики"])
        self.assertEqual(quote["deferred"], ["Лепка для двоих", "Школа лепки"])
        self.assertEqual(quote["calls"], {"GetTop": 1, "GetDynamics": 1})
        self.assertEqual(quote["cost_rub"], {"GetTop": "0.02", "GetDynamics": "0.02"})
        self.assertEqual(quote["full_list_rub"], "0.12")
        self.assertEqual(quote["estimated_rub"], "0.04")
        self.assertEqual(quote["remaining_rub"], "0.01")
        end = datetime.now(timezone.utc).date().replace(day=1) - timedelta(days=1)
        self.assertEqual(quote["to_date"], str(end))
        start = date.fromisoformat(quote["from_date"])
        self.assertEqual(start.day, 1)
        self.assertEqual((end.year - start.year) * 12 + end.month - start.month + 1, 24)
        self.assertEqual(quote["plan_id"], self.offline("plan", *self.options, "--years", "2")["plan_id"])
        self.assertNotEqual(quote["plan_id"], self.offline("plan", *self.options)["plan_id"])


    def test_operators_are_safe_for_top_but_not_silently_stripped_for_months(self):
        self.phrases.write_text('чат-бот +для школы\n"школа лепки"\n', encoding="utf-8")
        self.assertIn('"школа лепки"', self.offline("plan", *self.options)["selected"])
        error = self.offline("plan", *self.options, "--years", "2", error=True)
        self.assertIn("Строка 2", error)
        self.assertIn("--years 0", error)
        self.assertNotIn("лепки", error)


    def invoke(self, args, responses=(), env=DEMO, error=False):
        stdout, stderr = StringIO(), StringIO()
        with (
            patch.dict(os.environ, env, clear=True),
            patch("http.client.HTTPSConnection") as https,
            patch("socket.create_connection", side_effect=AssertionError("network disabled")),
            redirect_stdout(stdout), redirect_stderr(stderr),
        ):
            http = https.return_value
            http.getresponse.side_effect = [
                x if isinstance(x, Exception) else Mock(
                    status=x if isinstance(x, int) else 200,
                    read=Mock(return_value=json.dumps(x).encode()),
                ) for x in responses
            ]
            if error:
                with self.assertRaises(SystemExit) as caught:
                    MAIN(args)
                self.assertEqual(caught.exception.code, 2)
            else:
                MAIN(args)
        self.calls = http.request.call_args_list
        self.error = stderr.getvalue()
        self.assertNotIn(DEMO["YANDEX_SEARCH_API_KEY"], stdout.getvalue() + self.error)
        self.assertNotIn(DEMO["YANDEX_FOLDER_ID"], stdout.getvalue() + self.error)
        if error:
            return self.error
        return json.loads(stdout.getvalue())

    def approved(self, *extra):
        quote = self.offline("plan", *self.options, *extra)
        return ["run", *self.options, *extra, "--live", "--allow-paid", quote["plan_id"],
                "--out", str(self.out)]

    def test_batch_respects_the_preview_and_saves_raw_top_results_without_credentials(self):
        top = {"totalCount": "18", "results": [{"phrase": "лепка", "count": "14"}]}
        receipt = self.invoke(self.approved(), [top, {"totalCount": "0"}])
        self.assertEqual(receipt["attempts"], 2)
        self.assertEqual(receipt["max_charge_rub"], "0.04")
        self.assertEqual(receipt["deferred"], ["Школа лепки"])
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.calls[0].args, ("POST", "/v2/wordstat/topRequests"))
        self.assertEqual(self.calls[0].kwargs["headers"]["Authorization"], "Api-Key example-secret")
        self.assertEqual(json.loads(self.calls[0].kwargs["body"]), {
            "folderId": "demo-folder", "phrase": "Урок керамики", "numPhrases": 25,
            "regions": ["213"], "devices": ["DEVICE_PHONE"],
        })
        self.assertEqual(json.loads(self.calls[1].kwargs["body"])["phrase"], "Лепка для двоих")
        self.assertEqual(json.loads((self.out / "0001-top.json").read_text(encoding="utf-8")), top)
        for file in self.out.iterdir():
            saved = file.read_text(encoding="utf-8")
            self.assertNotIn("demo-folder", saved)
            self.assertNotIn("example-secret", saved)


    def test_timeout_charges_the_attempt_to_the_cap_and_does_not_retry_or_erase(self):
        self.options[2] = "1,00"
        opts = self.approved()
        err = self.invoke(opts, [{"totalCount": "18"}, TimeoutError("example-secret")], error=True)
        self.assertIn("0.04", err)
        self.assertEqual(len(self.calls), 2)
        receipt = json.loads((self.out / "receipt.json").read_text(encoding="utf-8"))
        self.assertEqual(receipt["attempts"], 2)
        self.assertEqual(receipt["max_charge_rub"], "0.04")
        self.assertEqual(receipt["stopped_at"], {"report": 2, "method": "GetTop"})
        self.assertTrue((self.out / "0001-top.json").exists())
        self.assertFalse((self.out / "0002-top.json").exists())
        self.invoke(opts, error=True)
        self.assertFalse(self.calls)


    def test_one_seed_requests_history_once_and_never_expands_into_related_phrases(self):
        opts = self.approved("--years", "2")
        top = {"totalCount": "18", "associations": [{"phrase": "новая тема", "count": "14"}]}
        history = {"results": []}
        receipt = self.invoke(opts, [top, history])
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(receipt["max_charge_rub"], "0.04")
        self.assertEqual(receipt["deferred"], ["Лепка для двоих", "Школа лепки"])
        self.assertEqual(self.calls[1].args, ("POST", "/v2/wordstat/dynamics"))
        plan = json.loads((self.out / "batch.json").read_text(encoding="utf-8"))["plan"]
        self.assertEqual(json.loads(self.calls[1].kwargs["body"]), {
            "folderId": "demo-folder", "phrase": "Урок керамики", "period": "PERIOD_MONTHLY",
            "fromDate": plan["from_date"] + "T00:00:00Z",
            "toDate": plan["to_date"] + "T00:00:00Z",
            "regions": ["213"], "devices": ["DEVICE_PHONE"],
        })
        self.assertEqual(json.loads((self.out / "0001-dynamics.json").read_text(encoding="utf-8")),
                         history)


    def test_replay_deduplicates_but_keeps_all_evidence_separate_without_intent_labels(self):
        first = {"totalCount": "200", "results": [{"phrase": "Цены   уроков", "count": "100"}],
                 "associations": [{"phrase": "Лепка для двоих", "count": "14"}]}
        second = {"totalCount": "18", "results": [{"phrase": "цены уроков", "count": "95"}],
                  "associations": [{"phrase": "новая тема", "count": "1"}]}
        self.invoke(self.approved(), [first, second])
        result = self.invoke(["report", str(self.out)], env={})
        self.assertFalse(self.calls)
        self.assertEqual(self.offline("report", self.out), result)
        self.assertEqual([r["total_count"] for r in result["reports"]], [200, 18])
        self.assertEqual(result["coverage"], {"expected": 2, "available": 2, "missing": []})
        self.assertEqual(result["plan"]["region"], 213)
        self.assertEqual(result["plan"]["deferred"], ["Школа лепки"])
        self.assertTrue(all("intent" not in q for q in result["queries"]))
        by_text = {x["query"]: x["evidence"] for x in result["queries"]}
        self.assertEqual(len(result["queries"]), 4)
        self.assertEqual(by_text["Цены уроков"], [
            {"source": "wordstat", "report": 1, "count": 100},
            {"source": "wordstat", "report": 2, "count": 95},
        ])
        self.assertEqual(by_text["Лепка для двоих"], [
            {"source": "seed", "report": 2}, {"source": "association", "report": 1, "count": 14},
        ])
        self.assertNotIn("Школа лепки", by_text)


    def saved_history(self):
        self.out.mkdir()
        (self.out / "batch.json").write_text(json.dumps({
            "source": "files", "started_at": "2025-01-15T00:00:00Z",
            "plan": {"selected": ["Лепка"], "deferred": [], "device": "all",
                     "region": None, "limit": 50, "from_date": "2023-01-01", "to_date": "2024-12-31"},
        }), encoding="utf-8")
        (self.out / "0001-top.json").write_text('{"totalCount":"0"}', encoding="utf-8")
        rows = []
        for year, daily in [(2023, 10), (2024, 20)]:
            days = [31, 28 if year == 2023 else 29, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
            for month, length in enumerate(days, 1):
                rows.append({"date": f"{year}-{month:02}-01T00:00:00Z", "count": str(daily * length),
                             "share": 0.003 if year == 2023 else "0.001"})
        return rows

    def analyze_history(self, rows):
        path = self.out / "0001-dynamics.json"
        path.write_text(json.dumps({"results": rows}), encoding="utf-8")
        return self.offline("report", self.out)["reports"][0]["seasonality"]

    def test_seasonality_compares_two_complete_cycles_with_a_leap_day_and_growth(self):
        rows = self.saved_history()
        rows[11]["count"] = "620"
        rows[23]["count"] = "1240"
        result = self.analyze_history(rows[::-1])
        self.assertEqual(result["peak_months"], [12])
        self.assertEqual(result["cycles"][0]["count"], 3960)
        self.assertEqual(result["cycles"][1]["count"], 7940)
        self.assertEqual(result["year_over_year_pct"], 100.51)
        self.assertEqual(result["months"][-1]["month"], 12)
        self.assertEqual(result["months"][-1]["above_average_cycles"], 2)
        self.assertAlmostEqual(result["months"][-1]["index_pct"], 184.36, delta=0.1)
        self.assertEqual(result["observations"][-1]["share"], 0.001)


    def test_partial_month_at_capture_time_is_not_evidence_even_in_a_saved_file(self):
        rows = self.saved_history()
        meta = self.out / "batch.json"
        batch = json.loads(meta.read_text(encoding="utf-8"))
        batch["started_at"] = "2024-12-28T10:00:00Z"
        meta.write_text(json.dumps(batch), encoding="utf-8")
        (self.out / "0001-dynamics.json").write_text(json.dumps({"results": rows}), encoding="utf-8")
        self.assertIn("месяц", self.offline("report", self.out, error=True))


    def test_calendar_length_flat_levels_and_a_one_time_spike_do_not_make_a_recurring_peak(self):
        rows = self.saved_history()
        flat = self.analyze_history(rows)
        self.assertEqual(flat["peak_months"], [])
        self.assertTrue(all(m["index_pct"] == 100 for m in flat["months"]))
        rows[9]["count"] = "5000"
        self.assertEqual(self.analyze_history(rows)["peak_months"], [])

    def test_gaps_and_empty_cycles_are_distinct_from_zero_months(self):
        rows = self.saved_history()
        result = self.analyze_history(rows[1:])
        self.assertEqual(result["missing_months"], ["2023-01"])
        self.assertIsNone(result["year_over_year_pct"])
        self.assertEqual(result["peak_months"], [])
        for row in rows[:12]:
            row["count"] = "0"
        result = self.analyze_history(rows)
        self.assertEqual(result["status"], "zero_volume_cycle")
        self.assertEqual(result["cycles"][0]["count"], 0)
        self.assertIsNone(result["year_over_year_pct"])
        self.assertEqual(result["months"], [])

    def test_reject_duplicate_month_wrong_period_and_invalid_numbers_privately(self):
        rows = self.saved_history()
        path = self.out / "0001-dynamics.json"
        for extra in ({"date": rows[1]["date"]}, {"date": "2022-01-01T00:00:00Z"},
                      {"date": "2023-01-03T00:00:00Z"}, {"count": "-1"},
                      {"share": "NaN"}, {"share": True}, {"count": "sensitive"}):
            with self.subTest(extra=extra):
                path.write_text(json.dumps({"results": [{**rows[0], **extra}, *rows[1:]]}), encoding="utf-8")
                err = self.offline("report", self.out, error=True)
                self.assertNotIn("sensitive", err)

    def test_declines_invalid_budget_and_stale_or_partial_approval_before_any_network(self):
        opts = self.approved()
        for bad in ["-1", "0.001", "0.059", "NaN", "1e2", "inf", ""]:
            with self.subTest(bad=bad):
                self.invoke(["run", opts[1], "--budget-rub", bad, *opts[4:]], error=True)
                self.assertFalse(self.calls)
        for args in [
            [x for x in opts if x != "--live"],
            [x for x in opts if x != "--allow-paid"],
            ["--allow-p" if x == "--allow-paid" else x for x in opts],
            [*opts, "--years", "2"], [*opts, "--limit", "3"], [*opts, "--region", "2"],
            [*opts, "--device", "tablet"], [*opts, "--budget-rub", "10"],
        ]:
            with self.subTest(args=args):
                self.invoke(args, error=True)
                self.assertFalse(self.calls)
        self.phrases.write_text("Личная фраза", encoding="utf-8")
        self.assertIn("Смета", self.invoke(opts, error=True))
        self.assertFalse(self.calls)
        self.assertFalse(self.out.exists())

    def test_no_complete_pair_affordable_leaves_everything_deferred(self):
        self.options[2] = "0,03"
        args = self.approved("--years", "2")
        err = self.invoke(args, env={}, error=True)
        self.assertIn("ни одна", err)
        self.assertFalse(self.calls)
        self.assertFalse(self.out.exists())

    def test_http_failure_preserves_available_top_and_marks_missing_history_without_retry(self):
        self.options[2] = "0.08"
        err = self.invoke(self.approved("--years", "2"), [{"totalCount": "0"}, 429], error=True)
        self.assertIn("HTTP 429", err)
        self.assertEqual(len(self.calls), 2)
        report = self.offline("report", self.out)
        self.assertEqual(report["coverage"], {
            "expected": 4, "available": 1,
            "missing": ["0001-dynamics.json", "0002-top.json", "0002-dynamics.json"],
        })
        self.assertEqual(report["reports"][0]["total_count"], 0)
        self.assertIsNone(report["reports"][1]["total_count"])
        self.assertIsNone(report["reports"][0]["seasonality"])


    def test_status_checks_just_the_environment_locally_and_never_blends_partial_credentials(self):
        for env in [DEMO, {"YANDEX_FOLDER_ID": "demo-folder"}]:
            with self.subTest(complete=len(env) == 2):
                result = self.invoke(["status"], env=env, error=len(env) != 2)
                if len(env) == 2:
                    self.assertTrue(result["configured"])
                    self.assertEqual(result["source"], "environment")
                    self.assertFalse(result["network_checked"])
                else:
                    self.assertIn("YANDEX_SEARCH_API_KEY", result)
                self.assertFalse(self.calls)


    def test_setup_refuses_redirected_input_even_when_the_keys_look_valid(self):
        with patch("sys.stdin", StringIO("demo-folder\nexample-secret\n")):
            err = self.invoke(["setup"], env={}, error=True)
        self.assertIn("терминал", err)
        self.assertFalse(self.calls)
        self.assertFalse(list(self.work.glob("*.json")))


    def test_setup_and_status_work_without_http_then_reuse_the_same_native_entry(self):
        for platform, source in [("win32", "windows"), ("darwin", "macos")]:
            vault = {}

            def credential(item=None):
                if item is not None:
                    vault["item"] = item
                return vault.get("item")

            self.out = self.work / platform
            with (
                self.subTest(platform=platform), patch.object(sys, "platform", platform),
                patch("wordstat_keys." + source, side_effect=credential),
                patch("sys.stdin.isatty", return_value=True),
                patch("getpass.getpass", side_effect=["demo-folder", "example-secret"]),
            ):
                self.assertFalse(self.invoke(["status"], env={})["configured"])
                connected = self.invoke(["setup"], env={})
                self.assertTrue(connected["configured"])
                self.assertEqual(connected["source"], source)
                self.assertFalse(self.calls)
                self.assertEqual(connected, self.invoke(["status"], env={}))
                self.assertFalse(self.calls)
                self.invoke(self.approved(), [{"totalCount": "0"}] * 2, env={})
                self.assertEqual(self.calls[0].kwargs["headers"]["Authorization"], "Api-Key example-secret")
                self.assertEqual(json.loads(self.calls[0].kwargs["body"])["folderId"], "demo-folder")


    def test_unexpected_api_reply_cannot_write_echoed_credentials_or_spoil_prior_results(self):
        opts = self.approved()
        err = self.invoke(opts, [
            {"totalCount": "18"},
            {"totalCount": "1", "extra": {"text": "Api-Key example-secret", "folder": "demo-folder"}},
        ], error=True)
        self.assertIn("№2", err)
        for file in self.out.iterdir():
            saved = file.read_text(encoding="utf-8")
            self.assertNotIn("demo-folder", saved)
            self.assertNotIn("example-secret", saved)
        self.assertEqual(self.offline("report", self.out)["coverage"]["missing"], ["0002-top.json"])


    def test_setup_does_not_repeat_a_secret_mistakenly_supplied_on_the_command_line(self):
        message = self.invoke(["setup", "--api-key", "example-secret"], env={}, error=True)
        self.assertIn("setup", message)
        self.assertFalse(self.calls)


    def test_existing_pair_requires_confirmation_and_preserves_json_stdout_on_rotation(self):
        vault = [b'["old-folder", "previous"]']

        def credential(item=None):
            if item is not None:
                vault.append(item)
            return vault[-1]

        with (
            patch.object(sys, "platform", "win32"), patch("wordstat_keys.windows", side_effect=credential),
            patch("sys.stdin", StringIO("нет\nда\n")), patch("sys.stdin.isatty", return_value=True),
            patch("getpass.getpass", side_effect=["demo-folder", "example-secret"]),
        ):
            self.assertIn("отменена", self.invoke(["setup"], env={}, error=True))
            self.assertEqual(len(vault), 1)
            self.assertTrue(self.invoke(["setup"], env={})["configured"])
            self.assertEqual(len(vault), 2)
            self.assertFalse(self.calls)


    def test_denied_and_incomplete_credentials_never_fall_back_to_insecure_storage(self):
        opts = self.approved()
        with patch.object(sys, "platform", "darwin"), patch("wordstat_keys.macos") as store:
            self.invoke(opts, env={"YANDEX_FOLDER_ID": "demo-folder"}, error=True)
            self.invoke(opts, env={**DEMO, "YANDEX_SEARCH_API_KEY": "bad\nheader"}, error=True)
            self.invoke(opts[:-1] + [str(self.out)], env={**DEMO, "YANDEX_FOLDER_ID": ""}, error=True)
            store.assert_not_called()
            store.side_effect = PermissionError("example-secret")
            self.assertIn("хранилище", self.invoke(opts, env={}, error=True))
            self.assertFalse(self.calls)
            self.assertFalse(self.out.exists())

    def test_never_prompt_or_write_a_key_on_fallback_to_echoed_input(self):
        import getpass
        with (
            patch.object(sys, "platform", "darwin"), patch("wordstat_keys.macos", return_value=None) as store,
            patch("sys.stdin.isatty", return_value=True),
            patch("getpass.getpass", side_effect=getpass.GetPassWarning("example-secret")),
        ):
            self.assertIn("скрытый", self.invoke(["setup"], env={}, error=True))
            self.assertEqual(store.call_count, 1)
            self.assertFalse(self.calls)

    def test_only_local_planning_and_reports_even_with_a_configured_vault(self):
        self.saved_history()
        with patch.object(sys, "platform", "darwin"), patch("wordstat_keys.macos") as store:
            self.invoke(["plan", *self.options], env={})
            self.assertFalse(self.calls)
            self.invoke(["report", str(self.out)], env={})
            self.assertFalse(self.calls)
            store.assert_not_called()


    def test_published_example_reproduces_the_budget_peak_and_data_gap_without_any_account(self):
        folder = ROOT / "examples/ceramics/yandex/wordstat-batch"
        quote = self.offline("plan", folder / "phrases.txt", "--budget-rub", "0.10", "--years", "2")
        report = self.offline("report", folder)
        self.assertEqual(quote["estimated_rub"], "0.08")
        self.assertEqual(quote["duplicates_removed"], 1)
        self.assertEqual(report["source"], "example")
        self.assertEqual(report["coverage"]["available"], 4)
        self.assertEqual(report["plan"]["deferred"], quote["deferred"])
        self.assertEqual(report["reports"][0]["seasonality"]["peak_months"], [12])
        self.assertEqual(report["reports"][1]["seasonality"]["missing_months"], ["2025-02"])
        self.assertEqual(report["reports"][1]["seasonality"]["peak_months"], [])
        self.assertEqual([x["seed"] for x in report["reports"]], quote["selected"])


    def test_batch_detects_changed_seed_order_so_it_cannot_silently_swap_volumes(self):
        self.invoke(self.approved(), [{"totalCount": "18"}, {"totalCount": "410"}])
        meta = self.out / "batch.json"
        batch = json.loads(meta.read_text(encoding="utf-8"))
        batch["plan"]["selected"].reverse()
        meta.write_text(json.dumps(batch), encoding="utf-8")
        error = self.offline("report", self.out, error=True)
        self.assertIn("batch.json", error)
        self.assertNotIn("керамики", error)


    def test_bad_segment_in_external_files_does_not_get_labeled_as_valid_measurement(self):
        self.saved_history()
        meta = self.out / "batch.json"
        original = json.loads(meta.read_text(encoding="utf-8"))
        for bad in [{"region": -1}, {"device": "unknown"}, {"limit": False}, {"deferred": "secret"},
                    {"selected": ["Лепка", "лепка"]}, {"from_date": "", "to_date": ""}]:
            with self.subTest(bad=bad):
                doc = {**original, "plan": {**original["plan"], **bad}}
                meta.write_text(json.dumps(doc), encoding="utf-8")
                err = self.offline("report", self.out, error=True)
                self.assertIn("batch.json", err)
                self.assertNotIn("secret", err)


    def test_duplicates_inside_one_response_are_kept_once_per_source_and_count(self):
        item = {"phrase": "пример", "count": "5"}
        self.options[2] = "0.02"
        self.invoke(self.approved(), [{"totalCount": "10", "results": [item, item, {**item, "count": "7"}],
                                       "associations": [{**item, "phrase": "  ПриМер  "}]}])
        rows = self.offline("report", self.out)["queries"]
        self.assertEqual(len(rows), 2)
        self.assertEqual([(x["source"], x["count"]) for x in rows[1]["evidence"]],
                         [("wordstat", 5), ("wordstat", 7), ("association", 5)])



if __name__ == "__main__":
    unittest.main()
