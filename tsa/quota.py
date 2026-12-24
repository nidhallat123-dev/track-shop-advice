"""Réservations SQLite atomiques, sans remboursement, par SKU et date pacifique."""

from datetime import datetime, timezone
from zoneinfo import ZoneInfo


class QuotaEpuise(Exception):
    """Une limite quotidienne ou mensuelle interdit la réservation."""


def _now():
    return datetime.now(timezone.utc)


def _notifier(titre, message):
    """Le raccordement macOS sera injecté par la CLI."""


# Google compte les recherches sans dire leur tarif. Celles que l'outil ne
# connaît pas sont donc retenues contre chaque plafond, par prudence.
INCONNU = "inconnu"


class QuotaGuard:
    def __init__(self, conn, sku, alerte_mois, max_mois, max_jour,
                 now=_now, notifier=_notifier):
        self.conn = conn
        self.sku = sku
        self.alerte_mois = alerte_mois
        self.max_mois = max_mois
        self.max_jour = max_jour
        self.now = now
        self.notifier = notifier

    def _jour(self):
        instant = self.now()
        if instant.tzinfo is None or instant.utcoffset() is None:
            raise ValueError("now() doit renvoyer un datetime conscient du fuseau")
        return instant.astimezone(ZoneInfo("America/Los_Angeles")).date().isoformat()

    def _consommation(self, jour):
        return self.conn.execute("""
            SELECT COALESCE(SUM(CASE WHEN jour = ? THEN n ELSE 0 END), 0),
                   COALESCE(SUM(n), 0)
            FROM quota WHERE sku IN (?, ?) AND substr(jour, 1, 7) = ?
        """, (jour, self.sku, INCONNU, jour[:7])).fetchone()

    def _total(self, jour):
        return self.conn.execute("""
            SELECT COALESCE(SUM(CASE WHEN jour = ? THEN n ELSE 0 END), 0),
                   COALESCE(SUM(n), 0)
            FROM quota WHERE substr(jour, 1, 7) = ?
        """, (jour, jour[:7])).fetchone()

    def total(self) -> tuple:
        """Recherches du jour et du mois, tous tarifs confondus."""
        return tuple(self._total(self._jour()))

    def _annoncer(self, titre, message):
        print(message)
        try:
            self.notifier(titre, message)
        except Exception:
            pass

    def reserver(self) -> None:
        stop = None
        alerte = False
        with self.conn:
            # Le verrou d'écriture précède la lecture : deux connexions ne
            # peuvent pas réserver simultanément la dernière place disponible.
            self.conn.execute("BEGIN IMMEDIATE")
            jour = self._jour()
            n_jour, n_mois = self._consommation(jour)
            if n_mois >= self.max_mois:
                stop = f"Quota {self.sku} épuisé : plafond mensuel de {self.max_mois} atteint."
            elif n_jour >= self.max_jour:
                stop = f"Quota {self.sku} épuisé : plafond quotidien de {self.max_jour} atteint."
            else:
                self.conn.execute("""
                    INSERT INTO quota(sku, jour, n) VALUES (?, ?, 1)
                    ON CONFLICT(sku, jour) DO UPDATE SET n = quota.n + 1
                """, (self.sku, jour))
                alerte = n_mois == self.alerte_mois - 1
        # Commit effectué avant tout retour, notification ou exception de quota.
        if stop is not None:
            self._annoncer("Quota épuisé", stop)
            raise QuotaEpuise(stop)
        if alerte:
            self._annoncer(
                "Alerte quota",
                f"Alerte quota {self.sku} : {self.alerte_mois} appels consommés ce mois.",
            )

    def aligner(self, jour_reel: int, mois_reel: int) -> bool:
        """Monter le compteur au compte réel de Google, sans jamais le baisser."""
        with self.conn:
            self.conn.execute("BEGIN IMMEDIATE")
            jour = self._jour()
            n_jour, n_mois = self._total(jour)
            manque_jour = max(0, jour_reel - n_jour)
            # Le jour « 00 » porte les appels des jours passés inconnus d'ici :
            # il compte dans le mois, jamais dans la journée.
            manque_mois = max(0, mois_reel - n_mois - manque_jour)
            for cle, manque in ((jour, manque_jour), (f"{jour[:7]}-00", manque_mois)):
                if manque:
                    self.conn.execute("""
                        INSERT INTO quota(sku, jour, n) VALUES (?, ?, ?)
                        ON CONFLICT(sku, jour) DO UPDATE SET n = quota.n + excluded.n
                    """, (INCONNU, cle, manque))
        return bool(manque_jour or manque_mois)

    def etat(self) -> dict:
        n_jour, n_mois = self._consommation(self._jour())
        return {"jour": n_jour, "mois": n_mois,
                "max_jour": self.max_jour, "max_mois": self.max_mois}
