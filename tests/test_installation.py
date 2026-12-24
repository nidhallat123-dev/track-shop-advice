"""Installation ailleurs : dossier de données, clé saisie et lanceur."""

import io
import os
import stat
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from tsa.cli import _enregistrer_cle, _ErreurCli
from tsa.config import base_par_defaut
from tsa.google import charger_cle

RACINE = Path(__file__).resolve().parent.parent


class TestInstallation(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_cle_saisie_protegee_et_relue(self):
        dossier, out = self.root / "config", io.StringIO()
        cle = "cle_fictive-0123456789abcdef"
        with redirect_stdout(out):
            _enregistrer_cle(lambda _: f"  {cle}\n", dossier)
        self.assertNotIn(cle, out.getvalue())
        self.assertEqual(stat.S_IMODE((dossier / ".env").stat().st_mode), 0o600)
        with patch.dict(os.environ, {"GOOGLE_PLACES_API_KEY": ""}):
            self.assertEqual(charger_cle(dossier / ".env"), cle)
        for mauvaise in ("", "trop court", "avec espace 0123456789abcdef"):
            with self.subTest(mauvaise=mauvaise), self.assertRaises(_ErreurCli):
                _enregistrer_cle(lambda _: mauvaise, dossier)
        self.assertEqual(charger_cle(dossier / ".env"), cle)

    def test_donnees_du_projet_sinon_dossier_personnel(self):
        avant = Path.cwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, avant)
        with patch.dict(os.environ, {"HOME": str(self.root), "TSA_DOSSIER": ""}):
            self.assertEqual(base_par_defaut(),
                             self.root / ".local/share/track-shop-advice/data/tsa.sqlite")
            (self.root / "data").mkdir()
            (self.root / "data" / "tsa.sqlite").touch()
            self.assertEqual(base_par_defaut(), Path("data/tsa.sqlite"))
            os.environ["TSA_DOSSIER"] = str(self.root / "ici")
            self.assertEqual(base_par_defaut(), self.root / "ici/data/tsa.sqlite")

    def test_lanceur_par_lien_symbolique(self):
        lien = self.root / "skills" / "track-shop-advice"
        lien.parent.mkdir()
        lien.symlink_to(RACINE / "skill" / "track-shop-advice")
        resultat = subprocess.run([f"{lien}/../../bin/tsa", "quota"], capture_output=True, text=True,
                                  env={**os.environ, "TSA_DOSSIER": str(self.root / "donnees")})
        self.assertEqual((resultat.returncode, resultat.stderr), (0, ""))
        self.assertIn("text_enterprise : jour 0/32", resultat.stdout)
        self.assertTrue((self.root / "donnees/data/tsa.sqlite").exists())


if __name__ == "__main__":
    unittest.main()
