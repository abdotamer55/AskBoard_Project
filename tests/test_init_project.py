# owner: A | the one-shot namer: it writes what the model said, or nothing at all
"""Tests for tools/init_project.py.

The tool writes the file the page labels itself from, so what matters is that it
writes what it was given and nothing else: a reply that is not the four keys
writes no file, an existing file is not replaced without `--force`, a dry run
touches nothing, the offline mock is refused instead of guessing, and the slug in
the file is always the one the cards carry.

Every test runs offline with a fake model, against cards and a CSV written into a
temporary directory.
"""

from __future__ import annotations

import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from askboard.cards import parse_yaml  # noqa: E402
from askboard.llm import MockLLM  # noqa: E402
from tools import init_project as ip  # noqa: E402

CARD_TEMPLATE = """---
id: {id}
project: egypt_houses
page: Pricing
metric: {metric}
date_range: test snapshot
source: test fixture
dimensions: []
recipe:
  table: data/houses.csv
  agg: median
  value: Price
  filters: {{}}
  group_by: []
---

## Statement
{statement}

## Evidence
- Median asking price: 1,000 EGP

## Method
Median of Price over every row.

## So what
It exists so this tool has something to name.
"""

CARDS = {
    "HS-001.md": CARD_TEMPLATE.format(
        id="HS-001",
        metric="median_price_egp",
        statement="Across the 12 listings in the extract the median asking price is 1,000 EGP.",
    ),
    "HS-002.md": CARD_TEMPLATE.format(
        id="HS-002",
        metric="median_price_per_sqm_egp",
        statement="The median asking price per square metre is 5,000 EGP.",
    ),
}

CSV_TEXT = "Type,Price,City\nDuplex,4000000,Nasr City\nVilla,9000000,Sheikh Zayed\nApartment,2500000,Maadi\n"

REPLY = """slug: egypt_houses
name: Egypt Houses
title: سوق العقارات في مصر
suggestions:
  - إيه وسيط سعر المتر للشقق؟
  - إيه أعلى سعر للمتر في أي مدينة؟
  - إيه الإيجار في المعادي؟
"""


class FakeLLM:
    """A model that answers with the text it was given, and remembers the ask."""

    name = "gemini"

    def __init__(self, reply: str = REPLY) -> None:
        self.reply = reply
        self.calls: list[dict] = []

    def complete(self, system: str, user: str, max_tokens: int = 800) -> str:
        self.calls.append({"system": system, "user": user, "max_tokens": max_tokens})
        return self.reply


class SilentLLM(FakeLLM):
    """A model that must not be called at all."""

    def complete(self, system: str, user: str, max_tokens: int = 800) -> str:  # pragma: no cover
        raise AssertionError("this run should not have asked a model")


class TempProject:
    """Cards, a CSV and an output path in a temporary directory."""

    def __init__(self, cards: dict[str, str] | None = None, csv_text: str | None = CSV_TEXT) -> None:
        self._dir = tempfile.TemporaryDirectory()
        self.root = Path(self._dir.name)
        self.cards = self.root / "cards"
        self.cards.mkdir()
        self.data = self.root / "houses.csv"
        if csv_text is not None:
            self.data.write_text(csv_text, encoding="utf-8")
        for name, text in (cards if cards is not None else CARDS).items():
            (self.cards / name).write_text(text, encoding="utf-8")
        self.out = self.root / "project.yaml"

    def __enter__(self) -> "TempProject":
        return self

    def __exit__(self, *exc) -> None:
        self._dir.cleanup()

    def run(self, *argv: str, llm=None) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = ip.main(
                [
                    "--cards-dir", str(self.cards),
                    "--data", str(self.data),
                    "--out", str(self.out),
                    *argv,
                ],
                llm=llm,
            )
        return code, out.getvalue(), err.getvalue()

    def written(self) -> dict:
        values = parse_yaml(self.out.read_text(encoding="utf-8").splitlines(), "project.yaml")
        assert isinstance(values, dict)
        return values


