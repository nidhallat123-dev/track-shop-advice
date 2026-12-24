"""Fusion des sources indépendantes, en conservant les commerces OSM."""

from tsa.geo import haversine_m
from tsa.texte import similarite


def fusionner(osm: list, ville: list, distance_m=75, sim_min=0.5) -> list[dict]:
    """Écarter les doublons Ville proches dont le nom correspond à un OSM."""
    return osm + [
        commerce for commerce in ville
        if not any(
            similarite(commerce["nom"], candidat["nom"]) >= sim_min
            and haversine_m(
                commerce["lat"], commerce["lon"], candidat["lat"], candidat["lon"],
            ) <= distance_m
            for candidat in osm
        )
    ]
