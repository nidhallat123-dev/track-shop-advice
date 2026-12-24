"""Lecture des établissements alimentaires et cache Ville avec HTTP injecté."""

import csv
import math
import os
import tempfile
import time
from datetime import datetime
from pathlib import Path

from tsa.geo import point_dans_zone


def _date_iso(valeur) -> str:
    """« 20250411 » devient « 2025-04-11 » ; vide si la date est absente ou fausse."""
    try:
        return datetime.strptime((valeur or "").strip(), "%Y%m%d").date().isoformat()
    except ValueError:
        return ""


def lire_ville(csv_path, types: list[str], segments, zone) -> list[dict]:
    """Garder les établissements ouverts autorisés situés dans la zone OSM."""
    commerces = []
    types_autorises = set(types)
    with open(csv_path, encoding="utf-8-sig", newline="") as fichier:
        for row in csv.DictReader(fichier):
            champs = {
                key: " ".join((row.get(key) or "").split())
                for key in ("business_id", "name", "address", "type", "statut")
            }
            if champs["statut"] != "Ouvert" or champs["type"] not in types_autorises:
                continue
            try:
                lat = float(row.get("latitude"))
                lon = float(row.get("longitude"))
            except (TypeError, ValueError):
                continue
            if not (math.isfinite(lat) and math.isfinite(lon)
                    and -90 <= lat <= 90 and -180 <= lon <= 180):
                continue
            if not point_dans_zone(lat, lon, segments):
                continue
            commerces.append({
                "source": "ville",
                "source_id": champs["business_id"],
                "nom": champs["name"],
                "adresse": champs["address"],
                "type": champs["type"],
                "lat": lat,
                "lon": lon,
                "zone": zone,
                "a_web": 0,
                "web": "",
                "vu_le": _date_iso(row.get("date_statut")),
            })
    return commerces


def telecharger_ville(cfg, dest="data/ville_businesses.csv", *, http) -> str:
    """Actualiser atomiquement le CSV absent ou âgé de plus de trente jours."""
    dest = os.fsdecode(dest)
    chemin = Path(dest)
    try:
        modification = chemin.stat().st_mtime
    except FileNotFoundError:
        pass
    else:
        if time.time() - modification <= 30 * 24 * 60 * 60:
            return dest

    contenu = http(cfg["ville_csv_url"], None, {"User-Agent": "track-shop-advice/0.1"})
    chemin.parent.mkdir(parents=True, exist_ok=True)
    temporaire = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", dir=chemin.parent, prefix=chemin.name + ".", delete=False,
        ) as fichier:
            temporaire = Path(fichier.name)
            fichier.write(contenu)
        os.replace(temporaire, chemin)
    finally:
        if temporaire is not None:
            temporaire.unlink(missing_ok=True)
    return dest
