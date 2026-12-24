"""Exclusion des chaînes et franchises : marque OSM, liste, noms répétés."""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from tsa.chaines import charger_liste, dans_liste, ids_chaines
from tsa.db import connect, upsert_commerce
from tsa.osm import parse_commerces


class TestListe(unittest.TestCase):
    def setUp(self):
        self.liste = charger_liste()

    def test_chaines_connues(self):
        for nom in ("Pharmacie Jean Coutu", "Tim Hortons", "McDonald’s", "PFK", "Metro",
                    "METRO PLUS", "Couche-Tard", "Allô! Mon Coco", "IGA Extra",
                    "Osmow's shawarma", "Frite Alors!", "Provigo Le Marché"):
            self.assertTrue(dans_liste(nom, self.liste), nom)

    def test_independants_conserves(self):
        for nom in ("Dépanneur Metro Mont-Royal", "Chez Maxi Coiffure", "Garage",
                    "La Source", "Debbie Coiffure", "Café Coraline", "Paperole", ""):
            self.assertFalse(dans_liste(nom, self.liste), nom)

    def test_commentaires_et_liste_modifiable(self):
        with tempfile.TemporaryDirectory() as dossier:
            chemin = Path(dossier) / "liste.txt"
            chemin.write_text("# note\n\nChez Test\n=Seul\n", encoding="utf-8")
            liste = charger_liste(chemin)
        self.assertTrue(dans_liste("Resto Chez Test Laval", liste))
        self.assertTrue(dans_liste("SEUL", liste))
        self.assertFalse(dans_liste("Seul au monde", liste))
        self.assertFalse(dans_liste("note", liste))


class TestMarqueOsm(unittest.TestCase):
    def marque(self, **tags):
        element = {"type": "node", "id": 1, "lat": 45.5, "lon": -73.5, "tags": tags}
        return parse_commerces(json.dumps({"elements": [element]}), "Laval")[0]["marque"]

    def test_marque(self):
        wiki = {"brand:wikidata": "Q1"}
        self.assertEqual(self.marque(name="Trek Montréal", shop="bicycle", brand="Trek", **wiki), "Trek")
        # Marque vendue par un salon indépendant : pas une enseigne.
        self.assertEqual(self.marque(name="Debbie Coiffure", shop="hairdresser", brand="Aveda", **wiki), "")
        # Un concessionnaire reste lié à sa marque, même sous un autre nom.
        self.assertEqual(self.marque(name="Coiteux", shop="car", brand="Hyundai", **wiki), "Hyundai")
        # Sans Wikidata, brand reprend souvent le nom d'un indépendant.
        self.assertEqual(self.marque(name="Vintage Parc", shop="clothes", brand="Vintage Parc"), "")
        self.assertEqual(self.marque(name="Indépendant", shop="clothes"), "")


class TestIds(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.chemin = Path(self.temp.name) / "tsa.sqlite"
        self.conn = connect(self.chemin)
        self.addCleanup(self.conn.close)
        self.n = 0

    def ajouter(self, nom, lat=45.5, **autres):
        self.n += 1
        return upsert_commerce(self.conn, {
            "source": "osm", "source_id": f"node/{self.n}", "nom": nom, "adresse": "",
            "type": "x", "lat": lat, "lon": -73.5, "zone": "Laval", "a_web": 0, "web": "", **autres})

    def test_trois_emplacements_distincts(self):
        ids = {self.ajouter(nom, 45.5 + i / 100, zone=zone) for i, (nom, zone) in enumerate(
            (("Zyx Sushi", "Laval"), ("ZYX SUSHI", "Laval"), ("Zyx sushi", "Verdun")))}
        for i in range(2):
            self.ajouter("Deux Succursales", 45.5 + i / 100)
        for i in range(4):
            self.ajouter("Même Adresse", 45.5 + i / 100000)
            self.ajouter("Dépanneur", 45.5 + i / 100)
        self.assertEqual(ids_chaines(self.conn), ids)

    def test_marque_et_liste(self):
        a = self.ajouter("Coiteux", marque="Hyundai")
        b = self.ajouter("Subway")
        self.ajouter("Indépendant")
        self.assertEqual(ids_chaines(self.conn), {a, b})

    def test_migration_ancienne_base(self):
        ancienne = Path(self.temp.name) / "ancienne.sqlite"
        with sqlite3.connect(ancienne) as conn:
            conn.execute("""CREATE TABLE commerces (id INTEGER PRIMARY KEY, source TEXT,
                source_id TEXT, nom TEXT, adresse TEXT, type TEXT, lat REAL, lon REAL,
                zone TEXT, a_web INTEGER, web TEXT, UNIQUE(source, source_id))""")
            conn.execute("INSERT INTO commerces (nom, lat, lon) VALUES ('Subway', 45.5, -73.5)")
        conn.close()
        for _ in range(2):
            conn = connect(ancienne)
            self.assertEqual(ids_chaines(conn), {1})
            conn.close()


if __name__ == "__main__":
    unittest.main()
