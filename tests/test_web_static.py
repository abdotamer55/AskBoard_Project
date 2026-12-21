# owner: C | the UI in web/ is served as plain files, offline, and the API beside it still answers
import json
import re
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from askboard import cards as card_store
from askboard import serve

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
FILES = ("index.html", "styles.css", "app.js")
FONTS = WEB / "assets" / "fonts"


class StaticUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = serve.create_server("127.0.0.1", 0)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def get(self, path):
        try:
            with urllib.request.urlopen(self.base + path, timeout=10) as resp:
                return resp.status, resp.headers.get("Content-Type", ""), resp.read().decode("utf-8")
        except urllib.error.HTTPError as err:
            return err.code, err.headers.get("Content-Type", ""), err.read().decode("utf-8")

    def get_bytes(self, path):
        try:
            with urllib.request.urlopen(self.base + path, timeout=10) as resp:
                return resp.status, resp.headers.get("Content-Type", ""), resp.read()
        except urllib.error.HTTPError as err:
            return err.code, err.headers.get("Content-Type", ""), err.read()

    # --- the page and its files -------------------------------------------

    def test_the_root_serves_the_html_page(self):
        status, ctype, body = self.get("/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", ctype)
        self.assertIn('<html lang="ar" dir="rtl">', body)
        self.assertIn('href="/styles.css"', body)
        self.assertIn('src="/app.js"', body)
        self.assertIn("AskBoard", body)

    def test_the_css_and_the_js_are_served_with_their_types(self):
        for path, ctype in (("/styles.css", "text/css"), ("/app.js", "javascript")):
            status, served, body = self.get(path)
            self.assertEqual(status, 200, path)
            self.assertIn(ctype, served, path)
            self.assertTrue(body.strip(), path)

    def test_the_logo_comes_from_assets(self):
        status, ctype, body = self.get("/assets/askboard-icon.svg")
        self.assertEqual(status, 200)
        self.assertIn("image/svg+xml", ctype)
        self.assertIn("<svg", body)

    # --- the typeface travels with the repository ---------------------------

    def test_the_cairo_files_are_served_from_the_repo(self):
        files = sorted((FONTS).glob("*.woff2"))
        self.assertGreaterEqual(len(files), 3, "arabic, latin and latin-ext")
        for font in files:
            status, ctype, body = self.get_bytes("/assets/fonts/" + font.name)
            self.assertEqual(status, 200, font.name)
            self.assertIn("font/woff2", ctype, font.name)
            self.assertEqual(body[:4], b"wOF2", font.name)

    def test_the_css_only_asks_for_files_that_are_in_the_repo(self):
        css = (WEB / "styles.css").read_text(encoding="utf-8")
        urls = re.findall(r'url\("([^"]+)"\)', css)
        self.assertTrue(urls, "the page loads its typeface from its own files")
        for url in urls:
            self.assertTrue(url.startswith("/assets/"), url)
            served = serve._static_file(url)
            self.assertIsNotNone(served, url)
            self.assertEqual(served.suffix, ".woff2", url)

    def test_cairo_is_the_first_face_and_covers_400_to_700(self):
        css = (WEB / "styles.css").read_text(encoding="utf-8")
        self.assertIn('--font: "Cairo"', css)
        self.assertIn('font-family: "Cairo"', css)
        self.assertIn("font-weight: 400 700", css)
        self.assertNotIn("letter-spacing: -", css, "negative tracking pulls Arabic letters together")

    def test_the_font_licence_ships_beside_the_files(self):
        licence = FONTS / "cairo-OFL.txt"
        self.assertTrue(licence.is_file())
        self.assertIn("SIL Open Font License", licence.read_text(encoding="utf-8"))

    # --- nothing loads from the network -----------------------------------

    def test_no_file_reaches_for_the_network(self):
        for name in FILES:
            text = (WEB / name).read_text(encoding="utf-8")
            self.assertNotIn("http://", text, name)
            self.assertNotIn("https://", text, name)
            self.assertNotIn("//cdn", text, name)
            self.assertNotIn("@import", text, name)

    # --- what the page asks the API ---------------------------------------

    def test_info_labels_the_page_from_the_data(self):
        with mock.patch.dict("os.environ", {"ASKBOARD_LLM": "mock"}):
            status, ctype, body = self.get("/api/info")
        self.assertEqual(status, 200)
        self.assertIn("application/json", ctype)
        payload = json.loads(body)
        self.assertEqual(
            set(payload),
            {"project", "project_name", "project_title", "suggestions", "cards", "model"},
        )
        self.assertEqual(payload["cards"], len(card_store.load_cards()))
        self.assertTrue(payload["project"])
        self.assertEqual(payload["model"], "mock (offline)")

    def test_info_names_the_model_the_environment_asks_for(self):
        with mock.patch.dict("os.environ", {"ASKBOARD_LLM": "gemini"}):
            self.assertEqual(serve.info()["model"], "gemini")
        with mock.patch.dict("os.environ", {"ASKBOARD_LLM": ""}):
            self.assertEqual(serve.info()["model"], "mock (offline)")

    def test_the_api_still_answers_beside_the_page(self):
        status, _, body = self.get("/api/health")
        self.assertEqual((status, json.loads(body)), (200, {"status": "ok"}))

    # --- the server serves the two folders and nothing else ---------------

    def test_unknown_paths_are_404_json(self):
        for path in ("/nope", "/nope.html", "/askboard/serve.py", "/assets/nope.svg", "/web/"):
            status, ctype, body = self.get(path)
            self.assertEqual(status, 404, path)
            self.assertEqual(json.loads(body), {"error": "not found"}, path)

    def test_a_path_cannot_walk_out_of_the_two_folders(self):
        for path in ("/../askboard/serve.py", "/%2e%2e/askboard/serve.py",
                     "/..%2faskboard%2fserve.py", "/assets/../askboard/serve.py",
                     "/assets/..%2f..%2f.git/config"):
            status, _, body = self.get(path)
            self.assertEqual(status, 404, path)
            self.assertNotIn("import", body, path)


class StaticLookupTests(unittest.TestCase):
    """The path mapping on its own, without a socket."""

    def test_index_and_the_two_roots(self):
        self.assertEqual(serve._static_file("/").name, "index.html")
        self.assertEqual(serve._static_file("/styles.css").parent.name, "web")
        self.assertEqual(serve._static_file("/assets/favicon.ico").parent.name, "assets")

    def test_the_fonts_come_from_web_assets_after_the_shared_assets(self):
        font = serve._static_file("/assets/fonts/cairo-arabic.woff2")
        self.assertEqual(font.parent.name, "fonts")
        self.assertEqual(font.parent.parent.name, "assets")
        self.assertEqual(font.parent.parent.parent.name, "web")
        self.assertIsNone(serve._static_file("/assets/fonts/nope.woff2"))

    def test_everything_else_is_none(self):
        for path in ("/web", "/assets/", "/data/egypt_houses.csv", "/askboard/serve.py",
                     "/tests/test_web_static.py", "/.git/config", "/assets/../web/index.html"):
            self.assertIsNone(serve._static_file(path), path)


if __name__ == "__main__":
    unittest.main()
