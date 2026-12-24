import json
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs

from tsa.config import load_config
from tsa.geo import point_dans_zone
from tsa.osm import (
    fetch_commerces,
    fetch_segments,
    parse_commerces,
    parse_segments,
    requete_commerces,
    requete_zone,
)


FIXTURES = Path(__file__).parent / "fixtures"
ZONE = "Quartier fictif"


def json_bytes(value):
    return json.dumps(value, ensure_ascii=False).encode("utf-8")


class TestOsm(unittest.TestCase):
    def setUp(self):
        self.cfg = load_config()
        # Sans secours, l'attente de 30 s s'applique.
        self.cfg.pop("overpass_secours", None)
        self.commerces = (FIXTURES / "overpass_commerces.json").read_bytes()
        self.zone = (FIXTURES / "overpass_zone.json").read_bytes()
        # Toute régression qui ajouterait une attente réelle échoue sans dormir.
        sleep_patch = patch("tsa.osm.time.sleep")
        self.sleep = sleep_patch.start()
        self.addCleanup(sleep_patch.stop)

    def test_requete_contient_zone_et_bbox(self):
        zone = 'Quartier "fictif" \\ test'
        relation = (
            'rel["boundary"="administrative"]'
            '["name"="Quartier \\"fictif\\" \\\\ test"]'
            '(45.4,-73.98,45.71,-73.47);'
        )
        query = requete_commerces(zone, self.cfg["bbox"])
        self.assertIn("[out:json]", query)
        self.assertIn(relation, query)
        self.assertIn("map_to_area->.a;", query)
        self.assertTrue(query.rstrip().endswith("out center meta;"))
        branches = [line.strip() for line in query.splitlines()
                    if line.strip().startswith("nwr")]
        self.assertEqual(len(branches), 4)
        for branch in branches:
            self.assertIn("(area.a)", branch)
            self.assertIn('["name"]', branch)
        self.assertIn('nwr(area.a)["shop"]["shop"!="vacant"]["name"];', branches)
        self.assertIn(
            'nwr(area.a)["amenity"~"^(restaurant|cafe|fast_food|bar|pub|'
            'ice_cream|pharmacy|dentist|doctors|veterinary|car_wash|'
            'driving_school)$"]["name"];', branches,
        )
        self.assertIn('nwr(area.a)["leisure"="fitness_centre"]["name"];', branches)
        self.assertIn(
            'nwr(area.a)["craft"~"^(shoemaker|tailor|key_cutter|photographer|'
            'jeweller)$"]["name"];', branches,
        )
        boundary = requete_zone(zone, self.cfg["bbox"])
        self.assertIn("[out:json]", boundary)
        self.assertIn(relation, boundary)
        self.assertTrue(boundary.rstrip().endswith("out geom;"))

    def test_parse_node_et_way_center(self):
        rows = parse_commerces(self.commerces, ZONE)
        self.assertEqual(rows, [
            {
                "source": "osm", "source_id": "node/123",
                "nom": "Café fictif des Nuages", "adresse": "12 Rue imaginaire",
                "type": "cafe", "lat": 45.51, "lon": -73.59, "zone": ZONE,
                "a_web": 0, "web": "", "marque": "", "noms_alt": "[]",
                "telephone": "", "courriel": "", "liens": "[]", "vu_le": "",
            },
            {
                "source": "osm", "source_id": "way/456",
                "nom": "Boulangerie fictive", "adresse": "Allée inventée",
                "type": "bakery", "lat": 45.515, "lon": -73.595, "zone": ZONE,
                "a_web": 1, "web": "https://boulangerie.example.invalid", "marque": "", "noms_alt": "[]",
                "telephone": "", "courriel": "", "vu_le": "",
                "liens": '["https://boulangerie.example.invalid", "https://contact.example.invalid", '
                         '"https://facebook.example.invalid/boulangerie"]',
            },
            {
                "source": "osm", "source_id": "relation/789",
                "nom": "Cordonnier fictif", "adresse": "", "type": "shoemaker",
                "lat": 45.512, "lon": -73.598, "zone": ZONE,
                "a_web": 1, "web": "https://facebook.example.invalid/cordonnier", "marque": "", "noms_alt": "[]",
                "telephone": "", "courriel": "", "vu_le": "",
                "liens": '["https://facebook.example.invalid/cordonnier"]',
            },
        ])

    def test_vu_le_garde_la_date_la_plus_recente(self):
        for tags, modifie, attendu in (
            ({}, "2009-08-08T01:02:03Z", "2009-08-08"),
            ({"check_date": "2025-08-27"}, "2023-01-01T00:00:00Z", "2025-08-27"),
            ({"check_date": "2010"}, "2023-01-01T00:00:00Z", "2023-01-01"),
            ({"check_date": "bientôt"}, None, ""),
        ):
            with self.subTest(attendu=attendu):
                element = {"type": "node", "id": 1, "lat": 45.51, "lon": -73.59,
                           "tags": {"name": "Commerce fictif", "shop": "books", **tags}}
                if modifie:
                    element["timestamp"] = modifie
                row = parse_commerces(json_bytes({"elements": [element]}), ZONE)[0]
                self.assertEqual(row["vu_le"], attendu)

    def test_a_web_facebook(self):
        rows = parse_commerces(self.commerces, ZONE)
        self.assertEqual(rows[2]["a_web"], 1)
        self.assertEqual(rows[2]["web"], "https://facebook.example.invalid/cordonnier")
        keys = ["website", "contact:website", "url", "facebook",
                "contact:facebook", "instagram", "contact:instagram"]
        for index, key in enumerate(keys):
            with self.subTest(first=key):
                tags = {"name": "Commerce fictif", "shop": "books"}
                tags.update({k: "https://example.invalid/" + k for k in keys[index:]})
                payload = {"elements": [{"type": "node", "id": 1,
                           "lat": 45.51, "lon": -73.59, "tags": tags}]}
                row = parse_commerces(json_bytes(payload), ZONE)[0]
                self.assertEqual(row["a_web"], 1)
                self.assertEqual(row["web"], tags[key])
                self.assertEqual(json.loads(row["liens"]), [tags[k] for k in keys[index:]])
        # La présence du tag, même vide, est le critère fixé par le plan.
        tags["contact:instagram"] = ""
        row = parse_commerces(json_bytes(payload), ZONE)[0]
        self.assertEqual((row["a_web"], row["web"]), (1, ""))

    def test_contacts_priorite_et_liens_complets_sans_doublon(self):
        tags = {"name": "Nuages", "shop": "books", "phone": " 514-555-0100 ",
                "contact:phone": "450-555-0100", "contact:mobile": "438-555-0100",
                "email": " info@nuages.invalid ", "contact:email": "autre@nuages.invalid",
                "website": "", "contact:website": "https://nuages.invalid",
                "url": "https://nuages.invalid", "facebook": " https://fb.invalid/nuages ",
                "contact:facebook": "https://fb.invalid/nuages", "instagram": "   ",
                "contact:instagram": "https://ig.invalid/nuages"}
        payload = {"elements": [{"type": "node", "id": 1, "lat": 45.5, "lon": -73.5,
                                 "tags": tags}]}
        for telephone, courriel in (("514-555-0100", "info@nuages.invalid"),
                                    ("450-555-0100", "autre@nuages.invalid"),
                                    ("438-555-0100", ""), ("", "")):
            row = parse_commerces(json_bytes(payload), ZONE)[0]
            self.assertEqual((row["telephone"], row["courriel"]), (telephone, courriel))
            self.assertEqual(json.loads(row["liens"]), ["https://nuages.invalid",
                             "https://fb.invalid/nuages", "https://ig.invalid/nuages"])
            self.assertEqual((row["web"], row["a_web"]), ("", 1))
            for key in ("phone", "contact:phone", "contact:mobile"):
                if tags[key].strip():
                    tags[key] = "  "
                    break
            for key in ("email", "contact:email"):
                if tags[key].strip():
                    tags[key] = ""
                    break

    def test_ignore_sans_nom(self):
        rows = parse_commerces(self.commerces, ZONE)
        self.assertNotIn("node/124", [r["source_id"] for r in rows])
        self.assertNotIn("node/125", [r["source_id"] for r in rows])
        self.assertTrue(all(r["nom"].strip() for r in rows))

    def test_ignore_shop_vacant(self):
        rows = parse_commerces(self.commerces, ZONE)
        self.assertNotIn("node/126", [r["source_id"] for r in rows])

    def test_ignore_positions_manquantes(self):
        rows = parse_commerces(self.commerces, ZONE)
        self.assertNotIn("node/127", [r["source_id"] for r in rows])
        self.assertNotIn("way/457", [r["source_id"] for r in rows])
        for element in [
            {"type": "node", "id": 1, "lon": -73.59},
            {"type": "node", "id": 2, "lat": None, "lon": -73.59},
            {"type": "way", "id": 3, "center": {"lat": 45.51}},
            {"type": "relation", "id": 4, "center": {"lon": -73.59}},
        ]:
            with self.subTest(element=element):
                element["tags"] = {"name": "Commerce fictif", "shop": "books"}
                self.assertEqual(parse_commerces(json_bytes({"elements": [element]}), ZONE), [])

    def test_parse_segments_trou(self):
        segments = parse_segments(self.zone)
        self.assertEqual(segments, [
            ((45.50, -73.61), (45.50, -73.57)),
            ((45.50, -73.57), (45.56, -73.57)),
            ((45.50, -73.61), (45.56, -73.61)),
            ((45.56, -73.61), (45.56, -73.57)),
            ((45.52, -73.60), (45.52, -73.58)),
            ((45.52, -73.58), (45.54, -73.58)),
            ((45.54, -73.58), (45.54, -73.60)),
            ((45.54, -73.60), (45.52, -73.60)),
        ])
        self.assertTrue(point_dans_zone(45.51, -73.59, segments))
        self.assertFalse(point_dans_zone(45.53, -73.59, segments))
        self.assertFalse(point_dans_zone(45.57, -73.59, segments))

    def test_zone_introuvable(self):
        for fetch in (fetch_segments, fetch_commerces):
            for elements in ([], [{"type": "node", "id": 1}]):
                with self.subTest(fetch=fetch.__name__, elements=elements):
                    http = Mock(return_value=json_bytes({"elements": elements}))
                    with self.assertRaises(ValueError) as raised:
                        fetch(ZONE, self.cfg, http)
                    self.assertEqual(str(raised.exception), "zone introuvable: " + ZONE)
                    http.assert_called_once()
        self.sleep.assert_not_called()

    def test_zone_valide_sans_commerces(self):
        http = Mock(side_effect=[self.zone, b'{"elements": []}'])
        self.assertEqual(fetch_commerces(ZONE, self.cfg, http), [])
        self.assertEqual(http.call_count, 2)
        self.sleep.assert_not_called()

    def test_reponse_incomplete_ne_vaut_pas_import_vide(self):
        for payload, error in (
            ({"elements": [], "remark": "runtime error: fixture interrompue"}, RuntimeError),
            ({}, ValueError),
        ):
            for endpoint in ("zone", "commerces"):
                with self.subTest(payload=payload, endpoint=endpoint):
                    prefix = [] if endpoint == "zone" else [self.zone]
                    fetch = fetch_segments if endpoint == "zone" else fetch_commerces
                    http = Mock(side_effect=prefix + [json_bytes(payload)])
                    with self.assertRaisesRegex(error, "Overpass.*(interrompue|invalide)"):
                        fetch(ZONE, self.cfg, http)
                    self.assertEqual(http.call_count, len(prefix) + 1)
        self.sleep.assert_not_called()

    def test_fetch_post_et_validation_avant_import(self):
        http = Mock(side_effect=[self.zone, self.commerces])
        self.assertEqual(fetch_commerces(ZONE, self.cfg, http),
                         parse_commerces(self.commerces, ZONE))
        self.assertEqual(http.call_count, 2)
        for request, expected in zip(http.call_args_list, (
            requete_zone(ZONE, self.cfg["bbox"]),
            requete_commerces(ZONE, self.cfg["bbox"]),
        )):
            url, data, headers = request.args
            self.assertEqual(url, "https://overpass-api.de/api/interpreter")
            self.assertIsInstance(data, bytes)
            self.assertEqual(parse_qs(data.decode("utf-8")), {"data": [expected]})
            self.assertEqual(headers, {
                "User-Agent": "track-shop-advice/0.1",
                "Content-Type": "application/x-www-form-urlencoded",
            })
        custom = dict(self.cfg, overpass_url="https://overpass.example.invalid/interpreter")
        http = Mock(return_value=self.zone)
        self.assertEqual(fetch_segments(ZONE, custom, http), parse_segments(self.zone))
        self.assertEqual(http.call_args.args[0], custom["overpass_url"])
        self.sleep.assert_not_called()

    def test_overpass_429_message(self):
        def http_429():
            return HTTPError(self.cfg["overpass_url"], 429, "Too Many Requests", {}, None)

        failures = (http_429, TimeoutError, lambda: URLError(TimeoutError()))
        # Tester chaque type d'échec sur la limite et sur les commerces.
        for endpoint in ("zone", "commerces"):
            prefix = [] if endpoint == "zone" else [self.zone]
            fetch = fetch_segments if endpoint == "zone" else fetch_commerces
            result = self.zone if endpoint == "zone" else self.commerces
            expected = (parse_segments(self.zone) if endpoint == "zone"
                        else parse_commerces(self.commerces, ZONE))
            for failure in failures:
                with self.subTest(endpoint=endpoint, failure=failure, success=True):
                    self.sleep.reset_mock()
                    http = Mock(side_effect=prefix + [failure(), result])
                    self.assertEqual(fetch(ZONE, self.cfg, http), expected)
                    self.assertEqual(http.call_count, len(prefix) + 2)
                    self.assertEqual(http.call_args_list[-2], http.call_args_list[-1])
                    self.sleep.assert_called_once_with(30)
                for second in (http_429, TimeoutError):
                    with self.subTest(endpoint=endpoint, failure=failure, second=second):
                        self.sleep.reset_mock()
                        http = Mock(side_effect=prefix + [failure(), second()])
                        with self.assertRaises(RuntimeError) as raised:
                            fetch(ZONE, self.cfg, http)
                        message = str(raised.exception)
                        self.assertIn("Overpass", message)
                        self.assertIn("après une relance", message)
                        self.assertIn("30", message)
                        self.assertTrue("429" in message or "délai" in message)
                        self.assertEqual(http.call_count, len(prefix) + 2)
                        self.sleep.assert_called_once_with(30)

    def test_autre_erreur_http_sans_relance(self):
        http = Mock(side_effect=HTTPError(
            self.cfg["overpass_url"], 403, "Forbidden", {}, None,
        ))
        with self.assertRaisesRegex(RuntimeError, "Overpass.*403"):
            fetch_segments(ZONE, self.cfg, http)
        http.assert_called_once()
        self.sleep.assert_not_called()

    def test_echec_http_apres_relance(self):
        http = Mock(side_effect=[TimeoutError(), HTTPError(
            self.cfg["overpass_url"], 503, "Service Unavailable", {}, None,
        )])
        with self.assertRaisesRegex(RuntimeError, "Overpass.*503.*après une relance"):
            fetch_segments(ZONE, self.cfg, http)
        self.assertEqual(http.call_count, 2)
        self.sleep.assert_called_once_with(30)


if __name__ == "__main__":
    unittest.main()
