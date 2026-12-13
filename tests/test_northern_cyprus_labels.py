"""Display rename must retain old country contracts, URLs and real prices."""
from copy import deepcopy
import json
import unittest
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

from test_international_release import Document, built, page_text, paths_for, record
import build
import config as C
import templates
from listing_contract import COUNTRY_CODES, country_for, country_label, currency_for


class NorthernCyprusLabels(unittest.TestCase):
    def test_display_aliases_keep_canonical_country_and_currency(self):
        aliases = ("Кипр", "CY", "Cyprus", "Северный Кипр", "Northern Cyprus",
                   "North Cyprus", "Kuzey Kıbrıs", "Βόρεια Κύπρος", "شمال قبرص", "Chipre del Norte")
        for alias in aliases:
            with self.subTest(alias=alias):
                row = record("north", country=alias, region="", currency="EUR", price=285000.75)
                original = deepcopy(row)
                result = build.normalize(row)
                self.assertEqual(country_for(row), "Кипр")
                self.assertEqual(country_label(alias), "Северный Кипр")
                self.assertEqual((result["country"], result["currency"], result["price"]),
                                 ("Кипр", "EUR", 285000.75))
                self.assertEqual(row, original)
                self.assertIsNone(currency_for(dict(row, currency="")))
        self.assertEqual(COUNTRY_CODES["Кипр"], "CY")
        self.assertEqual(country_label("Кипрское шоссе"), "Кипрское шоссе")
        self.assertEqual(country_label("Ставропольский край"), "Ставропольский край")

    def test_exact_pounds_and_unknown_currency_are_separate(self):
        same_place = {"country": "Кипр", "region": "Северный Кипр", "city": "Эсентепе"}
        rows = [record("gbp201", **same_place, currency="gbp", price=94950.25),
                record("eur202", **same_place, currency="EUR", price=250000.50),
                record("unk203", **same_place, currency="", price=95000)]
        with built(rows) as (root, _):
            history = paths_for(root)
            html = page_text(root, history[rows[0]["id"]])
            doc = Document(html)
            offer = doc.structured[0]["offers"]
            self.assertEqual((offer["price"], offer["priceCurrency"]), (94950.25, "GBP"))
            self.assertIn("94 950,25 £", html)
            self.assertEqual(doc.tags("meta", property="og:title")[0]["content"].count("Северный Кипр"), 1)
            self.assertEqual(doc.tags("meta", name="description")[0]["content"].count("Северный Кипр"), 1)
            self.assertEqual(html.count('<div class="pval">Северный Кипр</div>'), 1)
            unknown = page_text(root, history[rows[2]["id"]])
            self.assertNotIn("offers", Document(unknown).structured[0])
            self.assertIn("95 000 · валюта уточняется", unknown)
            entry = json.loads((root / "dist/geografiya/cities.json").read_text())["kvartiry"][0]
            landing = page_text(root, entry["path"])
            self.assertIn('data-currency="GBP"', landing)
            self.assertIn('data-currency="EUR"', landing)
            self.assertIn("94 950,25 £", landing)
            self.assertIn("250 000,5 €", landing)

    def test_navigation_shows_new_name_with_old_destination(self):
        html = templates.country_links()
        self.assertIn('>Северный Кипр</a>', html)
        self.assertIn(C.MAIN_SITE + "/cyprus", html)
        with patch.object(C, "PUBLISHED_COUNTRY_PAGES", frozenset()):
            doc = Document(templates.country_links())
            cyprus_link = doc.tags("a")[1]["href"]
            query = parse_qs(urlsplit(cyprus_link).fragment.split("?", 1)[1])
            self.assertEqual(query, {"geo_country": ["Кипр"]})

    def test_build_keeps_paths_iso_and_prices_while_renaming_display(self):
        snapshots = []
        for country in ("Кипр", "Северный Кипр"):
            row = record("north", country=country, region="Кипр", city="Гирне", currency="EUR", price=285000.75)
            with built([row]) as (root, _):
                history = paths_for(root)
                object_html = page_text(root, history[row["id"]])
                obj_doc = Document(object_html)
                listing = obj_doc.structured[0]
                self.assertEqual(listing["address"]["addressCountry"], "CY")
                self.assertEqual(listing["address"]["addressRegion"], "Северный Кипр")
                self.assertEqual(listing["offers"]["price"], 285000.75)
                self.assertEqual(listing["offers"]["priceCurrency"], "EUR")
                self.assertIn('Северный Кипр', obj_doc.tags("meta", property="og:title")[0]["content"])
                self.assertIn('Северный Кипр', obj_doc.tags("meta", name="description")[0]["content"])
                self.assertIn('<div class="pval">Северный Кипр</div>', object_html)
                self.assertNotIn('<div class="pval">Кипр</div>', object_html)
                hub = page_text(root, "/")
                self.assertIn('на Северном Кипре', hub)
                agent = Document(hub).structured[1]
                self.assertIn({"@type": "Place", "name": "Северный Кипр"}, agent["areaServed"])
                self.assertNotIn({"@type": "Country", "name": "Северный Кипр"}, agent["areaServed"])
                feed = json.loads((root / "dist/geografiya/cities.json").read_text())
                entry = feed["kvartiry"][0]
                self.assertEqual(entry["area"], "Северный Кипр")
                geo_html = page_text(root, entry["path"])
                self.assertIn('Северный Кипр', geo_html)
                self.assertIn('geo_country=%D0%9A%D0%B8%D0%BF%D1%80', geo_html)
                snapshots.append((history, entry["path"], obj_doc.tags("link", rel="canonical")))
        self.assertEqual(snapshots[0], snapshots[1])


if __name__ == "__main__":
    unittest.main(verbosity=2)
