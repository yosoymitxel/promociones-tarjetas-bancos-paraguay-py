import hashlib
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

from analysis import analyze_promo
from scraper_modules.basa_pdf import BASAPDFParser, PDFCache
from scraper_modules.explode import explode


SHOPPING_FEST_TEXT = """
PROMOCION- BASA SHOPPING FEST
Participan las tarjetas Mastercard Oro y Mastercard Black.
Vigencia: del 11 al 13 de diciembre del 2026.
Shoppings Adheridos:
• Shopping del sol
• Shopping mariano
• Shopping Mariscal lopez
• Shopping Multiplaza/ Multiplza
• Shopping Paseo la galeria
• Shopping pinedo
• Shopping San Lorenzo
• Fuente Shopping
• Shopping America
• Shopping Costanera
• Shopping Dubai
• Shopping Fuente
• Shopping la rural
• Shopping Lago
• Shopping Miller
• Shopping Paris
• Shopping Transchaco
• Shopping Villa Morra
• Villa Morra Shopping
• D Shopping
• Distrito Perseverancia
• Mall Excelsior
• Paseo 1811
• Century Plaza
• Paseo Via Allegra
• Paseo Alameda
• Plaza Madero
• Plaza Norte
• Estacion Los Jardines1- Beneficios tarjetas seleccionadas:
Tarjetas Adheridas: MasterCard Black, MasterCard Oro.
Tope de compra por mes de promoción:
MasterCard Black: GS 3.000.000.-
MasterCard Oro: GS 1.200.000.-
Condiciones:
- La transacción debe ser procesada exclusivamente por el POS de Infonet (Bancard).
- No acumulable con otras promociones.
- No aplica para compras por cupones, web/app de ningún comercio.
2- Para aplicar al reintegro el comercio debe estar ubicado dentro de algunos de los centros comerciales mencionados más arriba.
3- Cualquier situación no prevista en estas bases será resuelta por Banco Basa.
Los reintegros correspondientes a esta promoción serán acreditados en un plazo de 24 a 72
horas hábiles, contadas a partir de la fecha de la transacción.
Reintegro MasterCard
50%
"""


class BASAShoppingFestParserTests(unittest.TestCase):
    def setUp(self):
        self.parser = BASAPDFParser()
        self.parser._extract_text = lambda _pdf: SHOPPING_FEST_TEXT

    def test_extracts_complete_shopping_fest_details(self):
        parsed = self.parser.parse(b"%PDF-test", "BASA SHOPPING FEST")

        self.assertEqual(parsed["discount_percent"], 50)
        self.assertEqual(parsed["days"], ["Todos"])
        self.assertEqual(
            parsed["validity"],
            "Del 11 de diciembre de 2026 al 13 de diciembre de 2026",
        )
        self.assertEqual(len(parsed["affiliated_stores"]), 27)
        self.assertIn("Shopping del Sol", parsed["affiliated_stores"])
        self.assertIn("Shopping Multiplaza", parsed["affiliated_stores"])
        self.assertIn("Estación Los Jardines", parsed["affiliated_stores"])
        self.assertEqual(
            parsed["card_limits"],
            [
                {"card": "Mastercard Black", "limit": 3000000, "currency": "PYG"},
                {"card": "Mastercard Oro", "limit": 1200000, "currency": "PYG"},
            ],
        )
        self.assertTrue(any("POS de Infonet" in item for item in parsed["conditions"]))
        self.assertTrue(any("No acumulable" in item for item in parsed["conditions"]))
        self.assertEqual(parsed["reimbursement_time"], "24 a 72 horas hábiles")

    def test_validity_is_preserved_and_expiry_is_calculated(self):
        parsed = self.parser.parse(b"%PDF-test", "BASA SHOPPING FEST")
        promo = {
            "title": "BASA SHOPPING FEST",
            "desc": parsed["desc"],
            "validity": parsed["validity"],
            "discount_percent": parsed["discount_percent"],
            "days": parsed["days"],
            "installments": parsed["installments"],
            "category": None,
        }

        active = analyze_promo(dict(promo), today=date(2026, 12, 12))
        expired = analyze_promo(dict(promo), today=date(2026, 12, 14))
        self.assertEqual(active["validity"], parsed["validity"])
        self.assertFalse(active["expired"])
        self.assertTrue(expired["expired"])

    def test_parsed_shoppings_expand_to_searchable_promos(self):
        parsed = self.parser.parse(b"%PDF-test", "BASA SHOPPING FEST")
        parent = {
            "id": "basa-shopping-fest",
            "title": "BASA SHOPPING FEST",
            "desc": parsed["desc"],
            "href": "https://example.test/shopping-fest.pdf",
            "bankId": "basa",
            "affiliated_stores": parsed["affiliated_stores"],
            "card_limits": parsed["card_limits"],
            "conditions": parsed["conditions"],
        }
        expanded = explode([parent])
        self.assertEqual(len(expanded), 28)
        self.assertEqual(expanded[0]["title"], "BASA SHOPPING FEST")
        self.assertEqual(len(expanded[0]["affiliated_stores"]), 27)
        self.assertTrue(any(p["title"] == "Shopping del Sol" for p in expanded))
        self.assertTrue(all(p["bankId"] == "basa" for p in expanded))

    def test_cache_reparses_when_parser_schema_changes(self):
        url, pdf_bytes = "https://example.test/document.pdf", b"same-pdf"
        with tempfile.TemporaryDirectory() as directory:
            cache_path = Path(directory) / "pdf_cache.json"
            cache_path.write_text(
                json.dumps({
                    url: {
                        "hash": hashlib.md5(pdf_bytes).hexdigest(),
                        "parsed": {"desc": "old parser result"},
                    }
                }),
                encoding="utf-8",
            )
            refreshed = PDFCache(cache_path)
            self.assertTrue(refreshed.needs_parse(url, pdf_bytes))
            refreshed.store(url, pdf_bytes, {"desc": "new parser result"})
            refreshed.save()
            self.assertFalse(PDFCache(cache_path).needs_parse(url, pdf_bytes))


if __name__ == "__main__":
    unittest.main()
