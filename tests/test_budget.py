# owner: C | the cap raises and is never swallowed (contract 8)
import unittest

from askboard.guardrails.budget import Budget, BudgetExceeded


class BudgetTests(unittest.TestCase):
    def test_defaults_come_from_config(self):
        from askboard import config
        b = Budget()
        self.assertEqual((b.max_rounds, b.max_tokens), (config.MAX_ROUNDS, config.MAX_TOKENS))
        self.assertEqual((b.max_rounds, b.max_tokens), (3, 6000))

    def test_three_rounds_allowed_fourth_raises(self):
        b = Budget()
        for _ in range(3):
            b.start_round()
        with self.assertRaises(BudgetExceeded):
            b.start_round()

    def test_tokens_at_the_cap_are_fine_past_it_raises(self):
        b = Budget(max_tokens=100)
        b.charge(100)
        with self.assertRaises(BudgetExceeded) as ctx:
            b.charge(1)
        self.assertEqual(ctx.exception.tokens, 101)

    def test_negative_charge_cannot_refund(self):
        b = Budget(max_tokens=10)
        b.charge(-50)
        self.assertEqual(b.tokens, 0)


if __name__ == "__main__":
    unittest.main()
