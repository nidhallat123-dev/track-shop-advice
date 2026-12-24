import unittest

from tsa.geo import haversine_m, point_dans_zone


class TestGeo(unittest.TestCase):
    def test_haversine_plateau(self):
        depart = (45.5245, -73.5815)
        arrivee = (45.5265, -73.5795)
        distance = haversine_m(*depart, *arrivee)
        self.assertIsInstance(distance, float)
        self.assertAlmostEqual(distance, 270.0, delta=15.0)
        self.assertAlmostEqual(haversine_m(*arrivee, *depart), distance)
        self.assertEqual(haversine_m(*depart, *depart), 0.0)
        self.assertAlmostEqual(
            haversine_m(0.0, 0.0, 0.0, 1.0), 111_195.0, delta=100.0
        )
        self.assertAlmostEqual(
            haversine_m(0.0, 0.0, 0.0, 180.0), 20_015_087.0, delta=100.0
        )

    def test_point_dans_carre_et_trou(self):
        # Coordonnées (latitude, longitude), limites et orientations mélangées.
        segments = [
            ((45.54, -73.60), (45.54, -73.58)),
            ((45.56, -73.57), (45.56, -73.61)),
            ((45.52, -73.58), (45.54, -73.58)),
            ((45.50, -73.61), (45.56, -73.61)),
            ((45.52, -73.60), (45.52, -73.58)),
            ((45.50, -73.57), (45.50, -73.61)),
            ((45.52, -73.60), (45.54, -73.60)),
            ((45.56, -73.57), (45.50, -73.57)),
        ]
        for lat, lon, expected in [
            (45.51, -73.59, True),
            (45.53, -73.605, True),
            (45.53, -73.59, False),  # Trou.
            (45.57, -73.59, False),
            (45.49, -73.59, False),
            (45.53, -73.62, False),
            (45.53, -73.56, False),
            (45.50, -73.62, False),  # Rayon passant par les sommets.
            (45.52, -73.605, True),
        ]:
            with self.subTest(lat=lat, lon=lon):
                self.assertIs(point_dans_zone(lat, lon, segments), expected)
                self.assertIs(
                    point_dans_zone(lat, lon, [(b, a) for a, b in reversed(segments)]),
                    expected,
                )
        self.assertFalse(point_dans_zone(45.53, -73.59, []))
        autre_contour = [
            ((45.60, -73.61), (45.60, -73.59)),
            ((45.60, -73.59), (45.62, -73.59)),
            ((45.62, -73.59), (45.62, -73.61)),
            ((45.62, -73.61), (45.60, -73.61)),
        ]
        self.assertTrue(point_dans_zone(45.61, -73.60, segments + autre_contour))
