"""Assess saved answers only, including missing and partially reviewed samples."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "skills/geo-audit/scripts/geo.py"
EXAMPLE = ROOT / "examples/ceramics/geo/answers.json"


class GeoTest(unittest.TestCase):
    def item(self, key="1", **changes):
        return {
            "id": key, "engine": "Assistant", "model": "May", "mode": "web", "date": "2026-07-10",
            "question": "Где сделать чашку?", "status": "ok",
            "answer": "Советую Пласт. Глина рядом дороже.", **changes,
        }

    def study(self, *rows):
        return {
            "market": "Казань", "language": "ru",
            "brands": [{"name": "Пласт", "aliases": ["Plast Studio"], "domains": ["studio.example"]},
                       {"name": "Глина", "domains": ["clay.example"]}],
            "observations": list(rows),
        }

    def run_report(self, data, error=False):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "ответы.json"
            if isinstance(data, Path):
                path = data
            else:
                path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8-sig")
            p = subprocess.run([sys.executable, "-B", "-I", "-S", "-X", "utf8", str(SCRIPT), str(path)],
                               capture_output=True, encoding="utf-8", cwd=work, timeout=10)
        if error:
            self.assertEqual(p.returncode, 2, p.stderr)
            self.assertNotIn("Traceback", p.stderr)
            self.assertFalse(p.stdout)
            return p.stderr
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout)

    def totals(self, *rows):
        group, = self.run_report(self.study(*rows))["groups"]
        return group["brands"]["Пласт"]

    def test_candidate_names_are_not_recommendations_or_verified_mentions(self):
        row = self.totals(self.item(), self.item("2", answer="Слой пластика"),
                          self.item("3", answer="PLAST   Studio и ПЛАСТ."))
        self.assertEqual(row["name_hits"], 2)
        self.assertEqual(row["reviewed"], 0)
        self.assertIsNone(row["mention_pct"])
        self.assertIsNone(row["recommendation_pct"])

    def test_denominator_counts_complete_answers_and_reports_failed_attempts(self):
        rows = [self.item(), self.item("2", answer="Другой ответ"),
                self.item("3", answer=None, status="refused"), self.item("4", answer=None, status="error"),
                self.item("5", answer=None, status="missing")]
        group, = self.run_report(self.study(*rows))["groups"]
        self.assertEqual((group["attempts"], group["answers"], group["unique_questions"]), (5, 2, 1))
        self.assertEqual(group["skipped"], {"error": 1, "refused": 1, "missing": 1})
        self.assertEqual(group["brands"]["Пласт"]["name_hits"], 1)
        empty = self.totals(rows[-1])
        self.assertIsNone(empty["recommendation_pct"])

    def test_engines_models_modes_dates_and_brand_prompts_stay_separate(self):
        rows = [self.item(), self.item("2", engine="Other"), self.item("3", model="June"),
                self.item("4", mode="chat"), self.item("5", date="2026-07-11"),
                self.item("6", question="Плюсы Plast Studio?"),
                self.item("7", question="Сравнить Пласт и Глина"),
                self.item("8", prompted=True)]
        result = self.run_report(self.study(*rows))
        self.assertEqual((result["market"], result["language"]), ("Казань", "ru"))
        groups = result["groups"]
        self.assertEqual(len(groups), 6)
        prompted, = [g for g in groups if g["prompted"]]
        self.assertEqual(prompted["ids"], ["6", "7", "8"])
        self.assertEqual(groups[0]["answers"], 1)

    def test_domain_sources_are_counted_per_answer_and_without_manufacturing_endorsements(self):
        rows = [self.item(sources=["https://studio.example/a", "https://BOOK.studio.example/b"]),
                self.item("2", answer="См. https://studio.example/a", sources=[]),
                self.item("3", sources=["https://studio.example.unrelated.example/",
                                       "https://other.example/?next=studio.example"])]
        result = self.totals(*rows)
        self.assertEqual(result["source_coverage"], 3)
        self.assertEqual(result["linked_answers"], 1)
        self.assertEqual(result["link_pct"], 33.33)
        self.assertIsNone(result["recommendation_pct"])
        partial = self.totals(*rows, self.item("4"))
        self.assertEqual(partial["source_coverage"], 3)
        self.assertIsNone(partial["link_pct"])

    def test_partial_review_is_explicit_and_neutral_or_negative_are_not_positive(self):
        def answer(key, text, label):
            review = {"verdict": label, "quote": text} if label != "absent" else {"verdict": label}
            return self.item(key, answer=text, reviews={"Пласт": review})
        rows = [answer("1", "Советую Пласт.", "recommend"), answer("2", "Пласт есть.", "neutral"),
                answer("3", "Не советую Пласт.", "against"), answer("4", "Глина", "absent")]
        result = self.totals(*rows)
        self.assertEqual((result["reviewed"], result["mentions"], result["recommendations"]), (4, 3, 1))
        self.assertEqual(result["against"], 1)
        self.assertEqual((result["mention_pct"], result["recommendation_pct"]), (75, 25))
        partial = self.totals(*rows, answer("5", "Возможно Пласт", "unclear"), self.item("6"))
        self.assertEqual(partial["needs_review"], ["5", "6"])
        self.assertIsNone(partial["recommendation_pct"])
        self.assertEqual(result["recommendation_ids"], ["1"])

    def test_require_exact_evidence_for_the_named_brand_and_explain_false_hits(self):
        for review in ({"verdict": "recommend"}, {"verdict": "recommend", "quote": "Пласт лучший"},
                       {"verdict": "against", "quote": "Глина рядом дороже."},
                       {"verdict": "neutral", "quote": ""}, {"verdict": "typo"}, {"verdict": "absent"}):
            with self.subTest(review=review):
                self.run_report(self.study(self.item(reviews={"Пласт": review})), error=True)
        other = self.item(answer="Пласт глины был влажным.",
                          reviews={"Пласт": {"verdict": "absent", "reason": "Слой материала"}})
        self.assertEqual(self.totals(other)["mentions"], 0)
        self.run_report(self.study(self.item(reviews={"Лишняя": {"verdict": "absent"}})), error=True)

    def test_bad_attempts_cannot_silently_change_the_denominator(self):
        for update in ({"market": ""}, {"observations": []}, {"observations": [self.item()] * 2},
                       *({"observations": [self.item(**changes)]} for changes in (
                           {"status": "typo"}, {"date": "2026-02-29"}, {"answer": " "},
                           {"prompted": "false"}, {"id": None}, {"question": ""},
                           {"status": "error", "reviews": {"Пласт": {"verdict": "unclear"}}},
                           {"sources": ["file:///tmp/no"]}, {"sources": ["https://user:pw@studio.example/"]},
                           {"sources": "https://studio.example/"}))):
            with self.subTest(data=update):
                self.run_report(self.study(self.item()) | update, error=True)

    def test_require_distinct_brands_aliases_and_domain_ownership(self):
        for other in ({"name": "пласт", "domains": ["x.example"]},
                      {"name": "Другой", "aliases": ["Plast Studio"], "domains": ["x.example"]},
                      {"name": "Другой", "domains": ["shop.studio.example"]},
                      {"name": "Другой", "domains": ["https://x.example"]},
                      {"name": "Другой", "domains": [""]}):
            sample = self.study(self.item())
            sample["brands"].append(other)
            self.run_report(sample, error=True)
        self.run_report(self.study(self.item()) | {"brands": []}, error=True)
        sample = self.study(self.item(sources=["https://xn--e1afmkfd.xn--p1ai/a"]))
        sample["brands"][0]["domains"] = ["пример.рф"]
        group, = self.run_report(sample)["groups"]
        self.assertEqual(group["brands"]["Пласт"]["linked_answers"], 1)

    def test_domain_in_a_url_is_not_an_editorial_mention(self):
        sample = self.study(self.item(answer="https://studio.example/a", sources=["https://studio.example/a"]))
        sample["brands"][0]["aliases"].append("studio.example")
        group, = self.run_report(sample)["groups"]
        self.assertEqual(group["brands"]["Пласт"]["name_hits"], 0)
        self.assertEqual(group["brands"]["Пласт"]["linked_answers"], 1)
        sample["observations"][0]["reviews"] = {
            "Пласт": {"verdict": "recommend", "quote": "https://studio.example/a"}}
        self.run_report(sample, error=True)

    def test_domain_in_a_question_counts_as_a_prompt_even_when_flag_is_false(self):
        sample = self.study(self.item(question="Стоит идти на https://studio.example/a?", prompted=False))
        self.assertTrue(self.run_report(sample)["groups"][0]["prompted"])

    def test_published_sample_distinguishes_mentions_from_citations_and_recommendations(self):
        report = self.run_report(EXAMPLE)
        organic, prompted = report["groups"]
        self.assertEqual((organic["attempts"], organic["answers"]), (5, 4))
        studio = organic["brands"]["Пласт"]
        self.assertEqual((studio["mention_pct"], studio["recommendation_pct"], studio["link_pct"]),
                         (75, 25, 50))
        self.assertEqual(studio["against"], 1)
        self.assertTrue(prompted["prompted"])
        self.assertIsNone(prompted["brands"]["Пласт"]["recommendation_pct"])


if __name__ == "__main__":
    unittest.main()
