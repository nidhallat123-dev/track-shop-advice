"""Métiers haut de gamme, trouvés directement par Google Text Search.

OSM connaît trop peu ces métiers (30 avocats sur Montréal et Laval en décembre
2026). Google n'autorise à garder que l'identifiant d'une fiche : tout le reste
est affiché, puis oublié.
"""

import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import NamedTuple
from urllib.parse import urlencode, urlsplit

from tsa.chaines import charger_liste, dans_liste
from tsa.classement import site_propre
from tsa.google import decouvrir
from tsa.quota import QuotaEpuise
from tsa.site import correspond, couleur, raisons as raisons_site
from tsa.texte import normaliser


class Metier(NamedTuple):
    nom: str
    requetes: tuple
    types: frozenset = frozenset()  # vide : aucun type Google fiable, tout garder
    prix: tuple = ()
    a_confirmer: str = ""


_DENTAIRE = frozenset(("dentist", "dental_clinic"))
_AVOCAT = frozenset(("lawyer",))
_CABINET = "petit cabinet, et que ce domaine de droit est bien pratiqué"

METIERS = {
    "dentiste": Metier("Dentiste", ("dentiste",), _DENTAIRE),
    "orthodontiste": Metier("Orthodontiste", ("orthodontiste",), _DENTAIRE,
                            a_confirmer="que l'orthodontie est bien offerte"),
    "clinique-esthetique": Metier("Clinique d'esthétique", ("clinique médico-esthétique",),
                                  a_confirmer="clinique de soins, et non simple salon"),
    "physiotherapeute": Metier("Physiothérapeute", ("clinique de physiothérapie",),
                               frozenset(("physiotherapist",))),
    "chiropraticien": Metier("Chiropraticien", ("chiropraticien",), frozenset(("chiropractor",))),
    "optometriste": Metier("Optométriste", ("optométriste",),
                           a_confirmer="qu'un optométriste y reçoit"),
    "veterinaire": Metier("Vétérinaire", ("clinique vétérinaire",), frozenset(("veterinary_care",))),
    "notaire": Metier("Notaire", ("notaire",), a_confirmer="étude de notaire en activité"),
    "comptable": Metier("Comptable", ("comptable professionnel agréé CPA",), frozenset(("accounting",))),
    "courtier-immobilier": Metier("Courtier immobilier", ("courtier immobilier",),
                                  frozenset(("real_estate_agency", "real_estate_agent")),
                                  a_confirmer="indépendant, et non rattaché à une bannière"),
    "renovation": Metier("Rénovation haut de gamme", ("entrepreneur en rénovation haut de gamme",),
                         a_confirmer="projets haut de gamme et licence RBQ"),
    "restaurant": Metier("Restaurant haut de gamme", ("restaurant gastronomique",),
                         prix=("PRICE_LEVEL_EXPENSIVE", "PRICE_LEVEL_VERY_EXPENSIVE")),
    "avocat-immigration": Metier("Avocat en immigration", ("avocat en immigration",), _AVOCAT,
                                 a_confirmer=_CABINET),
    "avocat-famille": Metier("Avocat en droit de la famille", ("avocat en droit de la famille",),
                             _AVOCAT, a_confirmer=_CABINET),
    "avocat-dommages": Metier("Avocat en dommages corporels", ("avocat en dommages corporels",),
                              _AVOCAT, a_confirmer=_CABINET),
}
TOUS = "haut-de-gamme"

# « Montréal » se parcourt secteur par secteur : Google plafonne à 60 résultats
# par recherche, et les premiers d'une ville entière ont presque tous un site.
_SECTEURS = (
    "Outremont", "Westmount", "Mont-Royal", "Ville-Marie", "Le Plateau-Mont-Royal",
    "Rosemont–La Petite-Patrie", "Côte-des-Neiges–Notre-Dame-de-Grâce", "Le Sud-Ouest", "Verdun",
    "Ahuntsic-Cartierville", "Saint-Laurent", "Villeray–Saint-Michel–Parc-Extension",
    "Mercier–Hochelaga-Maisonneuve", "Saint-Léonard", "Anjou", "LaSalle", "Lachine",
    "Montréal-Nord", "Pierrefonds-Roxboro", "Rivière-des-Prairies–Pointe-aux-Trembles",
    "L'Île-Bizard–Sainte-Geneviève", "Côte-Saint-Luc", "Hampstead", "Pointe-Claire", "Dorval",
    "Kirkland", "Beaconsfield", "Dollard-des-Ormeaux",
)
_PRIX = {"PRICE_LEVEL_EXPENSIVE": "élevé", "PRICE_LEVEL_VERY_EXPENSIVE": "très élevé"}
_FRAICHEUR = timedelta(days=30)
ABSENT = "non indiqué sur la fiche"


def secteurs(zone, ville=None) -> list[str]:
    """Lieux à écrire dans la recherche, du plus précis au plus large."""
    if ville:
        return [", ".join(partie for partie in (zone, ville) if partie)]
    if normaliser(zone) == "montreal":
        return [f"{secteur}, Montréal" for secteur in _SECTEURS]
    return [zone if normaliser(zone) == "laval" else f"{zone}, Montréal"]


