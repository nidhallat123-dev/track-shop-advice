import io
import json
import os
import tempfile
import traceback
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError

from tsa.db import connect
from tsa.google import ErreurGoogle, charger_cle, chercher
from tsa.quota import QuotaEpuise, QuotaGuard


class TestGoogle(unittest.TestCase):
    def setUp(self):
        self.commerce = {
            "nom": "Café fictif", "adresse": "123 Rue fictive",
            "lat": 45.52, "lon": -73.58, "zone": "Ville-Marie",
        }
        self.cle = "cle-factice-test-google"

    def test_fieldmask_exact(self):
        events = []
        guard = Mock(sku="text_pro")
        guard.reserver.side_effect = lambda: events.append("reservation")
        places = [{"id": "fiche-fictive", "displayName": {"text": "Café fictif"}}]

        def http(url, data, headers):
            events.append("http")
            self.assertEqual(events, ["reservation", "http"])
            self.assertEqual(url, "https://places.googleapis.com/v1/places:searchText")
            # Des données non nulles désignent le POST du contrat HTTP injecté.
            self.assertIsInstance(data, bytes)
            self.assertEqual(headers, {
                "X-Goog-Api-Key": self.cle,
                "X-Goog-FieldMask": (
                    "places.id,places.displayName,places.formattedAddress,"
                    "places.location,places.businessStatus"
                ),
                "User-Agent": "track-shop-advice/0.1",
                "Content-Type": "application/json",
            })
            self.assertEqual(json.loads(data), {
                "textQuery": "Café fictif 123 Rue fictive",
                "locationBias": {"circle": {
                    "center": {"latitude": 45.52, "longitude": -73.58},
                    "radius": 300.0,
                }},
                "pageSize": 5, "languageCode": "fr",
            })
            return json.dumps({"places": places}).encode()

        original = dict(self.commerce)
        self.assertEqual(chercher(self.commerce, self.cle, guard, http), places)
        self.assertEqual(self.commerce, original)
        guard.reserver.assert_called_once_with()
        for response in ({}, {"places": []}):
            with self.subTest(response=response):
                fake = Mock(return_value=json.dumps(response).encode())
                self.assertEqual(chercher(self.commerce, self.cle, Mock(sku="text_pro"), fake), [])
                fake.assert_called_once()

    def test_quota_avant_requete(self):
        with tempfile.TemporaryDirectory() as directory:
            conn = connect(str(Path(directory) / "quota.sqlite"))
            self.addCleanup(conn.close)
            guard = QuotaGuard(
                conn, "text_pro", 4000, 4990, 100,
                now=lambda: datetime(2026, 12, 21, 20, tzinfo=timezone.utc),
            )
            with conn:
                conn.execute("INSERT INTO quota VALUES (?, ?, ?)",
                             ("text_pro", "2026-12-21", 100))
            http = Mock()
            with redirect_stdout(io.StringIO()), self.assertRaises(QuotaEpuise):
                chercher(self.commerce, self.cle, guard, http)
            http.assert_not_called()
            self.assertEqual(guard.etat()["jour"], 100)

    def test_cle_jamais_dans_erreur(self):
        errors = [
            HTTPError("https://example.invalid/" + self.cle, 403,
                      "API désactivée " + self.cle,
                      {"X-Goog-Api-Key": self.cle},
                      io.BytesIO(self.cle.encode())),
            URLError("clé invalide " + self.cle),
            HTTPError("https://example.invalid", 500, self.cle, {},
                      io.BytesIO(self.cle.encode())),
        ]
        for error in errors:
            with self.subTest(error=type(error).__name__, code=getattr(error, "code", None)):
                http = Mock(side_effect=error)
                guard = Mock(sku="text_pro")
                output = io.StringIO()
                with redirect_stdout(output), redirect_stderr(output):
                    with self.assertRaises(ErreurGoogle) as caught:
                        chercher(self.commerce, self.cle, guard, http)
                exception = caught.exception
                rendered = "".join(traceback.format_exception(exception))
                self.assertIn("Google", str(exception))
                self.assertIn("impossible", str(exception))
                self.assertNotIn(self.cle, rendered + output.getvalue())
                self.assertIsNone(exception.__cause__)
                self.assertIsNone(exception.__context__)
                if isinstance(error, HTTPError):
                    self.assertIn(str(error.code), str(exception))
                    error.close()
                guard.reserver.assert_called_once_with()
                http.assert_called_once()
        # Un objet d'erreur Google ne peut pas devenir une liste vide non plus.
        for status in ("PERMISSION_DENIED", "INVALID_ARGUMENT"):
            with self.subTest(status=status):
                http = Mock(return_value=json.dumps({"error": {
                    "code": 403, "status": status, "message": self.cle,
                }}).encode())
                with self.assertRaises(ErreurGoogle) as caught:
                    chercher(self.commerce, self.cle, Mock(sku="text_pro"), http)
                self.assertIn("403", str(caught.exception))
                self.assertNotIn(self.cle, str(caught.exception))

    def test_charger_cle_priorite_et_absence(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cle-test.txt"
            path.write_text("# fichier fictif\nAUTRE=ignore\n"
                            "GOOGLE_PLACES_API_KEY=cle-fichier-factice\n", encoding="utf-8")
            with patch.dict(os.environ, {"GOOGLE_PLACES_API_KEY": self.cle}, clear=True):
                with patch.object(Path, "read_text", side_effect=AssertionError("lecture interdite")):
                    self.assertEqual(charger_cle(), self.cle)
                    self.assertEqual(charger_cle(path), self.cle)
            for env in ({}, {"GOOGLE_PLACES_API_KEY": ""}):
                with self.subTest(env=env), patch.dict(os.environ, env, clear=True):
                    self.assertEqual(charger_cle(path), "cle-fichier-factice")
                    for absent in (Path(directory) / "absent.txt",):
                        with self.assertRaisesRegex(RuntimeError, "^clé Google absente$"):
                            charger_cle(absent)
                    for content in ("AUTRE=ignore\n", "GOOGLE_PLACES_API_KEY=\n"):
                        path.write_text(content, encoding="utf-8")
                        with self.assertRaisesRegex(RuntimeError, "^clé Google absente$"):
                            charger_cle(path)
                    path.write_text("GOOGLE_PLACES_API_KEY=cle-fichier-factice\n", encoding="utf-8")

    def test_sans_adresse(self):
        for zone, ville, lat, lon in (
            ("Ville-Marie", "Montréal", 45.52, -73.58),
            ("Laval", "Laval", 45.60, -73.72),
        ):
            for adresse in ("", None):
                with self.subTest(zone=zone, adresse=adresse):
                    commerce = dict(self.commerce, adresse=adresse, zone=zone, lat=lat, lon=lon)
                    http = Mock(return_value=b'{}')
                    self.assertEqual(chercher(commerce, self.cle, Mock(sku="text_pro"), http), [])
                    body = json.loads(http.call_args.args[1])
                    self.assertEqual(body["textQuery"], "Café fictif " + ville)
                    self.assertEqual(body["locationBias"], {"circle": {
                        "center": {"latitude": lat, "longitude": lon}, "radius": 300.0,
                    }})