class WritingTests(unittest.TestCase):
    def test_it_writes_the_four_keys_the_model_returned(self):
        with TempProject() as project:
            model = FakeLLM()
            code, out, err = project.run(llm=model)
            values = project.written()
        self.assertEqual(code, 0, err)
        self.assertIn("wrote", out)
        self.assertEqual(values["slug"], "egypt_houses")
        self.assertEqual(values["name"], "Egypt Houses")
        self.assertEqual(values["title"], "سوق العقارات في مصر")
        self.assertEqual(len(values["suggestions"]), 3)
        self.assertIn("سعر المتر", values["suggestions"][0])
        self.assertEqual(len(model.calls), 1)

    def test_the_file_reads_back_as_the_page_reads_it(self):
        from askboard.project import load_project

        with TempProject() as project:
            project.run(llm=FakeLLM())
            label = load_project(project.out)
        self.assertEqual((label.slug, label.name), ("egypt_houses", "Egypt Houses"))
        self.assertEqual(label.title, "سوق العقارات في مصر")
        self.assertEqual(len(label.suggestions), 3)

    def test_a_fenced_reply_with_a_sentence_around_it_is_read(self):
        reply = "Here you go:\n\n```yaml\n" + REPLY + "```\n\nHope this helps!"
        with TempProject() as project:
            code, _out, err = project.run(llm=FakeLLM(reply))
            values = project.written()
        self.assertEqual(code, 0, err)
        self.assertEqual(values["name"], "Egypt Houses")

    def test_a_bare_reply_with_a_trailing_sentence_is_read(self):
        reply = REPLY + "\nThat is my answer.\n"
        with TempProject() as project:
            code, _out, err = project.run(llm=FakeLLM(reply))
            values = project.written()
        self.assertEqual(code, 0, err)
        self.assertEqual(values["title"], "سوق العقارات في مصر")

    def test_the_slug_is_the_one_the_cards_carry(self):
        reply = REPLY.replace("slug: egypt_houses", "slug: housing_market")
        with TempProject() as project:
            code, _out, err = project.run(llm=FakeLLM(reply))
            values = project.written()
        self.assertEqual(code, 0, err)
        self.assertEqual(values["slug"], "egypt_houses")
        self.assertIn("the cards carry", err)

    def test_a_title_that_starts_with_ask_is_cut_down(self):
        reply = REPLY.replace("title: سوق العقارات في مصر", "title: اسأل عن سوق العقارات في مصر؟")
        with TempProject() as project:
            code, _out, err = project.run(llm=FakeLLM(reply))
            values = project.written()
        self.assertEqual(code, 0, err)
        self.assertEqual(values["title"], "سوق العقارات في مصر")
        self.assertIn("اسأل عن", err)

    def test_a_fifth_suggestion_is_dropped_with_a_note(self):
        reply = REPLY + "  - إيه أغلى مدينة؟\n  - إيه أرخص مدينة؟\n"
        with TempProject() as project:
            code, _out, err = project.run(llm=FakeLLM(reply))
            values = project.written()
        self.assertEqual(code, 0, err)
        self.assertEqual(len(values["suggestions"]), ip.MAX_SUGGESTIONS)
        self.assertIn("suggestions", err)


class RefusalTests(unittest.TestCase):
    def test_an_existing_file_is_not_replaced_without_force(self):
        with TempProject() as project:
            project.out.write_text("slug: kept\nname: Kept\ntitle: محفوظ\n", encoding="utf-8")
            model = FakeLLM()
            code, _out, err = project.run(llm=model)
            text = project.out.read_text(encoding="utf-8")
        self.assertEqual(code, 2)
        self.assertIn("--force", err)
        self.assertEqual(text, "slug: kept\nname: Kept\ntitle: محفوظ\n")
        self.assertEqual(model.calls, [], "the model is not asked for a file that cannot be written")

    def test_force_replaces_it(self):
        with TempProject() as project:
            project.out.write_text("slug: kept\nname: Kept\ntitle: محفوظ\n", encoding="utf-8")
            code, _out, err = project.run("--force", llm=FakeLLM())
            values = project.written()
        self.assertEqual(code, 0, err)
        self.assertEqual(values["name"], "Egypt Houses")

    def test_a_dry_run_prints_the_file_and_writes_nothing(self):
        with TempProject() as project:
            code, out, err = project.run("--dry-run", llm=FakeLLM())
            exists = project.out.exists()
        self.assertEqual(code, 0, err)
        self.assertFalse(exists)
        self.assertIn("slug: egypt_houses", out)
        self.assertIn("dry run", err)

    def test_a_dry_run_works_over_an_existing_file_without_force(self):
        with TempProject() as project:
            project.out.write_text("slug: kept\nname: Kept\ntitle: محفوظ\n", encoding="utf-8")
            code, out, _err = project.run("--dry-run", llm=FakeLLM())
            text = project.out.read_text(encoding="utf-8")
        self.assertEqual(code, 0)
        self.assertIn("Egypt Houses", out)
        self.assertIn("Kept", text)

    def test_a_broken_reply_writes_no_file(self):
        with TempProject() as project:
            code, _out, err = project.run(llm=FakeLLM("I could not do that."))
            exists = project.out.exists()
        self.assertEqual(code, 2)
        self.assertFalse(exists)
        self.assertIn("not the YAML", err)

    def test_yaml_that_is_missing_the_title_writes_no_file(self):
        reply = REPLY.replace("title: سوق العقارات في مصر\n", "")
        with TempProject() as project:
            code, _out, err = project.run(llm=FakeLLM(reply))
            exists = project.out.exists()
        self.assertEqual(code, 2)
        self.assertFalse(exists)
        self.assertIn("no title", err)

    def test_a_title_that_is_not_arabic_writes_no_file(self):
        reply = REPLY.replace("title: سوق العقارات في مصر", "title: Egypt real estate market")
        with TempProject() as project:
            code, _out, err = project.run(llm=FakeLLM(reply))
            exists = project.out.exists()
        self.assertEqual(code, 2)
        self.assertFalse(exists)
        self.assertIn("not Arabic", err)

    def test_two_suggestions_are_not_enough(self):
        reply = REPLY.replace("  - إيه الإيجار في المعادي؟\n", "")
        with TempProject() as project:
            code, _out, err = project.run(llm=FakeLLM(reply))
            exists = project.out.exists()
        self.assertEqual(code, 2)
        self.assertFalse(exists)
        self.assertIn("at least", err)

    def test_the_offline_mock_is_refused_instead_of_guessing(self):
        with TempProject() as project:
            model = MockLLM()
            code, _out, err = project.run(llm=model)
            exists = project.out.exists()
        self.assertEqual(code, 2)
        self.assertFalse(exists)
        self.assertIn("mock", err)
        self.assertIn("GEMINI_API_KEY", err)
        self.assertIn("--fallback", err)
        self.assertEqual(model.calls, [])

    def test_a_missing_key_is_explained(self):
        from askboard.llm import GeminiLLM

        with TempProject() as project:
            model = GeminiLLM(api_key="", model="gemini-test")
            code, _out, err = project.run(llm=model)
            exists = project.out.exists()
        self.assertEqual(code, 2)
        self.assertFalse(exists)
        self.assertIn("GEMINI_API_KEY", err)
        self.assertIn(".env", err)


