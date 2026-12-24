"""CLI locale : sources indépendantes, vérifications et exports de prospects."""

import argparse
import csv
import getpass
import json
import os
import re
import sqlite3
import ssl
import sys
import urllib.request
from contextlib import redirect_stdout
from datetime import date
from pathlib import Path

from tsa.chaines import ids_chaines
from tsa.classement import classer, site_connu
from tsa.config import base_par_defaut, load_config
from tsa.constat import (rediger, rediger_site, selectionner, selectionner_sites,
                         texte as texte_constats)
from tsa.db import (connect, lire_site, save_constats, save_site, save_verification,
                    upsert_commerce)
from tsa.fusion import fusionner
from tsa.google import ErreurGoogle, charger_cle, chercher, meilleur_match
from tsa.google_cloud import DOSSIER, ErreurCloud, acces_present, consommation
from tsa.lieux import est_perimetre_montreal, langue, lieu_connu, trouver_lieu
from tsa.metiers import METIERS, TOUS, memoriser, rechercher
from tsa.notifier import notifier as notifier_macos
from tsa.osm import fetch_commerces, fetch_segments
from tsa.quota import QuotaEpuise, QuotaGuard
from tsa.site import FILTRES, HorsLigne, analyser, correspond
from tsa.texte import normaliser
from tsa.ville import lire_ville, telecharger_ville


_SSL_CONTEXT = ssl.create_default_context()
if _SSL_CONTEXT.cert_store_stats()["x509_ca"] == 0 and Path("/etc/ssl/cert.pem").exists():
    _SSL_CONTEXT.load_verify_locations(cafile="/etc/ssl/cert.pem")


ATTRIBUTION = (
    "Sources : © les contributeurs d'OpenStreetMap (ODbL) · "
    "Ville de Montréal (CC-BY 4.0) · Google Maps"
)
ATTRIBUTION_MONDE = "Sources : © les contributeurs d'OpenStreetMap (ODbL) · Google Maps"
_ICONES = {"rouge": "🔴", "orange": "🟠", "jaune": "🟡", "fiche": "✅fiche"}
# Le noyau a un périmètre fixe. Une bbox seule accepterait aussi des zones
# de la Rive-Sud/Rive-Nord : limiter les noms aux municipalités/arrondissements
# autorisés, puis exiger leur véritable boundary OSM avant tout import.
_ZONES_AUTORISEES = {normaliser(nom) for nom in (
    "Laval", "Montréal", "Baie-D'Urfé", "Beaconsfield", "Côte-Saint-Luc",
    "Dollard-des-Ormeaux", "Dorval", "Hampstead", "Kirkland", "L'Île-Dorval",
    "Montréal-Est", "Montréal-Ouest", "Mont-Royal", "Pointe-Claire",
    "Sainte-Anne-de-Bellevue", "Senneville", "Westmount",
    "Ahuntsic-Cartierville", "Anjou", "Côte-des-Neiges–Notre-Dame-de-Grâce",
    "L'Île-Bizard–Sainte-Geneviève", "Lachine", "LaSalle",
    "Le Plateau-Mont-Royal", "Le Sud-Ouest", "Mercier–Hochelaga-Maisonneuve",
    "Montréal-Nord", "Outremont", "Pierrefonds-Roxboro",
    "Rivière-des-Prairies–Pointe-aux-Trembles", "Rosemont–La Petite-Patrie",
    "Saint-Laurent", "Saint-Léonard", "Verdun", "Ville-Marie",
    "Villeray–Saint-Michel–Parc-Extension",
)}


class _ErreurCli(Exception):
    """Diagnostic français contrôlé, sans détail brut du transport."""


class _ArgumentParser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, add_help=False, **kwargs)
        self._positionals.title = "arguments"
        self._optionals.title = "options"
        self.add_argument("-h", "--help", action="help", help="afficher cette aide et quitter")

    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(2, "Erreur : arguments invalides ou manquants. Consultez --help.\n")


def _limite(value):
    try:
        nombre = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("la limite doit être un entier positif ou nul") from None
    if nombre < 0:
        raise argparse.ArgumentTypeError("la limite doit être positive ou nulle")
    return nombre


