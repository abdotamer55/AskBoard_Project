import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from askboard.env import DEFAULT_PATH, load_env_file, parse_env


class ParseEnvTests(unittest.TestCase):
    def test_plain_lines(self):
        text = "ASKBOARD_LLM=gemini\nGEMINI_MODEL=gemini-3.8-flash\n"
        self.assertEqual(
            parse_env(text),
            {"ASKBOARD_LLM": "gemini", "GEMINI_MODEL": "gemini-3.8-flash"},
        )

    def test_comments_and_blank_lines(self):
        text = "# a comment\n\n   \n   # ASKBOARD_LLM=openai\nGEMINI_API_KEY=abc\n"
        self.assertEqual(parse_env(text), {"GEMINI_API_KEY": "abc"})

    def test_export_prefix_is_allowed(self):
        self.assertEqual(parse_env("export ASKBOARD_PORT=8080\n"), {"ASKBOARD_PORT": "8080"})
        self.assertEqual(parse_env("exported=1\n"), {"exported": "1"})

    def test_quotes_are_stripped(self):
        text = "A=\"double\"\nB='single'\nC=\"with \\\"quote\\\"\"\n"
        self.assertEqual(parse_env(text), {"A": "double", "B": "single", "C": 'with "quote"'})

    def test_single_quotes_are_literal(self):
        self.assertEqual(parse_env("A='keep \\n as is'\n"), {"A": "keep \\n as is"})

    def test_a_hash_inside_quotes_is_kept(self):
        self.assertEqual(parse_env('A="key # not a comment"\n'), {"A": "key # not a comment"})

    def test_trailing_comment_on_an_unquoted_value(self):
        self.assertEqual(parse_env("A=value  # note\n"), {"A": "value"})

    def test_an_equals_inside_the_value(self):
        self.assertEqual(parse_env("A=a=b\n"), {"A": "a=b"})

    def test_lines_that_are_not_variables_are_skipped(self):
        text = "no equals here\n=novalue\n9BAD=x\nBAD-KEY=x\nGOOD=1\n"
        self.assertEqual(parse_env(text), {"GOOD": "1"})

    def test_an_empty_value_leaves_the_variable_unset(self):
        self.assertEqual(parse_env("GEMINI_API_KEY=\nA=1\n"), {"A": "1"})

    def test_the_last_duplicate_wins(self):
        self.assertEqual(parse_env("A=1\nA=2\n"), {"A": "2"})


class LoadEnvFileTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.path = self.directory / ".env"

    def write(self, text):
        self.path.write_text(text, encoding="utf-8")

    def test_sets_the_variables_in_the_environment(self):
        self.write("ASKBOARD_TEST_ONE=1\nASKBOARD_TEST_TWO=two\n")
        with mock.patch.dict(os.environ, {}, clear=True):
            loaded = load_env_file(self.path)
            self.assertEqual(loaded, {"ASKBOARD_TEST_ONE": "1", "ASKBOARD_TEST_TWO": "two"})
            self.assertEqual(os.environ["ASKBOARD_TEST_ONE"], "1")
            self.assertEqual(os.environ["ASKBOARD_TEST_TWO"], "two")

    def test_a_real_environment_variable_wins(self):
        self.write("ASKBOARD_TEST_ONE=from-file\n")
        with mock.patch.dict(os.environ, {"ASKBOARD_TEST_ONE": "from-shell"}, clear=True):
            loaded = load_env_file(self.path)
            self.assertEqual(loaded, {})
            self.assertEqual(os.environ["ASKBOARD_TEST_ONE"], "from-shell")

    def test_override_is_opt_in(self):
        self.write("ASKBOARD_TEST_ONE=from-file\n")
        with mock.patch.dict(os.environ, {"ASKBOARD_TEST_ONE": "from-shell"}, clear=True):
            loaded = load_env_file(self.path, override=True)
            self.assertEqual(loaded, {"ASKBOARD_TEST_ONE": "from-file"})
            self.assertEqual(os.environ["ASKBOARD_TEST_ONE"], "from-file")

    def test_a_missing_file_changes_nothing(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(load_env_file(self.directory / "absent"), {})
            self.assertEqual(dict(os.environ), {})

    def test_a_directory_is_not_an_error(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(load_env_file(self.directory), {})

    def test_an_empty_file_changes_nothing(self):
        self.write("\n# only a comment\n")
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(load_env_file(self.path), {})
            self.assertEqual(dict(os.environ), {})

    def test_the_default_path_is_the_repository_root(self):
        self.assertEqual(DEFAULT_PATH.name, ".env")
        self.assertEqual(DEFAULT_PATH.parent, Path(__file__).resolve().parents[1])


if __name__ == "__main__":
    unittest.main()
