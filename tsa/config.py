"""Lecture de la configuration publique JSON."""

import json
import os
from pathlib import Path


def base_par_defaut() -> Path:
    """Base du projet si elle existe, sinon dossier personnel de l'utilisateur.

    Une mise à jour du plugin remplace son dossier : la liste et surtout le
    compteur de recherches doivent vivre ailleurs.
    """
    dossier = os.environ.get("TSA_DOSSIER", "").strip()
    if dossier:
        return Path(dossier).expanduser() / "data" / "tsa.sqlite"
    locale = Path("data/tsa.sqlite")
    if locale.exists():
        return locale
    return Path.home() / ".local" / "share" / "track-shop-advice" / "data" / "tsa.sqlite"


def load_config(path: str = "config/montreal.json") -> dict:
    with open(path, encoding="utf-8") as fichier:
        return json.load(fichier)
