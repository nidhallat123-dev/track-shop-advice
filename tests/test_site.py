"""Analyse de sites fictifs : aucun réseau, aucune clé."""

import io
import json
import socket
import ssl
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

from tsa import site
from tsa.cli import main
from tsa.db import connect, lire_site, save_site, save_verification, upsert_commerce
from tsa.site import (CertificatInvalide, HorsLigne, Injoignable, NonJuge, Reponse, analyser,
                      est_faible)

ZONE = "Le Plateau-Mont-Royal"
URL = "https://nuages.invalid/"
TEXTE = "Notre clinique vous accueille au cœur du quartier. " * 8
BONNE = ('<html><head><title>Nuages</title><meta name="viewport" content="width=device-width">'
         '<meta name="description" content="Clinique"></head><body>' + TEXTE +
         '<a href="/rdv">Prendre rendez-vous</a><p>© 2015-2026 Nuages</p></body></html>')


def page(corps=BONNE, code=200, **entetes):
    return Reponse(code, {"content-type": "text/html; charset=utf-8", **{
        nom.replace("_", "-"): valeur for nom, valeur in entetes.items()}}, corps.encode(), False)


def web(pages):
    """Transport fictif ; robots.txt absent par défaut."""
    vus = []

    def ouvrir(url):
        vus.append(url)
        reponse = pages.get(url, page("", 404))
        if isinstance(reponse, list):
            reponse = reponse.pop(0)
        if isinstance(reponse, Exception):
            raise reponse
        return reponse
    ouvrir.vus = vus
    return ouvrir


def juger(pages, url=URL):
    return analyser(url, web(pages), annee=2026)


