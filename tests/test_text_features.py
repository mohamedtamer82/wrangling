"""Tests for the text and pattern features.  Run:  python -m unittest discover -s tests -v"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from cleaning import similarity  # noqa: E402
from scrape_wikipedia import parse_grid  # noqa: E402
from text_features import (arabic_name, has_arabic, has_footnote, normalize_arabic,  # noqa: E402
                           normalize_team_name, parse_score, split_alternates, strip_footnotes)


class TestScores(unittest.TestCase):
    def test_en_dash(self):
        self.assertEqual(parse_score("2–1"), (2, 1))

    def test_hyphen_and_spaces(self):
        self.assertEqual(parse_score(" 3 - 0 "), (3, 0))

    def test_footnote_removed(self):
        self.assertEqual(parse_score("2–0[a]"), (2, 0))
        self.assertTrue(has_footnote("2–0[a]"))
        self.assertEqual(strip_footnotes("2–3[b]"), "2–3")

    def test_not_a_score(self):
        self.assertIsNone(parse_score(""))
        self.assertIsNone(parse_score("P–P"))
        self.assertIsNone(parse_score("—"))


class TestTeamNames(unittest.TestCase):
    def test_prefixes_and_suffixes(self):
        self.assertEqual(normalize_team_name("Al-Ahly SC"), "ahly")
        self.assertEqual(normalize_team_name("El Gouna FC"), "gouna")

    def test_abbreviations(self):
        self.assertEqual(normalize_team_name("Nott'm Forest"), "nottingham forest")
        self.assertEqual(normalize_team_name("Brighton & Hove Albion"), "brighton and hove albion")

    def test_similarity(self):
        self.assertEqual(similarity("Al Ahly", "Al-Ahly SC"), 1.0)
        self.assertGreater(similarity("Manchester Utd", "Manchester United"), 0.9)
        self.assertLess(similarity("Arsenal", "Chelsea"), 0.5)


class TestArabic(unittest.TestCase):
    def test_detect(self):
        self.assertTrue(has_arabic("النادي الأهلي"))
        self.assertFalse(has_arabic("Al Ahly"))

    def test_normalize(self):
        self.assertEqual(normalize_arabic("النَّادِي الأهلـــي"), "النادي الاهلي")
        self.assertEqual(normalize_arabic("إسماعيلية"), "اسماعيليه")
        self.assertEqual(normalize_arabic("مصرى"), "مصري")
        self.assertEqual(normalize_arabic("الأهلي\u200e"), "الاهلي")  # hidden direction mark removed

    def test_packed_cell(self):
        cell = "Abu Qir Fertilizers Sports Club, نادي أبو قير للأسمدة الرياضي, Abu Qir Semad"
        self.assertEqual(len(split_alternates(cell)), 3)
        self.assertEqual(arabic_name(cell), "نادي ابو قير للاسمده الرياضي")
        self.assertIsNone(arabic_name("Arsenal FC, AFC"))


class TestGrid(unittest.TestCase):
    HTML = """<table class="wikitable"><tr><th>Home \\ Away</th>
      <th><a href="/wiki/Al_Ahly_SC">AHL</a></th><th><a href="/wiki/Zamalek_SC">ZAM</a></th></tr>
      <tr><th><a href="/wiki/Al_Ahly_SC">Al Ahly</a></th><td></td><td>2–1</td></tr>
      <tr><th><a href="/wiki/Zamalek_SC">Zamalek</a></th><td>0–0[a]</td><td></td></tr></table>"""

    def test_grid_to_cells(self):
        cells, info = parse_grid(self.HTML, "Home \\ Away")
        self.assertEqual(len(cells), 4)
        self.assertEqual(int(cells["is_diagonal"].sum()), 2)
        match = cells[(cells["home_name_raw"] == "Al Ahly") & (cells["away_name_raw"] == "Zamalek")].iloc[0]
        self.assertEqual(parse_score(match["cell_text"]), (2, 1))
        self.assertEqual(info["abbreviations"], {"AHL": "Al Ahly", "ZAM": "Zamalek"})


if __name__ == "__main__":
    unittest.main()
