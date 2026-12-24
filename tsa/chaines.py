"""Repérer chaînes et franchises pour ne garder que les commerces indépendants."""

from collections import defaultdict
from pathlib import Path

from tsa.geo import haversine_m
from tsa.texte import normaliser


# Relatif au paquet : la CLI peut être lancée depuis un autre dossier.
LISTE = Path(__file__).resolve().parent.parent / "config" / "chaines.txt"
EMPLACEMENTS_MIN = 3
# En deçà, deux lignes de même nom décrivent le même commerce en double.
DISTANCE_M = 75
# Un nom fait seulement de ces mots ne désigne aucune enseigne.
_GENERIQUES = set(normaliser(
    "dépanneur épicerie marché boulangerie pâtisserie boucherie fruiterie café bar pub "
    "pizza pizzeria sushi casse-croûte coiffure coiffeur salon barbier barbershop beauté "
    "ongles esthétique spa nettoyeur buanderie cordonnerie cordonnier couture tailleur "
    "bijouterie fleuriste librairie pharmacie clinique dentaire dentiste médicale "
    "vétérinaire optique garage auto mécanique lave-auto gym boutique magasin tabagie "
    "quincaillerie animalerie friperie vente en consignation"
).split())


# Hors Québec : noms de métier courants, qui ne désignent pas une enseigne.
_GENERIQUES_MONDE = _GENERIQUES | set(normaliser(
    "alimentation générale superette taxiphone kiosque hammam cafétéria fast food "
    "bakery butcher grocery market supermarket pharmacy hairdresser barber laundry florist "
    "coffee shop store hotel farmacia panadería pastelería peluquería carnicería frutería "
    "ferretería estanco bodega cafetería restaurante supermercado alimentación floristería "
    "papelería lavandería zapatería joyería óptica farmàcia forn perruqueria carnisseria "
    "fruiteria ferreteria cafeteria queviures estètica "
    "مطعم مقهى صيدلية مخبزة حلاق جزار بقالة حلويات "
    "薬局 食堂 居酒屋 喫茶店 美容室 理容室 歯科 コンビニ ラーメン"
).split())


def charger_liste(chemin=LISTE) -> tuple[set, set]:
    """Lire (noms exacts, noms contenus) ; « = » impose l'égalité, « # » commente."""
    exacts, contenus = set(), set()
    for ligne in Path(chemin).read_text(encoding="utf-8").splitlines():
        ligne = ligne.strip()
        nom = normaliser(ligne)
        if nom and not ligne.startswith("#"):
            (exacts if ligne.startswith("=") else contenus).add(nom)
    return exacts, contenus


def dans_liste(nom, liste) -> bool:
    """Comparer des mots entiers, sans accents ni ponctuation."""
    exacts, contenus = liste
    nom = normaliser(nom)
    return nom in exacts or any(f" {chaine} " in f" {nom} " for chaine in contenus)


def _emplacements(positions) -> int:
    distincts = []
    for position in positions:
        if all(haversine_m(*position, *autre) > DISTANCE_M for autre in distincts):
            distincts.append(position)
    return len(distincts)


def ids_chaines(conn, liste=None) -> set[int]:
    """Identifiants à exclure, calculés par pays sur toutes les zones importées.

    La liste locale est québécoise : ailleurs, seuls la marque OSM et le nom répété
    comptent, sinon un indépendant étranger homonyme serait écarté.
    """
    liste = charger_liste() if liste is None else liste
    exclus, par_nom = set(), defaultdict(list)
    for id_, nom, marque, lat, lon, pays in conn.execute(
            """SELECT c.id, c.nom, c.marque, c.lat, c.lon, l.code_pays
               FROM commerces c LEFT JOIN lieux l ON l.zone = c.zone"""):
        if marque or (pays is None and dans_liste(nom, liste)):
            exclus.add(id_)
        cle = normaliser(nom)
        if set(cle.split()) - (_GENERIQUES if pays is None else _GENERIQUES_MONDE):
            par_nom[pays, cle].append((id_, (lat, lon)))
    for lignes in par_nom.values():
        if (len(lignes) >= EMPLACEMENTS_MIN
                and _emplacements(position for _, position in lignes) >= EMPLACEMENTS_MIN):
            exclus.update(id_ for id_, _ in lignes)
    return exclus