class TestAnalyse(unittest.TestCase):
    def test_bon_site_sans_defaut(self):
        self.assertEqual(juger({URL: page()}),
                         {"statut": "juge", "score": 0, "signaux": [], "codes": [], "url_finale": URL})

    def test_chaque_defaut_de_page(self):
        cas = [
            ('<meta name="viewport" content="width=device-width">', "", 3, "téléphone"),
            ("2015-2026", "2015-2023", 1, "Copyright affiché : 2023"),
            ("2015-2026", "2015-2021", 2, "Copyright affiché : 2021"),
            ("<title>Nuages</title>", "<title> </title>", 1, "titre"),
            ('<meta name="description" content="Clinique">', "", 1, "description"),
            ('<a href="/rdv">Prendre rendez-vous</a>', "<form><textarea></textarea></form>", 1, "rendez-vous"),
        ]
        for avant, apres, score, mot in cas:
            with self.subTest(mot=mot):
                analyse = juger({URL: page(BONNE.replace(avant, apres))})
                self.assertEqual((analyse["statut"], analyse["score"]), ("juge", score))
                self.assertEqual(len(analyse["signaux"]), 1)
                self.assertIn(mot, analyse["signaux"][0])
                self.assertNotIn("n'existe pas", analyse["signaux"][0])
                self.assertEqual(est_faible(analyse), score >= 3)

    def test_petits_defauts_seuls_jamais_faible(self):
        corps = f"<meta name='viewport' content='width=device-width'><p>{TEXTE}</p><p>© 2022 Nuages</p>"
        analyse = juger({URL: page(corps)})
        self.assertEqual((analyse["score"], len(analyse["signaux"])), (2, 5))
        self.assertFalse(est_faible(analyse))
        self.assertTrue(est_faible(juger({URL: page(corps.replace("2022", "2018"))})))

    def test_filtres(self):
        http = "http://nuages.invalid/"
        script = page("<html><script src='app.js'></script><div id='root'></div></html>")
        cas = {
            "mort": juger({URL: page("", 410)}), "certificat": juger({URL: CertificatInvalide()}),
            "http": juger({http: page(), URL: page()}, http),
            "telephone": juger({URL: page(BONNE.replace("viewport", "autre"))}),
            "vieux": juger({URL: page(BONNE.replace("2015-2026", "2023"))}),
            "rendez-vous": juger({URL: page(BONNE.replace("Prendre rendez-vous", "Voir").replace("/rdv", "/x")
                                              + "<textarea></textarea>")}),
            "formulaire": juger({URL: page(BONNE.replace("Prendre rendez-vous", "Voir").replace("/rdv", "/x"))}),
            "reseau": juger({URL: page("", 301, location="https://facebook.com/nuages")}),
        }
        self.assertEqual(set(cas) | {"avec", "faible"}, set(site.FILTRES))
        for nom, analyse in cas.items():
            with self.subTest(nom=nom):
                self.assertEqual([f for f in cas if site.correspond(analyse, (f,))],
                                 ["rendez-vous", nom] if nom == "formulaire" else [nom])
                self.assertTrue(site.correspond(analyse, ("avec", nom)))
                self.assertFalse(site.correspond(analyse, ("mort", "vieux")))
        # Illisible sans navigateur, mais l'absence de HTTPS reste certaine.
        self.assertEqual(juger({http: script, URL: CertificatInvalide()}, http)["codes"], ["http"])
        bloque = juger({URL: page("", 403)})
        self.assertTrue(site.correspond(bloque, ("avec",)))
        self.assertFalse(site.correspond(bloque, ("faible",)))
        self.assertNotIn("Défaut", " ".join(site.raisons(bloque)))

    def test_copyright_prudent(self):
        for pied in ("© 2024 Nuages", "© 2015-<script>new Date().getFullYear()</script>",
                     "Fondée en 1998", "Dre Nuage, DMD, FRCD(C), diplômée en 2009", "(c) 2025 Nuages", "© 2031 Nuages", "Nuages 2026 ©"):
            with self.subTest(pied=pied):
                self.assertEqual(juger({URL: page(BONNE.replace("© 2015-2026 Nuages", pied))})["score"], 0)

    def test_formulaire_accepte_mais_pas_la_recherche(self):
        lien = '<a href="/rdv">Prendre rendez-vous</a>'
        for html, codes in (("<form><input type='email' name='courriel'></form>", ["rendez-vous"]),
                            ("<iframe src='https://form.jotform.com/1'></iframe>", ["rendez-vous"]),
                            ("<iframe src='https://nuages.janeapp.com/'></iframe>", []),
                            ("<form role='search'><input name='mot'></form>", ["rendez-vous", "formulaire"]),
                            ("<form><input type='text' name='s'></form>", ["rendez-vous", "formulaire"])):
            with self.subTest(html=html):
                self.assertEqual(juger({URL: page(BONNE.replace(lien, html))})["codes"], codes)

    def test_page_contact_lue_avant_de_conclure(self):
        contact = URL + "contact"
        accueil = page(BONNE.replace('<a href="/rdv">Prendre rendez-vous</a>',
                                     '<a href="https://autre.invalid/contact">Ailleurs</a>'
                                     '<a href="mailto:a@b.invalid">Contact</a><a href="/contact#bas">Nous joindre</a>'))
        for suite, codes in ((page(TEXTE + "<form><textarea></textarea></form>"), ["rendez-vous"]),
                             (page(TEXTE + "<button>Réserver en ligne</button>"), []),
                             (page(TEXTE), ["rendez-vous", "formulaire"]),
                             (page("", 403), []), (NonJuge("coupé"), []),
                             (page("<div id='root'></div><script src='a.js'></script>"), [])):
            with self.subTest(suite=suite):
                ouvrir = web({URL: accueil, contact: suite})
                self.assertEqual(analyser(URL, ouvrir, 2026)["codes"], codes)
                self.assertEqual([u for u in ouvrir.vus if "robots" not in u], [URL, contact])

    def test_resume_cache_d_une_application_non_juge(self):
        corps = BONNE.replace("<body>", "<body><script type='module' src='/a.js'></script><div id='root'>")
        self.assertEqual(juger({URL: page(corps.replace("Prendre rendez-vous", "Équipe"))})["statut"], "non_juge")

    def test_site_injoignable_apres_un_second_essai(self):
        for echec in (Injoignable("il ne répond pas à temps"), page("", 500), page("", 522)):
            with self.subTest(echec=echec):
                ouvrir = web({"http://nuages.invalid/": echec})
                analyse = analyser("http://nuages.invalid", ouvrir, 2026)
                self.assertEqual((analyse["statut"], analyse["score"]), ("juge", 5))
                self.assertEqual(ouvrir.vus.count("http://nuages.invalid/"), 2)
        self.assertEqual(juger({URL: [page("", 502), page()]})["score"], 0)
        self.assertEqual(juger({URL: page("", 410)})["score"], 5)

    def test_domaine_mort_sans_essai_inutile(self):
        ouvrir = web({URL: Injoignable("son nom de domaine ne répond pas", dns=True)})
        self.assertEqual(analyser(URL, ouvrir, 2026)["score"], 5)
        self.assertEqual(ouvrir.vus.count(URL), 1)

    def test_vieux_lien_mais_site_vivant(self):
        analyse = juger({URL: page()}, URL + "vieux/lien")
        self.assertEqual((analyse["score"], analyse["url_finale"]), (0, URL))

    def test_https(self):
        http = "http://nuages.invalid/"
        for https, score, mot in ((CertificatInvalide(), 3, "pas de HTTPS"),
                                  (Injoignable("la connexion est refusée"), 3, "pas de HTTPS"),
                                  (page(), 1, "n'y mène pas")):
            with self.subTest(mot=mot, https=https):
                analyse = juger({http: page(), URL: https}, http)
                self.assertEqual(analyse["score"], score)
                self.assertIn(mot, analyse["signaux"][0])
        self.assertEqual(juger({http: page(), URL: NonJuge("coupé")}, http)["score"], 0)
        # Une adresse https morte dont la version http marche n'est pas une panne.
        analyse = juger({http: page(), URL: Injoignable("la connexion est refusée")})
        self.assertEqual((analyse["score"], analyse["url_finale"]), (3, http))
        self.assertEqual(juger({URL: CertificatInvalide()})["score"], 4)
        self.assertEqual(juger({http: page("", 301, location=URL), URL: page()}, http)["score"], 0)

    def test_non_juge_jamais_faible(self):
        robots = URL + "robots.txt"
        cas = {
            "401": {URL: page("", 401)}, "403": {URL: page("", 403)}, "429": {URL: page("", 429)},
            "pdf": {URL: page(content_type="application/pdf")},
            "robots": {robots: page("User-agent: *\nDisallow: /", content_type="text/plain"), URL: page()},
            "script": {URL: page("<html><script src='app.js'></script><div id='root'></div></html>")},
            "cloudflare": {URL: page("", 503, server="cloudflare")},
            "coupé": {URL: NonJuge("Connexion coupée par le site.")},
            "boucle": {URL: page("", 302, location=URL)},
        }
        for nom, pages in cas.items():
            with self.subTest(nom=nom):
                analyse = juger(pages)
                self.assertEqual((analyse["statut"], analyse["score"]), ("non_juge", 0))
                self.assertFalse(est_faible(analyse))
        ouvrir = web(cas["robots"])
        analyser(URL, ouvrir, 2026)
        self.assertNotIn(URL, ouvrir.vus)

    def test_redirections_html_et_reseau_social(self):
        suite = "https://nuages.invalid/accueil"
        self.assertEqual(juger({URL: page('<meta http-equiv="refresh" content="0;url=/accueil">'),
                                suite: page()})["url_finale"], suite)
        ouvrir = web({URL: page("", 301, location="https://www.facebook.com/nuages")})
        self.assertEqual(analyser(URL, ouvrir, 2026)["score"], 3)
        self.assertFalse(any("facebook" in url for url in ouvrir.vus))

    def test_adresses_bizarres_jamais_visitees(self):
        for url in ("ftp://nuages.invalid/", "file:///etc/passwd", "https://nuages.invalid:8080/",
                    "https://moi:secret@nuages.invalid/", "http://127.0.0.1/", "http://[::1]/",
                    "http://169.254.169.254/latest"):
            with self.subTest(url=url):
                ouvrir = web({})
                self.assertEqual(analyser(url, ouvrir, 2026)["statut"], "non_juge")
                self.assertEqual(ouvrir.vus, [])
                ouvrir = web({URL: page("", 302, location=url)})
                self.assertEqual(analyser(URL, ouvrir, 2026)["statut"], "non_juge")
                self.assertFalse(any("nuages.invalid/" not in vu for vu in ouvrir.vus))

    def test_hors_ligne_ne_condamne_personne(self):
        with self.assertRaises(HorsLigne):
            juger({URL + "robots.txt": HorsLigne("connexion Internet absente.")})


