import copy
import unittest

from tsa.fusion import fusionner
from tsa.geo import haversine_m


def commerce(source, source_id, nom, lat=45.51, lon=-73.59, web=""):
    return {
        "source": source, "source_id": source_id, "nom": nom,
        "adresse": "12 Rue imaginaire", "type": "Restaurant",
        "lat": lat, "lon": lon, "zone": "Quartier fictif",
        "a_web": int(bool(web)), "web": web,
    }


class TestFusion(unittest.TestCase):
    def setUp(self):
        self.osm = commerce("osm", "node/1", "Café Étoile Nord",
                            web="https://etoile.example.invalid")
        self.ville = commerce("ville", "v1", "Cafe Etoile Nord", lat=45.5101)

    def test_fusion_doublon(self):
        osm, ville = [self.osm], [self.ville]
        before = copy.deepcopy((osm, ville))
        rows = fusionner(osm, ville)
        self.assertEqual(rows, [self.osm])
        self.assertEqual(rows[0]["a_web"], 1)
        self.assertEqual(rows[0]["web"], "https://etoile.example.invalid")
        self.assertEqual((osm, ville), before)

    def test_fusion_garde_distincts(self):
        for change in [{"lat": 45.52}, {"nom": "Boucherie Soleil"}]:
            with self.subTest(change=change):
                ville = dict(self.ville, **change)
                self.assertEqual(fusionner([self.osm], [ville]), [self.osm, ville])

    def test_seuils_inclusifs_et_configurables(self):
        ville = dict(self.ville, nom="Café Étoile Sud")
        distance = haversine_m(self.osm["lat"], self.osm["lon"],
                               ville["lat"], ville["lon"])
        self.assertEqual(fusionner([self.osm], [ville], distance, 0.5), [self.osm])
        self.assertEqual(fusionner([self.osm], [ville], distance - 0.01, 0.5),
                         [self.osm, ville])
        self.assertEqual(fusionner([self.osm], [ville], distance, 0.51),
                         [self.osm, ville])

    def test_listes_vides(self):
        self.assertEqual(fusionner([], []), [])
        self.assertEqual(fusionner([self.osm], []), [self.osm])
        self.assertEqual(fusionner([], [self.ville]), [self.ville])

    def test_compare_tous_les_osm_et_preserve_ordre(self):
        distinct = commerce("osm", "node/2", "Boucherie Soleil")
        restant = commerce("ville", "v2", "Boulangerie Nuage")
        autre = commerce("ville", "v3", "Épicerie Lune")
        self.assertEqual(
            fusionner([distinct, self.osm], [restant, self.ville, autre]),
            [distinct, self.osm, restant, autre],
        )
