"""Import OSM via Overpass, avec transport HTTP injecté et limites administratives."""

import json
import time
from datetime import date
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode

from tsa.texte import normaliser


_WEB_TAGS = (
    "website", "contact:website", "url", "facebook", "contact:facebook",
    "instagram", "contact:instagram",
)


# Le même commerce peut porter un autre nom, ou une autre écriture, chez Google.
_NOMS_ALT = ("name:fr", "name:en", "name:es", "name:ar", "name:ja", "name:ja_rm",
             "name:ja-Latn", "alt_name", "int_name", "official_name")


def _relation(zone, bbox, relation=None) -> str:
    if relation is not None:
        return f"rel({int(relation)});"
    nom = zone.replace("\\", "\\\\").replace('"', '\\"')
    limites = ",".join(str(value) for value in bbox)
    return f'rel["boundary"="administrative"]["name"="{nom}"]({limites});'


def _entete(relation) -> str:
    return "[out:json];" if relation is None else "[out:json][timeout:50];"


def requete_commerces(zone, bbox, relation=None) -> str:
    """Sélectionner les commerces nommés dans l'aire administrative demandée."""
    return (
        f"{_entete(relation)}\n{_relation(zone, bbox, relation)}\n"
        "map_to_area->.a;\n(\n"
        '  nwr(area.a)["shop"]["shop"!="vacant"]["name"];\n'
        '  nwr(area.a)["amenity"~"^(restaurant|cafe|fast_food|bar|pub|'
        'ice_cream|pharmacy|dentist|doctors|veterinary|car_wash|'
        'driving_school)$"]["name"];\n'
        '  nwr(area.a)["leisure"="fitness_centre"]["name"];\n'
        '  nwr(area.a)["craft"~"^(shoemaker|tailor|key_cutter|photographer|'
        'jeweller)$"]["name"];\n'
        ");\nout center meta;"
    )


def requete_zone(zone, bbox, relation=None) -> str:
    """Demander les géométries des member ways de la relation administrative."""
    return f"{_entete(relation)}\n{_relation(zone, bbox, relation)}\nout geom;"


def _elements(json_bytes) -> list:
    payload = json.loads(json_bytes)
    # Overpass peut signaler une requête interrompue dans une réponse HTTP 200.
    # Une telle réponse ne constitue jamais une zone ou un import vide valide.
    if payload.get("remark"):
        raise RuntimeError("Overpass : requête interrompue, résultat inutilisable.")
    if not isinstance(payload.get("elements"), list):
        raise ValueError("Overpass : réponse invalide, liste d'éléments absente.")
    return payload["elements"]


def _marque(tags) -> str:
    """Enseigne de chaîne, ou vide si la marque est seulement un produit vendu.

    Sans identifiant Wikidata, brand reprend souvent le nom d'un indépendant.
    """
    marque = tags.get("brand", "").strip()
    if not marque or not tags.get("brand:wikidata"):
        return ""
    a, b = f" {normaliser(tags['name'])} ", f" {normaliser(marque)} "
    return marque if tags.get("shop") == "car" or a in b or b in a else ""


def _premier_non_vide(tags, cles) -> str:
    return next((tags[cle].strip() for cle in cles if tags.get(cle, "").strip()), "")


def _vu_le(element, tags) -> str:
    """Date la plus récente où la fiche a été modifiée ou contrôlée, sinon vide."""
    dates = []
    for valeur in (element.get("timestamp"), tags.get("check_date")):
        try:
            dates.append(date.fromisoformat((valeur or "")[:10]).isoformat())
        except ValueError:
            pass
    return max(dates, default="")