def _filtres(value):
    """Lire « sans » ou « http,telephone » ; l'ordre et les doublons ne comptent pas."""
    noms = sorted({nom.strip() for nom in value.split(",") if nom.strip()})
    if not noms or not set(noms) <= {"sans", *FILTRES} or ("sans" in noms and len(noms) > 1):
        raise argparse.ArgumentTypeError("filtre de site inconnu ou incompatible")
    return tuple(noms)


def _parser():
    parser = _ArgumentParser(prog="tsa", description="Prospection locale : Montréal et Laval, ou toute ville d'OSM.")
    commandes = parser.add_subparsers(dest="commande", required=True,
                                     title="commandes", metavar="COMMANDE")
    importer = commandes.add_parser("importer", help="importer OSM, et la Ville pour Montréal")
    verifier = commandes.add_parser("verifier", help="vérifier les commerces sans vérification Google")
    chercher_parser = commandes.add_parser("chercher", help="lister ou exporter les prospects vérifiés")
    constat = commandes.add_parser("constat", help="présenter des commerces et les raisons de leur sélection")
    for commande in (importer, verifier, chercher_parser, constat):
        commande.add_argument("--zone", metavar="ZONE",
                              help="nom administratif exact dans OSM ; quartier facultatif avec --ville")
        commande.add_argument("--ville", metavar="VILLE",
                              help="ville hors Montréal/Laval, avec son pays : « Barcelone, Espagne »")
    verifier.add_argument("--limite", type=_limite, default=20, metavar="N",
                          help="nombre maximal de vérifications (défaut : 20)")
    verifier.add_argument("--dry-run", action="store_true",
                          help="afficher la prévision sans appel, réservation ni clé")
    chercher_parser.add_argument("--couleur", choices=("rouge", "orange", "jaune", "fiche"),
                                 help="classement à afficher (défaut : rouge et orange)")
    chercher_parser.add_argument("--type", metavar="TYPE", help="filtrer le type stocké exact")
    chercher_parser.add_argument("--csv", action="store_true", help="exporter dans exports/<zone>-<date>.csv")
    constat.add_argument("--nombre", type=_limite, default=5, metavar="N",
                         help="nombre de constats demandés (défaut : 5)")
    constat.add_argument("--type", metavar="TYPE", help="filtrer le type stocké exact")
    constat.add_argument("--appels-max", type=_limite, default=0, metavar="N",
                         help="plafond de nouveaux appels Google (défaut : 0, aucune clé lue)")
    constat.add_argument("--sans-site", action="store_true",
                         help="retenir aussi les fiches Google sans site web (tarif Enterprise, 32 par jour)")
    constat.add_argument("--site-faible", action="store_true",
                         help="retenir les commerces dont le site a des défauts visibles (sans Google)")
    constat.add_argument("--sites-max", type=_limite, default=40, metavar="N",
                         help="nombre maximal de sites visités avec --site-faible (défaut : 40)")
    constat.add_argument("--deja-vus", action="store_true", help="inclure les commerces déjà présentés")
    constat.add_argument("--json", action="store_true", help="écrire uniquement l'objet JSON sur stdout")
    metier = commandes.add_parser("metier", help="trouver des métiers haut de gamme sans site web")
    metier.add_argument("metier", choices=(TOUS, *METIERS), metavar="METIER",
                        help=f"{TOUS} (tous à la fois), " + ", ".join(METIERS))
    metier.add_argument("--zone", metavar="ZONE",
                        help="quartier, « Laval » ou « Montréal » pour toute l'île, secteur par secteur")
    metier.add_argument("--ville", metavar="VILLE", help="autre ville, avec son pays : « Barcelone, Espagne »")
    metier.add_argument("--requete", metavar="TEXTE",
                        help="mots à chercher dans la langue locale, à la place de ceux du métier")
    metier.add_argument("--nombre", type=_limite, default=5, metavar="N",
                        help="nombre de constats demandés (défaut : 5)")
    metier.add_argument("--appels-max", type=_limite, default=5, metavar="N",
                        help="plafond de recherches Google, 20 fiches chacune (défaut : 5)")
    metier.add_argument("--site-faible", action="store_true",
                        help="retenir ceux dont le site a des défauts visibles, au lieu de ceux sans site")
    metier.add_argument("--sites-max", type=_limite, default=40, metavar="N",
                        help="nombre maximal de sites visités avec --site-faible (défaut : 40)")
    metier.add_argument("--deja-vus", action="store_true", help="refaire les recherches et montrer les déjà vus")
    metier.add_argument("--json", action="store_true", help="écrire uniquement l'objet JSON sur stdout")
    for commande in (constat, metier):
        commande.add_argument("--site", type=_filtres, default=(), metavar="FILTRE[,FILTRE]",
                              help="sans : n'a pas de site ; " + " ; ".join(
                                  f"{nom} : {sens}" for nom, sens in FILTRES.items()))
    commandes.add_parser("cle", help="enregistrer sa propre clé Google Places sur cet ordinateur")
    quota = commandes.add_parser("quota", help="afficher la consommation et les plafonds text_pro")
    quota.add_argument("--google", action="store_true",
                       help="lire aussi la consommation réelle dans Google Cloud (lecture seule)")
    return parser


