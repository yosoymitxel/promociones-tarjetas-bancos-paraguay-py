import unittest
from datetime import date

from analysis import analyze_promo


class ValidityTests(unittest.TestCase):
    def test_sentence_fragment_is_not_a_validity(self):
        promo = analyze_promo({"title": "Cuotas", "desc": "", "validity": "Y actualizada para"})
        self.assertIsNone(promo["validity"])

    def test_short_date_with_year_apart_expires(self):
        promo = {"title": "Promo", "desc": "", "validity": "Todos los jueves hasta el 31/12 de 2026"}
        self.assertFalse(analyze_promo(dict(promo), date(2026, 12, 24))["expired"])
        self.assertTrue(analyze_promo(dict(promo), date(2027, 1, 2))["expired"])


if __name__ == "__main__":
    unittest.main()