def parse_commerces(json_bytes, zone) -> list[dict]:
    """Normaliser exclusivement les noms, coordonnées et tags issus d'OSM."""
    commerces = []
    for element in _elements(json_bytes):
        tags = element.get("tags", {})
        nom = tags.get("name", "").strip()
        if not nom or tags.get("shop") == "vacant":
            continue
        kind = element["type"]
        position = element if kind == "node" else element.get("center", {})
        lat, lon = position.get("lat"), position.get("lon")
        if lat is None or lon is None:
            continue
        web_tag = next((tag for tag in _WEB_TAGS if tag in tags), None)
        adresse = " ".join(
            (tags.get("addr:housenumber", "") + " " + tags.get("addr:street", "")).split()
        )
        commerces.append({
            "source": "osm",
            "source_id": f'{kind}/{element["id"]}',
            "nom": nom,
            "adresse": adresse,
            "type": next((tags[tag] for tag in ("shop", "amenity", "leisure", "craft")
                          if tags.get(tag)), ""),
            "lat": lat,
            "lon": lon,
            "zone": zone,
            "a_web": int(web_tag is not None),
            "web": tags[web_tag] if web_tag is not None else "",
            "marque": _marque(tags),
            "vu_le": _vu_le(element, tags),
            "telephone": _premier_non_vide(tags, ("phone", "contact:phone", "contact:mobile")),
            "courriel": _premier_non_vide(tags, ("email", "contact:email")),
            "liens": json.dumps(list(dict.fromkeys(
                tags[tag].strip() for tag in _WEB_TAGS if tags.get(tag, "").strip()
            )), ensure_ascii=False),
            "noms_alt": json.dumps(list(dict.fromkeys(
                tags[tag].strip() for tag in _NOMS_ALT
                if tags.get(tag, "").strip() not in ("", nom)
            )), ensure_ascii=False),
        })
    return commerces


def parse_segments(json_bytes) -> list:
    """Conserver les segments outer et inner, sans imposer d'ordre aux ways."""
    segments = []
    for element in _elements(json_bytes):
        if element.get("type") != "relation":
            continue
        for member in element.get("members", []):
            if member.get("type") != "way":
                continue
            geometry = member.get("geometry", [])
            for start, end in zip(geometry, geometry[1:]):
                segments.append(((start["lat"], start["lon"]), (end["lat"], end["lon"])))
    return segments


def _post(query, cfg, http) -> bytes:
    data = urlencode({"data": query}).encode("utf-8")
    headers = {
        "User-Agent": "track-shop-advice/0.1",
        "Content-Type": "application/x-www-form-urlencoded",
    }
    secours = cfg.get("overpass_secours")
    for attempt in range(2):
        url = secours if attempt and secours else cfg["overpass_url"]
        try:
            return http(url, data, headers)
        except (OSError, URLError) as error:
            if isinstance(error, HTTPError):
                retry = error.code in (429, 502, 503, 504)
                detail = f"erreur HTTP {error.code}"
            elif isinstance(error, TimeoutError) or (
                isinstance(error, URLError) and isinstance(error.reason, TimeoutError)
            ):
                retry = True
                detail = "délai d'attente dépassé"
            else:
                retry = False
                detail = "connexion impossible"
            if retry and attempt == 0:
                # Un autre serveur public n'a pas à attendre la fin de la surcharge.
                if not secours:
                    time.sleep(30)
                continue
            suffix = (" après une relance" + ("" if secours else " de 30 s")) if attempt else ""
            raise RuntimeError(f"Overpass : {detail}{suffix}.") from error


def fetch_segments(zone, cfg, http) -> list:
    """Vérifier l'existence de la relation avant de renvoyer ses segments."""
    response = _post(requete_zone(zone, cfg["bbox"], cfg.get("relation")), cfg, http)
    if not any(element.get("type") == "relation" for element in _elements(response)):
        raise ValueError(f"zone introuvable: {zone}")
    return parse_segments(response)


def fetch_commerces(zone, cfg, http) -> list[dict]:
    """Refuser un import si la relation manque, même si aucun commerce n'est trouvé."""
    fetch_segments(zone, cfg, http)
    response = _post(requete_commerces(zone, cfg["bbox"], cfg.get("relation")), cfg, http)
    return parse_commerces(response, zone)
