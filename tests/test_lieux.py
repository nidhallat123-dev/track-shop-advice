"""Villes du monde : même noyau, lieux OSM fictifs, aucun réseau."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlparse

from tsa.chaines import ids_chaines
from tsa.cli import main
from tsa.db import connect, save_verification, upsert_commerce
from tsa.google import meilleur_match
from tsa.lieux import langue
from tsa.osm import _post
from tsa.texte import similarite

CONFIG = Path(__file__).resolve().parent.parent / "config" / "montreal.json"
LIEUX = {
    "Gràcia, Barcelone, Espagne": (3773080, "Gràcia", "Espagne", "es", "Bar Pepe", {}),
    "Shibuya, Tokyo, Japon": (1759477, "Arrondissement de Shibuya", "Japon", "jp",
                              "渋谷珈琲店", {"name:en": "Shibuya Coffee"}),
    "Bab El Oued, Alger, Algérie": (157185, "Bab El Oued", "Algérie", "dz",
                                    "مطعم النور", {"name:fr": "Restaurant Ennour"}),
    "Montréal, Canada": (1, "Montréal", "Canada", "ca", "X", {}),
}


class TestVilles(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Path(temp.name) / "tsa.sqlite"
        self.appels, self.google = [], []
        for item in (patch("tsa.google_cloud.DOSSIER", Path(temp.name) / "sans-acces"),
                     patch("tsa.lieux.time.sleep"), patch("tsa.osm.time.sleep"),
                     patch("tsa.cli.charger_cle", return_value="fictive"),
                     patch("tsa.notifier.subprocess.run"),
                     patch("urllib.request.urlopen", side_effect=AssertionError("réseau"))):
            item.start()
            self.addCleanup(item.stop)

    def http(self, url, data, headers):
        self.appels.append(url)
        if "nominatim" in url:
            q = parse_qs(urlparse(url).query)["q"][0]
            if q not in LIEUX:
                return b"[]"
            ident, nom, pays, code, _, _ = LIEUX[q]
            return json.dumps([
                {"osm_type": "node", "osm_id": 9, "category": "railway", "type": "station"},
                {"osm_type": "relation", "osm_id": ident, "category": "boundary",
                 "type": "administrative", "addresstype": "suburb", "name": nom,
                 "display_name": q, "address": {"country": pays, "country_code": code}},
            ]).encode()
        if "places.googleapis" in url:
            self.google.append(json.loads(data))
            return b"{}"
        self.assertIn("overpass", url)
        requete = parse_qs(data.decode())["data"][0]
        lieu = next(v for v in LIEUX.values() if f"rel({v[0]});" in requete)
        if "out geom" in requete:
            return json.dumps({"elements": [{"type": "relation", "members": [
                {"type": "way", "geometry": [{"lat": 0, "lon": 0}, {"lat": 1, "lon": 1}]}]}]}).encode()
        return json.dumps({"elements": [{"type": "node", "id": lieu[0], "lat": 1, "lon": 1,
            "tags": {"name": lieu[4], "amenity": "restaurant", **lieu[5]}}]}).encode()

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(list(args), http=self.http, db_path=self.db, config_path=CONFIG)
        return code, out.getvalue(), err.getvalue()

    def test_trois_villes_du_import_au_constat(self):
        attendus = (("Barcelone, Espagne", "Gràcia", "es"), ("Tokyo, Japon", "Shibuya", "ja"),
                    ("Alger, Algérie", "Bab El Oued", "fr"))
        for ville, quartier, code_langue in attendus:
            with self.subTest(ville=ville):
                lieu = ("--ville", ville, "--zone", quartier)
                code, out, err = self.run_cli("importer", *lieu)
                self.assertEqual((code, err), (0, ""))
                self.assertIn("OSM : 1 · Ville : 0", out)
                code, out, _ = self.run_cli("constat", *lieu, "--nombre", "1",
                                            "--appels-max", "1", "--json")
                resultat = json.loads(out)
                self.assertEqual((code, resultat["trouves"]), (0, 1))
                self.assertEqual(self.google[-1]["languageCode"], code_langue)
                self.assertTrue(self.google[-1]["textQuery"].endswith(ville))
                constat = resultat["constats"][0]
                self.assertTrue(constat["quartier"].endswith(ville))
                self.assertNotIn("Montr", json.dumps(resultat, ensure_ascii=False))
        # Aucune donnée de la Ville de Montréal demandée.
        self.assertFalse([u for u in self.appels if "donnees.montreal" in u])

    def test_lieu_garde_en_memoire(self):
        lieu = ("--ville", "Barcelone, Espagne", "--zone", "Gràcia")
        self.run_cli("importer", *lieu)
        self.run_cli("importer", *lieu)
        self.assertEqual(sum("nominatim" in u for u in self.appels), 1)
        self.appels.clear()
        self.assertEqual(self.run_cli("constat", *lieu)[0], 0)
        self.assertEqual(self.appels, [])

    def test_refus_clairs(self):
        for args, message in (
            (("importer", "--ville", "Barcelone"), "Préciser le pays"),
            (("importer", "--ville", "Nullepart, Espagne"), "Lieu introuvable"),
            (("importer", "--ville", "Montréal, Canada"), "sans --ville"),
            (("constat", "--ville", "Barcelone, Espagne"), "importer d'abord"),
        ):
            with self.subTest(args=args):
                code, _, err = self.run_cli(*args)
                self.assertEqual(code, 1)
                self.assertIn(message, err)
        self.assertEqual(self.run_cli("constat")[0], 2)

    def test_chaines_separees_par_pays(self):
        conn = connect(self.db)
        self.addCleanup(conn.close)
        with conn:
            conn.executemany("INSERT INTO lieux (relation, zone, code_pays) VALUES (?, ?, ?)",
                             [(1, "bcn", "es"), (2, "tyo", "jp")])
        def ajouter(nom, zone, lat):
            return upsert_commerce(conn, {
                "source": "osm", "source_id": f"node/{nom}{zone}{lat}", "nom": nom, "adresse": "",
                "type": "restaurant", "lat": lat, "lon": 1, "zone": zone, "a_web": 0, "web": ""})
        for zone, lat in (("bcn", 1), ("tyo", 2), ("Laval", 3)):
            ajouter("Casa Luna", zone, lat)
        provigo = ajouter("Provigo", "Laval", 4)
        ajouter("Provigo", "bcn", 5)
        for lat in (6, 7, 8):
            ajouter("Farmacia", "bcn", lat)
        repetes = {ajouter("Casa Sol", "bcn", lat) for lat in (9, 10, 11)}
        self.assertEqual(ids_chaines(conn), repetes | {provigo})

    def test_noms_non_latins(self):
        self.assertEqual(similarite("ＡＢＣ珈琲", "ABC珈琲"), 1.0)
        self.assertGreaterEqual(similarite("渋谷珈琲店", "珈琲店 渋谷"), 0.5)
        self.assertLess(similarite("渋谷珈琲店", "鈴木歯科"), 0.5)
        self.assertEqual(similarite("مطعم النور", "النور"), 1.0)
        cfg = {"distance_m": 75, "distance_large_m": 250, "sim_min": .5, "sim_forte": .8}
        place = {"displayName": {"text": "Shibuya Coffee"},
                 "location": {"latitude": 1, "longitude": 1}}
        commerce = {"nom": "渋谷珈琲店", "lat": 1, "lon": 1}
        self.assertIsNone(meilleur_match(commerce, [place], cfg))
        commerce["noms_alt"] = '["Shibuya Coffee"]'
        self.assertIs(meilleur_match(commerce, [place], cfg), place)

    def test_serveur_osm_de_secours_sans_attente(self):
        appels = []

        def http(url, data, headers):
            appels.append(url)
            if len(appels) == 1:
                raise HTTPError(url, 502, "occupé", None, None)
            return b"ok"

        with patch("tsa.osm.time.sleep") as attente:
            self.assertEqual(_post("q", {"overpass_url": "a", "overpass_secours": "b"}, http), b"ok")
        self.assertEqual(appels, ["a", "b"])
        attente.assert_not_called()

    def test_langues(self):
        self.assertEqual([langue(c) for c in ("es", "jp", "dz", "zz")], ["es", "ja", "fr", "en"])


if __name__ == "__main__":
    unittest.main()
