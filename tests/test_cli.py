"""Parcours CLI isolés : HTTP fictif, aucun secret ni service système réel."""

import csv
import io
import json
import os
import ssl
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.parse import parse_qs

from tsa.cli import _http, main
from tsa.config import load_config
from tsa.db import connect, save_verification, upsert_commerce
from tsa.quota import QuotaGuard


ATTRIBUTION = (
    "Sources : © les contributeurs d'OpenStreetMap (ODbL) · "
    "Ville de Montréal (CC-BY 4.0) · Google Maps"
)
FIXTURES = Path(__file__).parent / "fixtures"
ZONE = "Le Plateau-Mont-Royal"
CLE = "cle-entierement-fictive-cli"


class TestHttp(unittest.TestCase):
    def test_http_passe_un_contexte_ssl(self):
        with patch("tsa.cli.urllib.request.urlopen") as urlopen:
            urlopen.return_value.__enter__.return_value.read.return_value = b"{}"
            self.assertEqual(_http("https://example.invalid", None, {}), b"{}")
        urlopen.assert_called_once()
        self.assertEqual(urlopen.call_args.kwargs["timeout"], 60)
        context = urlopen.call_args.kwargs.get("context")
        self.assertIsInstance(context, ssl.SSLContext)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(context.check_hostname)


