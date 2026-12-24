import unittest
from copy import deepcopy
from math import degrees

from tsa.classement import classer, site_propre
from tsa.config import load_config
from tsa.google import meilleur_match


class TestClassement(unittest.TestCase):
    def setUp(self):
        self.commerce = {"nom": "Alpha Bravo Charlie", "lat": 45.52, "lon": -73.58}
        self.cfg = load_config()["match"]

    def place(self, identifiant, nom, distance):
        return {
            "id": identifiant, "displayName": {"text": nom},
            "location": {"latitude": self.commerce["lat"] + degrees(distance / 6_371_000),
                         "longitude": self.commerce["lon"]},
        }

    def test_match_proche_similaire(self):
        # Jaccard = 2/4 = 0.5, dans la petite distance seulement.
        proche = self.place("proche", "Alpha Bravo Delta", 74)
        self.assertIs(meilleur_match(self.commerce, [proche], self.cfg), proche)
        self.assertIsNone(meilleur_match(
            self.commerce, [self.place("trop-loin", "Alpha Bravo Delta", 76)], self.cfg))
        faible = self.place("faible", "Alpha Delta Echo", 10)
        self.assertIsNone(meilleur_match(self.commerce, [faible], self.cfg))

        # Jaccard = 4/5 = 0.8 sans contenance, dans la grande distance.
        commerce = dict(self.commerce, nom="Alpha Bravo Charlie Delta")
        large = self.place("large", "Bravo Alpha Charlie Delta Echo", 249)
        self.assertIs(meilleur_match(commerce, [large], self.cfg), large)
        self.assertIsNone(meilleur_match(commerce, [
            self.place("pas-assez-similaire", "Alpha Bravo Delta Echo", 200),
        ], self.cfg))

        meilleur = self.place("meilleur", self.commerce["nom"], 200)
        egal_plus_loin = self.place("egal", self.commerce["nom"], 240)
        for places in ([proche, meilleur, egal_plus_loin], [egal_plus_loin, meilleur, proche]):
            before = deepcopy(places)
            self.assertIs(meilleur_match(self.commerce, places, self.cfg), meilleur)
            self.assertEqual(places, before)
        # Les seuils sont inclusifs : aux valeurs calculées exactes aussi.
        for distance, seuil, nom in ((0, "distance_m", "Alpha Bravo Delta"),
                                     (0, "distance_large_m", self.commerce["nom"])):
            cfg = dict(self.cfg, distance_m=0, distance_large_m=0)
            candidate = self.place("limite", nom, distance)
            self.assertIs(meilleur_match(self.commerce, [candidate], cfg), candidate)
        invalides = [
            {}, {"displayName": {"text": ""}, "location": meilleur["location"]},
            dict(meilleur, displayName=None), dict(meilleur, displayName={"text": 12}),
            dict(meilleur, location=None), dict(meilleur, location={"latitude": 45.52}),
            dict(meilleur, location={"latitude": "invalide", "longitude": -73.58}),
            dict(meilleur, location={"latitude": float("nan"), "longitude": -73.58}),
            dict(meilleur, location={"latitude": 91, "longitude": -73.58}),
        ]
        self.assertIsNone(meilleur_match(self.commerce, invalides, self.cfg))
        self.assertIs(meilleur_match(self.commerce, invalides + [meilleur], self.cfg), meilleur)

    def test_pas_match_loin(self):
        loin = self.place("loin", self.commerce["nom"], 251)
        self.assertIsNone(meilleur_match(self.commerce, [loin], self.cfg))
        self.assertIsNone(meilleur_match(self.commerce, [], self.cfg))

    def test_classer_quatre_cas(self):
        for status in ("CLOSED_PERMANENTLY", "OPERATIONAL", "CLOSED_TEMPORARILY", None):
            with self.subTest(status=status):
                place = {"id": "fiche-fictive", "businessStatus": status}
                expected = ("ferme", "exclu") if status == "CLOSED_PERMANENTLY" else ("fiche", "ok")
                for a_web in (0, 1):
                    self.assertEqual(classer({"a_web": a_web}, place), (*expected, "fiche-fictive"))
        self.assertEqual(classer({"a_web": 1}, None), ("orange", "ok", None))
        self.assertEqual(classer({"a_web": 0}, None), ("rouge", "ok", None))

    def test_site_a_soi_ou_simple_reseau(self):
        for url, attendu in (
            ("https://nuages.invalid/menu", True), ("nuages.invalid", True), ("http://x.nuages.invalid", True),
            ("https://notfacebook.com", True), ("https://fr-ca.facebook.com/nuages", False),
            ("https://www.instagram.com/nuages/", False), ("https://linktr.ee/nuages", False),
            ("", False), (None, False), ("http://[cassé", False),
        ):
            with self.subTest(url=url):
                self.assertIs(site_propre(url), attendu)
                place = {"id": "p", "websiteUri": url}
                self.assertEqual(classer({}, place, True), ("fiche" if attendu else "jaune", "ok", "p"))
                self.assertEqual(classer({}, place)[0], "fiche")
        self.assertEqual(classer({}, {"id": "p", "businessStatus": "CLOSED_PERMANENTLY"}, True)[0], "ferme")
