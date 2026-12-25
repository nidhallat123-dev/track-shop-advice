"""Repérer les défauts visibles d'un site web : page d'accueil, puis page contact au besoin.

Les adresses viennent d'OSM, que n'importe qui peut modifier : elles sont
traitées comme hostiles. Seules des adresses publiques sont contactées, à la
première requête comme à chaque redirection. Un site qui refuse la lecture
automatique n'est jamais contourné ni noté : il est « non jugé ».
"""

import http.client
import ipaddress
import re
import socket
import ssl
import time
import zlib
from collections import namedtuple
from datetime import date
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote, urljoin, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

from tsa.classement import site_propre


SEUIL_FAIBLE = 3
# Filtres au choix ; plusieurs à la fois : le site doit les remplir tous.
FILTRES = {
    "avec": "a un site à lui, bon ou mauvais",
    "faible": "a un site faible, tous défauts confondus",
    "mort": "a un site qui ne s'ouvre pas",
    "http": "a un site sans HTTPS, ou qui reste ouvert en http",
    "certificat": "a un certificat de sécurité invalide",
    "telephone": "a un site non adapté au téléphone",
    "vieux": "affiche un copyright de 3 ans ou plus",
    "rendez-vous": "n'a aucune prise de rendez-vous ni réservation en ligne repérée",
    "formulaire": "n'a en plus aucun formulaire de contact repéré",
    "reseau": "a une adresse de site qui mène à un réseau social",
}
PANNE = 5
# Les défauts à 1 point, seuls, ne rendent jamais un site faible.
_MINEURS_MAX = 2
AGENT = "track-shop-advice"
_DELAI_S = 10
_DUREE_MAX_S = 20
_OCTETS_MAX = 1_000_000
_REDIRECTIONS_MAX = 5
_AGE_COPYRIGHT = 3
_AGE_COPYRIGHT_FORT = 5
_TEXTE_MIN = 200
# Une application peut cacher un résumé pour Google à la place de sa vraie page.
_TEXTE_MIN_APPLICATION = 1500
# Expiré, autosigné ou mauvais nom : un navigateur affiche une alerte. Une chaîne
# incomplète, elle, est souvent réparée par le navigateur : ne rien en conclure.
_CERTIFICAT_REFUSE = {10, 18, 19, 62}
_TEMOIN = "www.openstreetmap.org"

Reponse = namedtuple("Reponse", "code entetes corps tronque")


class HorsLigne(Exception):
    """L'ordinateur n'a plus de réseau : aucun site ne peut être jugé."""


class Injoignable(Exception):
    """Le site ne s'ouvre pas ; dns=True si son nom de domaine ne répond pas."""

    def __init__(self, raison, dns=False):
        super().__init__(raison)
        self.dns = dns


class CertificatInvalide(Exception):
    """Un navigateur afficherait une alerte de sécurité."""


class NonJuge(Exception):
    """Rien ne permet de juger ce site honnêtement."""


def _contexte():
    contexte = ssl.create_default_context()
    if contexte.cert_store_stats()["x509_ca"] == 0 and Path("/etc/ssl/cert.pem").exists():
        contexte.load_verify_locations(cafile="/etc/ssl/cert.pem")
    return contexte


def _publique(adresse) -> bool:
    ip = ipaddress.ip_address(adresse.split("%")[0])
    if ip.version == 6:
        # Une adresse IPv4 privée peut se cacher dans une adresse IPv6.
        interne = ip.ipv4_mapped or ip.sixtofour
        if interne is None and ip in ipaddress.ip_network("64:ff9b::/96"):
            interne = ipaddress.ip_address(int(ip) & 0xFFFFFFFF)
        if interne is not None:
            ip = interne
    return ip.is_global and not ip.is_multicast


def _resoudre(hote, port, resoudre=socket.getaddrinfo) -> str:
    """Première adresse du site ; refus si une seule de ses adresses est interne."""
    try:
        adresses = [info[4][0] for info in resoudre(hote, port, type=socket.SOCK_STREAM)]
    except (OSError, UnicodeError):
        try:
            resoudre(_TEMOIN, 443, type=socket.SOCK_STREAM)
        except OSError:
            raise HorsLigne("connexion Internet absente.") from None
        raise Injoignable("son nom de domaine ne répond pas", dns=True) from None
    if not adresses or not all(_publique(adresse) for adresse in adresses):
        raise NonJuge("Adresse interne ou réservée, non visitée.")
    return adresses[0]