def _faites(conn) -> set:
    limite = (datetime.now(timezone.utc) - _FRAICHEUR).isoformat()
    return {ligne[0] for ligne in conn.execute(
        "SELECT requete FROM metiers_recherches WHERE faite_le >= ?", (limite,))}


def _presentes(conn) -> set:
    return {ligne[0] for ligne in conn.execute("""
        SELECT place_id FROM metiers_vus
        UNION SELECT v.place_id FROM verifications v JOIN constats s ON s.commerce_id = v.commerce_id
        WHERE v.place_id IS NOT NULL
    """)}


def _porte(place) -> str:
    """Numéro et rue, sans le bureau ni l'étage."""
    rue = (place.get("formattedAddress") or "").split(",")[0]
    rue = re.sub(r"(?i)\s(bureau|suite|local|unit|office|app|apt|étage|#).*", "", rue)
    return normaliser(rue) or place["id"]


def _dans_perimetre(place, ville) -> bool:
    """Au Québec, écarter la Rive-Sud et la Rive-Nord que Google ajoute parfois."""
    if ville:
        return True
    adresse = f" {normaliser(place.get('formattedAddress') or '')} "
    return any(f" {normaliser(nom)} " in adresse for nom in ("Montréal", "Laval", *_SECTEURS))


def _hote(place) -> str:
    return (urlsplit(place["websiteUri"].strip()).hostname or "").lower().removeprefix("www.")


def _par_site(places, juger, filtres, sites_max, bilan) -> tuple[list, bool]:
    """Fiches dont le site remplit les filtres, les pires d'abord ; vrai si le plafond de visites coupe.

    Chaque site est visité une fois, même partagé par plusieurs praticiens. Rien
    n'est enregistré : son adresse vient de Google.
    """
    par_hote = {}
    for place in places:
        if site_propre(place.get("websiteUri")) and _hote(place) not in bilan["hotes"]:
            par_hote.setdefault(_hote(place), place)
    a_voir = list(par_hote.items())[:max(0, sites_max - bilan["sites_visites"])]
    bilan["hotes"].update(hote for hote, _ in a_voir)
    bilan["sites_visites"] += len(a_voir)
    with ThreadPoolExecutor(5) as pool:
        analyses = list(pool.map(lambda couple: juger(couple[1]["websiteUri"].strip()), a_voir))
    bilan["non_juges"] += sum(a["statut"] == "non_juge" for a in analyses)
    retenus = [(analyse, place) for analyse, (_, place) in zip(analyses, a_voir)
               if correspond(analyse, filtres)]
    return sorted(retenus, key=lambda couple: -couple[0]["score"]), len(a_voir) < len(par_hote)


def _rediger(place, metier, lieu, voisin, analyse=None) -> dict:
    nom = place["displayName"]["text"]
    lien = place.get("websiteUri")
    raisons = ["Fiche Google Maps ouverte, sans site web à elle "
               "(aucun lien, ou seulement un réseau social ou une plateforme)."]
    if analyse:
        raisons = raisons_site(analyse)
    if voisin:
        raisons.append(f"Attention : « {voisin} », à la même adresse, a un site. "
                       "C'est peut-être la même clinique ou le même cabinet.")
    if place.get("priceLevel") in _PRIX:
        raisons.append(f"Niveau de prix {_PRIX[place['priceLevel']]} selon Google.")
    if place.get("rating") and place.get("userRatingCount"):
        raisons.append(f"Note Google : {place['rating']}/5 pour {place['userRatingCount']} avis.")
    if metier.a_confirmer:
        raisons.append(f"À confirmer sur le web : {metier.a_confirmer}.")
    constat = {
        "nom": nom, "adresse": place.get("formattedAddress") or ABSENT,
        "quartier": f"secteur de recherche : {lieu}", "type": metier.nom,
        "telephone": place.get("internationalPhoneNumber") or ABSENT, "courriel": ABSENT,
        "liens": [lien] if lien else [], "couleur": "jaune", "raisons": raisons,
        "pages_vues": [{"titre": "Google Maps", "url": place.get("googleMapsUri") or ""}],
        "verifie_le": datetime.now(timezone.utc).isoformat(),
        "a_verifier": {"titre": "Google Maps — fiche à ouvrir",
                       "url": "https://www.google.com/maps/search/?" + urlencode(
                           {"api": 1, "query": nom, "query_place_id": place["id"]})},
    }
    if analyse:
        constat.update(couleur=couleur(analyse), site=lien, score=analyse["score"], signaux=analyse["signaux"],
                       a_verifier={"titre": "Site du commerce — à ouvrir pour confirmer", "url": lien})
        constat["pages_vues"].append({"titre": "Site du commerce", "url": lien})
    return constat


