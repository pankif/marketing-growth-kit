"""Exercise the same offline command that the skill uses."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "skills/seo-audit/scripts/audit_html.py"
PAGE = "https://studio.example/classes/beginner"


class AuditHtmlTest(unittest.TestCase):
    def run_page(self, source, url=PAGE):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "пример страницы.html"
            path.write_bytes(source.encode("utf-8") if isinstance(source, str) else source)
            return subprocess.run(
                [sys.executable, "-X", "utf8", str(SCRIPT), str(path), "--url", url],
                capture_output=True, encoding="utf-8", cwd=folder, timeout=10,
            )

    def audit(self, source, url=PAGE):
        result = self.run_page(source, url)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_multiple_titles_preserve_both_values(self):
        page = self.audit(
            "<head><title>Глина &amp; глазурь</title><title>Курс</title></head>"
        )
        self.assertEqual(page["titles"], ["Глина & глазурь", "Курс"])
        self.assertIn("multiple_titles", page["flags"])

    def test_graphics_and_inert_markup_do_not_add_document_titles(self):
        page = self.audit("""
            <html><head><title>Ceramics</title></head>
            <body><svg><title>Логотип</title></svg>
            <template><title>Запасной</title></template>
            <script>const text = '<title>Виджет</title>'</script>
            <!-- <title>Old</title> --></body></html>
        """)
        self.assertEqual(page["titles"], ["Ceramics"])
        self.assertNotIn("multiple_titles", page["flags"])

    def test_extracts_page_identity_and_readable_heading(self):
        page = self.audit("""
            <HTML lang="de"><head><title>Ton</title>
            <meta NAME="Description" content=" Kurs &amp; Atelier ">
            <meta name="description" content="Zweite Fassung"></head>
            <body><h1>Erste <em>Schritte</em><br>mit Ton</h1>
            <h1>Workshop</h1><template><h1>Other</h1></template></body></HTML>
        """)
        self.assertEqual(page["language"], "de")
        self.assertEqual(page["descriptions"], ["Kurs & Atelier", "Zweite Fassung"])
        self.assertIn("multiple_descriptions", page["flags"])
        self.assertEqual(page["h1"], ["Erste Schritte mit Ton", "Workshop"])

    def test_missing_and_blank_are_distinct(self):
        page = self.audit('<html><head><title>  </title></head><body></body></html>')
        self.assertIn("empty_title", page["flags"])
        self.assertIn("missing_description", page["flags"])
        self.assertIn("missing_h1", page["flags"])
        self.assertIsNone(page["language"])
        self.assertEqual(page["titles"], [""])

    def test_canonicals_preserve_evidence_and_resolve_first_base(self):
        page = self.audit("""
            <head><base href="/events/"><base href="https://other.example/">
            <link rel="alternate Canonical" href="spring">
            <link rel="canonical" href="https://studio.example/events/fall">
            </head>
        """)
        self.assertEqual(page["canonicals"], [
            "https://studio.example/events/spring", "https://studio.example/events/fall"
        ])
        self.assertIn("conflicting_canonicals", page["flags"])

    def test_equivalent_and_empty_canonical_urls_are_not_conflicts(self):
        page = self.audit("""
            <head><link rel="canonical" href="https://studio.example">
            <link rel="canonical" href="/"><link rel="canonical" href=""></head>
        """)
        self.assertIn("empty_canonical", page["flags"])
        self.assertIn("multiple_canonicals", page["flags"])
        self.assertNotIn("conflicting_canonicals", page["flags"])

    def test_scoped_robots_do_not_become_global_restrictions(self):
        page = self.audit("""
            <head><meta name="ROBOTS" content="index, follow">
            <meta name="Googlebot" content="none">
            <meta name="yandex" content="NOINDEX, follow"></head>
        """)
        self.assertEqual(page["robots"], {
            "robots": ["index, follow"], "googlebot": ["none"], "yandex": ["NOINDEX, follow"]
        })
        self.assertIn("noindex:googlebot", page["flags"])
        self.assertIn("noindex:yandex", page["flags"])
        self.assertNotIn("noindex:robots", page["flags"])

    def test_internal_links_keep_placement_and_exclude_same_page_fragments(self):
        page = self.audit("""
            <main><a href="#times">Когда</a>
            <a href="../prices#weekday">Стоимость <b>занятия</b></a>
            <a href="mailto:hello@studio.example">Contact</a>
            <a href="https://elsewhere.example/">Partner</a></main>
            <footer><a href="/prices">Цены</a></footer>
        """)
        self.assertEqual(page["internal_links"], [
            {"url": "https://studio.example/prices", "text": "Стоимость занятия", "area": "main"},
            {"url": "https://studio.example/prices", "text": "Цены", "area": "footer"},
        ])

    def test_json_ld_distinguishes_declared_types_from_broken_blocks(self):
        page = self.audit("""
            <script type="application/ld+json">
             {"@graph":[{"@type":["Course", "Event"]},{"@type":"Course"}]}
            </script>
            <script type="application/ld+json">[{"@type":"Organization"}]</script>
            <script type="application/ld+json">{bad}</script>
        """)
        self.assertEqual(page["json_ld_types"], ["Course", "Event", "Organization"])
        self.assertIn("invalid_json_ld", page["flags"])

    def test_preview_none_is_not_noindex(self):
        page = self.audit('<meta name="robots" content="index, max-image-preview: none">')
        self.assertNotIn("noindex:robots", page["flags"])

    def test_bad_input_does_not_create_findings(self):
        for source in [b"", b"Not found", b"\xff", b'{"error":"unavailable"}']:
            with self.subTest(source=source):
                result = self.run_page(source)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, "")
                self.assertNotIn("Traceback", result.stderr)
                self.assertTrue(result.stderr.strip())

    def test_requires_an_absolute_page_address(self):
        for url in ["../local", "file:///test", "https://", "https://studio.example:bad/"]:
            with self.subTest(url=url):
                result = self.run_page("<html></html>", url)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, "")
                self.assertNotIn("Traceback", result.stderr)

    def test_links_to_other_hosts_are_counted_without_private_paths(self):
        page = self.audit("""
            <main><a href="//book.studio.example/schedule">Расписание</a>
            <a href="https://book.studio.example/pay?session=private">Записаться</a>
            <a href="mailto:hello@studio.example">Contact</a>
            <a href="https://partner.example/classes">Курсы</a></main>
        """)
        self.assertEqual(page["other_hosts"], {"book.studio.example": 2, "partner.example": 1})
        self.assertNotIn("private", json.dumps(page))

    def test_bad_anchor_does_not_hide_the_rest_of_the_page(self):
        page = self.audit("""
            <html><title>Студия</title><body>
            <a href="https://[broken">Ошибка в ссылке</a>
            <a href="/schedule">Расписание</a></body></html>
        """)
        self.assertIn("invalid_link", page["flags"])
        self.assertEqual(page["titles"], ["Студия"])
        self.assertEqual(page["internal_links"][0]["url"], "https://studio.example/schedule")

    def test_explicit_default_ports_belong_to_same_origin(self):
        page = self.audit("""
            <html><head><link rel="canonical" href="https://studio.example:443/a">
            <link rel="canonical" href="/a"></head>
            <body><a href="https://studio.example:443/schedule">Times</a></body></html>
        """)
        self.assertNotIn("conflicting_canonicals", page["flags"])
        self.assertEqual(len(page["internal_links"]), 1)
        self.assertEqual(page["other_hosts"], {})

    def test_bad_canonical_does_not_make_a_local_file_the_canonical(self):
        page = self.audit("""
            <html><head><link rel="canonical" href="file:///tmp/site.html">
            <link rel="canonical" href="https://[broken"></head></html>
        """)
        self.assertIn("invalid_canonical", page["flags"])
        self.assertNotIn("conflicting_canonicals", page["flags"])


if __name__ == "__main__":
    unittest.main()