def _decompresser(corps, encodage) -> bytes:
    if encodage in ("", "identity"):
        return corps
    if encodage not in ("gzip", "deflate"):
        raise NonJuge("Page compressée dans un format non pris en charge.")
    try:
        return zlib.decompressobj(47).decompress(corps, _OCTETS_MAX)
    except zlib.error:
        raise NonJuge("Page illisible.") from None


def ouvrir(url) -> Reponse:
    """Une seule requête GET, sans suivre de redirection ni garder de cookie."""
    parties = urlsplit(url)
    port = parties.port or (443 if parties.scheme == "https" else 80)
    ip = _resoudre(parties.hostname, port)
    connexion = http.client.HTTPConnection(parties.hostname, port, timeout=_DELAI_S)
    fin = time.monotonic() + _DUREE_MAX_S
    try:
        # Se connecter à l'adresse déjà vérifiée : une seconde résolution
        # pourrait rendre une adresse interne.
        connexion.sock = socket.create_connection((ip, port), timeout=_DELAI_S)
        if parties.scheme == "https":
            connexion.sock = _contexte().wrap_socket(connexion.sock, server_hostname=parties.hostname)
        chemin = quote(parties.path or "/", safe="/%:@!$&'()*+,;=~-._")
        if parties.query:
            chemin += "?" + quote(parties.query, safe="/%:@!$&'()*+,;=~-._?")
        connexion.request("GET", chemin, headers={
            "Host": parties.netloc,
            "User-Agent": f"{AGENT}/0.1", "Accept": "text/html,*/*;q=0.5",
            "Accept-Language": "fr-CA,fr;q=0.9,en;q=0.5", "Accept-Encoding": "identity",
            "Connection": "close"})
        reponse = connexion.getresponse()
        corps = bytearray()
        while len(corps) <= _OCTETS_MAX:
            if time.monotonic() > fin:
                raise Injoignable("il ne répond pas à temps")
            bloc = reponse.read1(65536)
            if not bloc:
                break
            corps += bloc
        entetes = {nom.lower(): valeur for nom, valeur in reponse.getheaders()}
        tronque = len(corps) > _OCTETS_MAX
        contenu = _decompresser(bytes(corps[:_OCTETS_MAX]),
                                entetes.get("content-encoding", "").strip().lower())
        return Reponse(reponse.status, entetes, contenu, tronque or len(contenu) >= _OCTETS_MAX)
    except ssl.SSLCertVerificationError as exc:
        if exc.verify_code in _CERTIFICAT_REFUSE:
            raise CertificatInvalide() from None
        raise NonJuge("Certificat de sécurité impossible à vérifier d'ici.") from None
    except TimeoutError:
        raise Injoignable("il ne répond pas à temps") from None
    except ConnectionRefusedError:
        raise Injoignable("la connexion est refusée") from None
    except (OSError, http.client.HTTPException):
        # Coupure ou échec TLS : souvent un filtre anti-robots.
        raise NonJuge("Connexion coupée par le site.") from None
    finally:
        connexion.close()


def _valider(url) -> str:
    """Adresse http(s) ordinaire, sans identifiants ni port inhabituel."""
    try:
        parties = urlsplit(url)
        hote = (parties.hostname or "").encode("idna").decode("ascii")
        port = parties.port
    except (ValueError, UnicodeError):
        raise NonJuge("Adresse de site invalide.") from None
    if (parties.scheme not in ("http", "https") or not hote or parties.username is not None
            or port not in (None, 80, 443)):
        raise NonJuge("Adresse de site non prise en charge.")
    try:
        ipaddress.ip_address(hote.strip("[]"))
        raise NonJuge("Adresse numérique, non visitée.")
    except ValueError:
        pass
    return urlunsplit((parties.scheme, hote + (f":{port}" if port else ""),
                       parties.path or "/", parties.query, ""))


