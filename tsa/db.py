"""Persistance des sources indépendantes, vérifications et réservations."""

import sqlite3
from datetime import datetime, timezone
from pathlib import Path


def connect(path: str = "data/tsa.sqlite") -> sqlite3.Connection:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS commerces (
                id INTEGER PRIMARY KEY,
                source TEXT,
                source_id TEXT,
                nom TEXT,
                adresse TEXT,
                type TEXT,
                lat REAL,
                lon REAL,
                zone TEXT,
                a_web INTEGER,
                web TEXT,
                marque TEXT,
                telephone TEXT,
                courriel TEXT,
                liens TEXT,
                noms_alt TEXT,
                vu_le TEXT,
                UNIQUE(source, source_id)
            );
            CREATE TABLE IF NOT EXISTS verifications (
                commerce_id INTEGER PRIMARY KEY,
                place_id TEXT,
                couleur TEXT,
                statut TEXT,
                verifie_le TEXT,
                site_verifie INTEGER
            );
            CREATE TABLE IF NOT EXISTS quota (
                sku TEXT,
                jour TEXT,
                n INTEGER,
                PRIMARY KEY(sku, jour)
            );
            CREATE TABLE IF NOT EXISTS constats (
                commerce_id INTEGER PRIMARY KEY,
                sorti_le TEXT
            );
            CREATE TABLE IF NOT EXISTS lieux (
                relation INTEGER PRIMARY KEY,
                zone TEXT,
                nom TEXT,
                ville TEXT,
                pays TEXT,
                code_pays TEXT
            );
            CREATE TABLE IF NOT EXISTS requetes_lieux (
                requete TEXT PRIMARY KEY,
                relation INTEGER
            );
        """)
        colonnes = {ligne[1] for ligne in conn.execute("PRAGMA table_info(commerces)")}
        for colonne in ("marque", "telephone", "courriel", "liens", "noms_alt", "vu_le"):
            if colonne not in colonnes:
                # Ajouter les champs sans effacer les imports ni les vérifications.
                conn.execute(f"ALTER TABLE commerces ADD COLUMN {colonne} TEXT")
        if "site_verifie" not in {ligne[1] for ligne in conn.execute("PRAGMA table_info(verifications)")}:
            conn.execute("ALTER TABLE verifications ADD COLUMN site_verifie INTEGER")
    except Exception:
        conn.close()
        raise
    return conn


def upsert_commerce(conn, c: dict) -> int:
    with conn:
        conn.execute("""
            INSERT INTO commerces (
                source, source_id, nom, adresse, type, lat, lon, zone, a_web, web, marque,
                telephone, courriel, liens, noms_alt, vu_le
            ) VALUES (
                :source, :source_id, :nom, :adresse, :type, :lat, :lon, :zone, :a_web, :web, :marque,
                :telephone, :courriel, :liens, :noms_alt, :vu_le
            )
            ON CONFLICT(source, source_id) DO UPDATE SET
                nom = excluded.nom,
                adresse = excluded.adresse,
                type = excluded.type,
                lat = excluded.lat,
                lon = excluded.lon,
                zone = excluded.zone,
                a_web = excluded.a_web,
                web = excluded.web,
                marque = excluded.marque,
                telephone = excluded.telephone,
                courriel = excluded.courriel,
                liens = excluded.liens,
                noms_alt = excluded.noms_alt,
                vu_le = excluded.vu_le
        """, {"marque": "", "telephone": "", "courriel": "", "liens": "", "noms_alt": "", "vu_le": "", **c})
        commerce_id = conn.execute(
            "SELECT id FROM commerces WHERE source = ? AND source_id = ?",
            (c["source"], c["source_id"]),
        ).fetchone()[0]
    return commerce_id


def save_verification(conn, commerce_id, place_id, couleur, statut, site_verifie=False) -> None:
    with conn:
        conn.execute("""
            INSERT INTO verifications (commerce_id, place_id, couleur, statut, verifie_le, site_verifie)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(commerce_id) DO UPDATE SET
                place_id = excluded.place_id,
                couleur = excluded.couleur,
                statut = excluded.statut,
                verifie_le = excluded.verifie_le,
                site_verifie = excluded.site_verifie
        """, (commerce_id, place_id, couleur, statut, datetime.now(timezone.utc).isoformat(),
              int(site_verifie)))


def save_constats(conn, commerce_ids) -> None:
    """Mémoriser uniquement les constats dont l'affichage a réussi."""
    sorti_le = datetime.now(timezone.utc).isoformat()
    with conn:
        conn.executemany("""
            INSERT INTO constats (commerce_id, sorti_le) VALUES (?, ?)
            ON CONFLICT(commerce_id) DO UPDATE SET sorti_le = excluded.sorti_le
        """, ((ident, sorti_le) for ident in commerce_ids))
