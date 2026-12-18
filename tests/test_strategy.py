"""Exercise the installed skill through its local CLI in an isolated directory."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "skills/seo-strategy/scripts/strategy.py"
YANDEX = ROOT / "skills/yandex-analytics/scripts/yandex.py"
EXAMPLE = ROOT / "examples/ceramics"


class StrategyTest(unittest.TestCase):
    def invoke(self, *args, stdin="", error=False):
        with tempfile.TemporaryDirectory() as work:
            flags = []
            for index, value in enumerate(args):
                if isinstance(value, dict):
                    file = Path(work) / f"отчёт {index}.json"
                    file.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8-sig")
                    value = str(file)
                flags.append(value)
            process = subprocess.run(
                [sys.executable, "-I", "-S", "-B", "-X", "utf8", str(SCRIPT), *flags],
                cwd=work, input=stdin, encoding="utf-8", capture_output=True, timeout=10,
            )
        if error:
            self.assertEqual(process.returncode, 2, process.stderr)
            self.assertFalse(process.stdout)
            self.assertNotIn("Traceback", process.stderr)
            return process.stderr
        self.assertEqual(process.returncode, 0, process.stderr)
        return json.loads(process.stdout)

    def test_collect_keeps_seeds_and_related_topics_separate_without_adding_counts(self):
        wordstat = {"service": "wordstat", "total_count": 120,
                    "results": [{"phrase": "курс  Керамики", "count": 90},
                                {"phrase": "курс керамики для двоих", "count": 45}],
                    "associations": [{"phrase": "Курс керамики", "count": 30}]}
        result = self.invoke("collect", wordstat, "--seed", "Курс керамики", "--seed", "Глина")
        rows = {r["query"].casefold(): r["evidence"] for r in result["queries"]}
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows["курс керамики"], [
            {"source": "seed"}, {"source": "wordstat", "report": 1, "count": 90},
            {"source": "association", "report": 1, "count": 30},
        ])
        self.assertEqual(rows["глина"], [{"source": "seed"}])

    def test_query_evidence_uses_only_query_rows_and_does_not_assign_all_url_clicks(self):
        points = {"2026-03-10": {"impressions": 70, "clicks": 7, "position": 11},
                  "2026-03-11": {"impressions": 30, "clicks": 2, "position": 5}}
        report = {"service": "webmaster", "partial": True, "rows": [
            {"type": "QUERY", "value": "Курс", "days": points},
            {"type": "URL", "value": "/class", "days": points,
             "related": {"type": "QUERY", "value": "Тайный запрос"}},
        ]}
        result = self.invoke("collect", "-", stdin=json.dumps(report))
        self.assertEqual(len(result["queries"]), 1)
        row = result["queries"][0]
        self.assertEqual(row["query"], "Курс")
        evidence = row["evidence"][0]
        self.assertEqual(evidence["source"], "webmaster")
        self.assertEqual(evidence["impressions"], 100)
        self.assertEqual(evidence["clicks"], 9)
        self.assertEqual(evidence["ctr_pct"], 9)
        self.assertEqual(evidence["position"], 9.2)
        self.assertEqual(result["partial_reports"], [1])

    def test_partial_day_metrics_stay_unknown_and_reports_do_not_mix(self):
        def report(days):
            return {"service": "webmaster", "partial": False,
                    "rows": [{"type": "QUERY", "value": "чай", "days": days}]}
        first = report({"2026-03-10": {"impressions": 70, "clicks": 2},
                        "2026-03-11": {"impressions": 10, "position": 3.2}})
        second = report({"2026-04-10": {"impressions": 0, "clicks": 0}})
        third = report({})
        result = self.invoke("collect", first, second, third)
        a, b, c = result["queries"][0]["evidence"]
        self.assertEqual(a["dates"], ["2026-03-10", "2026-03-11"])
        self.assertEqual(a["impressions"], 80)
        for key in ("position", "clicks", "ctr_pct"):
            self.assertIsNone(a[key])
        self.assertEqual(b["report"], 2)
        self.assertEqual(b["clicks"], 0)
        self.assertIsNone(b["ctr_pct"])
        self.assertIsNone(c["impressions"])

    def test_collection_rejects_ambiguous_or_malformed_input_explaining_what_to_fix(self):
        for args, clue in [
            ([], "seed"),
            ([{"totalCount": "5"}], "yandex.py"),
            ([{"service": "metrika"}], "yandex.py"),
            ([{"service": "wordstat", "associations": [],
               "results": [{"phrase": "кино", "count": -2}]}], "count"),
            ([{"service": "webmaster", "partial": False,
               "rows": [{"type": "QUERY", "value": "тест", "days": {"2026-01-41": {}}}]}], "date"),
        ]:
            with self.subTest(clue=clue):
                self.assertIn(clue, self.invoke("collect", *args, error=True))

    def proposal(self, intent="Пробное занятие", **changes):
        return {
            "intent": intent, "reader": "Новичок выбирает группу",
            "fit": 3, "chance": 2, "effort": 1,
            "demand": {"score": 2, "source": "WM, 1–7 марта", "finding": "80 показов"},
            "format": "Подбор занятия", "deliverable": "Таблица групп",
            "gap": "Варианты для левшей", "next_step": "Перейти к расписанию",
            "metric": "Визиты с бронью / органические визиты",
            "evidence": [{"kind": "product", "source": "Прайс", "finding": "Есть группа по средам"}],
            "serp": [{"url": "https://rival.example/classes", "finding": "Только расписание"}],
            **changes,
        }

    def study(self, *topics):
        return {
            "market": "Россия, русский", "as_of": "2026-03-12", "goal": "Брони",
            "pages": [], "topics": list(topics),
            "queries": [{"intent": t["intent"], "query": t["intent"]} for t in topics],
        }

    def test_group_variants_by_confirmed_intent_and_update_the_existing_page(self):
        study = self.study(self.proposal())
        study["pages"].append({"intent": "пробное занятие", "url": "https://studio.example/try/"})
        study["queries"] += [
            {"query": " урок для новичка ", "intent": "Пробное   занятие"},
            {"query": "Урок для НОВИЧКА", "intent": "пробное занятие"},
            {"query": "ещё не проверяли"},
        ]
        report = self.invoke("plan", study)
        self.assertEqual(report["unassigned"], ["ещё не проверяли"])
        row, = report["plan"]
        self.assertEqual(row["queries"], ["Пробное занятие", "урок для новичка"])
        self.assertEqual(row["action"], "update")
        self.assertEqual(row["urls"], ["https://studio.example/try/"])
        self.assertEqual(row["deliverable"], "Таблица групп")
        self.assertEqual(row["metric"], "Визиты с бронью / органические визиты")

    def test_priority_uses_sourced_demand_and_separates_hypotheses_from_low_fit(self):
        study = self.study(
            self.proposal("Кружка", demand=None, chance=3, effort=0),
            self.proposal("Круг", demand={"score": 1, "source": "WM", "finding": "7 показов"}),
            self.proposal("Аренда", fit=0),
            self.proposal("Ваза", chance=1, demand={"score": 3, "source": "WM", "finding": "350 показов"}),
        )
        report = self.invoke("plan", study)
        self.assertEqual(report["as_of"], "2026-03-12")
        self.assertEqual(report["goal"], "Брони")
        self.assertEqual(report["market"], "Россия, русский")
        self.assertEqual([(r["intent"], r["action"], r["score"]) for r in report["plan"]], [
            ("Ваза", "create", 9), ("Круг", "create", 8),
            ("Кружка", "validate", None), ("Аренда", "hold", 6),
        ])
        self.assertIn("unknown_demand", report["plan"][2]["reasons"])
        self.assertIn("no_fit", report["plan"][3]["reasons"])

    def test_multiple_pages_or_shared_queries_go_to_review_without_forced_merges(self):
        study = self.study(self.proposal("Курс"), self.proposal("Подарок"), self.proposal("Купить круг"))
        study["queries"] += [{"query": "Занятие", "intent": "Курс"},
                             {"query": "занятие", "intent": "Подарок"}]
        study["pages"] = [{"url": "https://studio.example/" + s, "intent": "Купить круг"}
                          for s in ("wheel", "shop", "shop")]
        report = self.invoke("plan", study)
        rows = {r["intent"]: r for r in report["plan"]}
        self.assertTrue(all(r["action"] == "review" for r in rows.values()))
        self.assertIn("shared_query", rows["Курс"]["reasons"])
        self.assertEqual(rows["Подарок"]["shared_queries"], ["занятие"])
        self.assertIn("multiple_urls", rows["Купить круг"]["reasons"])
        self.assertEqual(len(rows["Купить круг"]["urls"]), 2)

    def test_a_topic_without_proof_or_a_useful_answer_cannot_enter_the_build_queue(self):
        study = self.study(
            self.proposal("Курс", evidence=[{"kind": "hypothesis", "finding": "Возможно"}]),
            self.proposal("Печь", serp=[]),
            self.proposal("Круг", gap="  "),
            self.proposal("Материалы", deliverable=""),
            self.proposal("Тур", demand={"score": 0, "source": "Замер", "finding": "Спрос ниже порога пилота"}),
        )
        rows = {r["intent"]: r for r in self.invoke("plan", study)["plan"]}
        for key, reason in [
            ("Курс", "no_product_evidence"), ("Печь", "no_serp"),
            ("Круг", "no_gap"), ("Материалы", "no_deliverable"),
        ]:
            self.assertEqual(rows[key]["action"], "validate")
            self.assertIn(reason, rows[key]["reasons"])
        self.assertEqual(rows["Тур"]["action"], "hold")
        self.assertIn("weak_demand", rows["Тур"]["reasons"])

    def test_rating_and_sources_must_be_explicit_and_unambiguous(self):
        for changes, clue in [
            ({"fit": 4}, "fit"), ({"chance": True}, "chance"), ({"effort": 1.5}, "effort"),
            ({"demand": {"score": 3}}, "source"),
            ({"demand": {"score": 2, "source": "WM", "finding": ""}}, "finding"),
            ({"evidence": [{"kind": "product", "finding": "есть"}]}, "source"),
            ({"serp": [{"url": "javascript:alert(0)", "finding": "похожая страница"}]}, "URL"),
            ({"metric": " "}, "metric"), ({"next_step": None}, "next_step"),
        ]:
            with self.subTest(clue=clue):
                study = self.study(self.proposal(**changes))
                self.assertIn(clue, self.invoke("plan", study, error=True))

    def test_no_topic_is_silently_lost_or_ranked_twice(self):
        for mistake, clue in [
            ({"topics": [self.proposal(), self.proposal()]}, "duplicate"),
            ({"queries": [{"intent": "Курс", "query": "Курс"}]}, "intent"),
            ({"pages": [{"intent": "курс", "url": "/workshop"}]}, "URL"),
            ({"as_of": "вчера"}, "date"),
            ({"market": ""}, "market"), ({"topics": {}}, "topics"),
            ({"queries": []}, "intent"),
        ]:
            with self.subTest(clue=clue):
                study = {**self.study(self.proposal()), **mistake}
                self.assertIn(clue, self.invoke("plan", study, error=True))

    def wm(self, rows, partial=False, **extra):
        return {"service": "webmaster", "partial": partial, "total_rows": len(rows) + int(partial),
                "rows": rows, **extra}

    def item(self, value, impressions, clicks, position, day="2026-03-10", kind="URL"):
        return {"type": kind, "value": value,
                "days": {day: {"impressions": impressions, "clicks": clicks, "position": position}}}

    def test_improve_finds_candidates_but_does_not_infer_verified_gaps_or_indexation(self):
        report = self.wm([
            self.item("/near", 30, 2, 8), self.item("/low", 340, 3, 5),
            self.item("/small", 29, 0, 9), self.item("/last", 30, 2, 20),
            self.item("мастер класс", 65, 1, 25, kind="QUERY"),
        ], partial=True)
        result = self.invoke("improve", report)
        self.assertIn("partial", result["warnings"])
        rows = {r["value"]: r for r in result["rows"]}
        self.assertEqual(rows["/near"]["signals"], ["near_top"])
        self.assertEqual(rows["/low"]["signals"], ["low_ctr"])
        self.assertEqual(rows["/last"]["signals"], ["near_top"])
        self.assertEqual(rows["/small"]["signals"], [])
        self.assertEqual(rows["мастер класс"]["signals"], ["check_coverage"])
        self.assertEqual(rows["мастер класс"]["type"], "QUERY")

    def test_compare_like_for_like_without_counting_a_missing_page_as_zero(self):
        old = self.wm([self.item("/a", 400, 20, 7, "2026-03-03"),
                       self.item("/gone", 200, 15, 5, "2026-03-03"),
                       self.item("/b", 111, 9, 4, "2026-03-03")])
        new = self.wm([self.item("/a", 220, 14, 7), self.item("/b", 122, 0, 4),
                       self.item("/new", 40, 4, 6)])
        result = self.invoke("improve", new, "--previous", old, "--same-segment")
        rows = {r["value"]: r for r in result["rows"]}
        self.assertIn("decline", rows["/a"]["signals"])
        self.assertEqual(rows["/a"]["click_change_pct"], -30)
        self.assertNotIn("decline", rows["/b"]["signals"])
        self.assertIsNone(rows["/new"]["click_change_pct"])
        self.assertNotIn("/gone", rows)
        self.assertEqual(result["missing_now"], [{"type": "URL", "value": "/gone"}])

    def test_partial_or_gapped_periods_never_produce_a_decline(self):
        old = self.wm([self.item("/a", 220, 22, 7, "2026-03-03")])
        new = self.wm([self.item("/a", 110, 0, 7)])
        args = ["--previous", old, "--same-segment"]
        cut = self.invoke("improve", {**new, "partial": True}, *args)
        self.assertIsNone(cut["rows"][0]["click_change_pct"])
        self.assertIn("comparison_skipped", cut["warnings"])
        new["rows"][0]["days"]["2026-03-12"] = {"impressions": 70, "clicks": 2}
        broken = self.invoke("improve", new, *args)
        self.assertIn("comparison_skipped", broken["warnings"])
        self.assertNotIn("decline", broken["rows"][0]["signals"])
        self.assertIsNone(broken["rows"][0]["click_change_pct"])

    def test_explicit_confirmation_does_not_override_known_segment_mismatches(self):
        new = self.wm([self.item("/a", 220, 14, 7)], request={"region": 2, "group": "url"})
        old = self.wm([self.item("/a", 300, 30, 7, "2026-03-03")],
                      request={"region": 213, "group": "url"})
        self.assertIn("--same-segment", self.invoke("improve", new, "--previous", old, error=True))
        self.assertIn("region", self.invoke("improve", new, "--previous", old, "--same-segment", error=True))
        self.assertIn("duplicate", self.invoke("improve", self.wm(new["rows"] * 2), error=True))

    def normalized(self, name):
        return subprocess.run(
            [sys.executable, "-I", "-S", "-X", "utf8", "-B", str(YANDEX), name,
             "--input", str(EXAMPLE / "yandex" / (name + ".json"))],
            capture_output=True, encoding="utf-8", check=True, timeout=10,
        ).stdout

    def test_existing_yandex_commands_feed_improve_by_domain_path_and_engine(self):
        wm = self.normalized("webmaster")
        metrika = json.loads(self.normalized("metrika"))
        report = self.invoke("improve", "-", "--metrika", metrika, "--engine", "Яндекс", stdin=wm)
        page, = report["rows"]
        self.assertEqual(page["ctr_pct"], 6.25)
        self.assertEqual(page["position"], 4.575)
        self.assertEqual(page["visits"], 20)
        self.assertEqual(page["goal_visits"], {"25": 3})
        self.assertEqual(page["goal_conversion_pct"], {"25": 15})
        self.assertEqual(report["engine"], "Яндекс")
        self.assertEqual(report["warnings"], [])

    def test_an_ambiguous_metrika_match_never_creates_false_conversions(self):
        metrika = json.loads(self.normalized("metrika"))
        path = "https://studio.example/workshops/wheel"
        items = [self.item(value, 80, 2, 4) for value in (path + "?utm=1", "/workshops/wheel", path + "/")]
        items.append(self.item(path, 80, 2, 4, kind="QUERY"))
        for item in items:
            item["days"]["2026-03-11"] = item["days"]["2026-03-10"]
        report = self.invoke("improve", self.wm(items), "--metrika", metrika, "--engine", "Яндекс")
        for page in report["rows"]:
            self.assertIsNone(page["visits"])
            self.assertIsNone(page["goal_visits"])
        self.assertIn("unmatched", report["warnings"])
        metrika["rows"].append(metrika["rows"][0])
        error = self.invoke("improve", "-", "--metrika", metrika, "--engine", "Яндекс",
                            stdin=self.normalized("webmaster"), error=True)
        self.assertIn("ambiguous", error)

    def test_incompatible_traffic_sources_and_dates_are_not_joined(self):
        wm = json.loads(self.normalized("webmaster"))
        metrika = json.loads(self.normalized("metrika"))
        for changes, clue in [
            ({"date1": "2026-03-03"}, "dates"),
            ({"filters": ""}, "organic"),
            ({"dimensions": ["ym:s:startURLDomain"]}, "dimensions"),
        ]:
            with self.subTest(clue=clue):
                other = {**metrika, "query": {**metrika["query"], **changes}}
                error = self.invoke("improve", wm, "--metrika", other, "--engine", "Яндекс", error=True)
                self.assertIn(clue, error)
        self.assertIn("--engine", self.invoke("improve", wm, "--metrika", metrika, error=True))
        self.assertIn("--metrika", self.invoke("improve", wm, "--engine", "Яндекс", error=True))
        other = {**wm, "request": {"region": 2, "device": "all"}}
        self.assertIn("region", self.invoke("improve", other, "--metrika", metrika,
                                           "--engine", "Яндекс", error=True))

    def test_limitations_survive_the_join_and_a_different_engine_is_rejected(self):
        wm = json.loads(self.normalized("webmaster"))
        metrika = {**json.loads(self.normalized("metrika")), "partial": True, "sampled": True,
                   "sample_share": 0.62, "total_rows_rounded": True,
                   "contains_sensitive_data": True, "data_lag": 240}
        report = self.invoke("improve", wm, "--metrika", metrika, "--engine", "Яндекс")
        self.assertIn("metrika_partial", report["warnings"])
        self.assertIn("metrika_sampled", report["warnings"])
        self.assertEqual(report["metrika"]["data_lag"], 240)
        self.assertEqual(report["metrika"]["timezone"], "+03:00")
        self.assertTrue(report["metrika"]["total_rows_rounded"])
        self.assertTrue(report["metrika"]["contains_sensitive_data"])
        self.assertEqual(report["metrika"]["sample_share"], 0.62)
        self.assertIn("Yandex", self.invoke("improve", wm, "--metrika", metrika, "--engine",
                                           "Google", error=True))

    def test_domain_and_path_must_have_one_unambiguous_webmaster_page(self):
        wm = json.loads(self.normalized("webmaster"))
        other = dict(wm["rows"][0], value="http://studio.example/workshops/wheel")
        wm["rows"].append(other)
        wm["total_rows"] = 2
        metrika = json.loads(self.normalized("metrika"))
        result = self.invoke("improve", wm, "--metrika", metrika, "--engine", "Яндекс")
        self.assertIn("ambiguous_url", result["warnings"])
        self.assertTrue(all(r["visits"] is None for r in result["rows"]))

    def test_low_ctr_requires_similar_peers_and_full_coverage(self):
        items = [self.item("/a", 100, 1, 4), self.item("/b", 100, 5, 4),
                 self.item("/c", 100, 4, 5), self.item("/d", 100, 6, 6),
                 self.item("/other", 100, 1, 2), self.item("query", 100, 1, 5, kind="QUERY")]
        result = self.invoke("improve", self.wm(items))
        self.assertIn("below_peers", result["rows"][0]["signals"])
        self.assertEqual(result["rows"][0]["peer_ctr_pct"], 5)
        for row in result["rows"][1:]:
            self.assertNotIn("below_peers", row["signals"])
        for sample in (self.wm(items[:3]), self.wm(items, partial=True)):
            row = self.invoke("improve", sample)["rows"][0]
            self.assertNotIn("below_peers", row["signals"])

    def test_collect_explains_why_a_page_report_has_no_query_counts(self):
        result = self.invoke("collect", "-", stdin=self.normalized("webmaster"))
        self.assertEqual(result["queries"], [])
        self.assertEqual(result["skipped_url_rows"], 1)
        self.assertEqual(result["partial_reports"], [])

    def test_bad_webmaster_metadata_is_not_treated_as_a_complete_query_report(self):
        item = self.item("текст", 200, 3, 5, kind="QUERY")
        for bad in (self.wm([item], total_rows=8), self.wm([item]) | {"partial": "false"},
                    self.wm([{**item, "type": "OTHER"}]), self.wm([{**item, "value": ""}]),
                    self.wm([item], request={"offset": 3}), self.wm([]) | {"rows": {}}):
            for command in ("improve", "collect"):
                with self.subTest(command=command, report=bad):
                    self.invoke(command, bad, error=True)

    def test_incomplete_dates_are_explicit_and_never_raise_a_priority_flag(self):
        full = self.item("/both", 370, 1, 8)
        full["days"]["2026-03-11"] = {"impressions": 70, "clicks": 0, "position": 9}
        result = self.invoke("improve", self.wm([full, self.item("/one", 300, 2, 8)]))
        self.assertIn("incomplete_dates", result["warnings"])
        self.assertIn("low_ctr", result["rows"][0]["signals"])
        self.assertEqual(result["rows"][1]["signals"], [])
        full["days"]["2026-03-13"] = full["days"]["2026-03-11"]
        gapped = self.invoke("improve", self.wm([full]))
        self.assertIn("incomplete_dates", gapped["warnings"])
        self.assertEqual(gapped["rows"][0]["signals"], [])

    def test_change_has_a_visible_baseline_and_skipped_periods_have_no_losses(self):
        old = self.wm([self.item("/a", 220, 22, 7, "2026-03-03"),
                       self.item("/old", 150, 15, 5, "2026-03-03")])
        new = self.wm([self.item("/a", 110, 0, 7)])
        args = ["--previous", old, "--same-segment"]
        report = self.invoke("improve", new, *args)
        self.assertEqual(report["previous_dates"], ["2026-03-03"])
        self.assertEqual(report["rows"][0]["previous_clicks"], 22)
        self.assertEqual(report["rows"][0]["click_change_pct"], -100)
        partial = self.invoke("improve", {**new, "partial": True}, *args)
        self.assertEqual(partial["missing_now"], [])
        self.assertIsNone(partial["rows"][0]["previous_clicks"])
        other = self.wm([self.item("круг", 33, 1, 4, kind="QUERY")])
        self.assertIn("comparison_skipped", self.invoke("improve", other, *args)["warnings"])
        self.assertIn("--previous", self.invoke("improve", new, "--same-segment", error=True))

    def test_collection_to_plan_retains_sources_for_each_phrase_without_double_counting(self):
        gathered = self.invoke("collect", "-", "--seed", "Лепка", stdin=self.normalized("wordstat"))
        study = self.study(self.proposal())
        first = gathered["queries"][1]
        study["queries"] = [first, {**first, "intent": "Пробное занятие"},
                            {**first, "intent": "Пробное занятие"}, {"query": "Лепка"}]
        report = self.invoke("plan", study)
        row, = report["plan"]
        self.assertEqual(report["unassigned"], ["Лепка"])
        self.assertEqual(row["query_evidence"], {first["query"]: first["evidence"]})
        self.assertEqual(row["query_evidence"][first["query"]][0]["count"], 800)

    def test_one_url_for_two_search_intents_needs_one_editorial_decision(self):
        study = self.study(self.proposal("Желаемая дата"), self.proposal("Цена"))
        study["pages"] = [{"url": "https://studio.example/try/", "intent": t["intent"]}
                          for t in study["topics"]]
        for row in self.invoke("plan", study)["plan"]:
            self.assertEqual(row["action"], "review")
            self.assertIn("shared_url", row["reasons"])

    def test_skip_missing_metrika_dimensions_and_preserve_attribution(self):
        wm = json.loads(self.normalized("webmaster"))
        metrika = json.loads(self.normalized("metrika"))
        metrika["query"]["attribution"] = "last"
        metrika["rows"][2]["dimensions"]["ym:s:startURLDomain"] = None
        report = self.invoke("improve", wm, "--metrika", metrika, "--engine", "Яндекс")
        self.assertIn("missing_dimensions", report["warnings"])
        self.assertEqual(report["metrika"]["attribution"], "last")
        self.assertEqual(report["rows"][0]["visits"], 20)
        metrika["query"]["ids"].append(321)
        self.assertIn("counter", self.invoke("improve", wm, "--metrika", metrika,
                                             "--engine", "Яндекс", error=True))

    def test_bad_evidence_urls_and_text_cannot_approve_a_page(self):
        for url in ("https://user:pass@studio.example/", "https://not a host/", "https://bad.example:abc/"):
            topic = self.proposal(serp=[{"url": url, "finding": "описание"}])
            error = self.invoke("plan", self.study(topic), error=True)
            self.assertNotIn(url, error)
        topic = self.proposal(gap=None, deliverable=None)
        result = self.invoke("plan", self.study(topic))
        self.assertEqual(result["plan"][0]["action"], "validate")
        self.assertIn("no_gap", result["plan"][0]["reasons"])

    def test_example_study_updates_an_existing_page_and_validates_an_unmeasured_idea(self):
        study = EXAMPLE / "strategy" / "study.json"
        report = self.invoke("plan", str(study))
        self.assertEqual([r["action"] for r in report["plan"]], ["update", "create", "validate"])
        page, couple, idea = report["plan"]
        self.assertEqual(page["urls"], ["https://studio.example/workshops/wheel"])
        self.assertEqual(len(page["queries"]), 2)
        self.assertEqual((page["score"], couple["score"]), (10, 8))
        self.assertEqual(couple["urls"], [])
        self.assertIsNone(idea["score"])
        self.assertIn("unknown_demand", idea["reasons"])

    def test_example_improvement_keeps_click_decline_separate_from_goal_visits(self):
        previous = EXAMPLE / "strategy" / "previous.json"
        report = self.invoke("improve", "-", "--previous", str(previous), "--same-segment",
                             "--metrika", json.loads(self.normalized("metrika")), "--engine", "Яндекс",
                             stdin=self.normalized("webmaster"))
        page, = report["rows"]
        self.assertEqual(page["signals"], ["decline"])
        self.assertEqual(page["previous_clicks"], 40)
        self.assertEqual(page["clicks"], 25)
        self.assertEqual(page["click_change_pct"], -37.5)
        self.assertEqual(page["goal_visits"], {"25": 3})

    def test_decline_shows_whether_visibility_or_click_through_changed(self):
        previous = EXAMPLE / "strategy" / "previous.json"
        report = self.invoke("improve", "-", "--previous", str(previous), "--same-segment",
                             stdin=self.normalized("webmaster"))
        page, = report["rows"]
        self.assertEqual((page["previous_impressions"], page["impressions"]), (640, 400))
        self.assertEqual((page["previous_ctr_pct"], page["ctr_pct"]), (6.25, 6.25))
        self.assertEqual(page["previous_position"], page["position"])

    def test_zero_rank_with_impressions_cannot_improve_average_position(self):
        item = self.item("/unknown", 320, 1, 0)
        item["days"]["2026-03-11"] = {"impressions": 320, "clicks": 2, "position": 16}
        page, = self.invoke("improve", self.wm([item]))["rows"]
        self.assertIsNone(page["position"])
        self.assertEqual(page["signals"], [])
        self.assertEqual(page["clicks"], 3)

    def test_partial_webmaster_source_remains_visible_after_grouping(self):
        item = self.item("пробное занятие", 50, 2, 4, kind="QUERY")
        collected = self.invoke("collect", self.wm([item], partial=True))
        study = self.study(self.proposal(demand=None))
        query, = collected["queries"]
        study["queries"] = [{**query, "intent": "Пробное занятие"}]
        topic, = self.invoke("plan", study)["plan"]
        self.assertTrue(topic["query_evidence"]["пробное занятие"][0]["partial"])
        self.assertIsNone(topic["score"])


if __name__ == "__main__":
    unittest.main()
