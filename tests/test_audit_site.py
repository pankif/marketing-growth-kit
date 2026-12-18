"""Practice the CLI offline and mock only network endpoints."""

from contextlib import redirect_stderr, redirect_stdout
from io import BytesIO, StringIO
import json
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "examples/ceramics"
SCRIPT = ROOT / "skills/seo-audit/scripts/audit_site.py"
BASE = "https://studio.example/"


class SiteTest(unittest.TestCase):
    def offline(self, pages, files=None, sitemap=None, robots=None, speed=(), error=False):
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work) / "проба"
            folder.mkdir()
            manifest = folder / "pages.json"
            manifest.write_text(json.dumps({"start_url": BASE, "pages": pages}), encoding="utf-8-sig")
            for name, body in (files or {}).items():
                (folder / name).write_text(body, encoding="utf-8")
            args = ["--input", str(manifest)]
            for flag, text, name in (("--sitemap", sitemap, "sitemap.xml"), ("--robots", robots, "robots.txt")):
                if text is not None:
                    path = folder / name
                    path.write_text(text, encoding="utf-8")
                    args.extend([flag, str(path)])
            for index, content in enumerate(speed):
                path = folder / f"speed{index}.json"
                path.write_text(json.dumps(content), encoding="utf-8")
                args.extend(["--speed", str(path)])
            result = subprocess.run(
                [sys.executable, "-B", "-I", "-S", "-X", "utf8", str(SCRIPT), *args],
                capture_output=True, encoding="utf-8", cwd=work, timeout=10,
            )
        if error:
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertNotIn("Traceback", result.stderr)
            self.assertFalse(result.stdout)
            return result.stderr
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def network(self, args, responses=(), addresses=("8.8.8.8",), error=False):
        requests = []
        output, stderr = StringIO(), StringIO()
        endpoints = [(2, 1, 6, "", (ip, 443)) for ip in addresses]
        replies = iter(responses)

        def tls(sock, server_hostname):
            self.assertEqual(server_hostname, "studio.example")
            try:
                status, content_type, body, *headers = next(replies)
            except StopIteration:
                self.fail("unexpected connection")
            stream = Mock()
            request = bytearray()
            requests.append(request)
            stream.sendall.side_effect = request.extend
            if isinstance(body, Exception):
                stream.makefile.return_value.readline.side_effect = body
                return stream
            data = body.encode() if isinstance(body, str) else body
            if not any(h.startswith(("Content-Length:", "Transfer-Encoding:")) for h in headers):
                headers.append(f"Content-Length: {len(data)}")
            head = "\r\n".join([f"HTTP/1.1 {status} test", f"Content-Type: {content_type}", *headers, "", ""])
            stream.makefile.return_value = BytesIO(head.encode() + data)
            return stream

        with (patch("socket.getaddrinfo", return_value=endpoints) as resolver,
              patch("socket.create_connection") as connect, patch("time.sleep") as pause,
              patch("ssl.create_default_context") as context,
              redirect_stdout(output), redirect_stderr(stderr)):
            context.return_value.wrap_socket.side_effect = tls
            main = runpy.run_path(str(SCRIPT))["main"]
            if error:
                with self.assertRaises(SystemExit) as raised:
                    main(args)
                self.assertEqual(raised.exception.code, 2)
                self.assertEqual(output.getvalue(), "")
            else:
                main(args)
        self.requests = [item.decode("ascii") for item in requests]
        self.paths = [req.split()[1] for req in self.requests]
        self.connect, self.resolver, self.pause = connect, resolver, pause
        return stderr.getvalue() if error else json.loads(output.getvalue())

    def home(self, **fields):
        return {"url": BASE, "html": "home.html", "status": 200, **fields}

    def test_existing_html_audit_scales_to_local_pages_without_assuming_http_200(self):
        pages = [self.home(), {"url": BASE + "new", "html": "new.html"}]
        files = {"home.html": '<title>Глина</title><a href="/new">Новинки</a>',
                 "new.html": '<meta name="googlebot" content="noindex"><h1>Свежие работы</h1>'}
        report = self.offline(pages, files)
        self.assertEqual(report["source"], "file")
        home, new = report["pages"]
        self.assertEqual(home["html"]["titles"], ["Глина"])
        self.assertEqual(new["html"]["h1"], ["Свежие работы"])
        self.assertIsNone(new["status"])
        self.assertIn("noindex:googlebot", new["html"]["flags"])

    def test_manifest_stays_in_one_folder_and_one_origin(self):
        for pages in ([], [self.home(), self.home(url=BASE.rstrip("/"))],
                      [self.home(), self.home(url="https://other.example/")],
                      [self.home(url="https://user:pw@studio.example/")],
                      [self.home(status="200")], [self.home(status=True)], [self.home(status=9)],
                      [self.home(html="../outside.html")], [self.home(html=str(DEMO / "workshop.html"))]):
            with self.subTest(pages=pages):
                self.offline(pages, {"home.html": "<title>Дом</title>", "../outside.html": "<h1>X</h1>"},
                             error=True)

    def test_http_and_per_bot_header_evidence_is_separate_from_html(self):
        pages = [self.home(x_robots_tag=["googlebot: noindex, nofollow", "max-image-preview: none"]),
                 {"url": BASE + "old", "status": 301, "location": "/"},
                 {"url": BASE + "missing", "status": 404, "html": "404.html"},
                 {"url": BASE + "file", "status": 200, "content_type": "application/pdf",
                  "x_robots_tag": "noindex"}, {"url": BASE + "timeout"}]
        report = self.offline(pages, {"home.html": "<title>Студия</title>",
                                      "404.html": "<title>Не найдено</title>"})
        home, old, missing, pdf, unknown = report["pages"]
        self.assertEqual(home["flags"], ["header_noindex:googlebot"])
        self.assertEqual(old["location"], BASE)
        self.assertIn("redirect", old["flags"])
        self.assertIn("http_error", missing["flags"])
        self.assertIsNone(missing["html"])
        self.assertIn("header_noindex:robots", pdf["flags"])
        self.assertIn("non_html", pdf["flags"])
        self.assertIn("missing_snapshot", unknown["flags"])

    def test_graph_distinguishes_redirects_errors_unknown_links_and_unreachable_pages(self):
        pages = [self.home(), {"url": BASE + "old", "status": 301, "location": "new"},
                 self.home(url=BASE + "new", html="new.html"),
                 {"url": BASE + "bad", "status": 404}, self.home(url=BASE + "hidden", html="new.html")]
        report = self.offline(pages, {"home.html": '<title>Глина</title><a href="/old">old</a>'
                                     '<a href="/later">later</a><a href="/bad">bad</a>'
                                     '<a href="https://booking.studio.example/">Бронь</a>',
                                     "new.html": '<title> глина </title><h1>Глина</h1>'})
        links = {a["to"]: a["kind"] for a in report["link_issues"]}
        self.assertEqual(links, {BASE + "bad": "http_error", BASE + "old": "redirect",
                                 BASE + "later": "unverified"})
        self.assertEqual(report["unreachable_in_sample"], [BASE + "hidden"])
        self.assertEqual(report["pages"][2]["depth"], 2)
        self.assertEqual(report["duplicates"]["title"], [[BASE, BASE + "new", BASE + "hidden"]])
        self.assertEqual(report["duplicates"]["h1"], [[BASE + "new", BASE + "hidden"]])

    def test_canonical_destinations_and_redirect_loops_are_checked_within_observed_rows(self):
        pages = [self.home(), self.home(url=BASE + "a", html="a.html"),
                 {"url": BASE + "b", "status": 301, "location": "c"},
                 {"url": BASE + "c", "status": 302, "location": "/b"},
                 {"url": BASE + "gone", "status": 410}, self.home(url=BASE + "d", html="d.html")]
        report = self.offline(pages, {"home.html": '<link rel="canonical" href="https://studio.example">',
                                      "a.html": '<link rel="canonical" href="/gone">',
                                      "d.html": '<link rel="canonical" href="/not-seen">'})
        home, a, b, c, _, d = report["pages"]
        self.assertNotIn("canonical_elsewhere", home["flags"])
        self.assertIn("canonical_http_error", a["flags"])
        self.assertIn("canonical_unverified", d["flags"])
        self.assertNotIn("canonical_http_error", d["flags"])
        self.assertIn("redirect_loop", b["flags"])
        self.assertIn("redirect_loop", c["flags"])

    def test_sitemap_separates_unseen_urls_from_known_errors_and_ignores_image_loc(self):
        xml = f"""<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" xmlns:i="urn:image">
          <url><loc>{BASE}no</loc><i:image><i:loc>{BASE}image.jpg</i:loc></i:image></url>
          <url><loc>{BASE}bad</loc></url><url><loc>{BASE}later</loc></url>
          <url><loc>{BASE}later</loc></url><url><loc>https://unrelated.example/</loc></url>
        </urlset>"""
        pages = [self.home(), self.home(url=BASE + "no", x_robots_tag="googlebot: noindex"),
                 {"url": BASE + "bad", "status": 404}]
        report = self.offline(pages, {"home.html": "<h1>Студия</h1>"}, sitemap=xml)
        self.assertEqual(report["sitemap"]["unchecked"], [BASE + "later"])
        self.assertEqual(report["sitemap"]["duplicates"], [BASE + "later"])
        self.assertEqual(report["sitemap"]["outside_origin"], 1)
        self.assertEqual(report["sitemap"]["not_listed"], [BASE])
        self.assertIn("sitemap_noindex:googlebot", report["pages"][1]["flags"])
        self.assertIn("sitemap_http_error", report["pages"][2]["flags"])

    def test_sitemap_index_is_not_mistaken_for_a_list_of_pages(self):
        index = f"<sitemapindex><sitemap><loc>{BASE}first.xml</loc></sitemap></sitemapindex>"
        report = self.offline([self.home()], {"home.html": "OK"}, sitemap=index)
        self.assertEqual(report["sitemap"]["children"], [BASE + "first.xml"])
        self.assertNotIn("not_listed", report["sitemap"])
        for bad in ("<urlset>", "<html/>", "<!DOCTYPE urlset><urlset/>", "<urlset><url/></urlset>"):
            self.offline([self.home()], {"home.html": "OK"}, sitemap=bad, error=True)

    def test_robots_selects_specific_groups_keeps_allow_ties_and_matches_paths(self):
        robots = """User-agent: *
Disallow: /lessons/*
Allow: /lessons/open$
Disallow: /lessons/open$
Disallow: /глина
Disallow: /box?hidden
User-agent: Googlebot
Disallow: /private
User-agent: googlebot
User-agent: Yandex
Disallow: /other # note
User-agent: OAI-SearchBot
Disallow:
Sitemap: https://studio.example/map.xml"""
        pages = [self.home(url=BASE + path) for path in
                 ("", "lessons/open", "lessons/open/2", "private", "other",
                  "%D0%B3%D0%BB%D0%B8%D0%BD%D0%B0", "boxXhidden", "box?hidden")]
        report = self.offline(pages, {"home.html": "OK"}, robots=robots)
        self.assertEqual(report["robots"]["sitemaps"], [BASE + "map.xml"])
        self.assertEqual([p["blocked_for"] for p in report["pages"]], [
            [], [], ["GrowthKitBot"], ["Googlebot"], ["Googlebot", "Yandex"],
            ["GrowthKitBot"], [], ["GrowthKitBot"]])
        self.assertIsNone(self.offline(pages[:1], {"home.html": "OK"})["pages"][0]["blocked_for"])

    def test_performance_distinguishes_lab_tbt_from_real_visitor_inp(self):
        lab = {"finalUrl": BASE + "new", "requestedUrl": BASE, "configSettings": {"formFactor": "mobile"},
               "categories": {"performance": {"score": 0.83}}, "audits": {
                   "largest-contentful-paint": {"numericValue": 2510}, "total-blocking-time": {"numericValue": 43}}}
        field = {"record": {"key": {"origin": BASE.rstrip("/"), "formFactor": "PHONE"},
                           "metrics": {"largest_contentful_paint": {"percentiles": {"p75": 2500}},
                                       "interaction_to_next_paint": {"percentiles": {"p75": 200}},
                                       "cumulative_layout_shift": {"percentiles": {"p75": "0.10"}}}}}
        speed = [lab, {"lighthouseResult": lab, "loadingExperience": {"id": BASE}}, field]
        result = self.offline([self.home()], {"home.html": "OK"}, speed=speed)["speed"]
        self.assertEqual(result[0]["performance"], 83)
        self.assertEqual(result[0]["url"], BASE + "new")
        self.assertEqual(result[0]["tbt_ms"], 43)
        self.assertNotIn("inp_ms", result[0])
        self.assertEqual(result[1]["lcp_ms"], 2510)
        self.assertTrue(result[1]["psi_field_not_imported"])
        self.assertEqual(result[2]["scope"], "origin")
        self.assertEqual(result[2]["p75"]["inp_ms"], 200)
        self.assertEqual(result[2]["p75"]["cls"], 0.1)
        self.assertTrue(result[2]["all_good"])
        self.assertNotIn("url", result[2])

    def test_partial_or_mismatched_speed_data_never_certifies_page(self):
        record = {"key": {"url": BASE}, "metrics": {"largest_contentful_paint": {"percentiles": {"p75": 3100}}}}
        result = self.offline([self.home()], {"home.html": "OK"}, speed=[{"record": record}])["speed"][0]
        self.assertIsNone(result["all_good"])
        self.assertEqual(result["over_good_threshold"], ["lcp_ms"])
        for bad in ({"key": {"url": "https://other.example/"}, "metrics": {}},
                    {"key": {"origin": BASE + "should-be-url"}, "metrics": {}},
                    {"key": {"url": BASE}, "metrics": {"cumulative_layout_shift": {"percentiles": {"p75": "NaN"}}}}):
            self.offline([self.home()], {"home.html": "OK"}, speed=[{"record": bad}], error=True)

    def test_live_crawl_fetches_controls_first_pins_ip_and_stops_at_page_cap(self):
        html = ('<title>Дом</title><a href="/visit">Где мы</a><a href="/visit#map">Карта</a>'
                '<a href="/other">Фото</a><a href="/more">Другие</a>')
        report = self.network(["--live", BASE, "--max-pages", "2"], [
            (200, "text/plain", "User-agent: *\nCrawl-delay: 2\nSitemap: " + BASE + "map.xml"),
            (200, "application/xml", f"<urlset><url><loc>{BASE}other</loc></url></urlset>"),
            (200, "text/html", html), (200, "text/html", "<h1>Адрес</h1>", "X-Robots-Tag: googlebot: noindex")])
        self.assertEqual(self.paths, ["/robots.txt", "/map.xml", "/", "/visit"])
        self.assertTrue(all(call.args[0] == ("8.8.8.8", 443) for call in self.connect.call_args_list))
        self.resolver.assert_called_once()
        self.assertEqual(self.pause.call_count, 3)
        for request in self.requests:
            self.assertIn("GET /", request)
            self.assertIn("User-Agent: GrowthKitBot/", request)
            self.assertNotRegex(request.lower(), r"authorization:|cookie:")
        self.assertEqual(report["source"], "live")
        self.assertTrue(report["crawl"]["limit_reached"])
        self.assertEqual(report["crawl"]["requests"], 4)
        self.assertEqual(report["pages"][1]["html"]["h1"], ["Адрес"])
        self.assertIn("header_noindex:googlebot", report["pages"][1]["flags"])
        self.assertEqual(report["sitemap"]["unchecked"], [BASE + "other"])

    def test_sitemap_fallback_and_discovered_links_never_visit_the_same_page_twice(self):
        xml = f"<urlset><url><loc>{BASE}a</loc></url><url><loc>{BASE}b</loc></url></urlset>"
        report = self.network(["--live", BASE], [
            (404, "text/plain", ""), (200, "application/xml", xml),
            (200, "text/html", "<title>Дом</title>"),
            (200, "text/html", '<main><a href="/b">Вторая</a></main>'),
            (200, "text/html", '<main><a href="/a">Первая</a></main>')])
        self.assertEqual(self.paths, ["/robots.txt", "/sitemap.xml", "/", "/a", "/b"])
        self.assertFalse(report["crawl"]["limit_reached"])
        self.assertEqual(report["unreachable_in_sample"], [BASE + "a", BASE + "b"])

    def test_explicit_mode_only_and_invalid_scope_never_opens_a_connection(self):
        for args in ([], ["--live", BASE, "--input", "a"], ["--live", BASE, "--robots", "a"],
                     ["--input", "a", "--max-pages", "1"], ["--li", BASE],
                     ["--live", BASE, "--max-pages", "0"], ["--live", BASE, "--max-pages", "51"]):
            self.network(args, error=True)
            self.resolver.assert_not_called()
        for url in ("http://studio.example/", "https://studio.example:444/", "https://me:pw@studio.example/",
                    "https://localhost/", BASE + "?token=ignored", BASE + "%2f%2fother.example/x",
                    BASE + "%2e%2e/new", BASE + "logout", BASE + "api/users", BASE + "x\npath"):
            with self.subTest(target=url):
                self.network(["--live", url], error=True)
                self.resolver.assert_not_called()
        for ip in ("127.0.0.1", "10.0.0.1", "::1", "169.254.169.254", "224.1.1.1", "fc00::1"):
            self.network(["--live", BASE], addresses=("8.8.8.8", ip), error=True)
            self.connect.assert_not_called()

    def test_denied_unreadable_or_challenged_robots_never_continues_to_content(self):
        for status, body in ((403, "no"), (301, ""), (429, ""), (502, ""), (200, TimeoutError()),
                             (200, "User-agent: *\nDisallow: /"),
                             (200, "User-agent: *\nCrawl-delay: 15"),
                             (200, "<html>Check browser</html>"), (200, "Human verification required"),
                             (200, b"\xff"), (200, b"x" * 2097153)):
            with self.subTest(status=status, kind=type(body).__name__):
                self.network(["--live", BASE], [(status, "text/plain", body)], error=True)
                self.assertEqual(self.paths, ["/robots.txt"])

    def test_denials_cross_host_redirect_query_and_assets_do_not_extend_scope(self):
        robots = "User-agent: *\nDisallow: /hidden\nSitemap: https://other.example/map.xml\n"
        links = ["/hidden", "https://other.example/", "/path?checkout=true", "/%6cogout",
                 "/admin/", "/f.pdf", "/leave", "/move"]
        html = "<main>" + "".join(f'<a href="{url}">link</a>' for url in links) + "</main>"
        report = self.network(["--live", BASE], [
            (200, "text/plain", robots), (200, "text/html", html),
            (302, "text/plain", "", "Location: https://other.example/"),
            (301, "text/plain", "", "Location: /new"),
            (200, "text/html", "<title>Привет</title>")])
        self.assertEqual(self.paths, ["/robots.txt", "/", "/leave", "/move", "/new"])
        self.assertIn("redirect_unverified", report["pages"][1]["flags"])
        self.assertEqual(report["crawl"]["skipped"]["robots"], 1)
        self.assertEqual(report["pages"][-1]["depth"], 2)

    def test_partial_failures_keep_confirmed_http_and_stop_on_busy_status(self):
        for status in (429, 503):
            report = self.network(["--live", BASE], [
                (410, "text/plain", ""), (200, "text/html", "<h1>not a sitemap</h1>"),
                (200, "text/html", '<main><a href="/big">1</a><a href="/slow">2</a><a href="/busy">3</a>'
                                   '<a href="/never">4</a></main>'),
                (200, "text/html", b"x" * 2097153), (200, "text/html", TimeoutError()),
                (status, "text/html", "<title>Проверка</title>")])
            self.assertEqual(self.paths[-1], "/busy")
            self.assertEqual(report["crawl"]["warnings"], ["invalid_sitemap", "stopped_busy"])
            self.assertIn("body_too_large", report["pages"][1]["flags"])
            self.assertEqual(report["pages"][1]["status"], 200)
            self.assertIsNone(report["pages"][2]["status"])
            self.assertEqual(report["link_issues"][0]["kind"], "unverified")
            self.assertEqual(report["pages"][-1]["status"], status)

    def test_truncated_robots_does_not_grant_permission(self):
        for header in ("Content-Length: 100", "Transfer-Encoding: chunked"):
            response = (200, "text/plain", "User-agent: *\n", header)
            self.network(["--live", BASE], [response], error=True)
            self.assertEqual(self.paths, ["/robots.txt"])

    def test_portable_example_finds_disagreement_between_map_and_page(self):
        args = ["--input", str(DEMO / "site.json"), "--robots", str(DEMO / "site/robots.txt"),
                "--sitemap", str(DEMO / "site/sitemap.xml"), "--speed", str(DEMO / "site/lab.json"),
                "--speed", str(DEMO / "site/field.json")]
        report = self.network(args)
        self.resolver.assert_not_called()
        self.connect.assert_not_called()
        rows = {p["url"]: p for p in report["pages"]}
        course = rows[BASE + "workshops/wheel"]
        self.assertIn("sitemap_noindex:googlebot", course["flags"])
        self.assertEqual(course["blocked_for"], [])
        self.assertEqual(rows[BASE + "care"]["status"], 404)
        self.assertEqual(rows[BASE + "contacts"]["depth"], 3)
        self.assertEqual(report["sitemap"]["unchecked"], [BASE + "glazes"])
        self.assertEqual(report["speed"][1]["over_good_threshold"], ["inp_ms"])

    def test_not_modified_and_interim_responses_do_not_prove_a_broken_link(self):
        pages = [self.home(), {"url": BASE + "cache", "status": 304},
                 {"url": BASE + "early", "status": 103}]
        html = '<main><a href="/cache">Каталог</a><a href="/early">Идеи</a></main>'
        report = self.offline(pages, {"home.html": html})
        self.assertEqual([link["kind"] for link in report["link_issues"]], ["unverified", "unverified"])
        self.assertIn("unexpected_status", report["pages"][1]["flags"])


if __name__ == "__main__":
    unittest.main()