class TestCli(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.db_path = self.root / "data" / "tsa.sqlite"
        self.config_path = self.root / "config.json"
        self.cfg = load_config()
        self.config_path.write_text(json.dumps(self.cfg), encoding="utf-8")
        self.previous_cwd = Path.cwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, self.previous_cwd)
        self.exports = self.root / "exports"
        self.cache = self.root / "data" / "ville_businesses.csv"
        self.http = Mock(side_effect=self.fake_http)
        # Jamais le vrai fichier d'accès du Mac dans les tests.
        acces = patch("tsa.google_cloud.DOSSIER", self.root / "sans-acces")
        acces.start()
        self.addCleanup(acces.stop)
        self.google_results = [[], [], []]
        self.google_calls = 0
        self.now = datetime(2026, 12, 22, 20, tzinfo=timezone.utc)
        patches = [
            # Toute fuite vers l'adaptateur réel échoue immédiatement.
            patch("urllib.request.urlopen", side_effect=AssertionError("réseau interdit")),
            patch.dict(os.environ, {"GOOGLE_PLACES_API_KEY": CLE}),
            patch("tsa.notifier.subprocess.run"),
            patch("tsa.cli.QuotaGuard", side_effect=self.guard),
            patch("tsa.osm.time.sleep"),
        ]
        self.mocks = []
        for item in patches:
            self.mocks.append(item.start())
            self.addCleanup(item.stop)
        self.subprocess = self.mocks[2]

    def guard(self, *args, **kwargs):
        return QuotaGuard(*args, **kwargs, now=lambda: self.now)

    def fake_http(self, url, data, headers):
        self.assertEqual(headers["User-Agent"], "track-shop-advice/0.1")
        if url == self.cfg["overpass_url"]:
            self.assertIsNotNone(data)
            query = parse_qs(data.decode())["data"][0]
            filename = "overpass_zone.json" if "out geom;" in query else "overpass_commerces.json"
            return (FIXTURES / filename).read_bytes()
        if url == self.cfg["ville_csv_url"]:
            self.assertIsNone(data)
            return (
                "business_id,name,address,city,state,type,statut,date_statut,latitude,longitude,x,y\n"
                "ville-1,Épicerie indépendante,90 Rue inventée,ailleurs,QC,Épicerie,Ouvert,,45.511,-73.599,,\n"
                "ville-2,Fermé Ville,91 Rue inventée,ailleurs,QC,Épicerie,Fermé,,45.511,-73.599,,\n"
            ).encode()
        self.assertEqual(url, "https://places.googleapis.com/v1/places:searchText")
        self.assertEqual(headers["X-Goog-Api-Key"], CLE)
        # La réservation doit déjà être visible sur une autre connexion.
        with self.connection() as conn:
            count = conn.execute("SELECT SUM(n) FROM quota").fetchone()[0]
        self.assertGreaterEqual(count, self.google_calls + 1)
        result = self.google_results[self.google_calls]
        self.google_calls += 1
        if isinstance(result, Exception):
            raise result
        return json.dumps({"places": result}).encode()

    def connection(self):
        # addCleanup ferme aussi les connexions sorties de leur transaction.
        conn = connect(self.db_path)
        self.addCleanup(conn.close)
        return conn

    def run_cli(self, *argv, **kwargs):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(list(argv), http=self.http, db_path=self.db_path,
                        config_path=self.config_path, **kwargs)
        self.assertNotIn(CLE, out.getvalue() + err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())
        return code, out.getvalue(), err.getvalue()

    def seed(self, n=2, zone=ZONE):
        conn = self.connection()
        ids = []
        for index in range(n):
            ids.append(upsert_commerce(conn, {
                "source": "osm", "source_id": f"node/{index}",
                "nom": f"Commerce indépendant {index}",
                "adresse": f"{index} Rue source", "type": "cafe",
                "lat": 45.51, "lon": -73.59, "zone": zone,
                "a_web": 0, "web": "",
            }))
        return conn, ids

    def assert_attribution(self, output):
        self.assertEqual(output.rstrip().splitlines()[-1], ATTRIBUTION)

    def assert_no_google_content(self):
        for path in self.root.rglob("*"):
            if path.is_file():
                content = path.read_bytes()
                for sentinel in (CLE, "SENTINELLE_GOOGLE", "45.512001", "-73.598001"):
                    self.assertNotIn(sentinel.encode(), content, str(path))

    def test_cli_bout_en_bout(self):
        code, out, err = self.run_cli("importer", "--zone", ZONE)
        self.assertEqual((code, err), (0, ""))
        self.assertIn("OSM : 3", out)
        self.assertIn("Ville : 1", out)
        self.assertEqual([c.args[0] for c in self.http.call_args_list],
                         [self.cfg["overpass_url"], self.cfg["overpass_url"], self.cfg["ville_csv_url"]])
        self.assertTrue(self.cache.is_file())
        conn = self.connection()
        before = conn.execute("SELECT * FROM commerces ORDER BY id").fetchall()
        self.google_results = [[], [], [{
            "id": "fiche-fictive", "displayName": {"text": "Cordonnier fictif SENTINELLE_GOOGLE"},
            "formattedAddress": "SENTINELLE_GOOGLE", "location": {
                "latitude": 45.512001, "longitude": -73.598001,
            }, "businessStatus": "OPERATIONAL",
        }]]
        code, out, err = self.run_cli("verifier", "--zone", ZONE, "--limite", "3")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.google_calls, 3)
        self.assert_attribution(out)
        self.assertEqual(conn.execute("SELECT * FROM commerces ORDER BY id").fetchall(), before)
        self.assertEqual(conn.execute("SELECT couleur FROM verifications ORDER BY commerce_id").fetchall(),
                         [("rouge",), ("orange",), ("fiche",)])
        code, out, err = self.run_cli("chercher", "--zone", ZONE, "--couleur", "rouge")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Café fictif des Nuages", out)
        self.assertNotIn("Boulangerie fictive", out)
        self.assertNotIn("Épicerie indépendante", out)  # pas encore vérifiée
        self.assert_attribution(out)
        self.assert_no_google_content()
        # Zone absente ou hors périmètre, et échec après la boundary : aucun import partiel.
        for zone, responses in (
            (ZONE, [b'{"elements": []}']),
            ("Longueuil", None),
            ("Ville-Marie", [(FIXTURES / "overpass_zone.json").read_bytes(), TimeoutError(), TimeoutError()]),
        ):
            with self.subTest(zone=zone, responses=responses):
                self.http.side_effect = responses or AssertionError("zone extérieure")
                code, out, err = self.run_cli("importer", "--zone", zone)
                self.assertNotEqual(code, 0)
                self.assertTrue(err)
                self.assertEqual(conn.execute("SELECT * FROM commerces ORDER BY id").fetchall(), before)
        self.assertIn("OSM", err)

    def test_dry_run_aucun_appel(self):
        conn, _ = self.seed(3)
        with patch.dict(os.environ, {}, clear=True), patch(
            "tsa.cli.charger_cle", side_effect=AssertionError("clé interdite"),
        ), patch.object(QuotaGuard, "reserver", side_effect=AssertionError("réservation interdite")):
            code, out, err = self.run_cli("verifier", "--zone", ZONE, "--limite", "2", "--dry-run")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("2 appel", out)
        self.assertIn("text_pro", out)
        self.assertIn("0/160", out)
        self.assertIn("0/4990", out)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM quota").fetchone()[0], 0)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM verifications").fetchone()[0], 0)
        self.http.assert_not_called()
        self.subprocess.assert_not_called()
        for value in ("-1", "invalide"):
            code, out, err = self.run_cli("verifier", "--zone", ZONE, "--limite", value)
            self.assertNotEqual(code, 0)
            self.assertIn("Erreur", err)
        # Lot vide : aucune clé chargée non plus et attribution présente.
        with patch("tsa.cli.charger_cle", side_effect=AssertionError("clé interdite")):
            code, out, _ = self.run_cli("verifier", "--zone", "Laval")
        self.assertEqual(code, 0)
        self.assert_attribution(out)

    def test_chercher_csv_attribution(self):
        conn, ids = self.seed(4)
        with conn:
            conn.execute("UPDATE commerces SET nom = 'Zèbre', web = 'https://source.example.invalid' WHERE id = ?", (ids[0],))
            conn.execute("UPDATE commerces SET nom = 'Alpha' WHERE id = ?", (ids[1],))
            conn.execute("UPDATE commerces SET type = 'bakery' WHERE id = ?", (ids[2],))
            conn.execute("UPDATE commerces SET nom = 'Beta', type = 'bakery', source = 'ville' WHERE id = ?", (ids[3],))
        for ident, couleur in zip(ids, ("rouge", "orange", "fiche", "rouge")):
            save_verification(conn, ident, None, couleur, "ok")
        for args, expected in (([], ["Beta", "Alpha", "Zèbre"]), (["--type", "cafe"], ["Alpha", "Zèbre"]),
                               (["--couleur", "fiche"], ["Commerce indépendant 2"]),
                               (["--type", "absent"], [])):
            with self.subTest(args=args):
                code, out, err = self.run_cli("chercher", "--zone", ZONE, "--csv", *args)
                self.assertEqual((code, err), (0, ""))
                self.assert_attribution(out)
                paths = list(self.exports.glob("*.csv"))
                self.assertEqual(len(paths), 1)
                lines = paths[0].read_text(encoding="utf-8").splitlines()
                self.assertEqual(lines[-1], ATTRIBUTION)
                rows = list(csv.reader(lines[:-1]))
                self.assertEqual(rows[0], ["nom", "adresse", "type", "couleur", "web", "source"])
                self.assertEqual([r[0] for r in rows[1:]], expected)
                self.assertTrue(all(r[-1] in ("osm", "ville") for r in rows[1:]))
                self.assertEqual([r[-1] for r in rows[1:] if r[0] == "Beta"],
                                 ["ville"] if "Beta" in expected else [])
                if "Zèbre" in expected:
                    self.assertIn("https://source.example.invalid", paths[0].read_text())
        # Une zone contenant des séparateurs ne sort jamais du dossier d'export.
        with conn:
            conn.execute("UPDATE commerces SET zone = '../../zone / test'")
        code, out, _ = self.run_cli("chercher", "--zone", "../../zone / test", "--csv")
        self.assertEqual(code, 0)
        self.assertEqual(len(list(self.exports.glob("*.csv"))), 2)
        self.assert_no_google_content()
        self.http.assert_not_called()

    def test_chaines_exclues(self):
        conn, ids = self.seed(4)
        with conn:
            conn.execute("UPDATE commerces SET nom = 'Provigo' WHERE id IN (?, ?)", (ids[0], ids[1]))
        # La limite s'applique après l'exclusion : l'indépendant suivant passe.
        code, out, err = self.run_cli("verifier", "--zone", ZONE, "--limite", "1")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Chaînes et franchises exclues : 2.", out)
        self.assertEqual(self.google_calls, 1)
        self.assertEqual([r[0] for r in conn.execute("SELECT commerce_id FROM verifications")], [ids[2]])
        # Une chaîne vérifiée avant l'ajout du filtre disparaît aussi des listes.
        save_verification(conn, ids[0], None, "rouge", "ok")
        code, out, err = self.run_cli("chercher", "--zone", ZONE, "--csv")
        self.assertEqual((code, err), (0, ""))
        self.assertNotIn("Provigo", out)
        contenu = next(self.exports.glob("*.csv")).read_text(encoding="utf-8")
        self.assertNotIn("Provigo", contenu)
        self.assertIn("Commerce indépendant 2", contenu)

    def test_quota_affiche(self):
        conn = self.connection()
        with conn:
            conn.execute("INSERT INTO quota VALUES ('text_pro', '2026-12-21', 9)")
            conn.execute("INSERT INTO quota VALUES ('text_pro', '2026-12-22', 7)")
        with patch("tsa.cli.charger_cle", side_effect=AssertionError("clé interdite")):
            code, out, err = self.run_cli("quota")
        self.assertEqual((code, err), (0, ""))
        for value in ("text_pro", "7/160", "16/4990"):
            self.assertIn(value, out)
        self.http.assert_not_called()
        self.subprocess.assert_not_called()
        # Vérification locale de l'adaptateur : POST/GET, timeout explicite.
        from tsa.cli import _http
        response = Mock()
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        response.read.return_value = b"fictif"
        with patch("urllib.request.urlopen", return_value=response) as urlopen:
            for data, method in ((None, "GET"), (b"corps", "POST")):
                self.assertEqual(_http("https://example.invalid", data, {"User-Agent": "track-shop-advice/0.1"}), b"fictif")
                args, kwargs = urlopen.call_args
                self.assertEqual(args[0].get_method(), method)
                self.assertGreater(kwargs["timeout"], 0)

    def test_quota_mi_parcours_garde_resultats(self):
        conn, ids = self.seed()
        with conn:
            conn.execute("INSERT INTO quota VALUES ('text_pro', '2026-12-22', 159)")
        self.subprocess.side_effect = OSError("notification indisponible")
        code, out, err = self.run_cli("verifier", "--zone", ZONE)
        self.assertNotEqual(code, 0)
        self.assertIn("épuisé", out + err)
        self.assert_attribution(out)
        self.assertEqual(self.google_calls, 1)
        self.subprocess.assert_called_once()
        args, kwargs = self.subprocess.call_args
        self.assertEqual(args[0][0:2], ["osascript", "-e"])
        self.assertIn("display notification", args[0][2])
        self.assertGreater(kwargs["timeout"], 0)
        # Réouverture réelle et changement de jour, sans effacer l'historique.
        conn.close()
        conn = self.connection()
        first = conn.execute("SELECT * FROM verifications").fetchall()
        self.assertEqual([r[0] for r in first], [ids[0]])
        self.assertEqual(conn.execute("SELECT n FROM quota").fetchone()[0], 160)
        self.now += timedelta(days=1)
        code, out, err = self.run_cli("verifier", "--zone", ZONE)
        self.assertEqual((code, err), (0, ""))
        self.assertIn("1 appel", out)
        self.assertEqual(self.google_calls, 2)
        self.assertEqual(conn.execute("SELECT * FROM verifications WHERE commerce_id = ?", (ids[0],)).fetchall(), first)
        self.assertEqual(conn.execute("SELECT jour, n FROM quota ORDER BY jour").fetchall(),
                         [("2026-12-22", 160), ("2026-12-23", 1)])
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM verifications").fetchone()[0], 2)

    def test_google_403_arrete_lot(self):
        conn, ids = self.seed(3)
        error = HTTPError("https://example.invalid/" + CLE, 403, CLE,
                          {"X-Goog-Api-Key": CLE}, io.BytesIO(CLE.encode()))
        self.addCleanup(error.close)
        self.google_results = [[], error, []]
        code, out, err = self.run_cli("verifier", "--zone", ZONE)
        self.assertNotEqual(code, 0)
        self.assertIn("403", err)
        self.assert_attribution(out)
        self.assertEqual(self.google_calls, 2)
        self.assertEqual(conn.execute("SELECT commerce_id FROM verifications").fetchall(), [(ids[0],)])
        self.assertEqual(conn.execute("SELECT n FROM quota").fetchone()[0], 2)
        self.assert_no_google_content()

    def test_import_laval_sans_ville(self):
        self.cache.parent.mkdir(parents=True)
        self.cache.write_text("cache Ville interdit", encoding="utf-8")
        with patch("tsa.cli.telecharger_ville", side_effect=AssertionError("CSV interdit")), patch(
            "tsa.cli.lire_ville", side_effect=AssertionError("lecture interdite"),
        ):
            code, out, err = self.run_cli("importer", "--zone", "Laval")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("OSM : 3", out)
        self.assertIn("Ville : 0", out)
        conn = self.connection()
        self.assertEqual(conn.execute("SELECT DISTINCT source, zone FROM commerces").fetchall(), [("osm", "Laval")])
        self.assertTrue(all(c.args[0] == self.cfg["overpass_url"] for c in self.http.call_args_list))
        self.assertEqual(self.cache.read_text(), "cache Ville interdit")

    def test_chercher_exclut_fermes(self):
        conn, ids = self.seed(4)
        for ident, couleur, statut in zip(ids, ("ferme", "rouge", "fiche", "orange"), ("exclu", "exclu", "ok", "ok")):
            save_verification(conn, ident, None, couleur, statut)
        for args in ([], ["--couleur", "rouge"], ["--couleur", "orange"], ["--couleur", "fiche"]):
            with self.subTest(args=args):
                code, out, err = self.run_cli("chercher", "--zone", ZONE, "--csv", *args)
                self.assertEqual((code, err), (0, ""))
                self.assert_attribution(out)
                content = next(self.exports.glob("*.csv")).read_text()
                for index in (0, 1):
                    self.assertNotIn(f"Commerce indépendant {index}", out + content)
        # Une fermeture découverte est persistée sans apparaître dans la liste.
        conn, ids = self.seed(1, zone="Laval")
        # seed conserve l'identité source : effacer l'ancienne vérification pour ce cas.
        with conn:
            conn.execute("DELETE FROM verifications WHERE commerce_id = ?", (ids[0],))
        self.google_results = [[{
            "id": "ferme-fictif", "displayName": {"text": "Commerce indépendant 0"},
            "location": {"latitude": 45.51, "longitude": -73.59},
            "businessStatus": "CLOSED_PERMANENTLY",
        }]]
        code, out, err = self.run_cli("verifier", "--zone", "Laval")
        self.assertEqual((code, err), (0, ""))
        self.assertNotIn("Commerce indépendant 0", out)
        self.assert_attribution(out)
        self.assertEqual(conn.execute("SELECT couleur, statut FROM verifications WHERE commerce_id = ?", (ids[0],)).fetchone(), ("ferme", "exclu"))
        self.subprocess.assert_not_called()


if __name__ == "__main__":
    unittest.main()