def _http(url, data, headers):
    """Transport urllib sans journalisation ; GET si data est None, sinon POST."""
    request = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(request, timeout=60, context=_SSL_CONTEXT) as response:
        return response.read()


def _attribution(lieu):
    return ATTRIBUTION if lieu is None else ATTRIBUTION_MONDE


def _lieu(conn, args, cfg, http):
    """Lieu demandé par --ville, ou None pour le parcours Montréal/Laval."""
    if "," not in args.ville:
        raise _ErreurCli("Préciser le pays : --ville \"Barcelone, Espagne\".")
    if args.commande != "importer":
        lieu = lieu_connu(conn, args.ville, args.zone)
        if lieu is None:
            raise _ErreurCli("Ville ou quartier pas encore importé : lancer importer d'abord.")
        return lieu
    try:
        lieu = trouver_lieu(conn, args.ville, args.zone, cfg, http)
    except OSError:
        raise _ErreurCli("Nominatim : connexion impossible.") from None
    except ValueError:
        raise _ErreurCli("Lieu introuvable dans OSM, ou sans limite administrative. "
                         "Vérifier le nom, ou essayer la ville entière.") from None
    if est_perimetre_montreal(lieu):
        raise _ErreurCli("Pour Montréal et Laval, utiliser --zone sans --ville.")
    print(f"Lieu trouvé : {lieu['zone']}")
    return lieu


def _afficher_quota(guard):
    etat = guard.etat()
    print(f"Quota {guard.sku} : jour {etat['jour']}/{etat['max_jour']} · "
          f"mois {etat['mois']}/{etat['max_mois']}")


def _afficher_google_cloud(guard, http):
    try:
        reel = consommation(http)
    except ErreurCloud as exc:
        raise _ErreurCli(f"Google Cloud : {exc}") from None
    jour_local, mois_local = guard.total()
    print(f"Google Cloud, projet {reel['projet']} : jour {reel['text_jour']} · "
          f"mois {reel['text_mois']} recherche(s) Text Search")
    for ligne in reel["lignes"]:
        print(f"- {ligne['service']} · {ligne['methode']} : "
              f"jour {ligne['jour']} · mois {ligne['mois']}")
    if not reel["lignes"]:
        print("Aucun appel Google Places vu ce mois-ci dans ce projet.")
    if reel["text_mois"] > mois_local or reel["text_jour"] > jour_local:
        print("⚠️ Google compte plus d'appels que le tracker : la clé sert peut-être ailleurs. "
              "Le plafond local ne voit pas ces appels.")
    print("Requêtes comptées par Google, avec environ 5 minutes de retard ; ce n'est pas la facture.")


def _afficher_commerce(commerce, couleur):
    print(f"{_ICONES[couleur]} {commerce['nom']} — {commerce['adresse']} "
          f"· {commerce['type']} · {commerce['source']}")


