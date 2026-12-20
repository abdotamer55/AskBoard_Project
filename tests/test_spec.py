# owner: B | tests for askboard/spec.py (contract 9)
import unittest

from askboard.spec import extract, load_vocabulary


class SpecTests(unittest.TestCase):
    def test_per_sqm_with_city(self):
        spec = extract("متوسط سعر المتر في الساحل الشمالي كام؟")
        self.assertEqual(spec.metric, "median_price_per_sqm_egp")
        self.assertEqual(spec.agg, "median")
        self.assertEqual(spec.filters, {"City": "North Coast"})
        self.assertEqual((spec.language, spec.missing, spec.unsupported), ("ar", [], None))

    def test_english(self):
        spec = extract("What is the price of a 3-bedroom villa in Sheikh Zayed?")
        self.assertEqual(spec.metric, "median_price_egp")
        self.assertEqual(
            spec.filters,
            {"City": "Sheikh Zayed", "Type": "Stand Alone Villa", "Bedrooms": "3"},
        )
        self.assertEqual(spec.language, "en")

    def test_colloquial_and_prefixes(self):
        spec = extract("الشقة اللي اوضتين بالتقسيط في التجمع بكام")
        self.assertEqual(spec.metric, "median_price_egp")
        self.assertEqual(
            spec.filters,
            {"City": "New Cairo - El Tagamoa", "Type": "Apartment",
             "Payment_Option": "Installment", "Bedrooms": "2"},
        )

    def test_longest_value_wins(self):
        self.assertEqual(extract("سعر المتر في حدائق أكتوبر").filters,
                         {"City": "Hadayek 6th of October"})
        self.assertEqual(extract("price of unfurnished studio").filters,
                         {"Furnished": "No", "Type": "Studio"})

    def test_comparison_keeps_no_filter(self):
        spec = extract("الأسعار كاش ولا تقسيط")
        self.assertEqual(spec.metric, "median_price_egp")
        self.assertEqual(spec.filters, {})

    def test_share_and_count(self):
        self.assertEqual(extract("نسبة الشقق كام").metric, "unit_type_share_pct")
        self.assertEqual(extract("how many listings in Maadi").metric, "listing_count")

    def test_missing_metric(self):
        spec = extract("عايز شقة في المعادي")
        self.assertEqual(spec.missing, ["metric"])
        self.assertIsNone(spec.unsupported)

    def test_unmatched_city_adds_missing_city_without_silent_fallback(self):
        spec = extract("متوسط سعر المتر في المنصورة كام؟")
        self.assertEqual(spec.metric, "median_price_per_sqm_egp")
        self.assertEqual(spec.filters, {})
        self.assertIn("city", spec.missing)
        self.assertIsNone(spec.unsupported)

    def test_a_ranking_question_does_not_ask_for_a_city(self):
        # "which city" / "في أي مدينة" asks across cities: it is not a missing city slot.
        for question in ("Which city has the highest median price per m2?",
                         "إيه أعلى سعر للمتر في أي مدينة؟"):
            spec = extract(question)
            self.assertNotIn("city", spec.missing, question)
            self.assertEqual(spec.metric, "median_price_per_sqm_egp", question)

    def test_vocabulary_loads_expected_sections(self):
        vocab = load_vocabulary()
        self.assertIsInstance(vocab, dict)
        self.assertIn("metrics", vocab)
        self.assertIn("dimensions", vocab)

    def test_unsupported(self):
        self.assertIsNotNone(extract("سعر الإيجار في المعادي").unsupported)
        self.assertIsNone(extract("سعر الإيجار في المعادي").metric)
        self.assertEqual(extract("مين أحسن لاعب؟").unsupported, "unknown")
        self.assertEqual(extract("").unsupported, "unknown")


if __name__ == "__main__":
    unittest.main()