class FallbackTests(unittest.TestCase):
    def test_fallback_names_the_data_without_asking_a_model(self):
        with TempProject() as project:
            code, _out, err = project.run("--fallback", llm=SilentLLM())
            values = project.written()
        self.assertEqual(code, 0, err)
        self.assertEqual(values["slug"], "egypt_houses")
        self.assertEqual(values["name"], "Egypt Houses")
        self.assertEqual(values["title"], "Egypt Houses")
        self.assertNotIn("suggestions", values)
        self.assertIn("no model was asked", err)

    def test_fallback_over_an_existing_file_still_needs_force(self):
        with TempProject() as project:
            project.out.write_text("slug: kept\nname: Kept\ntitle: محفوظ\n", encoding="utf-8")
            code, _out, err = project.run("--fallback", llm=SilentLLM())
        self.assertEqual(code, 2)
        self.assertIn("--force", err)


class PromptTests(unittest.TestCase):
    def test_the_prompt_carries_the_cards_and_the_data_but_not_the_whole_csv(self):
        big_csv = "Type,Price,City\n" + "".join(
            f"Apartment,{1000000 + index},City{index}\n" for index in range(500)
        )
        with TempProject(csv_text=big_csv) as project:
            model = FakeLLM()
            code, _out, err = project.run(llm=model)
        self.assertEqual(code, 0, err)
        user = model.calls[0]["user"]
        self.assertIn("HS-001", user)
        self.assertIn("median_price_per_sqm_egp", user)
        self.assertIn("median asking price is 1,000 EGP", user)
        self.assertIn("City", user)
        self.assertIn("500 rows", user)
        self.assertLess(len(user), 4000, "the whole CSV must not be in the prompt")
        self.assertEqual(model.calls[0]["max_tokens"], ip.MAX_TOKENS)

    def test_a_missing_csv_is_noted_and_the_cards_still_name_it(self):
        with TempProject(csv_text=None) as project:
            project.data.unlink(missing_ok=True)
            model = FakeLLM()
            code, _out, err = project.run(llm=model)
            values = project.written()
        self.assertEqual(code, 0, err)
        self.assertIn("no CSV", err)
        self.assertEqual(values["name"], "Egypt Houses")
        self.assertNotIn("columns:", model.calls[0]["user"])


class RepositoryFileTests(unittest.TestCase):
    def test_the_file_in_the_repository_is_one_this_tool_could_have_written(self):
        values = parse_yaml(
            (ROOT / "data" / "project.yaml").read_text(encoding="utf-8").splitlines(),
            "data/project.yaml",
        )
        draft = ip.validate(values, "egypt_houses")
        self.assertEqual(draft.slug, "egypt_houses")
        self.assertTrue(draft.name)
        self.assertGreaterEqual(len(draft.suggestions), ip.MIN_SUGGESTIONS)


if __name__ == "__main__":
    unittest.main()
