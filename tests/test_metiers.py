"""Recherche par métier : Google simulé, aucun réseau ni secret réel."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

from tsa.cli import _ZONES_AUTORISEES, main
from tsa.db import connect
from tsa.google import MASQUE_METIER, decouvrir
from tsa.google_cloud import ErreurCloud
from tsa.metiers import _SECTEURS, METIERS, TOUS
from tsa.site import HorsLigne
from tsa.texte import normaliser

CONFIG = Path(__file__).resolve().parent.parent / "config" / "montreal.json"
CLE = "cle-fictive-metiers"
ZONE = "Le Plateau-Mont-Royal"


def fiche(n, **autres):
    return {"id": f"id-{n}", "displayName": {"text": f"Cabinet Nuage {n}"},
            "formattedAddress": f"{n} Rue Fictive, Montréal, QC", "businessStatus": "OPERATIONAL",
            "types": ["dentist", "health"], "googleMapsUri": f"https://maps.google.com/?cid={n}", **autres}


class TestMetiers(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db = self.root / "data" / "tsa.sqlite"
        self.demandes, self.reponses = [], []
        for item in (patch("tsa.google_cloud.DOSSIER", self.root / "sans-acces"),
                     patch("tsa.cli.charger_cle", return_value=CLE),
                     patch("urllib.request.urlopen", side_effect=AssertionError("réseau interdit"))):
            item.start()
            self.addCleanup(item.stop)

    def http(self, url, data, headers):
        self.assertEqual(url, "https://places.googleapis.com/v1/places:searchText")
        self.assertEqual(headers["X-Goog-FieldMask"], MASQUE_METIER)
        self.demandes.append(json.loads(data))
        reponse = self.reponses.pop(0) if self.reponses else {}
        return json.dumps(reponse).encode()

    def lancer(self, metier="dentiste", *args, zone=ZONE, json_=True):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["metier", metier, *(["--zone", zone] if zone else []), *(["--json"] if json_ else []), *args],
                        http=self.http, db_path=self.db, config_path=CONFIG, notifier=Mock())
        self.assertNotIn(CLE, out.getvalue() + err.getvalue())
        return code, json.loads(out.getvalue()) if json_ and out.getvalue() else out.getvalue(), err.getvalue()

    def noms(self, obj):
        return [c["nom"] for c in obj["constats"]]

    def test_garde_seulement_les_fiches_utiles(self):
        self.reponses = [{"places": [
            fiche(1, websiteUri="https://nuage.invalid"),
            fiche(2, formattedAddress="1 Rue Fictive bureau 200, Montréal, QC"),
            fiche(3, websiteUri="https://www.facebook.com/nuage", rating=4.8, userRatingCount=210,
                  internationalPhoneNumber="+1 514-555-0100"),
            fiche(4, businessStatus="CLOSED_PERMANENTLY"), fiche(5, businessStatus="CLOSED_TEMPORARILY"),
            fiche(6, types=["restaurant"]), fiche(7, formattedAddress="7 Rue X, Longueuil, QC"),
            fiche(8, displayName={"text": "Centre dentaire Lapointe Plateau"}), {"id": "sans-nom"}, "invalide",
        ]}]
        code, obj, err = self.lancer()
        self.assertEqual(code, 0)
        self.assertEqual(self.demandes, [{"textQuery": f"dentiste, {ZONE}, Montréal", "pageSize": 20,
                                          "languageCode": "fr"}])
        # Le voisin d'une clinique qui a un site passe en dernier, avec un avertissement.
        self.assertEqual(self.noms(obj), ["Cabinet Nuage 3", "Cabinet Nuage 2"])
        trois, deux = obj["constats"]
        self.assertIn("4.8/5 pour 210 avis", " ".join(trois["raisons"]))
        self.assertEqual((trois["telephone"], trois["type"], trois["couleur"]),
                         ("+1 514-555-0100", "Dentiste", "jaune"))
        self.assertIn("« Cabinet Nuage 1 », à la même adresse, a un site", " ".join(deux["raisons"]))
        self.assertIn("query_place_id=id-3", trois["a_verifier"]["url"])
        self.assertEqual((obj["appels"], obj["examines"], obj["avec_site"]), (1, 3, 1))
        self.assertEqual(obj["quota"], {"jour": 1, "mois": 1, "max_jour": 32, "max_mois": 990})
        self.assertIn("1 bannière", err)

    def test_seul_l_identifiant_est_garde_et_rien_n_est_repaye(self):
        self.reponses = [{"places": [fiche(1, internationalPhoneNumber="+1 514-555-0100")]}]
        self.assertEqual(self.noms(self.lancer()[1]), ["Cabinet Nuage 1"])
        conn = connect(self.db)
        self.addCleanup(conn.close)
        contenu = "\n".join(conn.iterdump())
        self.assertIn("id-1", contenu)
        for interdit in ("Cabinet Nuage", "Rue Fictive", "555-0100", "maps.google"):
            self.assertNotIn(interdit, contenu)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM commerces").fetchone()[0], 0)
        code, obj, _ = self.lancer()
        self.assertEqual((code, obj["appels"], obj["trouves"], len(self.demandes)), (0, 0, 0, 1))
        self.reponses = [{"places": [fiche(1)]}]
        self.assertEqual(self.lancer("dentiste", "--deja-vus")[1]["trouves"], 1)

    def test_pages_suivantes_puis_reprise_du_reste(self):
        self.reponses = [{"places": [fiche(1), fiche(2)], "nextPageToken": "suite"},
                         {"places": [fiche(3), fiche(4)]}]
        obj = self.lancer("dentiste", "--nombre", "3")[1]
        self.assertEqual(self.noms(obj), [f"Cabinet Nuage {n}" for n in (1, 2, 3)])
        self.assertEqual(self.demandes[1]["pageToken"], "suite")
        # Il restait la fiche 4 : la recherche n'est pas marquée comme épuisée.
        self.reponses = [{"places": [fiche(1), fiche(2)], "nextPageToken": "suite"}, {"places": [fiche(3), fiche(4)]}]
        self.assertEqual(self.noms(self.lancer("dentiste", "--nombre", "3")[1]), ["Cabinet Nuage 4"])

    def test_echec_affichage_ne_memorise_rien(self):
        class EnPanne(io.StringIO):
            def flush(self):
                raise OSError("panne fictive")
        self.reponses = [{"places": [fiche(1)]}]
        with redirect_stdout(EnPanne()), redirect_stderr(io.StringIO()):
            self.assertEqual(main(["metier", "dentiste", "--zone", ZONE], http=self.http, db_path=self.db,
                                  config_path=CONFIG, notifier=Mock()), 1)
        self.reponses = [{"places": [fiche(1)]}]
        self.assertEqual(self.lancer()[1]["trouves"], 1)

    def test_montreal_par_secteur_et_plafonds(self):
        obj = self.lancer("notaire", "--appels-max", "3", zone="Montréal")[1]
        self.assertEqual([d["textQuery"] for d in self.demandes],
                         [f"notaire, {s}, Montréal" for s in _SECTEURS[:3]])
        self.assertEqual(obj["appels"], 3)
        code, obj, err = self.lancer(TOUS, "--appels-max", "100", "--nombre", "50", zone="Montréal")
        self.assertEqual((code, obj["appels"], len(self.demandes)), (1, 29, 32))
        self.assertIn("plafond quotidien de 32", err)
        self.assertLessEqual({normaliser(s) for s in _SECTEURS}, _ZONES_AUTORISEES)

    def test_tous_les_metiers_varient_et_restaurant_filtre_par_prix(self):
        self.reponses = [{"places": [fiche(10 * i + j, types=[]) for j in range(3)], "nextPageToken": "x"}
                         for i in range(len(METIERS))]
        obj = self.lancer(TOUS, "--nombre", "15", "--appels-max", "20")[1]
        self.assertEqual([c["type"] for c in obj["constats"]], [m.nom for m in METIERS.values()])
        prix = [d["priceLevels"] for d in self.demandes if "priceLevels" in d]
        self.assertEqual(prix, [["PRICE_LEVEL_EXPENSIVE", "PRICE_LEVEL_VERY_EXPENSIVE"]])

    def test_survol_une_page_par_metier_puis_metiers_suivants(self):
        plein = {"places": [fiche(1, websiteUri="https://a.invalid")], "nextPageToken": "x"}
        self.reponses = [plein] * 4
        self.lancer(TOUS, "--appels-max", "4")
        termes = [m.requetes[0] for m in METIERS.values()]
        self.assertEqual([d["textQuery"].split(",")[0] for d in self.demandes], termes[:4])
        self.lancer(TOUS, "--appels-max", "2")
        self.assertEqual([d["textQuery"].split(",")[0] for d in self.demandes[4:]], termes[4:6])
        # Demandé seul, le métier est creusé au-delà de la première page.
        self.reponses = [plein, {"places": [fiche(2)]}]
        self.assertEqual(self.noms(self.lancer("dentiste")[1]), ["Cabinet Nuage 2"])

    def test_ailleurs_dans_le_monde(self):
        self.reponses = [{"places": [fiche(1, formattedAddress="Carrer X, Barcelona")]}]
        obj = self.lancer("dentiste", "--ville", "Barcelone, Espagne", "--requete", "dentista", zone="Gràcia")[1]
        self.assertEqual(self.demandes[0]["textQuery"], "dentista, Gràcia, Barcelone, Espagne")
        self.assertEqual(obj["trouves"], 1)

    def test_erreur_google_garde_les_resultats_et_refus_prudents(self):
        self.reponses = [{"places": [fiche(1)], "nextPageToken": "x"}, {"error": {"code": 403, "message": CLE}}]
        code, obj, err = self.lancer()
        self.assertEqual((code, obj["trouves"], obj["appels"]), (1, 1, 2))
        self.assertIn("403", err)
        avant = len(self.demandes)
        for args, zone in ((("inconnu",), ZONE), (("dentiste",), "Longueuil"), (("dentiste",), None),
                           (("dentiste", "--ville", "Barcelone"), None), ((TOUS, "--requete", "x"), ZONE)):
            with self.subTest(args=args, zone=zone):
                self.assertNotEqual(self.lancer(*args, zone=zone, json_=False)[0], 0)
        with patch("tsa.cli.acces_present", return_value=True), \
                patch("tsa.cli.consommation", side_effect=ErreurCloud("illisible.")):
            self.assertEqual(self.lancer(json_=False)[0], 1)
        self.assertEqual(len(self.demandes), avant)
        with self.assertRaises(ValueError):
            decouvrir("x", CLE, Mock(sku="text_pro"), self.http)

    def test_site_faible_retient_les_pires_sans_rien_garder(self):
        scores = {"https://bon.invalid/": 1, "https://vieux.invalid/": 3, "https://mort.invalid/": 5}

        def juger(url):
            return {"statut": "juge" if url in scores else "non_juge", "score": scores.get(url, 0),
                    "signaux": [f"Défaut {scores.get(url)}."],
                    "codes": ["mort"] if "mort" in url else [], "url_finale": url}
        places = [fiche(1, websiteUri="https://bon.invalid/"), fiche(2, websiteUri="https://vieux.invalid/"),
                  fiche(3, websiteUri="https://www.vieux.invalid/equipe"), fiche(4),
                  fiche(5, websiteUri="https://facebook.com/nuage"), fiche(6, websiteUri="https://mort.invalid/"),
                  fiche(7, websiteUri="https://bloque.invalid/")]
        self.reponses = [{"places": places}]
        with patch("tsa.cli.analyser", side_effect=juger) as analyser:
            code, obj, _ = self.lancer("dentiste", "--site-faible")
            self.assertEqual(code, 0)
            self.assertEqual(self.noms(obj), ["Cabinet Nuage 6", "Cabinet Nuage 2"])
            self.assertEqual((obj["sites_visites"], obj["non_juges"], obj["appels"]), (4, 1, 1))
            c = obj["constats"][0]
            self.assertEqual((c["couleur"], c["site"], c["score"]), ("site_faible", "https://mort.invalid/", 5))
            self.assertIn("Défaut 5.", c["raisons"][0])
            self.assertNotIn("sans site web", " ".join(c["raisons"]))
            conn = connect(self.db)
            self.addCleanup(conn.close)
            contenu = "\n".join(conn.iterdump())
            for interdit in ("vieux.invalid", "mort.invalid", "Cabinet Nuage", "Défaut"):
                self.assertNotIn(interdit, contenu)
            # Épuisée pour ce critère, la recherche reste à faire pour « sans site ».
            self.assertEqual(self.lancer("dentiste", "--site-faible")[1]["appels"], 0)
            analyser.reset_mock()
            self.reponses = [{"places": places}]
            self.assertEqual(sorted(self.noms(self.lancer("dentiste")[1])), ["Cabinet Nuage 4", "Cabinet Nuage 5"])
            analyser.assert_not_called()
            # Chaque filtre a sa propre recherche ; « sans » équivaut à la demande simple.
            self.reponses = [{"places": places}]
            self.assertEqual(self.lancer("dentiste", "--site", "sans")[1]["appels"], 0)
            self.assertEqual(self.lancer("dentiste", "--site", "mort", "--deja-vus")[1]["constats"][0]["nom"],
                             "Cabinet Nuage 6")
            self.reponses = [{"places": places}]
            obj = self.lancer("dentiste", "--site", "avec", "--deja-vus")[1]
            bloque = next(c for c in obj["constats"] if c["nom"] == "Cabinet Nuage 7")
            self.assertEqual(bloque["couleur"], "site")
            self.assertIn("Site non jugé", bloque["raisons"][0])

    def test_site_faible_plafond_de_visites_et_hors_ligne(self):
        places = [fiche(n, websiteUri=f"https://nuage{n}.invalid/") for n in range(4)]
        faible = {"statut": "juge", "score": 3, "signaux": ["Défaut."], "codes": [], "url_finale": ""}
        self.reponses = [{"places": places, "nextPageToken": "x"}]
        with patch("tsa.cli.analyser", return_value=faible) as analyser:
            obj = self.lancer("dentiste", "--site-faible", "--sites-max", "2")[1]
            self.assertEqual((obj["trouves"], obj["appels"], analyser.call_count), (2, 1, 2))
            # Les sites non visités restent à voir : rien n'est marqué comme épuisé.
            self.reponses = [{"places": places}]
            self.assertEqual(self.noms(self.lancer("dentiste", "--site-faible")[1]),
                             ["Cabinet Nuage 2", "Cabinet Nuage 3"])
        self.reponses = [{"places": [fiche(9, websiteUri="https://nuage9.invalid/")]}]
        with patch("tsa.cli.analyser", side_effect=HorsLigne("connexion Internet absente.")):
            code, obj, err = self.lancer("dentiste", "--site-faible", "--deja-vus")
        self.assertEqual((code, obj["trouves"]), (1, 0))
        self.assertIn("Internet absente", err)

    def test_affichage_texte(self):
        self.reponses = [{"places": [fiche(1)]}]
        out = self.lancer("avocat-famille", json_=False)[1]
        self.assertEqual(self.demandes[0]["textQuery"], f"avocat en droit de la famille, {ZONE}, Montréal")
        self.assertIn("0 constat(s)", out)  # un dentiste n'est pas un avocat
        self.assertIn("Source : Google Maps", out)


if __name__ == "__main__":
    unittest.main()