class _Page(HTMLParser):
    """Relever seulement les éléments utiles aux signaux."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.viewport = self.description = self.contact = self.annee_auto = False
        self.application = False
        self.scripts = 0
        self.titre, self.textes, self.actions = [], [], []
        self.liens = []
        self.rafraichir = None
        self._ignore = self._titre = self._action = 0
        self._champs = None

    def handle_starttag(self, tag, attrs):
        attrs = {nom: valeur or "" for nom, valeur in attrs}
        self.application |= attrs.get("id") in ("root", "app")
        if tag in ("script", "style", "template"):
            self._ignore += 1
            self.scripts += tag == "script"
        elif tag == "title":
            self._titre += 1
        elif tag == "meta":
            nom, contenu = attrs.get("name", "").lower(), attrs.get("content", "").strip()
            self.viewport |= nom == "viewport" and bool(contenu)
            self.description |= nom == "description" and bool(contenu)
            if attrs.get("http-equiv", "").lower() == "refresh":
                cible = re.search(r"url\s*=\s*['\"]?([^'\"\s]+)", contenu, re.I)
                self.rafraichir = cible.group(1) if cible else self.rafraichir
        elif tag in ("a", "button"):
            self._action += 1
            self.actions.append(" " + attrs.get("href", "") + " " + attrs.get("aria-label", "") + " ")
            if attrs.get("href"):
                self.liens.append([attrs["href"], attrs.get("aria-label", "")])
        elif tag == "iframe":
            self.actions.append(" " + attrs.get("src", "") + " ")
        elif tag == "form":
            self._champs = attrs.get("role", "").lower() != "search"
        elif tag == "textarea" or (tag == "input" and attrs.get("type", "text").lower() in (
                "text", "email", "tel", "date")):
            # Une simple boîte de recherche n'est pas un formulaire de contact.
            if self._champs is not False and attrs.get("name", "").lower() not in ("s", "q", "search", "query"):
                self.contact = True

    def handle_endtag(self, tag):
        if tag in ("script", "style", "template"):
            self._ignore = max(0, self._ignore - 1)
        elif tag == "title":
            self._titre = max(0, self._titre - 1)
        elif tag in ("a", "button"):
            self._action = max(0, self._action - 1)
        elif tag == "form":
            self._champs = None

    def handle_data(self, data):
        if self._ignore:
            self.annee_auto |= "getFullYear" in data
        elif self._titre:
            self.titre.append(data)
        else:
            self.textes.append(data)
            if self._action:
                self.actions.append(data)
                if self.liens:
                    self.liens[-1][1] += " " + data


_RENDEZ_VOUS = re.compile(
    r"rendez[\s-]*vous|\brdv\b|r[ée]serv|appointment|\bbook(?:ing)?\b|\bcitas?\b|schedul"
    r"|janeapp|gorendezvous|calendly|clinia|opentable|resy\.com|libroreserve|fresha|squareup", re.I)
_FORMULAIRE = re.compile(r"typeform|jotform|docs\.google\.com/forms|forms\.gle", re.I)
_PAGE_CONTACT = re.compile(r"contact|joindre|nous[ -]?[ée]crire", re.I)
_ANNEE = r"(?:19|20)\d\d"
_COPYRIGHT = re.compile(
    rf"(?:{_ANNEE}\s*)?(?:©|\(c\)(?=\s*{_ANNEE})|copyright|tous droits r[ée]serv[ée]s)[^©]{{0,40}}", re.I)


def _texte(corps, type_contenu) -> str:
    declare = (re.search(r"charset=[\"']?([\w-]+)", type_contenu, re.I)
               or re.search(rb"<meta[^>]+charset=[\"']?([\w-]+)", corps[:4096], re.I))
    nom = declare.group(1) if declare else "utf-8"
    try:
        return corps.decode(nom if isinstance(nom, str) else nom.decode("ascii"))
    except (LookupError, UnicodeError):
        return corps.decode("utf-8", "replace")


def _illisible(page, texte) -> bool:
    return bool(page.scripts) and len(texte) < (_TEXTE_MIN_APPLICATION if page.application else _TEXTE_MIN)


def _contact(page, url, visite) -> tuple[bool, bool, str] | None:
    """(rendez-vous, formulaire, pages lues), ou None si rien n'est certain.

    Le formulaire est souvent sur la page contact : la lire avant de conclure.
    """
    def lire(p):
        actions = " ".join(p.actions)
        return bool(_RENDEZ_VOUS.search(actions)), p.contact or bool(_FORMULAIRE.search(actions))
    rdv, formulaire = lire(page)
    if rdv:
        return rdv, formulaire, ""
    hote = urlsplit(url).hostname
    for lien, texte in page.liens:
        try:
            cible = urljoin(url, lien.strip()).split("#")[0]
            interne = cible.startswith("http") and urlsplit(cible).hostname == hote and cible != url
        except ValueError:
            continue
        if not interne or not _PAGE_CONTACT.search(urlsplit(cible).path + " " + texte):
            continue
        try:
            _, reponse, suite = visite.aller(cible)
        except (Injoignable, CertificatInvalide, NonJuge):
            return None
        if suite is None or reponse.tronque or _illisible(suite, " ".join(" ".join(suite.textes).split())):
            return None
        rdv, formulaire_contact = lire(suite)
        return rdv, formulaire or formulaire_contact, "la page d'accueil ni sur la page contact"
    return rdv, formulaire, "la page visitée"


def _signaux_page(page, texte, tronque, annee, contact) -> list[tuple[int, str, str]]:
    signaux = []
    if not page.viewport:
        signaux.append((3, "telephone", "Page non adaptée au téléphone (aucun réglage d'affichage mobile)."))
    # Une année écrite par un script n'est pas visible ici : ne rien conclure.
    if not page.annee_auto and not tronque:
        annees = [int(a) for bloc in _COPYRIGHT.findall(texte)
                  for a in re.findall(rf"(?<!\d){_ANNEE}(?!\d)", bloc) if int(a) <= annee]
        if annees and annee - max(annees) >= _AGE_COPYRIGHT:
            signaux.append((2 if annee - max(annees) >= _AGE_COPYRIGHT_FORT else 1, "vieux",
                            f"Copyright affiché : {max(annees)}."))
    if not "".join(page.titre).strip():
        signaux.append((1, "titre", "Aucun titre de page repéré."))
    if not page.description:
        signaux.append((1, "description", "Aucune description pour Google repérée sur la page visitée."))
    if not tronque and contact and not contact[0]:
        _, formulaire, pages = contact
        signaux.append((1, "rendez-vous", f"Aucune prise de rendez-vous ni réservation repérée sur {pages}."))
        if not formulaire:
            signaux.append((1, "formulaire", f"Aucun formulaire de contact repéré sur {pages}."))
    return signaux


class _Visite:
    """Une visite : robots.txt, redirections et un seul nouvel essai."""

    def __init__(self, ouvrir):
        self.ouvrir = ouvrir
        self.robots = {}
        self.essais = 2

    def _requete(self, url):
        """Retenter une fois un délai ou une erreur 5xx, une seule fois par visite."""
        while True:
            try:
                reponse = self.ouvrir(url)
                if reponse.code < 500:
                    return reponse
                protege = ("cloudflare" in reponse.entetes.get("server", "").lower()
                           and not 520 <= reponse.code <= 526)
                if protege or reponse.entetes.get("cf-mitigated"):
                    raise NonJuge("Le site refuse la lecture automatique.")
                echec = Injoignable(f"il répond par une erreur {reponse.code}")
            except Injoignable as exc:
                echec = exc
            self.essais -= 1
            if self.essais <= 0 or echec.dns:
                raise echec

    def _autorise(self, url) -> bool:
        parties = urlsplit(url)
        racine = f"{parties.scheme}://{parties.netloc}"
        if racine not in self.robots:
            regles = RobotFileParser()
            lignes = []
            try:
                adresse = racine + "/robots.txt"
                for _ in range(_REDIRECTIONS_MAX):
                    reponse = self.ouvrir(adresse)
                    if reponse.code not in (301, 302, 303, 307, 308):
                        break
                    adresse = _valider(urljoin(adresse, reponse.entetes.get("location", "")))
                if reponse.code == 200 and "html" not in reponse.entetes.get("content-type", ""):
                    lignes = reponse.corps.decode("utf-8", "replace").splitlines()
            except Injoignable as exc:
                # La page dira elle-même si le site est injoignable.
                self.essais = 2 if exc.dns else 1
            except (NonJuge, CertificatInvalide):
                pass
            regles.parse(lignes)
            self.robots[racine] = regles
        return self.robots[racine].can_fetch(AGENT, url)

    def aller(self, url):
        """Suivre les redirections ; retourner (url finale, réponse, page ou None)."""
        for _ in range(_REDIRECTIONS_MAX + 1):
            url = _valider(url)
            if not site_propre(url):
                return url, None, None
            if not self._autorise(url):
                raise NonJuge("Le fichier robots.txt du site interdit la lecture automatique.")
            reponse = self._requete(url)
            if reponse.code in (301, 302, 303, 307, 308) and reponse.entetes.get("location"):
                url = urljoin(url, reponse.entetes["location"])
                continue
            if reponse.code != 200:
                return url, reponse, None
            type_contenu = reponse.entetes.get("content-type", "")
            if type_contenu and "html" not in type_contenu.lower():
                raise NonJuge("La page d'accueil n'est pas une page web ordinaire.")
            page = _Page()
            page.feed(_texte(reponse.corps, type_contenu))
            page.close()
            if page.rafraichir:
                suite = urljoin(url, page.rafraichir)
                if suite.split("#")[0] != url:
                    url = suite
                    continue
            return url, reponse, page
        raise NonJuge("Trop de redirections.")


def _signal_https(url, ouvrir) -> tuple[int, str, str] | None:
    """Le site s'affiche en http : son adresse https fonctionne-t-elle ?"""
    parties = urlsplit(url)
    try:
        reponse = ouvrir(urlunsplit(("https", parties.hostname, parties.path or "/", parties.query, "")))
    except (Injoignable, CertificatInvalide):
        return 3, "http", "Site non sécurisé : pas de HTTPS valide."
    except NonJuge:
        return None
    if reponse.code >= 400:
        return None
    return 1, "http", "La version HTTPS existe, mais l'adresse http n'y mène pas."