def _importer(conn, zone, cfg, http, db_path, lieu=None):
    if lieu is None and normaliser(zone) not in _ZONES_AUTORISEES:
        raise _ErreurCli("Zone introuvable ou hors périmètre Montréal/Laval. "
                         "Les noms administratifs exacts viennent d'OSM.")
    reponses_osm = {}

    def http_osm(url, data, headers):
        # fetch_commerces revalide lui-même la boundary. Réutiliser sa réponse
        # dans cet import évite une deuxième requête identique à Overpass.
        requete = (url, data)
        if requete not in reponses_osm:
            reponses_osm[requete] = http(url, data, headers)
        return reponses_osm[requete]

    try:
        segments = fetch_segments(zone, cfg, http_osm)
        if not segments:
            raise _ErreurCli("OSM : limite administrative vide, import annulé.")
        osm = fetch_commerces(zone, cfg, http_osm)
    except ValueError:
        raise _ErreurCli("OSM : zone introuvable ou réponse invalide. "
                         "Les noms administratifs exacts viennent d'OSM.") from None
    except RuntimeError as exc:
        # Les diagnostics Overpass sont construits par le module, sans réponse brute.
        conseil = " Réessayer plus tard, ou préciser un quartier avec --zone si la zone est grande." if lieu else ""
        raise _ErreurCli(f"OSM : {exc}{conseil}") from None
    ville = []
    if lieu is None and normaliser(zone) != normaliser("Laval"):
        cache = Path(db_path).parent / "ville_businesses.csv"
        try:
            chemin = telecharger_ville(cfg, dest=cache, http=http)
            ville = lire_ville(chemin, cfg["ville_types"], segments, zone)
        except (OSError, ValueError, csv.Error):
            raise _ErreurCli("Import Ville impossible : téléchargement ou CSV invalide.") from None
    commerces = fusionner(osm, ville, distance_m=cfg["match"]["distance_m"],
                          sim_min=cfg["match"]["sim_min"])
    # Aucun upsert avant la réussite de toutes les sources requises.
    for commerce in commerces:
        upsert_commerce(conn, commerce)
    print(f"Import terminé — OSM : {sum(c['source'] == 'osm' for c in commerces)} · "
          f"Ville : {sum(c['source'] == 'ville' for c in commerces)}")


def _sans_chaines(conn, lignes, exclus=None):
    """Retirer chaînes et franchises, en annonçant combien."""
    exclus = ids_chaines(conn) if exclus is None else exclus
    gardes = [ligne for ligne in lignes if ligne["id"] not in exclus]
    if len(gardes) < len(lignes):
        print(f"Chaînes et franchises exclues : {len(lignes) - len(gardes)}.")
    return gardes