def _valides(places, metier, ville, liste) -> tuple[list, int]:
    """Fiches ouvertes, du bon métier et du bon secteur ; puis chaînes écartées."""
    gardees, chaines = [], 0
    for place in places:
        if not isinstance(place, dict) or not place.get("id"):
            continue
        nom = (place.get("displayName") or {}).get("text")
        types = set(place.get("types") or ())
        if (not nom or place.get("businessStatus", "OPERATIONAL") != "OPERATIONAL"
                or (metier.types and types and not metier.types & types)
                or not _dans_perimetre(place, ville)):
            continue
        # La liste des bannières est québécoise.
        if not ville and dans_liste(nom, liste):
            chaines += 1
            continue
        gardees.append(place)
    return gardees, chaines


def rechercher(conn, choix, zone, ville, nombre, appels_max, cle, guard, http, *,
               langue="fr", requete=None, deja_vus=False, bilan=None, juger=None, sites_max=40,
               filtres=("faible",)):
    """Produire les constats un par un ; le bilan reste juste si Google s'arrête.

    bilan["trouves"] associe l'identifiant à présenter et son constat. Avec juger,
    retenir les fiches dont le site remplit les filtres, au lieu de celles sans site.
    """
    bilan = {} if bilan is None else bilan
    bilan.update(trouves={}, faites=[], examines=0, avec_site=0, chaines=0, appels=0,
                 sites_visites=0, non_juges=0, hotes=set())
    # Une recherche épuisée pour un critère ne l'est pas pour l'autre.
    suffixe = f" (site {'+'.join(sorted(filtres))})" if juger else ""
    metiers = list(METIERS) if choix == TOUS else [choix]
    # Tous les métiers à la fois : une page et un prospect par métier, pour varier.
    survol = choix == TOUS
    par_recherche = 1 if survol else nombre
    liste = charger_liste()
    presentes, faites = (set(), set()) if deja_vus else (_presentes(conn), _faites(conn))
    for lieu in secteurs(zone, ville):
        for identifiant in metiers:
            metier = METIERS[identifiant]
            for terme in ((requete,) if requete else metier.requetes):
                texte = f"{terme}, {lieu}"
                epuisee, premiere_page = texte + suffixe, f"{texte}{suffixe} (page 1)"
                if epuisee in faites or (survol and premiere_page in faites):
                    continue
                page, retenus, reste, sites = None, 0, False, {}
                while True:
                    if (len(bilan["trouves"]) >= nombre or bilan["appels"] >= appels_max
                            or (juger and bilan["sites_visites"] >= sites_max)):
                        return bilan
                    bilan["appels"] += 1
                    try:
                        places, page = decouvrir(texte, cle, guard, http, langue=langue,
                                                 prix=metier.prix, page=page)
                    except QuotaEpuise:
                        bilan["appels"] -= 1  # refusé par le plafond : rien n'est parti
                        raise
                    places, chaines = _valides(places, metier, ville, liste)
                    bilan["chaines"] += chaines
                    bilan["examines"] += len(places)
                    sites.update((_porte(p), p["displayName"]["text"]) for p in places
                                 if site_propre(p.get("websiteUri")))
                    sans = [p for p in places if not site_propre(p.get("websiteUri"))]
                    bilan["avec_site"] += len(places) - len(sans)
                    a_presenter = [p for p in (places if juger else sans)
                                   if p["id"] not in presentes and p["id"] not in bilan["trouves"]]
                    if juger:
                        par_site, reste = _par_site(a_presenter, juger, filtres, sites_max, bilan)
                        nouveaux = [(None, place, analyse) for analyse, place in par_site]
                    else:
                        # Un praticien sans site chez une clinique qui en a un passe en dernier.
                        nouveaux = sorted(((sites.get(_porte(p)), p, None) for p in a_presenter),
                                          key=lambda trio: trio[0] is not None)
                    for voisin, place, analyse in nouveaux:
                        if len(bilan["trouves"]) >= nombre or retenus >= par_recherche:
                            reste = True
                            break
                        bilan["trouves"][place["id"]] = _rediger(place, metier, lieu, voisin, analyse)
                        retenus += 1
                    if not page:
                        break
                    if survol and not reste:
                        bilan["faites"].append(premiere_page)
                    if survol or reste or retenus >= par_recherche:
                        reste = True
                        break
                if not reste:
                    # Tout a été vu : inutile de repayer cette recherche avant 30 jours.
                    bilan["faites"].append(epuisee)
    return bilan


def memoriser(conn, bilan) -> None:
    """Garder identifiants et recherches épuisées, une fois l'affichage réussi."""
    date = datetime.now(timezone.utc).isoformat()
    with conn:
        conn.executemany("""
            INSERT INTO metiers_vus (place_id, sorti_le) VALUES (?, ?)
            ON CONFLICT(place_id) DO UPDATE SET sorti_le = excluded.sorti_le
        """, ((ident, date) for ident in bilan["trouves"]))
        conn.executemany("""
            INSERT INTO metiers_recherches (requete, faite_le) VALUES (?, ?)
            ON CONFLICT(requete) DO UPDATE SET faite_le = excluded.faite_le
        """, ((texte, date) for texte in bilan["faites"]))
