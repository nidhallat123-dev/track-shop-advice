import csv
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from tsa.config import load_config
from tsa.ville import lire_ville, telecharger_ville


FIXTURE = Path(__file__).parent / "fixtures" / "ville_mini.csv"
ZONE = "Quartier fictif"
SEGMENTS = [
    ((45.50, -73.61), (45.50, -73.57)),
    ((45.50, -73.57), (45.56, -73.57)),
    ((45.56, -73.57), (45.56, -73.61)),
    ((45.56, -73.61), (45.50, -73.61)),
]
JOUR = 24 * 60 * 60


class TestVille(unittest.TestCase):
    def setUp(self):
        self.cfg = load_config()

    def test_garde_ouvert_whitelist_dans_zone(self):
        self.assertEqual(lire_ville(FIXTURE, self.cfg["ville_types"], SEGMENTS, ZONE), [
            {
                "source": "ville", "source_id": "v1",
                "nom": "Restaurant des Nuages",
                "adresse": "12 Rue imaginaire, local 2", "type": "Restaurant",
                "lat": 45.51, "lon": -73.59, "zone": ZONE,
                "a_web": 0, "web": "", "vu_le": "2026-12-01",
            },
            {
                "source": "ville", "source_id": "v6",
                "nom": "Boulangerie fictive", "adresse": "22 Rue imaginaire",
                "type": "Boulangerie", "lat": 45.515, "lon": -73.595,
                "zone": ZONE, "a_web": 0, "web": "", "vu_le": "2026-12-01",
            },
        ])
        self.assertEqual(lire_ville(FIXTURE, [], SEGMENTS, ZONE), [])
        self.assertEqual(lire_ville(FIXTURE, self.cfg["ville_types"], [], ZONE), [])

    def test_ignore_lat_vide(self):
        rows = lire_ville(FIXTURE, self.cfg["ville_types"], SEGMENTS, ZONE)
        self.assertNotIn("v5", [row["source_id"] for row in rows])
        self.assertTrue(all(isinstance(row["lat"], float) for row in rows))
        self.assertTrue(all(isinstance(row["lon"], float) for row in rows))

    def test_bom_et_espaces(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "ville.csv"
            # Le BOM ne doit pas altérer la clé business_id.
            path.write_text(FIXTURE.read_text(encoding="utf-8"), encoding="utf-8-sig")
            self.assertEqual(
                lire_ville(path, self.cfg["ville_types"], SEGMENTS, ZONE),
                lire_ville(FIXTURE, self.cfg["ville_types"], SEGMENTS, ZONE),
            )
            with FIXTURE.open(encoding="utf-8", newline="") as source:
                reader = csv.DictReader(source)
                row = next(reader)
                fields = reader.fieldnames
            row.update(business_id=" v1 ", type=" Restaurant ", statut=" Ouvert ")
            with path.open("w", encoding="utf-8-sig", newline="") as output:
                writer = csv.DictWriter(output, fieldnames=fields)
                writer.writeheader()
                writer.writerow(row)
            actual = lire_ville(path, self.cfg["ville_types"], SEGMENTS, ZONE)
            self.assertEqual(len(actual), 1)
            self.assertEqual(actual[0]["source_id"], "v1")
            self.assertEqual(actual[0]["type"], "Restaurant")

    def test_ignore_coordonnees_invalides(self):
        with FIXTURE.open(encoding="utf-8", newline="") as source:
            reader = csv.DictReader(source)
            row = next(reader)
            fields = reader.fieldnames
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "ville.csv"
            for lat, lon in [
                ("abc", "-73.59"), ("45.51", ""), ("45.51", "abc"),
                ("nan", "-73.59"), ("45.51", "nan"),
                ("inf", "-73.59"), ("45.51", "-inf"),
                ("91", "-73.59"), ("-91", "-73.59"),
                ("45.51", "181"), ("45.51", "-181"),
            ]:
                with self.subTest(lat=lat, lon=lon):
                    with path.open("w", encoding="utf-8", newline="") as output:
                        writer = csv.DictWriter(output, fieldnames=fields)
                        writer.writeheader()
                        writer.writerow(dict(row, latitude=lat, longitude=lon))
                    self.assertEqual(
                        lire_ville(path, self.cfg["ville_types"], SEGMENTS, ZONE), [],
                    )

    def test_cache_ville_30_jours(self):
        now = 1_800_000_000.0
        payload = FIXTURE.read_bytes()
        for age, expected_call in [(None, True), (31, True), (1, False), (30, False)]:
            with self.subTest(age=age), tempfile.TemporaryDirectory() as folder:
                dest = Path(folder) / "nested" / "ville.csv"
                if age is not None:
                    dest.parent.mkdir()
                    dest.write_bytes(b"cache existant")
                    os.utime(dest, (now - age * JOUR, now - age * JOUR))
                http = Mock(return_value=payload)
                with patch("tsa.ville.time.time", return_value=now):
                    result = telecharger_ville(self.cfg, str(dest), http=http)
                self.assertEqual(result, str(dest))
                if expected_call:
                    http.assert_called_once_with(
                        self.cfg["ville_csv_url"], None,
                        {"User-Agent": "track-shop-advice/0.1"},
                    )
                    self.assertEqual(dest.read_bytes(), payload)
                else:
                    http.assert_not_called()
                    self.assertEqual(dest.read_bytes(), b"cache existant")
                self.assertEqual(list(dest.parent.iterdir()), [dest])

    def test_cache_echec_http_conserve_ancien(self):
        with tempfile.TemporaryDirectory() as folder:
            dest = Path(folder) / "ville.csv"
            dest.write_bytes(b"ancien cache")
            os.utime(dest, (0, 0))
            http = Mock(side_effect=OSError("transport fictif indisponible"))
            with self.assertRaisesRegex(OSError, "transport fictif"):
                telecharger_ville(self.cfg, str(dest), http=http)
            self.assertEqual(dest.read_bytes(), b"ancien cache")
            self.assertEqual(list(dest.parent.iterdir()), [dest])

    def test_cache_remplacement_atomique(self):
        with tempfile.TemporaryDirectory() as folder:
            dest = Path(folder) / "ville.csv"
            dest.write_bytes(b"ancien cache")
            os.utime(dest, (0, 0))
            payload = FIXTURE.read_bytes()

            def echec_remplacement(source, target):
                self.assertEqual(Path(target), dest)
                self.assertEqual(Path(source).parent, dest.parent)
                self.assertNotEqual(Path(source), dest)
                self.assertEqual(Path(source).read_bytes(), payload)
                self.assertEqual(dest.read_bytes(), b"ancien cache")
                raise OSError("remplacement fictif impossible")

            with patch("tsa.ville.os.replace", side_effect=echec_remplacement) as replace:
                with self.assertRaisesRegex(OSError, "remplacement fictif"):
                    telecharger_ville(self.cfg, str(dest), http=Mock(return_value=payload))
            replace.assert_called_once()
            self.assertEqual(dest.read_bytes(), b"ancien cache")
            self.assertEqual(list(dest.parent.iterdir()), [dest])