def _enregistrer_cle(demander=getpass.getpass, dossier=None):
    """Saisie masquée, puis fichier lisible par cet utilisateur seulement."""
    try:
        cle = demander("Colle ta clé Google Places (rien ne s'affiche), puis Entrée : ").strip()
    except (EOFError, KeyboardInterrupt):
        cle = ""
    if not re.fullmatch(r"[A-Za-z0-9_-]{20,}", cle):
        raise _ErreurCli("clé vide ou invalide, rien n'a été enregistré.")
    dossier = Path(dossier or DOSSIER)
    dossier.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(dossier / ".env", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fichier:
        os.fchmod(fd, 0o600)
        fichier.write(f"GOOGLE_PLACES_API_KEY={cle}\n")
    print("Clé enregistrée sur cet ordinateur seulement.")
    return 0


def _cle_google():
    try:
        return charger_cle()
    except RuntimeError:
        raise _ErreurCli("clé Google absente") from None


def _preparer_google(guard, http):
    """Clé Places, après alignement du compteur sur le compte réel de Google.

    Sans fichier d'accès, le compteur local suffit. Avec un accès illisible,
    aucun appel : mieux vaut s'arrêter que dépasser le gratuit sans le voir.
    """
    cle = _cle_google()
    if acces_present():
        try:
            reel = consommation(http)
        except ErreurCloud as exc:
            raise _ErreurCli(f"Google Cloud : {exc} Aucune recherche lancée, par prudence.") from None
        if guard.aligner(reel["text_jour"], reel["text_mois"]):
            print("⚠️ Google compte plus d'appels que le tracker : compteur remonté au compte de Google. "
                  "La clé sert peut-être ailleurs.", file=sys.stderr)
    return cle


def _verifier_commerce(conn, commerce, cfg, http, guard, cle, lieu=None):
    """Vérifier et valider immédiatement les seuls champs Google autorisés."""
    places = chercher(commerce, cle, guard, http, lieu)
    place = meilleur_match(commerce, places, cfg["match"])
    avec_site = guard.sku == "text_enterprise"
    couleur, statut, place_id = classer(commerce, place, avec_site)
    save_verification(conn, commerce["id"], place_id, couleur, statut, avec_site)
    return couleur, statut


def _verifier(conn, args, cfg, http, guard, lieu=None):
    lignes = conn.execute("""
        SELECT c.* FROM commerces c
        WHERE c.zone = ? AND NOT EXISTS (
            SELECT 1 FROM verifications v WHERE v.commerce_id = c.id
        ) ORDER BY c.id
    """, (args.zone,)).fetchall()
    # Exclure avant la limite : une chaîne ne consomme jamais le quota.
    commerces = _sans_chaines(conn, lignes)[:args.limite]
    print(f"Prévision : {len(commerces)} appel(s) text_pro.")
    _afficher_quota(guard)
    fermes = 0
    try:
        if args.dry_run or not commerces:
            return 0
        cle = _preparer_google(guard, http)
        for row in commerces:
            commerce = dict(row)
            try:
                couleur, statut = _verifier_commerce(conn, commerce, cfg, http, guard, cle, lieu)
            except (QuotaEpuise, ErreurGoogle) as exc:
                print(f"Arrêt du lot : {exc} Résultats déjà validés conservés.", file=sys.stderr)
                return 1
            if statut == "ok" and couleur != "ferme":
                _afficher_commerce(commerce, couleur)
            else:
                fermes += 1
        return 0
    finally:
        if fermes:
            print(f"⛔fermé : {fermes} commerce(s) exclu(s).")
        print(_attribution(lieu))


def _constater(conn, args, cfg, http, guard, lieu=None):
    exclus = ids_chaines(conn)
    code = appels = 0
    retenues = ("rouge", "jaune") if args.sans_site else ("rouge", "orange")
    # QuotaGuard annonce lui-même ses alertes : aucune annonce sur stdout,
    # qui doit rester un unique objet lorsque --json est demandé.
    with redirect_stdout(sys.stderr):
        candidats = _sans_chaines(conn, selectionner(
            conn, args.zone, args.type, args.deja_vus, sans_site=args.sans_site), exclus)
        trouves = len(candidats)
        if trouves < args.nombre and args.appels_max:
            a_verifier = _sans_chaines(conn, selectionner(
                conn, args.zone, args.type, args.deja_vus, non_verifies=True,
                sans_site=args.sans_site), exclus)
            depart = None
            try:
                if a_verifier:
                    cle = _preparer_google(guard, http)
                depart = guard.total()[1]
                for row in a_verifier[:args.appels_max]:
                    couleur, statut = _verifier_commerce(conn, dict(row), cfg, http, guard, cle, lieu)
                    if statut == "ok" and couleur in retenues:
                        trouves += 1
                    if trouves >= args.nombre:
                        break
            except (QuotaEpuise, ErreurGoogle, _ErreurCli) as exc:
                print(f"Arrêt du lot : {exc} Résultats déjà validés conservés.")
                code = 1
            if depart is not None:
                appels = guard.total()[1] - depart
            candidats = [c for c in selectionner(conn, args.zone, args.type, args.deja_vus, sans_site=args.sans_site)
                         if c["id"] not in exclus]
    candidats = candidats[:args.nombre]
    resultat = {"demandes": args.nombre, "trouves": len(candidats),
                "constats": [rediger(c) for c in candidats], "appels": appels,
                "tarif": guard.sku, "quota": guard.etat(),
                "attribution": _attribution(lieu)}
    print(json.dumps(resultat, ensure_ascii=False) if args.json else texte_constats(resultat))
    # Une écriture différée peut encore échouer (tube fermé, disque plein).
    # Ne marquer aucun commerce avant que la sortie complète ait été vidée.
    sys.stdout.flush()
    save_constats(conn, (c["id"] for c in candidats))
    return code


def _metier(conn, args, http, guard):
    """Constats par métier : même forme que « constat », rien de Google n'est gardé."""
    if args.ville and "," not in args.ville:
        raise _ErreurCli("Préciser le pays : --ville \"Barcelone, Espagne\".")
    if args.requete and args.metier == TOUS:
        raise _ErreurCli("--requete s'utilise avec un seul métier.")
    if not args.ville and normaliser(args.zone) not in _ZONES_AUTORISEES:
        raise _ErreurCli("Zone hors Montréal/Laval : utiliser --ville avec le pays.")
    lieu = lieu_connu(conn, args.ville, args.zone) if args.ville else None
    code, bilan = 0, {}
    with redirect_stdout(sys.stderr):
        cle = _preparer_google(guard, http)
        try:
            rechercher(conn, args.metier, args.zone, args.ville, args.nombre, args.appels_max, cle,
                       guard, http, langue=langue(lieu["code_pays"]) if lieu else "fr",
                       requete=args.requete, deja_vus=args.deja_vus, bilan=bilan,
                       juger=analyser if args.site else None, sites_max=args.sites_max,
                       filtres=args.site)
        except (QuotaEpuise, ErreurGoogle, HorsLigne) as exc:
            print(f"Arrêt du lot : {exc} Résultats déjà trouvés conservés.")
            code = 1
        print(f"{bilan['examines']} fiche(s) examinée(s) : {bilan['avec_site']} avec un site, "
              f"{bilan['chaines']} bannière(s) écartée(s) en plus.")
    resultat = {"demandes": args.nombre, "trouves": len(bilan["trouves"]),
                "constats": list(bilan["trouves"].values()), "appels": bilan["appels"],
                "examines": bilan["examines"], "avec_site": bilan["avec_site"],
                "tarif": guard.sku, "quota": guard.etat(), "attribution": "Source : Google Maps"}
    if args.site:
        resultat.update(sites_visites=bilan["sites_visites"], non_juges=bilan["non_juges"])
    print(json.dumps(resultat, ensure_ascii=False) if args.json else texte_constats(resultat))
    sys.stdout.flush()
    memoriser(conn, bilan)
    return code


def _constater_sites(conn, args, guard, lieu=None):
    """Visiter les sites connus d'OSM ; ni clé, ni appel Google."""
    if args.sans_site or args.appels_max:
        raise _ErreurCli("Un filtre sur le site ne va ni avec --sans-site ni avec --appels-max.")
    trouves, code, visites, non_juges = [], 0, 0, 0
    with redirect_stdout(sys.stderr):
        candidats = _sans_chaines(conn, selectionner_sites(
            conn, args.zone, args.type, args.deja_vus))
        for row in candidats:
            if len(trouves) >= args.nombre:
                break
            url = site_connu(row)
            analyse = lire_site(conn, row["id"], url)
            if analyse is None:
                if visites >= args.sites_max:
                    continue
                visites += 1
                try:
                    analyse = save_site(conn, row["id"], url, analyser(url))
                except HorsLigne as exc:
                    print(f"Arrêt du lot : {exc} Résultats déjà validés conservés.")
                    code = 1
                    break
            non_juges += analyse["statut"] == "non_juge"
            if correspond(analyse, args.site):
                trouves.append((row, analyse))
    trouves.sort(key=lambda t: -t[1]["score"])
    resultat = {"demandes": args.nombre, "trouves": len(trouves),
                "constats": [rediger_site(row, analyse) for row, analyse in trouves], "appels": 0,
                "tarif": guard.sku, "quota": guard.etat(), "attribution": _attribution(lieu),
                "sites_visites": visites, "non_juges": non_juges}
    print(json.dumps(resultat, ensure_ascii=False) if args.json else texte_constats(resultat))
    sys.stdout.flush()
    save_constats(conn, (row["id"] for row, _ in trouves))
    return code


def _chercher(conn, args, lieu, exports):
    couleurs = [args.couleur] if args.couleur else ["rouge", "orange"]
    sql = """
        SELECT c.id, c.nom, c.adresse, c.type, v.couleur, c.web, c.source
        FROM commerces c JOIN verifications v ON v.commerce_id = c.id
        WHERE c.zone = ? AND v.statut = 'ok' AND v.couleur IN ({})
          AND c.source IN ('osm', 'ville')
    """.format(",".join("?" for _ in couleurs))
    params = [args.zone, *couleurs]
    if args.type is not None:
        sql += " AND c.type = ?"
        params.append(args.type)
    sql += " ORDER BY c.type, c.nom, c.id"
    commerces = _sans_chaines(conn, conn.execute(sql, params).fetchall())
    try:
        print(f"{len(commerces)} résultat(s).")
        for commerce in commerces:
            _afficher_commerce(commerce, commerce["couleur"])
        if args.csv:
            zone = re.sub(r"[^\w-]+", "-", args.zone, flags=re.UNICODE).strip("-_") or "zone"
            chemin = exports / f"{zone}-{date.today().isoformat()}.csv"
            chemin.parent.mkdir(parents=True, exist_ok=True)
            with chemin.open("w", encoding="utf-8", newline="") as fichier:
                writer = csv.writer(fichier)
                writer.writerow(["nom", "adresse", "type", "couleur", "web", "source"])
                writer.writerows(tuple(c)[1:] for c in commerces)
                # Ligne littérale, y compris pour une liste vide.
                fichier.write(_attribution(lieu) + "\n")
            print(f"CSV : {chemin}")
    finally:
        print(_attribution(lieu))


def main(argv=None, *, http=None, db_path=None,
         config_path="config/montreal.json", notifier=None) -> int:
    """Exécuter une commande ; retourner un code sans traceback attendu."""
    conn = None
    try:
        try:
            parser = _parser()
            args = parser.parse_args(argv)
            if args.commande not in ("quota", "cle") and not (args.zone or args.ville):
                parser.error("zone ou ville manquante")
        except SystemExit as exc:
            return int(exc.code)
        if args.commande in ("constat", "metier"):
            if args.site == ("sans",):
                if args.site_faible:
                    raise _ErreurCli("--site sans ne va pas avec --site-faible.")
                # « metier » cherche déjà ceux sans site quand aucun filtre n'est donné.
                args.site, args.sans_site = (), True
            elif args.site_faible:
                args.site = tuple(sorted({*args.site, "faible"}))
        if args.commande == "cle":
            return _enregistrer_cle()
        cfg = load_config(config_path)
        db_path = base_par_defaut() if db_path is None else db_path
        conn = connect(db_path)
        conn.row_factory = sqlite3.Row
        transport = http if http is not None else _http
        lieu = None
        if getattr(args, "ville", None) and args.commande != "metier":
            lieu = _lieu(conn, args, cfg, transport)
            args.zone = lieu["zone"]
            cfg = {**cfg, "relation": lieu["relation"]}
        if args.commande == "importer":
            _importer(conn, args.zone, cfg, transport, db_path, lieu)
        elif args.commande == "chercher":
            _chercher(conn, args, lieu, Path(db_path).parent.parent / "exports")
        else:
            enterprise = args.commande == "metier" or getattr(args, "sans_site", False)
            sku = "text_enterprise" if enterprise else "text_pro"
            guard = QuotaGuard(conn, sku, **cfg["quota"][sku],
                               notifier=notifier if notifier is not None else notifier_macos)
            if args.commande == "quota":
                _afficher_quota(guard)
                _afficher_quota(QuotaGuard(conn, "text_enterprise", **cfg["quota"]["text_enterprise"]))
                if args.google:
                    _afficher_google_cloud(guard, transport)
            elif args.commande == "metier":
                return _metier(conn, args, transport, guard)
            elif args.commande == "constat" and args.site:
                return _constater_sites(conn, args, guard, lieu)
            elif args.commande == "constat":
                return _constater(conn, args, cfg, transport, guard, lieu)
            else:
                return _verifier(conn, args, cfg, transport, guard, lieu)
        return 0
    except _ErreurCli as exc:
        print(f"Erreur : {exc}", file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, TypeError, csv.Error, sqlite3.Error):
        # Ne pas afficher un contexte brut susceptible de contenir des secrets.
        print("Erreur : fichier local, configuration ou données invalides/inaccessibles.", file=sys.stderr)
        return 1
    finally:
        if conn is not None:
            conn.close()