class TestTransport(unittest.TestCase):
    def test_adresses_internes_refusees(self):
        def resoudre(*adresses):
            return lambda *a, **k: [(0, 0, 0, "", (ip, 443)) for ip in adresses]
        for ip in ("127.0.0.1", "10.0.0.5", "192.168.1.1", "169.254.169.254", "100.64.0.1", "0.0.0.0",
                   "::1", "fe80::1%en0", "fd00::1", "::ffff:127.0.0.1", "64:ff9b::7f00:1", "224.0.0.1"):
            with self.subTest(ip=ip), self.assertRaises(NonJuge):
                site._resoudre("nuages.invalid", 443, resoudre("93.184.216.34", ip))
        self.assertEqual(site._resoudre("nuages.invalid", 443, resoudre("93.184.216.34")), "93.184.216.34")

    def test_domaine_mort_ou_ordinateur_hors_ligne(self):
        def mort(hote, *a, **k):
            if hote != "www.openstreetmap.org":
                raise socket.gaierror(8, "inconnu")
            return []
        with self.assertRaises(Injoignable) as capture:
            site._resoudre("nuages.invalid", 443, mort)
        self.assertTrue(capture.exception.dns)
        with self.assertRaises(HorsLigne):
            site._resoudre("nuages.invalid", 443, Mock(side_effect=socket.gaierror(8, "inconnu")))

    def servir(self, brut):
        """Réponse HTTP brute lue par le vrai transport, sans réseau."""
        prise = Mock()
        prise.makefile.return_value = io.BufferedReader(io.BytesIO(brut))
        with (patch("tsa.site._resoudre", return_value="93.184.216.34"),
              patch("socket.create_connection", return_value=prise) as connexion):
            reponse = site.ouvrir("http://nuages.invalid/a b?q=é")
        self.assertEqual(connexion.call_args.args[0], ("93.184.216.34", 80))
        return reponse, b"".join(appel.args[0] for appel in prise.sendall.call_args_list)

    def test_requete_sobre_et_taille_limitee(self):
        reponse, envoye = self.servir(b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\n\r\n" + b"x" * 3_000_000)
        self.assertEqual((reponse.code, len(reponse.corps), reponse.tronque), (200, 1_000_000, True))
        self.assertTrue(envoye.startswith(b"GET /a%20b?q=%C3%A9 HTTP/1.1\r\nHost: nuages.invalid\r\n"))
        self.assertIn(b"User-Agent: track-shop-advice/0.1", envoye)
        self.assertNotIn(b"Cookie", envoye)

    def test_bombe_compressee_limitee(self):
        import gzip
        corps = gzip.compress(b"0" * 50_000_000)
        reponse, _ = self.servir(b"HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\n\r\n" + corps)
        self.assertEqual((len(reponse.corps), reponse.tronque), (1_000_000, True))

    def test_erreurs_de_connexion(self):
        def certificat(code):
            exc = ssl.SSLCertVerificationError("detail")
            exc.verify_code = code
            return exc
        for erreur, attendue in ((certificat(10), CertificatInvalide), (certificat(62), CertificatInvalide),
                                 (certificat(20), NonJuge), (TimeoutError(), Injoignable),
                                 (ConnectionRefusedError(), Injoignable), (ConnectionResetError(), NonJuge)):
            with (self.subTest(erreur=erreur), patch("tsa.site._resoudre", return_value="93.184.216.34"),
                  patch("socket.create_connection", side_effect=erreur), self.assertRaises(attendue)):
                site.ouvrir(URL)


class TestCommande(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db_path = Path(temp.name) / "tsa.sqlite"
        self.conn = connect(self.db_path)
        self.addCleanup(self.conn.close)
        self.scores, self.codes = {}, {}
        self.analyser = self.patcher("tsa.cli.analyser", side_effect=self.analyse)
        self.cle = self.patcher("tsa.cli.charger_cle", side_effect=AssertionError("clé interdite"))
        self.http = Mock(side_effect=AssertionError("Google interdit"))

    def patcher(self, cible, **kwargs):
        item = patch(cible, **kwargs)
        self.addCleanup(item.stop)
        return item.start()

    def analyse(self, url):
        score = self.scores.get(url, 0)
        if isinstance(score, Exception):
            raise score
        return {"statut": "non_juge" if score is None else "juge", "score": score or 0,
                "signaux": [f"Défaut {score}."] if score else [],
                "codes": self.codes.get(url, []), "url_finale": url}

    def ajouter(self, score, **autres):
        n = self.conn.execute("SELECT COUNT(*) FROM commerces").fetchone()[0] + 1
        url = f"https://nuages{n}.invalid/"
        self.scores[url] = score
        return upsert_commerce(self.conn, {
            "source": "osm", "source_id": f"node/{n}", "nom": f"Nuages {n}", "adresse": f"{n} Rue fictive",
            "zone": ZONE, "type": "dentist", "lat": 45.5, "lon": -73.5, "a_web": 1, "web": url,
            "liens": json.dumps(["https://facebook.com/nuages", url]), "vu_le": f"2099-01-{30 - n:02}",
            **autres})

    def lancer(self, *args, json_=True, base=("--site-faible",)):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["constat", "--zone", ZONE, *base, *(["--json"] if json_ else []), *args],
                        http=self.http, db_path=self.db_path)
        self.cle.assert_not_called()
        self.http.assert_not_called()
        return code, json.loads(out.getvalue()) if json_ and out.getvalue() else out.getvalue(), err.getvalue()

    def visites(self):
        return [appel.args[0] for appel in self.analyser.call_args_list]

    def test_tri_contrat_et_deja_vus(self):
        faible, _, non_juge, pire = (self.ajouter(s) for s in (3, 2, None, 5))
        self.ajouter(5, type="cafe")
        self.ajouter(5, web="", liens='["https://facebook.com/nuages"]')
        ferme = self.ajouter(5)
        save_verification(self.conn, ferme, "x", "ferme", "exclu")
        self.ajouter(5, marque="Chaîne")
        code, obj, _ = self.lancer("--type", "dentist")
        self.assertEqual(code, 0)
        self.assertEqual(set(obj), {"demandes", "trouves", "constats", "appels", "tarif", "quota",
                                    "attribution", "sites_visites", "non_juges"})
        self.assertEqual((obj["trouves"], obj["appels"], obj["sites_visites"], obj["non_juges"]), (2, 0, 4, 1))
        self.assertEqual([c["nom"] for c in obj["constats"]], [f"Nuages {pire}", f"Nuages {faible}"])
        c = obj["constats"][0]
        self.assertEqual((c["couleur"], c["site"], c["score"], c["type"]),
                         ("site_faible", f"https://nuages{pire}.invalid/", 5, "Dentiste"))
        self.assertIn("Défaut 5.", c["raisons"][0])
        self.assertNotIn("Google Maps", json.dumps(c))
        self.assertEqual([p["titre"] for p in c["pages_vues"]], ["OpenStreetMap", "Site du commerce"])
        # Rien n'est revisité, et un commerce présenté ne revient que sur demande.
        self.analyser.reset_mock()
        self.assertEqual(self.lancer("--type", "dentist")[1]["trouves"], 0)
        self.assertEqual(self.lancer("--type", "dentist", "--deja-vus")[1]["trouves"], 2)
        self.assertEqual(self.visites(), [])

    def test_filtre_choisi(self):
        mort, http, les_deux = (self.ajouter(s) for s in (5, 1, 3))
        for ident, codes in ((mort, ["mort"]), (http, ["http"]), (les_deux, ["http", "telephone"])):
            self.codes[f"https://nuages{ident}.invalid/"] = codes
        self.ajouter(None)
        sans = self.ajouter(0, a_web=0, web="", liens="[]")
        save_verification(self.conn, sans, None, "rouge", "ok")

        def noms(filtre):
            code, obj, _ = self.lancer("--deja-vus", base=("--site", filtre))
            self.assertEqual(code, 0)
            return {int(c["nom"].split()[1]) for c in obj["constats"]}
        self.assertEqual(noms("mort"), {mort})
        self.assertEqual(noms("http"), {http, les_deux})
        self.assertEqual(noms("telephone, http"), {les_deux})
        self.assertEqual(noms("avec"), {mort, http, les_deux, 4})
        self.assertEqual(noms("sans"), {sans})
        for base in (("--site", "inconnu"), ("--site", "sans,http"), ("--site", "")):
            with self.subTest(base=base):
                self.assertEqual(self.lancer(base=base)[0], 2)
        self.assertEqual(self.lancer("--site", "sans")[0], 1)

    def test_arret_au_nombre_et_plafond_de_visites(self):
        for score in (3, 0, 3, 3):
            self.ajouter(score)
        code, obj, _ = self.lancer("--nombre", "1")
        self.assertEqual((code, obj["trouves"], obj["sites_visites"]), (0, 1, 1))
        _, obj, _ = self.lancer("--sites-max", "1")
        self.assertEqual((obj["trouves"], obj["sites_visites"]), (0, 1))

    def test_hors_ligne_garde_les_resultats(self):
        self.ajouter(4)
        self.ajouter(HorsLigne("connexion Internet absente."))
        self.ajouter(5)
        code, obj, err = self.lancer()
        self.assertEqual((code, obj["trouves"]), (1, 1))
        self.assertIn("Internet absente", err)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM sites").fetchone()[0], 1)

    def test_texte_et_options_incompatibles(self):
        self.ajouter(3)
        for options in (("--sans-site",), ("--appels-max", "5")):
            code, sortie, err = self.lancer(*options)
            self.assertEqual((code, sortie), (1, ""))
            self.assertIn("Un filtre sur le site ne va ni", err)
        self.assertEqual(self.visites(), [])
        code, sortie, _ = self.lancer(json_=False)
        self.assertEqual(code, 0)
        self.assertIn("Sites visités : 1 · non jugés : 0", sortie)

    def test_memoire_30_jours_pour_la_meme_adresse(self):
        ident = self.ajouter(3)
        save_site(self.conn, ident, URL, self.analyse(f"https://nuages{ident}.invalid/"))
        self.assertEqual(lire_site(self.conn, ident, URL)["score"], 3)
        self.assertIsNone(lire_site(self.conn, ident, "https://autre.invalid/"))
        with self.conn:
            self.conn.execute("UPDATE sites SET analyse_le = '2020-01-01T00:00:00+00:00'")
        self.assertIsNone(lire_site(self.conn, ident, URL))


if __name__ == "__main__":
    unittest.main()