def _analyser(url, ouvrir, annee):
    visite = _Visite(ouvrir)
    try:
        finale, reponse, page = visite.aller(url)
    except Injoignable as exc:
        # Un site resté en http refuse la connexion https : ce n'est pas une panne.
        if exc.dns or not url.startswith("https://"):
            raise
        try:
            finale, reponse, page = _Visite(ouvrir).aller("http://" + url[len("https://"):])
        except (Injoignable, NonJuge, CertificatInvalide):
            raise exc from None
    if reponse is not None and reponse.code in (404, 410) and urlsplit(finale).path != "/":
        # Le lien enregistré peut être vieux alors que le site va bien.
        finale, reponse, page = visite.aller(urljoin(finale, "/"))
    if reponse is None:
        return finale, [(3, "reseau", "L'adresse mène seulement à un réseau social ou à une plateforme.")]
    if reponse.code in (404, 410):
        raise Injoignable(f"il répond par une erreur {reponse.code}")
    if page is None:
        raise NonJuge("Le site refuse la lecture automatique." if reponse.code in (401, 403, 429)
                      else f"Réponse inattendue du site ({reponse.code}).")
    texte = " ".join(" ".join(page.textes).split())
    https = _signal_https(finale, ouvrir) if finale.startswith("http://") else None
    if _illisible(page, texte):
        # Le contenu est illisible, mais l'absence de HTTPS reste certaine.
        if https is None:
            raise NonJuge("Page construite par un script : illisible sans navigateur.")
        return finale, [https]
    return finale, _signaux_page(page, texte, reponse.tronque, annee, _contact(page, finale, visite)) + ([https] if https else [])


