import sqlite3
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from tsa.config import load_config
from tsa.db import connect, save_verification, upsert_commerce


class TestDb(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "nested" / "tsa.sqlite"
        self.conn = connect(str(self.path))
        self.addCleanup(self.conn.close)

    def test_schema_cree_tables(self):
        self.assertTrue(self.path.parent.is_dir())
        expected = {
            "commerces": [
                ("id", "INTEGER", 1), ("source", "TEXT", 0),
                ("source_id", "TEXT", 0), ("nom", "TEXT", 0),
                ("adresse", "TEXT", 0), ("type", "TEXT", 0),
                ("lat", "REAL", 0), ("lon", "REAL", 0),
                ("zone", "TEXT", 0), ("a_web", "INTEGER", 0),
                ("web", "TEXT", 0),
                ("marque", "TEXT", 0),
                ("telephone", "TEXT", 0), ("courriel", "TEXT", 0),
                ("liens", "TEXT", 0), ("noms_alt", "TEXT", 0), ("vu_le", "TEXT", 0),
            ],
            "verifications": [
                ("commerce_id", "INTEGER", 1), ("place_id", "TEXT", 0),
                ("couleur", "TEXT", 0), ("statut", "TEXT", 0),
                ("verifie_le", "TEXT", 0), ("site_verifie", "INTEGER", 0),
            ],
            "quota": [("sku", "TEXT", 1), ("jour", "TEXT", 2), ("n", "INTEGER", 0)],
            "constats": [("commerce_id", "INTEGER", 1), ("sorti_le", "TEXT", 0)],
            "metiers_vus": [("place_id", "TEXT", 1), ("sorti_le", "TEXT", 0)],
            "metiers_recherches": [("requete", "TEXT", 1), ("faite_le", "TEXT", 0)],
            "lieux": [("relation", "INTEGER", 1), ("zone", "TEXT", 0), ("nom", "TEXT", 0),
                      ("ville", "TEXT", 0), ("pays", "TEXT", 0), ("code_pays", "TEXT", 0)],
            "requetes_lieux": [("requete", "TEXT", 1), ("relation", "INTEGER", 0)],
            "sites": [("commerce_id", "INTEGER", 1), ("url", "TEXT", 0), ("analyse_le", "TEXT", 0),
                      ("statut", "TEXT", 0), ("score", "INTEGER", 0), ("signaux", "TEXT", 0),
                      ("codes", "TEXT", 0)],
        }
        self.assertEqual(
            {row[0] for row in self.conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )}, set(expected),
        )
        for table, columns in expected.items():
            with self.subTest(table=table):
                self.assertEqual(
                    [(r[1], r[2], r[5]) for r in self.conn.execute(
                        f"PRAGMA table_info({table})"
                    )], columns,
                )
        cfg = load_config()
        self.assertEqual(cfg["bbox"], [45.40, -73.98, 45.71, -73.47])
        self.assertEqual(cfg["quota"], {
            "text_pro": {"alerte_mois": 4000, "max_mois": 4990, "max_jour": 160},
            "text_enterprise": {"alerte_mois": 800, "max_mois": 990, "max_jour": 32},
        })
        self.assertEqual(cfg["match"], {
            "distance_m": 75, "distance_large_m": 250,
            "sim_min": 0.5, "sim_forte": 0.8,
        })
        self.assertEqual(cfg["overpass_url"], "https://overpass-api.de/api/interpreter")
        self.assertEqual(cfg["ville_csv_url"],
            "https://donnees.montreal.ca/dataset/c1d65779-d3cb-44e8-af0a-b9f2c5f7766d/"
            "resource/28a4957d-732e-48f9-8adb-0624867d9bb0/download/businesses.csv")
        self.assertEqual(cfg["ville_types"], [
            "Restaurant", "Épicerie avec préparation", "Épicerie",
            "Restaurant service rapide", "Bar salon, taverne", "Magasin à rayons",
            "Casse-croûte", "Pâtisserie/Boulangerie", "Restaurant mets pour emporter",
            "Boucherie-épicerie", "Supermarché", "Traiteur", "Boulangerie",
            "Charcuterie", "Bar laitier", "Bar laitier saisonnier", "Brasserie",
            "Aliments naturels", "Boucherie", "Confiserie/chocolaterie", "Poissonnerie",
            "Charcuterie/fromage", "Pâtisserie-dépôt", "Café, thé, infusion, tisane",
        ])
        custom = self.path.parent / "custom.json"
        custom.write_text('{"nom": "Épicerie"}', encoding="utf-8")
        self.assertEqual(load_config(str(custom)), {"nom": "Épicerie"})

    def test_upsert_idempotent(self):
        commerce = {
            "source": "osm", "source_id": "node/123", "nom": "Café fictif",
            "adresse": "123 Rue fictive", "type": "cafe", "lat": 45.52,
            "lon": -73.58, "zone": "Le Plateau-Mont-Royal", "a_web": 0, "web": "",
        }
        first_id = upsert_commerce(self.conn, commerce)
        before = datetime.now().astimezone()
        self.assertIsNone(save_verification(self.conn, first_id, "place-fictif", "fiche", "ok"))
        after = datetime.now().astimezone()
        updated = dict(commerce, nom="Nouveau nom", adresse="456 Rue fictive",
                       type="bakery", lat=45.53, lon=-73.59, zone="Ville-Marie",
                       a_web=1, web="https://example.invalid")
        self.assertEqual(upsert_commerce(self.conn, updated), first_id)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM commerces").fetchone()[0], 1)
        columns = list(updated)
        self.assertEqual(self.conn.execute(
            "SELECT " + ", ".join(columns) + " FROM commerces WHERE id = ?", (first_id,)
        ).fetchone(), tuple(updated.values()))
        other = sqlite3.connect(self.path)
        self.addCleanup(other.close)
        verification = other.execute("SELECT * FROM verifications").fetchone()
        self.assertEqual(verification[:4], (first_id, "place-fictif", "fiche", "ok"))
        timestamp = datetime.fromisoformat(verification[4])
        self.assertLessEqual(before, timestamp)
        self.assertLessEqual(timestamp, after)
        save_verification(self.conn, first_id, None, "rouge", "ok")
        self.assertEqual(other.execute(
            "SELECT commerce_id, place_id, couleur, statut FROM verifications"
        ).fetchall(), [(first_id, None, "rouge", "ok")])
        self.assertNotEqual(upsert_commerce(self.conn, dict(commerce, source="ville")), first_id)
        with self.assertRaises(sqlite3.IntegrityError):
            with self.conn:
                self.conn.execute(
                    "INSERT INTO commerces(source, source_id) VALUES ('osm', 'node/123')"
                )

    def test_migration_contacts_preserve_donnees_et_verifications(self):
        ancienne = self.path.parent / "ancienne.sqlite"
        with sqlite3.connect(ancienne) as conn:
            conn.execute("""CREATE TABLE commerces (id INTEGER PRIMARY KEY, source TEXT,
                source_id TEXT, nom TEXT, adresse TEXT, type TEXT, lat REAL, lon REAL,
                zone TEXT, a_web INTEGER, web TEXT, marque TEXT, UNIQUE(source, source_id))""")
            conn.execute("INSERT INTO commerces (id, nom, marque) VALUES (7, 'Nuages', '')")
            conn.execute("""CREATE TABLE verifications (commerce_id INTEGER PRIMARY KEY,
                place_id TEXT, couleur TEXT, statut TEXT, verifie_le TEXT)""")
            conn.execute("INSERT INTO verifications VALUES (7, NULL, 'rouge', 'ok', '2026-12-21')")
        conn.close()
        for _ in range(2):
            conn = connect(ancienne)
            try:
                self.assertEqual(conn.execute(
                    "SELECT id, nom, marque, telephone, courriel, liens FROM commerces"
                ).fetchall(), [(7, "Nuages", "", None, None, None)])
                self.assertEqual(conn.execute("SELECT * FROM verifications").fetchall(),
                                 [(7, None, "rouge", "ok", "2026-12-21", None)])
                self.assertEqual(conn.execute("SELECT * FROM constats").fetchall(), [])
            finally:
                conn.close()

    def test_upsert_contacts_et_valeurs_vides_ville(self):
        commerce = {"source": "osm", "source_id": "node/9", "nom": "Nuages",
                    "adresse": "9 Rue fictive", "type": "cafe", "lat": 45.5,
                    "lon": -73.5, "zone": "Laval", "a_web": 1, "web": "https://ex.invalid",
                    "telephone": "514-555-0100", "courriel": "info@ex.invalid",
                    "liens": '["https://ex.invalid"]'}
        ident = upsert_commerce(self.conn, commerce)
        for changements in ({}, {"telephone": "450-555-0100", "courriel": "", "liens": "[]"}):
            commerce.update(changements)
            self.assertEqual(upsert_commerce(self.conn, commerce), ident)
            self.assertEqual(self.conn.execute(
                "SELECT telephone, courriel, liens FROM commerces WHERE id = ?", (ident,)
            ).fetchone(), tuple(commerce[c] for c in ("telephone", "courriel", "liens")))
        ville = {k: v for k, v in commerce.items() if k not in ("telephone", "courriel", "liens")}
        ident = upsert_commerce(self.conn, dict(ville, source="ville", a_web=0, web=""))
        self.assertEqual(self.conn.execute(
            "SELECT telephone, courriel, liens FROM commerces WHERE id = ?", (ident,)
        ).fetchone(), ("", "", ""))
