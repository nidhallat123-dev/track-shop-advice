"""Classement noyau sans conserver les détails d'une fiche Google."""

import json
from urllib.parse import urlsplit


# Une page sur ces services n'est pas un site web à soi.
_PAS_UN_SITE = ("facebook.com", "fb.com", "fb.me", "instagram.com", "tiktok.com", "twitter.com",
                "x.com", "youtube.com", "linkedin.com", "linktr.ee", "beacons.ai",
                "google.com", "goo.gl", "ubereats.com", "doordash.com", "skipthedishes.com",
                "wa.me", "whatsapp.com")


def site_propre(url) -> bool:
    """Vrai si l'adresse mène à un site à soi, pas à un réseau ou une plateforme."""
    url = (url or "").strip()
    try:
        hote = (urlsplit(url if "://" in url else "//" + url).hostname or "").lower()
    except ValueError:
        return False
    return "." in hote and not any(hote == h or hote.endswith("." + h) for h in _PAS_UN_SITE)


def site_connu(commerce) -> str | None:
    """Premier site à soi déjà inscrit dans la source importée, sinon None."""
    liens = json.loads(commerce["liens"]) if commerce["liens"] else []
    return next((lien.strip() for lien in (*liens, commerce["web"]) if site_propre(lien)), None)


def classer(commerce, place: dict | None, avec_site=False) -> tuple[str, str, str | None]:
    """Retourner uniquement couleur, statut et identifiant Google éventuel.

    « jaune » : fiche Google ouverte sans site à elle, si le site a été demandé.
    """
    if place is not None:
        if place.get("businessStatus") == "CLOSED_PERMANENTLY":
            return "ferme", "exclu", place.get("id")
        if avec_site and not site_propre(place.get("websiteUri")):
            return "jaune", "ok", place.get("id")
        return "fiche", "ok", place.get("id")
    couleur = "orange" if commerce.get("a_web") else "rouge"
    return couleur, "ok", None
