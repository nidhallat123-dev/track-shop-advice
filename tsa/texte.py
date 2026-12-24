"""Normalisation Unicode et comparaison des noms de commerces."""

import unicodedata


MOTS_VIDES = {
    "le", "la", "les", "l", "de", "du", "des", "d", "et", "the",
    "inc", "enr", "ltee", "restaurant", "resto",
}


def _sans_espaces(nom) -> bool:
    """Écritures chinoise, japonaise ou thaïe, sans espaces entre les mots."""
    return any("\u2e80" <= c <= "\u9fff" or "\uf900" <= c <= "\ufaff"
               or "\uff00" <= c <= "\uffef" or "\u0e00" <= c <= "\u0e7f" for c in nom)


def _paires(nom) -> set:
    nom = nom.replace(" ", "")
    return {nom[i:i + 2] for i in range(len(nom) - 1)} or {nom}


def normaliser(nom: str) -> str:
    """Retirer accents et mots vides, séparer la ponctuation et réduire les espaces."""
    if _sans_espaces(nom):
        # Pleine et demi-chasse : « ＡＢＣ » et « ABC » sont le même nom.
        nom = unicodedata.normalize("NFKC", nom)
    sans_accents = "".join(
        caractere
        for caractere in unicodedata.normalize("NFD", nom.lower())
        if unicodedata.category(caractere) != "Mn"
    )
    mots = "".join(
        caractere if caractere.isalnum() else " "
        for caractere in sans_accents
    ).split()
    return " ".join(mot for mot in mots if mot not in MOTS_VIDES)


def similarite(a, b) -> float:
    """Jaccard des tokens, ou 1.0 pour deux noms non vides avec contenance."""
    a, b = normaliser(a), normaliser(b)
    if not a or not b:
        return 0.0
    if a in b or b in a:
        return 1.0
    if _sans_espaces(a) and _sans_espaces(b):
        paires_a, paires_b = _paires(a), _paires(b)
        return 2 * len(paires_a & paires_b) / (len(paires_a) + len(paires_b))
    tokens_a, tokens_b = set(a.split()), set(b.split())
    return len(tokens_a & tokens_b) / len(tokens_a | tokens_b)
