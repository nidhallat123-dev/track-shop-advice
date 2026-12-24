import io
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock

from tsa.db import connect
from tsa.quota import QuotaEpuise, QuotaGuard


class TestQuota(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = str(Path(temp.name) / "tsa.sqlite")
        self.conn = self.open_connection()
        self.now = datetime(2026, 12, 31, 20, tzinfo=timezone.utc)
        self.notifier = Mock()
        self.guard = self.make_guard()

    def open_connection(self):
        conn = connect(self.path)
        self.addCleanup(conn.close)
        return conn

    def make_guard(self, conn=None, sku="text_pro", notifier=None):
        return QuotaGuard(
            self.conn if conn is None else conn, sku, 4000, 4990, 160,
            now=lambda: self.now,
            notifier=self.notifier if notifier is None else notifier,
        )

    def seed(self, n, day="2026-12-30", sku="text_pro"):
        with self.conn:
            self.conn.execute("INSERT INTO quota(sku, jour, n) VALUES (?, ?, ?)",
                              (sku, day, n))

    def test_reserver_incremente(self):
        self.assertEqual(self.guard.etat(),
                         {"jour": 0, "mois": 0, "max_jour": 160, "max_mois": 4990})
        self.assertIsNone(self.guard.reserver())
        self.assertFalse(self.conn.in_transaction)
        observer = self.open_connection()
        self.assertEqual(observer.execute("SELECT * FROM quota").fetchall(),
                         [("text_pro", "2026-12-31", 1)])
        self.make_guard(sku="autre_sku").reserver()
        self.assertEqual(self.guard.etat()["jour"], 1)
        self.assertEqual(self.make_guard(sku="autre_sku").etat()["jour"], 1)

        def reserve(_):
            conn = connect(self.path)
            try:
                self.make_guard(conn).reserver()
            finally:
                conn.close()

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(reserve, range(12)))
        self.assertEqual(self.guard.etat(),
                         {"jour": 13, "mois": 13, "max_jour": 160, "max_mois": 4990})
        self.notifier.assert_not_called()

    def test_aligner_monte_sans_jamais_descendre(self):
        self.seed(3)
        self.seed(2, day="2026-12-31")
        self.assertTrue(self.guard.aligner(10, 50))
        self.assertEqual((self.guard.etat()["jour"], self.guard.etat()["mois"]), (10, 50))
        # Mêmes chiffres, ou chiffres Google en retard : rien ne bouge.
        self.assertFalse(self.guard.aligner(10, 50))
        self.assertFalse(self.guard.aligner(0, 0))
        self.guard.reserver()
        self.assertEqual((self.guard.etat()["jour"], self.guard.etat()["mois"]), (11, 51))
        # Google rattrape son retard : cet appel n'est pas compté deux fois.
        self.assertFalse(self.guard.aligner(11, 51))
        self.assertEqual(self.guard.etat()["mois"], 51)

    def test_appels_inconnus_retenus_contre_chaque_tarif(self):
        autre = self.make_guard(sku="text_enterprise")
        self.guard.reserver()
        autre.reserver()
        self.assertFalse(self.guard.aligner(2, 2))
        self.assertTrue(autre.aligner(5, 9))
        self.assertEqual(self.guard.total(), (5, 9))
        for guard in (self.guard, autre):
            self.assertEqual((guard.etat()["jour"], guard.etat()["mois"]), (4, 8))

    def test_aligner_bloque_apres_base_effacee(self):
        self.guard.aligner(0, 4990)
        with redirect_stdout(io.StringIO()), self.assertRaises(QuotaEpuise):
            self.guard.reserver()
        self.now = datetime(2027, 1, 1, 20, tzinfo=timezone.utc)
        self.guard.reserver()
        self.assertEqual(self.guard.etat()["mois"], 1)

    def test_stop_jour_a_160(self):
        for _ in range(160):
            self.guard.reserver()
        before = self.guard.etat()
        with redirect_stdout(io.StringIO()), self.assertRaises(QuotaEpuise):
            self.guard.reserver()
        self.assertEqual(before["jour"], 160)
        self.assertEqual(self.guard.etat(), before)
        self.assertFalse(self.conn.in_transaction)

    def test_stop_mois_a_4990(self):
        self.seed(4990)
        before = self.guard.etat()
        with redirect_stdout(io.StringIO()), self.assertRaises(QuotaEpuise):
            self.guard.reserver()
        self.assertEqual(self.guard.etat(), before)
        self.assertEqual(before["mois"], 4990)
        self.assertEqual(self.conn.execute(
            "SELECT COUNT(*) FROM quota WHERE jour = '2026-12-31'"
        ).fetchone()[0], 0)

    def test_alerte_a_4000_une_fois(self):
        self.seed(3999)
        self.notifier.side_effect = RuntimeError("notification indisponible")
        output = io.StringIO()
        with redirect_stdout(output):
            self.guard.reserver()
            self.assertEqual(self.guard.etat()["mois"], 4000)
            self.guard.reserver()
        self.assertEqual(self.guard.etat()["mois"], 4001)
        self.notifier.assert_called_once()
        self.assertEqual(len(self.notifier.call_args.args), 2)
        self.assertEqual(len(output.getvalue().splitlines()), 1)
        self.assertIn("4000", output.getvalue())
        self.assertIn("text_pro", output.getvalue())

    def test_mois_en_heure_pacifique(self):
        self.now = datetime(2027, 1, 1, 5, tzinfo=timezone.utc)
        self.seed(10)
        self.seed(20, "2026-11-30")
        self.seed(30, "2027-01-01")
        self.guard.reserver()
        self.assertEqual(self.conn.execute(
            "SELECT n FROM quota WHERE sku = 'text_pro' AND jour = '2026-12-31'"
        ).fetchone(), (1,))
        self.assertEqual(self.guard.etat(),
                         {"jour": 1, "mois": 11, "max_jour": 160, "max_mois": 4990})
        self.now = datetime(2027, 1, 1, 8, tzinfo=timezone.utc)
        self.guard.reserver()
        self.assertEqual(self.guard.etat()["jour"], 31)
        self.assertEqual(self.guard.etat()["mois"], 31)

    def test_reservation_persistante_apres_reouverture(self):
        self.seed(3999)
        with redirect_stdout(io.StringIO()):
            self.guard.reserver()
        observer = self.open_connection()
        self.assertEqual(self.make_guard(observer).etat()["mois"], 4000)
        self.conn.close()
        guard = self.make_guard(self.open_connection())
        output = io.StringIO()
        with redirect_stdout(output):
            guard.reserver()
        self.assertEqual(guard.etat()["mois"], 4001)
        self.assertEqual(observer.execute(
            "SELECT n FROM quota WHERE sku = 'text_pro' AND jour = '2026-12-31'"
        ).fetchone(), (2,))
        self.notifier.assert_called_once()
        self.assertEqual(output.getvalue(), "")

    def test_stop_notifie_sans_incrementer(self):
        self.seed(160, "2026-12-31")
        self.seed(4990, sku="mensuel")
        for sku in ("text_pro", "mensuel"):
            with self.subTest(sku=sku):
                notifier = Mock(side_effect=RuntimeError("notification indisponible"))
                guard = self.make_guard(sku=sku, notifier=notifier)
                before = self.conn.execute("SELECT * FROM quota ORDER BY sku, jour").fetchall()
                output = io.StringIO()
                with redirect_stdout(output), self.assertRaises(QuotaEpuise):
                    guard.reserver()
                self.assertEqual(self.conn.execute(
                    "SELECT * FROM quota ORDER BY sku, jour"
                ).fetchall(), before)
                notifier.assert_called_once()
                title, message = notifier.call_args.args
                self.assertTrue(title)
                self.assertIn(sku, message)
                self.assertIn(message, output.getvalue())
                self.assertEqual(len(output.getvalue().splitlines()), 1)
