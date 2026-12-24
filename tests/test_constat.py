"""Constats locaux et compléments Google fictifs, sans réseau ni secret réel."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlparse

from tsa.cli import ATTRIBUTION, main
from tsa.config import load_config
from tsa.db import connect, save_verification, upsert_commerce
from tsa.google import FIELD_MASK
from tsa.google_cloud import ErreurCloud
from tsa.quota import QuotaGuard


ZONE = "Le Plateau-Mont-Royal"
DATE = "2026-12-21T20:30:00+00:00"
ABSENT = "rien trouvé dans la source"
VILLE_URL = "https://donnees.montreal.ca/dataset/c1d65779-d3cb-44e8-af0a-b9f2c5f7766d"
CLE = "cle-fictive-constat"


class TestConstat(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db_path = self.root / "tsa.sqlite"
        self.cfg = load_config()
        self.config_path = self.root / "config.json"
        self.config_path.write_text(json.dumps(self.cfg), encoding="utf-8")
        self.conn = connect(self.db_path)
        self.addCleanup(self.conn.close)
        self.reponses = []
        self.appeles = []
        self.masque = FIELD_MASK
        self.http = Mock(side_effect=self.faux_http)
        self.cle = self.patcher("tsa.cli.charger_cle", return_value=CLE)
        self.patcher("urllib.request.urlopen", side_effect=AssertionError("réseau interdit"))
        self.patcher("tsa.cli.QuotaGuard", side_effect=self.guard)
        self.notifier = Mock()
        # Jamais le vrai fichier d'accès du Mac dans les tests.
        self.patcher("tsa.google_cloud.DOSSIER", self.root / "sans-acces")

    def patcher(self, cible, *args, **kwargs):
        item = patch(cible, *args, **kwargs)
        result = item.start()
        self.addCleanup(item.stop)
        return result

    def guard(self, *args, **kwargs):
        return QuotaGuard(*args, **kwargs,
                          now=lambda: datetime(2026, 12, 23, 20, tzinfo=timezone.utc))

    def faux_http(self, url, data, headers):
        self.assertEqual(url, "https://places.googleapis.com/v1/places:searchText")
        self.assertEqual(headers["X-Goog-FieldMask"], self.masque)
        self.assertEqual(headers["X-Goog-Api-Key"], CLE)
        observer = connect(self.db_path)
        try:
            # Chaque appel est réservé, chaque vérification précédente déjà validée.
            self.assertEqual(observer.execute("SELECT SUM(n) FROM quota").fetchone()[0],
                             len(self.appeles) + 1)
            self.assertEqual(observer.execute("SELECT COUNT(*) FROM verifications").fetchone()[0],
                             self.verifies_avant + len(self.appeles))
        finally:
            observer.close()
        self.appeles.append(json.loads(data)["textQuery"])
        return json.dumps(self.reponses.pop(0)).encode()

    def ajouter(self, couleur=None, statut="ok", **autres):
        n = self.conn.execute("SELECT COUNT(*) FROM commerces").fetchone()[0] + 1
        commerce = {"source": "osm", "source_id": f"node/{n}", "nom": f"Nuages {n}",
                    "adresse": f"{n} Rue fictive", "zone": ZONE, "type": "cafe",
                    "lat": 45.5, "lon": -73.5, "a_web": 0, "web": "", **autres}
        ident = upsert_commerce(self.conn, commerce)
        if couleur:
            save_verification(self.conn, ident, None, couleur, statut)
            with self.conn:
                self.conn.execute("UPDATE verifications SET verifie_le = ? WHERE commerce_id = ?",
                                  (DATE, ident))
        return ident

    def lancer(self, *args, json_=True, sortie=None):
        self.verifies_avant = self.conn.execute("SELECT COUNT(*) FROM verifications").fetchone()[0]
        out, err = sortie if sortie is not None else io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["constat", "--zone", ZONE, *(["--json"] if json_ else []), *args],
                        http=self.http, db_path=self.db_path, config_path=self.config_path,
                        notifier=self.notifier)
        contenu = out.getvalue()
        self.assertNotIn(CLE, contenu + err.getvalue())
        return code, json.loads(contenu) if json_ else contenu, err.getvalue()

    def sortis(self):
        return self.conn.execute("SELECT commerce_id, sorti_le FROM constats ORDER BY commerce_id").fetchall()

    def place(self, nom, ferme=False):
        return {"id": "fiche-fictive", "displayName": {"text": nom},
                "formattedAddress": "DETAIL_GOOGLE_INTERDIT",
                "location": {"latitude": 45.5, "longitude": -73.5},
                "businessStatus": "CLOSED_PERMANENTLY" if ferme else "OPERATIONAL"}

    def test_compte_google_prioritaire_avant_le_lot(self):
        self.ajouter()
        acces = self.root / "acces"
        acces.mkdir()
        (acces / "a.json").write_text('{"type": "service_account"}', encoding="utf-8")
        self.patcher("tsa.google_cloud.DOSSIER", acces)
        lecture = self.patcher("tsa.cli.consommation",
                               return_value={"text_jour": 160, "text_mois": 900})
        code, obj, err = self.lancer("--appels-max", "5")
        self.assertEqual((code, obj["trouves"], self.appeles), (1, 0, []))
        self.assertEqual((obj["quota"]["jour"], obj["quota"]["mois"]), (160, 900))
        self.assertIn("Google compte plus d'appels", err)
        # Compte réel illisible : aucun appel plutôt qu'un risque de dépassement.
        lecture.side_effect = ErreurCloud("connexion impossible.")
        code, obj, err = self.lancer("--appels-max", "5")
        self.assertEqual((code, self.appeles), (1, []))
        self.assertIn("connexion impossible", err)
        # Sans complément Google demandé, rien n'est lu.
        lecture.reset_mock()
        self.assertEqual(self.lancer()[0], 0)
        lecture.assert_not_called()

    def test_json_rouge_orange_contacts_et_pages(self):
        orange = self.ajouter("orange", a_web=1, web="https://nuages.invalid",
                             telephone="514-555-0100", courriel="info@nuages.invalid",
                             liens='["https://nuages.invalid", "https://fb.invalid/nuages"]')
        rouge = self.ajouter("rouge", nom="Étoile & fils")
        code, obj, err = self.lancer()
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(set(obj), {"demandes", "trouves", "constats", "appels", "tarif",
                                    "quota", "attribution"})
        self.assertEqual((obj["demandes"], obj["trouves"]), (5, 2))
        self.assertEqual(obj["attribution"], ATTRIBUTION)
        self.assertEqual(obj["quota"], {"jour": 0, "mois": 0, "max_jour": 160, "max_mois": 4990})
        r, o = obj["constats"]
        self.assertEqual([c["couleur"] for c in obj["constats"]], ["rouge", "orange"])
        self.assertEqual((r["nom"], r["adresse"], r["quartier"], r["type"]),
                         ("Étoile & fils", "2 Rue fictive", ZONE, "Café"))
        self.assertEqual((r["telephone"], r["courriel"]), (ABSENT, ABSENT))
        self.assertEqual((o["telephone"], o["courriel"]), ("514-555-0100", "info@nuages.invalid"))
        self.assertEqual(o["liens"], ["https://nuages.invalid", "https://fb.invalid/nuages"])
        self.assertEqual(r["verifie_le"], DATE)
        self.assertIn("Aucune fiche Google Maps correspondante trouvée le 2026-12-21.", r["raisons"])
        self.assertIn("Aucun site ni réseau inscrit dans la source.", r["raisons"])
        self.assertIn("Un site ou réseau est connu dans la source.", o["raisons"])
        for constat, ident in ((r, rouge), (o, orange)):
            self.assertIn("Semble indépendant : aucune chaîne détectée.", constat["raisons"])
            self.assertNotIn("n'existe pas", " ".join(constat["raisons"]))
            self.assertEqual(constat["pages_vues"], [{"titre": "OpenStreetMap",
                             "url": f"https://www.openstreetmap.org/node/{ident}"}])
            recherche = constat["a_verifier"]
            self.assertIn("recherche à faire", recherche["titre"])
            url = urlparse(recherche["url"])
            self.assertEqual((url.scheme, url.netloc, url.path), ("https", "www.google.com", "/maps/search/"))
            self.assertEqual(parse_qs(url.query), {"api": ["1"], "query": [
                f"{constat['nom']} {constat['adresse']} Montréal"]})
        self.assertEqual([r[0] for r in self.sortis()], [orange, rouge])
        for _, date in self.sortis():
            self.assertIsNotNone(datetime.fromisoformat(date).tzinfo)
        self.cle.assert_not_called()
        self.http.assert_not_called()

    def test_source_ville_limites_et_url_exacte(self):
        self.ajouter("rouge", source="ville", type="Épicerie", zone=ZONE)
        code, obj, err = self.lancer()
        self.assertEqual((code, err), (0, ""))
        c = obj["constats"][0]
        self.assertEqual(c["type"], "Épicerie")
        self.assertEqual(c["pages_vues"], [{"titre": "Ville de Montréal", "url": VILLE_URL}])
        raisons = " ".join(c["raisons"])
        self.assertIn("Cette source n'indique jamais de site, téléphone ou réseau", raisons)
        self.assertIn("à confirmer sur le web", raisons)
        self.assertNotIn("Aucun site ni réseau inscrit dans la source.", c["raisons"])

    def test_ancien_web_conserve_et_tag_vide_signale_prudemment(self):
        ancien = self.ajouter("orange", a_web=1, web="https://ancien.invalid")
        self.ajouter("orange", a_web=1, web="", liens="[]")
        with self.conn:
            self.conn.execute("UPDATE commerces SET telephone=NULL, courriel=NULL, liens=NULL WHERE id=?",
                              (ancien,))
        code, obj, err = self.lancer()
        self.assertEqual((code, err), (0, ""))
        a, vide = obj["constats"]
        self.assertEqual(a["liens"], ["https://ancien.invalid"])
        self.assertEqual((a["telephone"], a["courriel"]), (ABSENT, ABSENT))
        self.assertEqual(vide["liens"], [])
        self.assertNotIn("Un site ou réseau est connu dans la source.", vide["raisons"])
        self.assertIn("Un tag de site ou réseau est présent dans la source, mais son lien est vide ; "
                      "à confirmer sur le web.", vide["raisons"])

    def test_cle_absente_garde_le_json_et_les_candidats_locaux(self):
        self.ajouter("rouge")
        self.ajouter()
        self.cle.side_effect = RuntimeError("clé Google absente")
        code, obj, err = self.lancer("--appels-max", "40")
        self.assertEqual((code, obj["trouves"], obj["quota"]["jour"]), (1, 1, 0))
        self.assertIn("clé Google absente", err)
        self.assertEqual([r[0] for r in self.sortis()], [1])
        self.http.assert_not_called()

    def test_filtrage_zone_statut_type_chaines_et_nombre(self):
        self.ajouter("rouge", nom="Provigo")
        self.ajouter("rouge", marque="Enseigne fictive")
        for i in range(3):
            self.ajouter("rouge", nom="Zyx Succursales", lat=45.5 + i / 100,
                         zone="Laval" if i == 2 else ZONE)
        self.ajouter("rouge", zone="Laval")
        self.ajouter("rouge", statut="exclu")
        self.ajouter("fiche")
        self.ajouter("ferme", statut="exclu")
        self.ajouter("rouge", type="bakery")
        self.ajouter("rouge", type="Cafe")
        bon = self.ajouter("rouge", type="cafe")
        self.ajouter("rouge", type="cafe")
        code, obj, err = self.lancer("--type", "cafe", "--nombre", "1")
        self.assertEqual(code, 0)
        self.assertIn("Chaînes et franchises exclues", err)
        self.assertEqual([c["nom"] for c in obj["constats"]], [f"Nuages {bon}"])
        self.assertEqual(obj["demandes"], 1)
        self.assertEqual([r[0] for r in self.sortis()], [bon])

    def test_deja_vus_exclus_et_option_reinclut(self):
        a, b = self.ajouter("rouge"), self.ajouter("orange", a_web=1)
        _, premier, _ = self.lancer("--nombre", "1")
        date = self.sortis()[0][1]
        _, suivant, _ = self.lancer()
        self.assertEqual([c["nom"] for c in premier["constats"]], [f"Nuages {a}"])
        self.assertEqual([c["nom"] for c in suivant["constats"]], [f"Nuages {b}"])
        self.assertEqual(self.sortis()[0][1], date)
        _, vide, _ = self.lancer()
        self.assertEqual(vide["constats"], [])
        _, tous, _ = self.lancer("--deja-vus")
        self.assertEqual(tous["trouves"], 2)
        self.http.assert_not_called()

    def test_appels_zero_sans_cle_ni_reservation(self):
        self.ajouter()
        with patch.object(QuotaGuard, "reserver", side_effect=AssertionError("réservation interdite")):
            code, obj, err = self.lancer("--appels-max", "0")
        self.assertEqual((code, obj["trouves"], err), (0, 0, ""))
        self.http.assert_not_called()
        self.cle.assert_not_called()
        self.assertEqual(self.sortis(), [])

    def test_arret_des_nombre_atteint_et_sauvegarde_immediate(self):
        self.ajouter("rouge")
        for _ in range(3):
            self.ajouter()
        self.reponses = [{"places": [self.place("Nuages 2")]}, {"places": []}]
        code, obj, err = self.lancer("--nombre", "2", "--appels-max", "40")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual((obj["trouves"], len(self.appeles), obj["quota"]["jour"]), (2, 2, 2))
        self.assertEqual(self.conn.execute("SELECT commerce_id, couleur FROM verifications ORDER BY commerce_id").fetchall(),
                         [(1, "rouge"), (2, "fiche"), (3, "rouge")])
        self.assertEqual([r[0] for r in self.sortis()], [1, 3])
        self.assertNotIn(b"DETAIL_GOOGLE_INTERDIT", self.db_path.read_bytes())
        self.assertNotIn(CLE.encode(), self.db_path.read_bytes())
        self.cle.assert_called_once_with()

    def test_assez_de_candidats_ou_aucun_eligible_sans_cle(self):
        self.ajouter("rouge")
        self.ajouter()
        code, obj, err = self.lancer("--nombre", "1", "--appels-max", "40")
        self.assertEqual((code, obj["trouves"], err), (0, 1, ""))
        code, obj, err = self.lancer("--type", "absent", "--appels-max", "40")
        self.assertEqual((code, obj["trouves"], err), (0, 0, ""))
        self.http.assert_not_called()
        self.cle.assert_not_called()

    def test_complement_filtre_type_zone_chaines_et_deja_verifies(self):
        self.ajouter(nom="Subway")
        self.ajouter(marque="Marque")
        self.ajouter(type="bakery")
        self.ajouter(zone="Laval")
        self.ajouter("fiche")
        bon = self.ajouter()
        self.reponses = [{"places": []}]
        code, obj, err = self.lancer("--type", "cafe", "--appels-max", "40")
        self.assertEqual(code, 0)
        self.assertIn("exclues", err)
        self.assertEqual(self.appeles, [f"Nuages {bon} {bon} Rue fictive"])
        self.assertEqual(obj["trouves"], 1)

    def test_priorite_des_appels_sous_plafond(self):
        site = self.ajouter(a_web=1, telephone="514-555-0101")
        courriel = self.ajouter(courriel="info@nuages.invalid")
        self.ajouter(a_web=1)
        sans_contact = self.ajouter(a_web=None, telephone=None, courriel="")
        telephone = self.ajouter(telephone="514-555-0102")
        champs_vides = self.ajouter(a_web="", telephone="", courriel=None)
        self.reponses = [{"places": []} for _ in range(5)]

        code, _, err = self.lancer("--nombre", "6", "--appels-max", "5")

        self.assertEqual((code, err), (0, ""))
        ordre = [sans_contact, champs_vides, courriel, telephone, site]
        self.assertEqual(self.appeles, [f"Nuages {i} {i} Rue fictive" for i in ordre])

    def test_fiches_recentes_avant_les_vieilles(self):
        vieux = self.ajouter(vu_le="2009-08-08")
        sans_date = self.ajouter()
        ville = self.ajouter(source="ville", source_id="v1", vu_le="2015-02-01")
        recent = self.ajouter(vu_le="2099-01-02")
        site = self.ajouter(vu_le="2099-01-03", a_web=1)
        self.reponses = [{"places": []} for _ in range(5)]
        code, obj, _ = self.lancer("--appels-max", "5")
        ordre = [recent, ville, site, vieux, sans_date]
        self.assertEqual(self.appeles, [f"Nuages {i} {i} Rue fictive" for i in ordre])
        self.assertEqual(code, 0)
        raisons = {c["nom"]: " ".join(c["raisons"]) for c in obj["constats"]}
        self.assertIn("mise à jour le 2099-01-02", raisons[f"Nuages {recent}"])
        self.assertNotIn("peut être fermé", raisons[f"Nuages {recent}"])
        self.assertIn("Ouvert » au registre de la Ville depuis le 2015-02-01", raisons[f"Nuages {ville}"])
        self.assertIn("peut être fermé", raisons[f"Nuages {vieux}"])
        self.assertIn("peut être fermé", raisons[f"Nuages {sans_date}"])

    def test_sans_site_fiche_google_sans_site_a_elle(self):
        self.masque = FIELD_MASK + ",places.websiteUri"
        deja_fiche = self.ajouter("fiche", vu_le="2099-01-05")
        avec_site = self.ajouter(vu_le="2099-01-04")
        facebook = self.ajouter(vu_le="2099-01-03", a_web=1, liens='["https://facebook.com/nuages"]')
        self.ajouter(vu_le="2099-01-06", a_web=1, web="https://nuages.invalid")  # site connu : aucun appel
        absent = self.ajouter(vu_le="2099-01-02")
        self.reponses = [
            {"places": [self.place(f"Nuages {deja_fiche}")]},
            {"places": [{**self.place(f"Nuages {avec_site}"), "websiteUri": "https://nuages-site.invalid/"}]},
            {"places": [{**self.place(f"Nuages {facebook}"), "websiteUri": "https://www.facebook.com/nuages"}]},
            {"places": []},
        ]

        def http(url, data, headers):
            self.assertEqual(headers["X-Goog-FieldMask"], self.masque)
            self.appeles.append(json.loads(data)["textQuery"])
            return json.dumps(self.reponses.pop(0)).encode()
        self.http.side_effect = http
        code, obj, err = self.lancer("--sans-site", "--appels-max", "20")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.appeles, [f"Nuages {i} {i} Rue fictive"
                                        for i in (deja_fiche, avec_site, facebook, absent)])
        self.assertEqual((obj["appels"], obj["tarif"]), (4, "text_enterprise"))
        self.assertEqual(obj["quota"], {"jour": 4, "mois": 4, "max_jour": 32, "max_mois": 990})
        self.assertEqual([(c["nom"], c["couleur"]) for c in obj["constats"]], [
            (f"Nuages {deja_fiche}", "jaune"), (f"Nuages {facebook}", "jaune"),
            (f"Nuages {absent}", "rouge")])
        jaune = obj["constats"][0]
        self.assertIn("sans site web à elle", jaune["raisons"][0])
        self.assertNotIn("Rien trouvé", " ".join(jaune["raisons"]))
        self.assertEqual(parse_qs(urlparse(jaune["a_verifier"]["url"]).query)["query_place_id"],
                         ["fiche-fictive"])
        # Aucun détail Google n'est gardé, et rien n'est revérifié ensuite.
        self.assertNotIn("nuages-site", "\n".join(self.conn.iterdump()))
        code, obj, _ = self.lancer("--sans-site", "--appels-max", "20")
        self.assertEqual((code, obj["appels"], obj["trouves"]), (0, 0, 0))

    def test_sans_site_bloque_a_32_par_jour(self):
        for _ in range(40):
            self.ajouter()
        self.http.side_effect = lambda *a: self.appeles.append(1) or b'{"places": []}'
        code, obj, err = self.lancer("--sans-site", "--nombre", "40", "--appels-max", "40")
        self.assertEqual((code, len(self.appeles), obj["appels"]), (1, 32, 32))
        self.assertIn("plafond quotidien de 32", err)

    def test_plafond_appels_et_ferme_exclu(self):
        for _ in range(4):
            self.ajouter()
        self.reponses = [{"places": [self.place("Nuages 1", ferme=True)]}, {"places": []}]
        code, obj, err = self.lancer("--appels-max", "2")
        self.assertEqual((code, obj["trouves"], len(self.appeles)), (0, 1, 2))
        self.assertEqual(self.conn.execute("SELECT couleur, statut FROM verifications WHERE commerce_id=1").fetchone(),
                         ("ferme", "exclu"))
        self.assertNotIn("Nuages 1", json.dumps(obj))

    def test_quota_arret_resultats_partiels_et_json_pur(self):
        self.cfg["quota"]["text_pro"].update(max_jour=1, alerte_mois=1)
        self.config_path.write_text(json.dumps(self.cfg), encoding="utf-8")
        self.ajouter("orange", a_web=1)
        self.ajouter()
        self.ajouter()
        self.reponses = [{"places": []}]
        code, obj, err = self.lancer("--appels-max", "40")
        self.assertEqual((code, obj["trouves"], len(self.appeles)), (1, 2, 1))
        self.assertEqual([c["couleur"] for c in obj["constats"]], ["rouge", "orange"])
        self.assertIn("Alerte quota", err)
        self.assertIn("épuisé", err)
        self.assertIn("Résultats déjà validés conservés", err)
        self.assertEqual(obj["quota"]["jour"], 1)
        self.assertEqual([r[0] for r in self.sortis()], [1, 2])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM verifications").fetchone()[0], 2)

    def test_google_erreur_ne_devient_pas_rouge_et_garde_partiels(self):
        self.ajouter("rouge")
        self.ajouter()
        self.ajouter()
        self.reponses = [{"places": []}, {"error": {"code": 403, "message": CLE}}]
        code, obj, err = self.lancer("--appels-max", "40")
        self.assertEqual((code, obj["trouves"], len(self.appeles)), (1, 2, 2))
        self.assertIn("403", err)
        self.assertEqual(obj["quota"]["jour"], 2)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM verifications").fetchone()[0], 2)

    def test_texte_constat_et_champs_absents(self):
        self.ajouter("rouge", nom="", adresse="", type="type_inconnu")
        code, out, err = self.lancer(json_=False)
        self.assertEqual((code, err), (0, ""))
        for attendu in ("CONSTAT 1/5", "Lieu", "Quartier", "Activité", "Contacts", "Pourquoi",
                        "Pages vues", "À vérifier", "recherche à faire", "type_inconnu", ABSENT, DATE):
            self.assertIn(attendu, out)
        self.assertEqual(out.rstrip().splitlines()[-1], ATTRIBUTION)

    def test_echec_affichage_ne_marque_pas_deja_vu(self):
        ident = self.ajouter("rouge")

        class SortieEnPanne(io.StringIO):
            def flush(self):
                raise OSError("affichage fictif impossible")

        for json_ in (False, True):
            with self.subTest(json=json_):
                code, _, err = self.lancer(json_=json_, sortie=SortieEnPanne())
                self.assertEqual(code, 1)
                self.assertIn("Erreur", err)
                self.assertEqual(self.sortis(), [])
        _, obj, _ = self.lancer()
        self.assertEqual(obj["trouves"], 1)
        self.assertEqual([r[0] for r in self.sortis()], [ident])

    def test_nombre_zero_et_arguments_invalides(self):
        self.ajouter()
        code, obj, err = self.lancer("--nombre", "0", "--appels-max", "40")
        self.assertEqual((code, obj["trouves"], err), (0, 0, ""))
        for option in ("--nombre", "--appels-max"):
            for valeur in ("-1", "invalide"):
                with self.subTest(option=option, valeur=valeur):
                    code, out, err = self.lancer(option, valeur, json_=False)
                    self.assertEqual((code, out), (2, ""))
                    self.assertIn("Erreur", err)
        self.cle.assert_not_called()
        self.http.assert_not_called()
