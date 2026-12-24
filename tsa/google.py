"""Text Search Pro injecté et rapprochement éphémère des fiches Google."""

import json
import math
import os
from pathlib import Path
from urllib.error import HTTPError

from tsa.geo import haversine_m
from tsa.lieux import langue
from tsa.quota import QuotaGuard
from tsa.texte import similarite


URL_TEXT_SEARCH = "https://places.googleapis.com/v1/places:searchText"
FIELD_MASK = (
    "places.id,places.displayName,places.formattedAddress,"
    "places.location,places.businessStatus"
)
# Le tarif dépend des champs demandés : lier le masque au compteur empêche de
# lancer une recherche Enterprise (1 000 gratuites) sous le plafond Pro (5 000).
MASQUES = {"text_pro": FIELD_MASK, "text_enterprise": FIELD_MASK + ",places.websiteUri"}
# Recherche par métier : mêmes champs au plus « Enterprise », jamais les avis écrits.
MASQUE_METIER = ("places.id,places.displayName,places.formattedAddress,places.businessStatus,"
                 "places.types,places.googleMapsUri,places.websiteUri,places.internationalPhoneNumber,"
                 "places.rating,places.userRatingCount,places.priceLevel,nextPageToken")


class ErreurGoogle(Exception):
    """Échec fatal de vérification, distinct d'une recherche sans résultat."""


def charger_cle(path=None) -> str:
    """Lire uniquement la clé prévue, en privilégiant l'environnement non vide."""
    cle = os.environ.get("GOOGLE_PLACES_API_KEY", "").strip()
    if cle:
        return cle
    chemin = Path(path) if path is not None else (
        Path.home() / ".config" / "track-shop-advice" / ".env"
    )
    try:
        contenu = chemin.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        contenu = ""
    for ligne in contenu.splitlines():
        nom, separateur, valeur = ligne.partition("=")
        if separateur and nom.strip() == "GOOGLE_PLACES_API_KEY":
            cle = valeur.strip()
            if len(cle) >= 2 and cle[0] == cle[-1] and cle[0] in "\"'":
                cle = cle[1:-1].strip()
            if cle:
                return cle
    raise RuntimeError("clé Google absente")


def _erreur_http(code) -> str:
    # Ne jamais interpoler une valeur textuelle venant de l'exception/réponse.
    if type(code) is int and 100 <= code <= 599:
        return f"Vérification Google impossible : erreur HTTP {code}."
    return "Vérification Google impossible : erreur du service."


def _envoyer(demande, masque, cle, guard, http) -> dict:
    """Réserver un appel avant le POST, sans relance ni persistance Google."""
    corps = json.dumps(demande).encode("utf-8")
    headers = {
        "X-Goog-Api-Key": cle,
        "X-Goog-FieldMask": masque,
        "User-Agent": "track-shop-advice/0.1",
        "Content-Type": "application/json",
    }
    # QuotaEpuise se propage directement ; aucun HTTP après un refus.
    guard.reserver()
    erreur = None
    try:
        reponse = http(URL_TEXT_SEARCH, corps, headers)
    except HTTPError as exc:
        erreur = _erreur_http(exc.code)
    except Exception:
        erreur = "Vérification Google impossible : échec de la requête."
    # Lever hors du except évite de conserver la requête ou la réponse brute
    # dans __context__, même lorsque le traceback est rendu par l'appelant.
    if erreur is not None:
        raise ErreurGoogle(erreur)

    try:
        resultat = json.loads(reponse)
    except (ValueError, TypeError, UnicodeError):
        erreur = "Vérification Google impossible : réponse JSON invalide."
    if erreur is not None:
        raise ErreurGoogle(erreur)
    if not isinstance(resultat, dict):
        raise ErreurGoogle("Vérification Google impossible : réponse invalide.")
    if "error" in resultat:
        detail = resultat["error"]
        code = detail.get("code") if isinstance(detail, dict) else None
        raise ErreurGoogle(_erreur_http(code))
    if not isinstance(resultat.get("places", []), list):
        raise ErreurGoogle("Vérification Google impossible : liste de fiches invalide.")
    return resultat


def chercher(commerce: dict, cle, guard: QuotaGuard, http, lieu=None) -> list[dict]:
    """Retrouver un commerce précis, déjà connu d'une source indépendante."""
    adresse = (commerce.get("adresse") or "").strip()
    if lieu is None:
        ville = "Laval" if commerce.get("zone") == "Laval" else "Montréal"
    else:
        ville = f"{lieu['ville']}, {lieu['pays']}"
    demande = {
        "textQuery": commerce["nom"] + " " + (adresse or ville),
        "locationBias": {"circle": {
            "center": {"latitude": commerce["lat"], "longitude": commerce["lon"]},
            "radius": 300.0,
        }},
        "pageSize": 5,
        "languageCode": "fr" if lieu is None else langue(lieu["code_pays"]),
    }
    return _envoyer(demande, MASQUES[guard.sku], cle, guard, http).get("places", [])


def decouvrir(requete, cle, guard, http, *, langue="fr", prix=(), page=None) -> tuple[list, str | None]:
    """Jusqu'à 20 fiches pour une recherche libre, et la page suivante éventuelle."""
    if guard.sku != "text_enterprise":
        raise ValueError("la recherche par métier exige le plafond Enterprise")
    demande = {"textQuery": requete, "pageSize": 20, "languageCode": langue}
    if prix:
        demande["priceLevels"] = list(prix)
    if page:
        demande["pageToken"] = page
    resultat = _envoyer(demande, MASQUE_METIER, cle, guard, http)
    suivante = resultat.get("nextPageToken")
    return resultat.get("places", []), suivante if isinstance(suivante, str) and suivante else None


def _coordonnees(location):
    if not isinstance(location, dict):
        return None
    try:
        latitude, longitude = location["latitude"], location["longitude"]
        if isinstance(latitude, bool) or isinstance(longitude, bool):
            return None
        lat, lon = float(latitude), float(longitude)
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    if (math.isfinite(lat) and math.isfinite(lon)
            and -90 <= lat <= 90 and -180 <= lon <= 180):
        return lat, lon
    return None


def meilleur_match(commerce, places, cfg_match) -> dict | None:
    """Choisir le nom le plus similaire admissible, puis la distance minimale."""
    meilleur = None
    meilleur_score = None
    noms = [commerce["nom"], *json.loads(commerce.get("noms_alt") or "[]")]
    for place in places:
        if not isinstance(place, dict):
            continue
        display_name = place.get("displayName")
        nom = display_name.get("text") if isinstance(display_name, dict) else None
        coordonnees = _coordonnees(place.get("location"))
        if not isinstance(nom, str) or not nom.strip() or coordonnees is None:
            continue
        sim = max(similarite(candidat, nom) for candidat in noms)
        distance = haversine_m(commerce["lat"], commerce["lon"], *coordonnees)
        admissible = (
            distance <= cfg_match["distance_m"] and sim >= cfg_match["sim_min"]
        ) or (
            distance <= cfg_match["distance_large_m"] and sim >= cfg_match["sim_forte"]
        )
        score = (sim, -distance)
        if admissible and (meilleur_score is None or score > meilleur_score):
            meilleur, meilleur_score = place, score
    return meilleur
