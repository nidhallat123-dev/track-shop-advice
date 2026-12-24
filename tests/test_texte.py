import unittest

from tsa.texte import normaliser, similarite


class TestTexte(unittest.TestCase):
    def test_normaliser_accents(self):
        for nom, expected in [
            ("Café L'Étoile Inc.", "cafe etoile"),
            ("  RESTAURANT\tLe CAFÉ—ÉTOILE,\nLtée.  ", "cafe etoile"),
            ("Cafe\u0301 L’Étoile", "cafe etoile"),
            ("Café_Bar/Étoile", "cafe bar etoile"),
            ("le la les l de du des d et the inc enr ltée restaurant resto", ""),
            ("Délice Boulangerie Restobar", "delice boulangerie restobar"),
            ("", ""),
            ("'...—!", ""),
        ]:
            with self.subTest(nom=nom):
                self.assertEqual(normaliser(nom), expected)

    def test_similarite_contenue(self):
        for a, b in [
            ("Boulangerie Guillaume", "Guillaume"),
            ("Café L'Étoile Inc.", "CAFE ETOILE"),
            ("Guillaume", "Guill"),  # Contenance de chaîne, même sans token entier.
        ]:
            with self.subTest(a=a, b=b):
                self.assertEqual(similarite(a, b), 1.0)
                self.assertEqual(similarite(b, a), 1.0)

    def test_similarite_differente(self):
        self.assertLess(similarite("Café Étoile", "Boucherie Soleil"), 0.5)
        self.assertAlmostEqual(
            similarite("Café Étoile Nord", "Café Étoile Sud"), 0.5
        )
        self.assertAlmostEqual(
            similarite("Café Café Nord", "Café Sud Sud"), 1.0 / 3.0
        )
        for a, b in [("", ""), ("Restaurant Inc.", "le resto"), ("", "Café")]:
            with self.subTest(a=a, b=b):
                self.assertEqual(similarite(a, b), 0.0)
                self.assertEqual(similarite(b, a), 0.0)
