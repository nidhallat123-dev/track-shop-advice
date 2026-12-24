"""Trouver une ville ou un quartier du monde dans OSM, via Nominatim injecté."""

import json
import time
from urllib.parse import urlencode

from tsa.texte import normaliser


# Langue locale demandée à Google ; hors table, l'anglais sert de repli.
_LANGUES = {langue: pays.split() for langue, pays in {
    "fr": "fr be lu mc sn ci ml bf ne tg bj cm ga cg cd mg ht dz ma tn",
    "es": "es mx ar co cl pe ve ec gt cu bo do hn py sv ni cr pa uy",
    "pt": "pt br ao mz cv", "de": "de at ch li", "it": "it sm va", "nl": "nl",
    "ja": "jp", "ko": "kr", "zh-CN": "cn", "zh-TW": "tw", "zh-HK": "hk",
    "ar": "eg sa ae qa kw bh om jo lb iq sy ye ly sd ps mr", "he": "il",
    "tr": "tr", "el": "gr cy", "ru": "ru by", "uk": "ua", "pl": "pl", "cs": "cz",
    "ro": "ro md", "hu": "hu", "bg": "bg", "sr": "rs", "hr": "hr", "sv": "se",
    "no": "no", "da": "dk", "fi": "fi", "th": "th", "vi": "vn", "id": "id", "fa": "ir",
}.items()}


def langue(code_pays) -> str:
    return next((cle for cle, pays in _LANGUES.items() if code_pays in pays), "en")


def _requete(ville, quartier) -> str:
    return ", ".join(" ".join(partie.split()) for partie in (quartier, ville) if partie)


def lieu_connu(conn, ville, quartier=None) -> dict | None:
    """Relire un lieu déjà trouvé, sans réseau."""
    ligne = conn.execute("""
        SELECT l.relation, l.zone, l.nom, l.ville, l.pays, l.code_pays
        FROM requetes_lieux r JOIN lieux l ON l.relation = r.relation
        WHERE r.requete = ?
    """, (_requete(ville, quartier).lower(),)).fetchone()
    return None if ligne is None else dict(zip(
        ("relation", "zone", "nom", "ville", "pays", "code_pays"), tuple(ligne)))


def trouver_lieu(conn, ville, quartier, cfg, http) -> dict:
    """Trouver la limite administrative, puis la mémoriser ; ValueError si absente."""
    connu = lieu_connu(conn, ville, quartier)
    if connu:
        return connu
    requete = _requete(ville, quartier)
    url = cfg["nominatim_url"] + "?" + urlencode({
        "q": requete, "format": "jsonv2", "addressdetails": 1, "limit": 5,
        "accept-language": "fr",
    })
    # Politique Nominatim : au plus une requête par seconde.
    time.sleep(1)
    resultats = json.loads(http(url, None, {"User-Agent": "track-shop-advice/0.1"}))
    if not isinstance(resultats, list):
        raise ValueError("réponse Nominatim invalide")
    trouve = next((
        r for r in resultats
        if r.get("osm_type") == "relation" and r.get("category") == "boundary"
        and r.get("type") == "administrative" and r.get("addresstype") != "country"
    ), None)
    if trouve is None:
        raise ValueError(f"lieu introuvable : {requete}")
    adresse = trouve.get("address", {})
    with conn:
        # Le libellé complet distingue deux quartiers de même nom.
        conn.execute("""
            INSERT INTO lieux (relation, zone, nom, ville, pays, code_pays)
            VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(relation) DO NOTHING
        """, (trouve["osm_id"], trouve["display_name"], trouve["name"],
              ville.split(",")[0].strip(), adresse.get("country", ""),
              adresse.get("country_code", "")))
        conn.execute("INSERT INTO requetes_lieux (requete, relation) VALUES (?, ?)",
                     (requete.lower(), trouve["osm_id"]))
    return lieu_connu(conn, ville, quartier)


def est_perimetre_montreal(lieu) -> bool:
    """Montréal et Laval gardent leur parcours, avec les données de la Ville."""
    return lieu["code_pays"] == "ca" and (
        normaliser(lieu["ville"]) in ("montreal", "laval")
        or normaliser(lieu["nom"]) in ("montreal", "laval"))
