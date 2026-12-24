"""Sélection et rédaction de constats prudents à partir des sources enregistrées."""

import json
from urllib.parse import urlencode

from tsa.classement import site_connu
from tsa.site import couleur, raisons as raisons_site


ABSENT = "rien trouvé dans la source"
VILLE_URL = "https://donnees.montreal.ca/dataset/c1d65779-d3cb-44e8-af0a-b9f2c5f7766d"
_TYPES = {
    "restaurant": "Restaurant", "cafe": "Café", "fast_food": "Restauration rapide",
    "bar": "Bar", "pub": "Pub", "ice_cream": "Glacier", "bakery": "Boulangerie",
    "confectionery": "Confiserie", "pastry": "Pâtisserie", "butcher": "Boucherie",
    "seafood": "Poissonnerie", "cheese": "Fromagerie", "deli": "Épicerie fine",
    "greengrocer": "Fruiterie", "convenience": "Dépanneur", "supermarket": "Supermarché",
    "hairdresser": "Salon de coiffure", "beauty": "Salon de beauté", "clothes": "Vêtements",
    "shoes": "Chaussures", "books": "Librairie", "florist": "Fleuriste",
    "jewelry": "Bijouterie", "jeweller": "Joaillier", "optician": "Opticien",
    "pharmacy": "Pharmacie", "dentist": "Dentiste", "doctors": "Cabinet médical",
    "veterinary": "Clinique vétérinaire", "car": "Concessionnaire automobile",
    "car_repair": "Garage automobile", "car_wash": "Lave-auto", "bicycle": "Vélos",
    "hardware": "Quincaillerie", "pet": "Animalerie", "laundry": "Buanderie",
    "dry_cleaning": "Nettoyeur", "shoemaker": "Cordonnier", "tailor": "Tailleur",
    "key_cutter": "Serrurier", "photographer": "Photographe",
    "alcohol": "Vente d'alcool", "variety_store": "Bazar", "second_hand": "Seconde main",
    "furniture": "Meubles", "tattoo": "Salon de tatouage", "music": "Disques et musique",
    "mobile_phone": "Téléphonie", "copyshop": "Centre de copie", "toys": "Jouets",
    "houseware": "Articles de maison", "stationery": "Papeterie", "massage": "Massothérapie",
    "interior_decoration": "Décoration", "grocery": "Épicerie", "gift": "Cadeaux",
    "art": "Galerie d'art", "e-cigarette": "Vapotage",
    "cosmetics": "Cosmétiques", "computer": "Informatique", "tobacco": "Tabagie",
    "kitchen": "Cuisines", "coffee": "Café en grains", "bed": "Literie", "sports": "Sport",
    "sewing": "Mercerie", "health_food": "Aliments naturels", "frame": "Encadrement",
    "fabric": "Tissus", "chocolate": "Chocolaterie", "boutique": "Boutique",
    "baby_goods": "Articles pour bébé", "antiques": "Antiquités", "photo": "Photo",
    "travel_agency": "Agence de voyages", "newsagent": "Kiosque à journaux", "paint": "Peinture", "doityourself": "Rénovation",
    "musical_instrument": "Instruments de musique", "food": "Alimentation",
    "driving_school": "École de conduite", "fitness_centre": "Centre de remise en forme",
}


# Le registre de la Ville ne garde que les commerces « Ouvert » : jamais périmé.
# Une fiche OSM sans modification ni contrôle depuis 3 ans décrit souvent un
# commerce disparu ; elle passe après toutes les autres.
_PERIMEE = "(c.source = 'osm' AND COALESCE(c.vu_le, '') < date('now', '-3 years'))"


