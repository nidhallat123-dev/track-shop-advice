"""Distances et appartenance aux limites issues des sources indépendantes."""

from math import asin, cos, radians, sin, sqrt


def haversine_m(lat1, lon1, lat2, lon2) -> float:
    """Distance en mètres sur une Terre sphérique, coordonnées en degrés."""
    phi1, phi2 = radians(lat1), radians(lat2)
    delta_phi = radians(lat2 - lat1)
    delta_lambda = radians(lon2 - lon1)
    a = (
        sin(delta_phi / 2) ** 2
        + cos(phi1) * cos(phi2) * sin(delta_lambda / 2) ** 2
    )
    # Les arrondis peuvent dépasser légèrement [0, 1] aux antipodes.
    return 2 * 6_371_000.0 * asin(sqrt(min(1.0, max(0.0, a))))


def point_dans_zone(
    lat,
    lon,
    segments: list[tuple[tuple[float, float], tuple[float, float]]],
) -> bool:
    """Test pair/impair sur tous les segments (lat, lon), trous inclus."""
    dedans = False
    for (lat1, lon1), (lat2, lon2) in segments:
        # Intervalle semi-ouvert : chaque sommet n'est compté qu'une fois.
        # Les segments horizontaux sont ainsi ignorés sans division par zéro.
        if (lat1 > lat) != (lat2 > lat):
            intersection_lon = lon1 + (lat - lat1) * (lon2 - lon1) / (lat2 - lat1)
            if lon < intersection_lon:
                dedans = not dedans
    return dedans