def analyser(url, ouvrir=ouvrir, annee=None) -> dict:
    """Juger un site sans rien enregistrer.

    « faible » veut dire statut « juge » et score d'au moins SEUIL_FAIBLE.
    HorsLigne se propage : une panne locale ne doit condamner aucun site.
    """
    url = (url or "").strip()
    if "://" not in url:
        url = "https://" + url
    annee = date.today().year if annee is None else annee
    statut, finale = "juge", url
    try:
        finale, signaux = _analyser(url, ouvrir, annee)
    except Injoignable as exc:
        signaux = [(PANNE, "mort", f"Le site ne s'ouvre pas : {exc}.")]
    except CertificatInvalide:
        signaux = [(4, "certificat", "Certificat de sécurité invalide : le navigateur affiche une alerte.")]
    except NonJuge as exc:
        statut, signaux = "non_juge", [(0, "", str(exc))]
    signaux.sort(key=lambda signal: -signal[0])
    mineurs = sum(points for points, *_ in signaux if points == 1)
    score = sum(points for points, *_ in signaux if points > 1) + min(mineurs, _MINEURS_MAX)
    return {"statut": statut, "score": score,
            "signaux": [phrase for *_, phrase in signaux],
            "codes": [code for _, code, _ in signaux if code], "url_finale": finale}


def est_faible(analyse) -> bool:
    return analyse["statut"] == "juge" and analyse["score"] >= SEUIL_FAIBLE


def correspond(analyse, filtres) -> bool:
    """Le site remplit-il tous les filtres demandés ? Voir FILTRES."""
    return all(filtre == "avec" or (est_faible(analyse) if filtre == "faible"
                                    else filtre in analyse["codes"]) for filtre in filtres)


def raisons(analyse, quand="") -> list[str]:
    """Dire ce qui a été relevé, sans faire d'un site non jugé un site fautif."""
    if analyse["statut"] == "non_juge":
        return [f"Site non jugé : {signal}" for signal in analyse["signaux"]]
    if not analyse["signaux"]:
        return [f"Site visité{quand} : aucun défaut repéré."]
    return [*(f"Défaut relevé{quand} : {signal}" for signal in analyse["signaux"]),
            "Relevé automatique : ouvrir le site pour confirmer avant d'en parler."]


def couleur(analyse) -> str:
    return "site_faible" if est_faible(analyse) else "site"