def selectionner(conn, zone, type_=None, deja_vus=False, *, non_verifies=False, sans_site=False):
    """Même périmètre pour les candidats et le complément à vérifier.

    sans_site ajoute les fiches Google sans site et écarte tout site déjà connu.
    Une fiche vue avant sans demander son site reste alors à vérifier.
    """
    relire = " AND NOT (v.couleur = 'fiche' AND COALESCE(v.site_verifie, 0) = 0)" if sans_site else ""
    couleurs = "'rouge', 'jaune'" if sans_site else "'rouge', 'orange'"
    if non_verifies:
        sql = f"""SELECT c.*, {_PERIMEE} AS perimee FROM commerces c WHERE NOT EXISTS (
            SELECT 1 FROM verifications v WHERE v.commerce_id = c.id{relire}
        )"""
    else:
        sql = f"""SELECT c.*, {_PERIMEE} AS perimee, v.couleur, v.verifie_le, v.place_id,
                l.nom AS lieu_nom, l.ville AS lieu_ville, l.pays AS lieu_pays
            FROM commerces c JOIN verifications v ON v.commerce_id = c.id
            LEFT JOIN lieux l ON l.zone = c.zone
            WHERE v.statut = 'ok' AND v.couleur IN ({couleurs})"""
    sql += " AND c.zone = ? AND c.source IN ('osm', 'ville')"
    params = [zone]
    if type_ is not None:
        sql += " AND c.type = ?"
        params.append(type_)
    if not deja_vus:
        sql += " AND NOT EXISTS (SELECT 1 FROM constats s WHERE s.commerce_id = c.id)"
    if non_verifies and sans_site:
        # Tout site connu est déjà écarté : une page Facebook ne pénalise pas.
        sql += " ORDER BY perimee, COALESCE(c.vu_le, '') DESC, c.id"
    elif non_verifies:
        sql += """ ORDER BY perimee, CASE
            WHEN COALESCE(c.a_web, 0) NOT IN (0, '') THEN 2
            WHEN COALESCE(c.telephone, '') = '' AND COALESCE(c.courriel, '') = '' THEN 0
            ELSE 1 END, COALESCE(c.vu_le, '') DESC, c.id"""
    else:
        sql += (" ORDER BY perimee, CASE v.couleur WHEN 'jaune' THEN 0 WHEN 'rouge' THEN 1 ELSE 2 END,"
                " COALESCE(c.vu_le, '') DESC, c.id")
    lignes = conn.execute(sql, params).fetchall()
    return [ligne for ligne in lignes if not site_connu(ligne)] if sans_site else lignes


def selectionner_sites(conn, zone, type_=None, deja_vus=False) -> list:
    """Commerces dont OSM connaît déjà un site à eux, fiches récentes d'abord."""
    sql = f"""SELECT c.*, {_PERIMEE} AS perimee,
            l.nom AS lieu_nom, l.ville AS lieu_ville, l.pays AS lieu_pays
        FROM commerces c LEFT JOIN lieux l ON l.zone = c.zone
        WHERE c.zone = ? AND c.source = 'osm' AND NOT EXISTS (
            SELECT 1 FROM verifications v WHERE v.commerce_id = c.id AND v.couleur = 'ferme')"""
    params = [zone]
    if type_ is not None:
        sql += " AND c.type = ?"
        params.append(type_)
    if not deja_vus:
        sql += " AND NOT EXISTS (SELECT 1 FROM constats s WHERE s.commerce_id = c.id)"
    sql += " ORDER BY perimee, COALESCE(c.vu_le, '') DESC, c.id"
    return [ligne for ligne in conn.execute(sql, params) if site_connu(ligne)]


def rediger_site(commerce, analyse) -> dict:
    """Même présentation qu'un constat, avec les défauts relevés sur le site."""
    c = dict(commerce)
    site = site_connu(c)
    base = rediger({**c, "couleur": couleur(analyse), "verifie_le": analyse["analyse_le"]})
    raisons = raisons_site(analyse, f" le {analyse['analyse_le'].split('T')[0]}")
    if "mort" in analyse["codes"]:
        raisons.append("Attention : le lien d'OpenStreetMap peut être vieux ou mal écrit ; "
                       "chercher le site actuel sur le web.")
    if c.get("perimee"):
        raisons.append("Attention : vieille fiche OpenStreetMap, le commerce peut être fermé.")
    raisons.append("Semble indépendant : aucune chaîne détectée.")
    return {**base, "raisons": raisons, "site": site, "score": analyse["score"],
            "signaux": analyse["signaux"],
            "pages_vues": [*base["pages_vues"], {"titre": "Site du commerce", "url": site}],
            "a_verifier": {"titre": "Site du commerce — à ouvrir pour confirmer", "url": site}}


