"""Consommation réelle lue dans Cloud Monitoring, en lecture seule.

Le compte de service n'a que le droit monitoring.read. Sa clé, le jeton et les
réponses d'erreur brutes ne sont jamais affichés ni enregistrés.
"""

import base64
import hashlib
import json
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from zoneinfo import ZoneInfo


DOSSIER = Path.home() / ".config" / "track-shop-advice"
_JETON = "https://oauth2.googleapis.com/token"
_DROIT = "https://www.googleapis.com/auth/monitoring.read"
# Compteur général des API : celui de Google Maps (maps.googleapis.com/service/v2)
# est resté vide alors que des recherches Places avaient bien été reçues.
_FILTRE = ('metric.type = "serviceruntime.googleapis.com/api/request_count" '
           'AND resource.type = "consumed_api" '
           'AND resource.labels.service = starts_with("places")')
_SHA256 = bytes.fromhex("3031300d060960864801650304020105000420")


class ErreurCloud(Exception):
    """Diagnostic contrôlé, sans secret ni réponse brute."""


def charger_acces(dossier=None) -> dict:
    """Trouver l'unique fichier JSON de compte de service."""
    trouves = []
    for chemin in sorted(Path(dossier or DOSSIER).glob("*.json")):
        try:
            contenu = json.loads(chemin.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(contenu, dict) and contenu.get("type") == "service_account":
            trouves.append(contenu)
    if not trouves:
        raise ErreurCloud("accès Google Cloud absent : déposer le fichier JSON du compte "
                          "de service dans ~/.config/track-shop-advice/.")
    if len(trouves) > 1:
        raise ErreurCloud("plusieurs fichiers d'accès Google Cloud : n'en garder qu'un.")
    if not all(isinstance(trouves[0].get(cle), str)
               for cle in ("project_id", "client_email", "private_key")):
        raise ErreurCloud("fichier d'accès Google Cloud incomplet.")
    return trouves[0]


def acces_present(dossier=None) -> bool:
    """Un fichier d'accès est déposé, même s'il s'avère ensuite invalide."""
    return any(Path(dossier or DOSSIER).glob("*.json"))


def _element(der, debut):
    """Bornes du contenu d'un élément DER, puis position suivante."""
    taille, debut = der[debut + 1], debut + 2
    if taille & 0x80:
        octets = taille & 0x7F
        taille, debut = int.from_bytes(der[debut:debut + octets], "big"), debut + octets
    return debut, debut + taille


def signer(message: bytes, cle_pem: str) -> bytes:
    """RS256 avec une clé PKCS#8, sans dépendance externe."""
    der = base64.b64decode("".join(
        ligne for ligne in cle_pem.splitlines() if "-----" not in ligne))
    position, _ = _element(der, 0)
    for _ in range(2):  # version, puis algorithme
        _, position = _element(der, position)
    position, _ = _element(der, position)  # OCTET STRING contenant la clé RSA
    position, _ = _element(der, position)
    nombres = []
    for _ in range(4):  # version, module, exposant public, exposant privé
        debut, position = _element(der, position)
        nombres.append(int.from_bytes(der[debut:position], "big"))
    _, module, _, prive = nombres
    longueur = (module.bit_length() + 7) // 8
    condense = _SHA256 + hashlib.sha256(message).digest()
    bloc = b"\x00\x01" + b"\xff" * (longueur - len(condense) - 3) + b"\x00" + condense
    return pow(int.from_bytes(bloc, "big"), prive, module).to_bytes(longueur, "big")


def _b64(contenu) -> bytes:
    if not isinstance(contenu, bytes):
        contenu = json.dumps(contenu, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(contenu).rstrip(b"=")


def _json(http, url, data, headers) -> dict:
    """Appel dont l'échec ne laisse fuir ni jeton ni réponse."""
    erreur = None
    try:
        resultat = json.loads(http(url, data, headers))
        if isinstance(resultat, dict):
            return resultat
        erreur = "réponse invalide."
    except HTTPError as exc:
        if exc.code == 403:
            erreur = ("accès refusé. Vérifier le rôle « Lecteur Monitoring » du compte de "
                      "service et que l'API Cloud Monitoring est activée.")
        elif url == _JETON:
            erreur = f"fichier d'accès refusé (HTTP {exc.code}). Clé supprimée ou horloge du Mac fausse ?"
        else:
            erreur = f"erreur HTTP {exc.code}."
    except ValueError:
        erreur = "réponse invalide."
    except OSError:
        erreur = "connexion impossible."
    raise ErreurCloud(erreur)


def _jeton(acces, http, maintenant) -> str:
    emis = int(maintenant.timestamp())
    corps = _b64({"alg": "RS256", "typ": "JWT"}) + b"." + _b64({
        "iss": acces["client_email"], "scope": _DROIT, "aud": _JETON,
        "iat": emis, "exp": emis + 600,
    })
    try:
        signature = signer(corps, acces["private_key"])
    except (ValueError, IndexError, OverflowError):
        signature = None
    if signature is None:
        raise ErreurCloud("clé du fichier d'accès Google Cloud illisible.")
    reponse = _json(http, _JETON, urlencode({
        "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
        "assertion": (corps + b"." + _b64(signature)).decode(),
    }).encode(), {"Content-Type": "application/x-www-form-urlencoded"})
    if not isinstance(reponse.get("access_token"), str):
        raise ErreurCloud("réponse invalide.")
    return reponse["access_token"]


def _compter(acces, jeton, http, debut, fin) -> Counter:
    """Requêtes par (service, méthode) entre deux instants."""
    secondes = max(60, int((fin - debut).total_seconds()))
    parametres = [
        ("filter", _FILTRE),
        ("interval.startTime", (fin - timedelta(seconds=secondes)).strftime("%Y-%m-%dT%H:%M:%SZ")),
        ("interval.endTime", fin.strftime("%Y-%m-%dT%H:%M:%SZ")),
        ("aggregation.alignmentPeriod", f"{secondes}s"),
        ("aggregation.perSeriesAligner", "ALIGN_SUM"),
        ("aggregation.crossSeriesReducer", "REDUCE_SUM"),
        ("aggregation.groupByFields", "resource.labels.service"),
        ("aggregation.groupByFields", "resource.labels.method"),
        ("view", "FULL"),
    ]
    base = f"https://monitoring.googleapis.com/v3/projects/{quote(acces['project_id'], safe='')}/timeSeries?"
    total, page = Counter(), ""
    while True:
        reponse = _json(http, base + urlencode(parametres + ([("pageToken", page)] if page else [])),
                        None, {"Authorization": f"Bearer {jeton}"})
        for serie in reponse.get("timeSeries", []):
            labels = serie["resource"]["labels"]
            total[labels.get("service", "?"), labels.get("method", "?")] += sum(
                int(point["value"].get("int64Value", 0)) for point in serie["points"])
        page = reponse.get("nextPageToken")
        if not page:
            return total


def consommation(http, dossier=None, maintenant=None) -> dict:
    """Appels Places du jour et du mois, aux bornes de facturation (heure du Pacifique)."""
    acces = charger_acces(dossier)
    fin = (maintenant or datetime.now(timezone.utc)).astimezone(timezone.utc).replace(microsecond=0)
    minuit = fin.astimezone(ZoneInfo("America/Los_Angeles")).replace(hour=0, minute=0, second=0)
    jeton = _jeton(acces, http, fin)
    jour, mois = (_compter(acces, jeton, http, debut.astimezone(timezone.utc), fin)
                  for debut in (minuit, minuit.replace(day=1)))
    lignes = [{"service": cle[0], "methode": cle[1], "jour": jour[cle], "mois": mois[cle]}
              for cle in sorted(set(jour) | set(mois))]
    recherche = [ligne for ligne in lignes if "searchtext" in ligne["methode"].lower()]
    return {"projet": acces["project_id"], "lignes": lignes,
            "text_jour": sum(ligne["jour"] for ligne in recherche),
            "text_mois": sum(ligne["mois"] for ligne in recherche)}
