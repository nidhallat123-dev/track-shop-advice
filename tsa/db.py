"""Persistance des sources indépendantes, vérifications et réservations."""

import json
import sqlite3
from datetime import datetime, timedelta, timezone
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
            CREATE TABLE IF NOT EXISTS metiers_vus (
                place_id TEXT PRIMARY KEY,
                sorti_le TEXT
            );
            CREATE TABLE IF NOT EXISTS metiers_recherches (
                requete TEXT PRIMARY KEY,
                faite_le TEXT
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
            CREATE TABLE IF NOT EXISTS sites (
                commerce_id INTEGER PRIMARY KEY,
                url TEXT,
                analyse_le TEXT,
                statut TEXT,
                score INTEGER,
                signaux TEXT,
                codes TEXT
            );
        """)
        colonnes = {ligne[1] for ligne in conn.execute("PRAGMA table_info(commerces)")}
        for colonne in ("marque", "telephone", "courriel", "liens", "noms_alt", "vu_le"):
            if colonne not in colonnes:
                # Ajouter les champs sans effacer les imports ni les vérifications.
                conn.execute(f"ALTER TABLE commerces ADD COLUMN {colonne} TEXT")
        if "site_verifie" not in {ligne[1] for ligne in conn.execute("PRAGMA table_info(verifications)")}:
            conn.execute("ALTER TABLE verifications ADD COLUMN site_verifie INTEGER")
        if "codes" not in {ligne[1] for ligne in conn.execute("PRAGMA table_info(sites)")}:
            conn.execute("ALTER TABLE sites ADD COLUMN codes TEXT")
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


def lire_site(conn, commerce_id, url, jours=30) -> dict | None:
    """Analyse récente de cette même adresse, sinon None."""
    limite = (datetime.now(timezone.utc) - timedelta(days=jours)).isoformat()
    ligne = conn.execute("""
        SELECT statut, score, signaux, analyse_le, codes FROM sites
        WHERE codes IS NOT NULL AND commerce_id = ? AND url = ? AND analyse_le >= ?
    """, (commerce_id, url, limite)).fetchone()
    if ligne is None:
        return None
    return {"statut": ligne[0], "score": ligne[1], "signaux": json.loads(ligne[2]),
            "analyse_le": ligne[3], "codes": json.loads(ligne[4])}


def save_site(conn, commerce_id, url, analyse) -> dict:
    """Mémoriser l'analyse d'une adresse venue d'OSM, jamais d'une adresse Google."""
    analyse_le = datetime.now(timezone.utc).isoformat()
    with conn:
        conn.execute("""
            INSERT INTO sites (commerce_id, url, analyse_le, statut, score, signaux, codes)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(commerce_id) DO UPDATE SET
                url = excluded.url,
                analyse_le = excluded.analyse_le,
                statut = excluded.statut,
                score = excluded.score,
                signaux = excluded.signaux,
                codes = excluded.codes
        """, (commerce_id, url, analyse_le, analyse["statut"], analyse["score"],
              json.dumps(analyse["signaux"], ensure_ascii=False), json.dumps(analyse["codes"])))
    return {**analyse, "analyse_le": analyse_le}


def save_constats(conn, commerce_ids) -> None:
    """Mémoriser uniquement les constats dont l'affichage a réussi."""
    sorti_le = datetime.now(timezone.utc).isoformat()
    with conn:
        conn.executemany("""
            INSERT INTO constats (commerce_id, sorti_le) VALUES (?, ?)
            ON CONFLICT(commerce_id) DO UPDATE SET sorti_le = excluded.sorti_le
        """, ((ident, sorti_le) for ident in commerce_ids))
