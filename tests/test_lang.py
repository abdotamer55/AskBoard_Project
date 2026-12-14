import unittest

from askboard.lang import detect_language, normalize


class NormalizeTests(unittest.TestCase):
    def test_letters_and_diacritics(self):
        self.assertEqual(normalize("أَسْعَارُ الشَّقّـة"), "اسعار الشقه")
        self.assertEqual(normalize("إلى مؤجر هادئ"), "الي موجر هادي")

    def test_digits_and_separators(self):
        self.assertEqual(normalize("٣ غرف بـ ١٬٥٠٠٬٠٠٠"), "3 غرف ب 1500000")
        self.assertEqual(normalize("٢٫٥ مليون."), "2.5 مليون")
        self.assertEqual(normalize("1,500,000"), "1500000")

    def test_punctuation_case_and_spaces(self):
        self.assertEqual(normalize("  Price per M²,  New Cairo? "), "price per m2 new cairo")
        self.assertEqual(normalize("القاهرة،الجيزة؟"), "القاهره الجيزه")

    def test_empty(self):
        self.assertEqual(normalize(""), "")

    def test_idempotent(self):
        once = normalize("متوسطُ سعرِ المترِ في التجمّع؟")
        self.assertEqual(normalize(once), once)


class DetectLanguageTests(unittest.TestCase):
    def test_arabic_english_mixed(self):
        self.assertEqual(detect_language("المتر بكام؟"), "ar")
        self.assertEqual(detect_language("How much is a villa?"), "en")
        self.assertEqual(detect_language("سعر apartment في Sheikh Zayed"), "ar")

    def test_no_letters_defaults_to_arabic(self):
        self.assertEqual(detect_language("123 ؟"), "ar")
        self.assertEqual(detect_language(""), "ar")


if __name__ == "__main__":
    unittest.main()