# owner: C | the page's name comes from data/project.yaml, and a different dataset renames it
import json
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

from askboard import project as project_label
from askboard import serve

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"


def project_file(directory: Path, text: str) -> Path:
    path = directory / "project.yaml"
    path.write_text(text, encoding="utf-8")
    return path


class ProjectLabelTests(unittest.TestCase):
    """`load_project` reads one file; everything it cannot read falls back."""

    def test_the_repository_file_names_the_dataset(self):
        label = project_label.load_project()
        self.assertEqual(label.slug, "egypt_houses")
        self.assertEqual(label.name, "Egypt Houses")
        self.assertEqual(label.title, "سوق العقارات في مصر")
        self.assertTrue(label.suggestions)
        self.assertIn("سعر المتر", label.suggestions[0])

    def test_another_file_names_another_dataset(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = project_file(Path(tmp), "slug: retail_sales\nname: Retail Sales\ntitle: مبيعات التجزئة\n")
            label = project_label.load_project(path)
        self.assertEqual((label.slug, label.name, label.title), ("retail_sales", "Retail Sales", "مبيعات التجزئة"))
        self.assertEqual(label.suggestions, ())

    def test_no_file_falls_back_to_the_card_slug(self):
        label = project_label.load_project(ROOT / "data" / "nope.yaml", fallback_slug="retail_sales")
        self.assertEqual((label.slug, label.name), ("retail_sales", "Retail Sales"))
        self.assertEqual(label.title, "Retail Sales")  # the landing line still reads as a sentence
        self.assertEqual(label.suggestions, ())

    def test_a_partial_file_keeps_what_it_has_and_fills_the_rest(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = project_file(Path(tmp), "slug: clinic_visits\nname: Clinic Visits\n")
            label = project_label.load_project(path, fallback_slug="egypt_houses")
        self.assertEqual((label.slug, label.name), ("clinic_visits", "Clinic Visits"))
        self.assertEqual(label.title, "Clinic Visits")

    def test_a_broken_file_labels_the_page_from_the_cards_instead_of_failing(self):
        for text in ("just a line with no key\n", "\tindented: with a tab\n", ""):
            with tempfile.TemporaryDirectory() as tmp:
                path = project_file(Path(tmp), text)
                label = project_label.load_project(path, fallback_slug="egypt_houses")
            self.assertEqual(label.name, "Egypt Houses", text)

    def test_blank_values_are_treated_as_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = project_file(Path(tmp), 'slug: ""\nname: "  "\ntitle: ""\n')
            label = project_label.load_project(path, fallback_slug="egypt_houses")
        self.assertEqual((label.slug, label.name), ("egypt_houses", "Egypt Houses"))

    def test_suggestions_drop_blank_lines_and_keep_their_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = project_file(Path(tmp), "suggestions:\n  - first?\n  - '  '\n  - ثاني؟\n")
            label = project_label.load_project(path)
        self.assertEqual(label.suggestions, ("first?", "ثاني؟"))

    def test_nothing_at_all_still_labels_the_page(self):
        label = project_label.load_project(ROOT / "data" / "nope.yaml")
        self.assertEqual((label.slug, label.name), ("askboard", "AskBoard"))


class InfoTests(unittest.TestCase):
    """`/api/info` carries the label, and the page has no dataset name of its own."""

    def test_info_carries_the_label_and_keeps_the_old_fields(self):
        with mock.patch.dict("os.environ", {"ASKBOARD_LLM": "mock"}):
            payload = serve.info()
        self.assertEqual(
            set(payload),
            {"project", "project_name", "project_title", "suggestions", "cards", "model"},
        )
        self.assertEqual(payload["project"], "egypt_houses")
        self.assertEqual(payload["project_name"], "Egypt Houses")
        self.assertEqual(payload["model"], "mock (offline)")

    def test_another_project_file_renames_the_whole_page(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = project_file(
                Path(tmp),
                "slug: retail_sales\nname: Retail Sales\ntitle: مبيعات التجزئة\nsuggestions:\n  - إيه أعلى فرع مبيعًا؟\n",
            )
            with mock.patch.object(project_label, "DEFAULT_PROJECT_FILE", path):
                payload = serve.info()
        self.assertEqual(payload["project_name"], "Retail Sales")
        self.assertEqual(payload["project_title"], "مبيعات التجزئة")
        self.assertEqual(payload["suggestions"], ["إيه أعلى فرع مبيعًا؟"])

    def test_a_missing_project_file_still_answers_with_the_card_slug(self):
        with mock.patch.object(project_label, "DEFAULT_PROJECT_FILE", ROOT / "data" / "nope.yaml"):
            payload = serve.info()
        self.assertEqual(payload["project_name"], "Egypt Houses")  # from the cards' `project:`
        self.assertEqual(payload["suggestions"], [])

    def test_http_info_serves_the_same_payload(self):
        server = serve.create_server("127.0.0.1", 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{server.server_address[1]}/api/info"
            with urllib.request.urlopen(url, timeout=10) as response:
                body = json.loads(response.read().decode("utf-8"))
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual(body["project_name"], "Egypt Houses")
        self.assertIn("project_title", body)
        self.assertIsInstance(body["suggestions"], list)


class PageTests(unittest.TestCase):
    """The hooks the page needs, and no second place that names the data."""

    def setUp(self):
        self.html = (WEB / "index.html").read_text(encoding="utf-8")
        self.js = (WEB / "app.js").read_text(encoding="utf-8")

    def test_the_header_has_a_dataset_label_that_the_script_fills(self):
        self.assertIn('id="project-name"', self.html)
        self.assertIn('getElementById("project-name")', self.js)
        self.assertIn("info.project_name", self.js)

    def test_the_landing_title_is_a_hook_not_a_fixed_sentence(self):
        self.assertIn('id="empty-title"', self.html)
        self.assertIn("info.project_title", self.js)

    def test_the_suggestions_come_from_the_project_when_it_names_any(self):
        self.assertIn("info.suggestions", self.js)
        self.assertIn('id="suggestions"', self.html)

    def test_the_question_box_example_follows_the_project(self):
        self.assertIn("LABELS.placeholder + info.suggestions[0]", self.js)

    def test_the_page_still_says_something_without_javascript(self):
        # the shipped words stay in the HTML as the fallback the API replaces
        self.assertIn("اسأل عن سوق العقارات في مصر", self.html)
        self.assertIn("Egypt Houses", self.html)


if __name__ == "__main__":
    unittest.main()