def rediger(commerce) -> dict:
    """Ne présenter comme pages vues que les sources du commerce importé."""
    c = dict(commerce)
    # Les bases antérieures aux contacts peuvent encore avoir seulement web.
    liens = json.loads(c["liens"]) if c.get("liens") else []
    if not isinstance(liens, list) or any(not isinstance(lien, str) for lien in liens):
        raise ValueError("liens de source invalides")
    if not liens and (c.get("web") or "").strip():
        liens = [c["web"].strip()]
    date = (c.get("verifie_le") or "").split("T")[0] or ABSENT
    jaune = c["couleur"] == "jaune"
    raisons = [f"Fiche Google Maps trouvée le {date}, sans site web à elle "
               "(aucun lien, ou seulement un réseau social ou une plateforme)." if jaune else
               f"Aucune fiche Google Maps correspondante trouvée le {date}."]
    vu_le = c.get("vu_le")
    if c["source"] == "ville":
        if vu_le:
            raisons.append(f"Inscrit « Ouvert » au registre de la Ville depuis le {vu_le}.")
        raisons.append("Cette source n'indique jamais de site, téléphone ou réseau ; "
                       "à confirmer sur le web.")
        page = {"titre": "Ville de Montréal", "url": VILLE_URL}
    else:
        if c["couleur"] == "orange":
            raisons.append("Un site ou réseau est connu dans la source." if liens else
                           "Un tag de site ou réseau est présent dans la source, mais son lien est vide ; "
                           "à confirmer sur le web.")
        else:
            raisons.append("Un réseau est connu dans la source, mais pas de site." if liens else
                           "Aucun site ni réseau inscrit dans la source.")
        if c.get("perimee"):
            raisons.append("Attention : fiche OpenStreetMap " + (f"inchangée depuis le {vu_le}" if vu_le
                           else "sans date") + ", le commerce peut être fermé.")
        elif vu_le:
            raisons.append(f"Fiche OpenStreetMap mise à jour le {vu_le}.")
        page = {"titre": "OpenStreetMap",
                "url": f"https://www.openstreetmap.org/{c['source_id']}"}
    if not jaune:
        raisons.append("« Rien trouvé » lors de cette recherche Google Maps ne prouve pas "
                       "une absence sur Internet.")
    raisons.append("Semble indépendant : aucune chaîne détectée.")
    quartier = c.get("zone")
    if c.get("lieu_ville"):
        ville = f"{c['lieu_ville']}, {c['lieu_pays']}"
        quartier = f"{c['lieu_nom']}, {ville}"
    else:
        ville = "Laval" if c["zone"] == "Laval" else "Montréal"
    requete = " ".join(part for part in (c.get("nom"), c.get("adresse"), ville) if part)
    lien = {"api": 1, "query": requete}
    if jaune and c.get("place_id"):
        lien["query_place_id"] = c["place_id"]
    return {
        "nom": c.get("nom") or ABSENT,
        "adresse": c.get("adresse") or ABSENT,
        "quartier": quartier or ABSENT,
        "type": (_TYPES.get(c["type"], c["type"]) if c["source"] == "osm" else c["type"]) or ABSENT,
        "telephone": c.get("telephone") or ABSENT,
        "courriel": c.get("courriel") or ABSENT,
        "liens": liens,
        "couleur": c["couleur"],
        "raisons": raisons,
        "pages_vues": [page],
        "verifie_le": c.get("verifie_le") or ABSENT,
        "a_verifier": {"titre": "Google Maps — fiche à ouvrir" if jaune else "Google Maps — recherche à faire",
                       "url": "https://www.google.com/maps/search/?" + urlencode(lien)},
    }


def texte(resultat) -> str:
    lignes = [f"{resultat['trouves']} constat(s) sur {resultat['demandes']} demandé(s)."]
    for index, c in enumerate(resultat["constats"], 1):
        lignes.extend([
            "", f"CONSTAT {index}/{resultat['demandes']} — {c['couleur']}",
            f"Lieu : {c['nom']} — {c['adresse']}",
            f"Quartier : {c['quartier']}", f"Activité : {c['type']}",
            f"Contacts : téléphone : {c['telephone']} · courriel : {c['courriel']}",
            "Liens connus : " + (", ".join(c["liens"]) or ABSENT),
            f"Vérifié le : {c['verifie_le']}", "Pourquoi :",
            *(f"- {raison}" for raison in c["raisons"]), "Pages vues :",
            *(f"- {page['titre']} : {page['url']}" for page in c["pages_vues"]),
            f"À vérifier : {c['a_verifier']['titre']} : {c['a_verifier']['url']}",
        ])
    if "sites_visites" in resultat:
        lignes.extend(["", f"Sites visités : {resultat['sites_visites']} · "
                       f"non jugés : {resultat['non_juges']}"])
    q = resultat["quota"]
    lignes.extend(["", f"Quota {resultat['tarif']} : jour {q['jour']}/{q['max_jour']} · "
                   f"mois {q['mois']}/{q['max_mois']}", resultat["attribution"]])
    return "\n".join(lignes)
