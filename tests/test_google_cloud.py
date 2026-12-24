"""Cloud Monitoring simulé ; la clé RSA est jetable, créée pour le test."""

import base64
import io
import json
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlparse

from tsa.cli import main
from tsa.google_cloud import ErreurCloud, consommation, signer

CONFIG = Path(__file__).resolve().parent.parent / "config" / "montreal.json"


@unittest.skipUnless(shutil.which("openssl"), "openssl absent")
class TestGoogleCloud(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pem = subprocess.run(
            ["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048"],
            capture_output=True, check=True, text=True).stdout

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dossier = Path(temp.name)
        self.acces = {"type": "service_account", "project_id": "projet-fictif",
                      "client_email": "lecteur@fictif.invalid", "private_key": self.pem}
        self.ecrire("acces.json", self.acces)
        self.intervalles, self.echec = [], None
        dossier = patch("tsa.google_cloud.DOSSIER", self.dossier)
        dossier.start()
        self.addCleanup(dossier.stop)

    def ecrire(self, nom, contenu):
        (self.dossier / nom).write_text(json.dumps(contenu), encoding="utf-8")

    def http(self, url, data, headers):
        if self.echec:
            raise HTTPError(url, self.echec, "secret-brut", None, io.BytesIO(b"secret-brut"))
        if "oauth2" in url:
            jwt = parse_qs(data.decode())["assertion"][0]
            charge = jwt.split(".")[1]
            contenu = json.loads(base64.urlsafe_b64decode(charge + "=" * (-len(charge) % 4)))
            self.assertEqual(contenu["scope"], "https://www.googleapis.com/auth/monitoring.read")
            return b'{"access_token": "jeton-secret"}'
        self.assertEqual(headers, {"Authorization": "Bearer jeton-secret"})
        self.assertIsNone(data)
        self.assertIn("/projects/projet-fictif/timeSeries", url)
        q = parse_qs(urlparse(url).query)
        # Le compteur « maps.googleapis.com/service/v2 » reste vide pour ce projet.
        self.assertIn("serviceruntime.googleapis.com/api/request_count", q["filter"][0])
        self.intervalles.append((q["interval.startTime"][0], q["interval.endTime"][0]))
        mois = len(self.intervalles) > 1
        if mois and "pageToken" not in q:
            return self.series(("SearchText", 40), suite="p2")
        return self.series(("SearchText", 7), ("GetPlace", 2))

    @staticmethod
    def series(*lignes, suite=""):
        return json.dumps({"timeSeries": [
            {"resource": {"labels": {"service": "places.googleapis.com",
                                     "method": f"google.maps.places.v1.Places.{methode}"}},
             "points": [{"value": {"int64Value": str(n)}}]} for methode, n in lignes],
            "nextPageToken": suite}).encode()

    def run_cli(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["quota", "--google"], http=self.http,
                        db_path=self.dossier / "t.sqlite", config_path=CONFIG)
        return code, out.getvalue(), err.getvalue()

    def test_signature_acceptee_par_openssl(self):
        cle, sig = self.dossier / "cle.pem", self.dossier / "sig"
        cle.write_text(self.pem)
        sig.write_bytes(signer(b"message", self.pem))
        publique = self.dossier / "pub.pem"
        subprocess.run(["openssl", "pkey", "-in", cle, "-pubout", "-out", publique], check=True)
        verdict = subprocess.run(["openssl", "dgst", "-sha256", "-verify", publique,
                                  "-signature", sig], input=b"message", capture_output=True)
        self.assertEqual(verdict.returncode, 0, verdict)

    def test_jour_et_mois_du_pacifique_avec_pages(self):
        # 2 h UTC le 1er janvier : encore le 31 décembre au Pacifique.
        resultat = consommation(self.http, maintenant=datetime(2027, 1, 1, 2, tzinfo=timezone.utc))
        self.assertEqual((resultat["text_jour"], resultat["text_mois"]), (7, 47))
        self.assertEqual(self.intervalles[0], ("2026-12-31T08:00:00Z", "2027-01-01T02:00:00Z"))
        self.assertEqual(self.intervalles[1][0], "2026-12-01T08:00:00Z")

    def test_affichage_alerte_sans_secret(self):
        code, out, err = self.run_cli()
        self.assertEqual((code, err), (0, ""))
        self.assertIn("projet-fictif : jour 7 · mois 47", out)
        self.assertIn("Google compte plus d'appels", out)
        self.assertNotIn("secret", out)
        self.assertNotIn("PRIVATE", out)

    def test_erreurs_claires_sans_fuite(self):
        self.echec = 403
        code, out, err = self.run_cli()
        self.assertEqual(code, 1)
        self.assertIn("Quota text_pro", out)
        self.assertIn("Lecteur Monitoring", err)
        self.assertNotIn("secret-brut", out + err)
        self.ecrire("acces.json", {**self.acces, "private_key": "cassée"})
        self.assertIn("illisible", self.run_cli()[2])
        self.ecrire("acces.json", {"type": "autre"})
        self.assertIn("absent", self.run_cli()[2])
        self.ecrire("a.json", self.acces)
        self.ecrire("b.json", self.acces)
        with self.assertRaises(ErreurCloud):
            consommation(self.http)


if __name__ == "__main__":
    unittest.main()
