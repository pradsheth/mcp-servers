"""Offline tests: the map services are replaced by canned responses."""

import os
import ssl
import unittest
import urllib.parse
from unittest import mock

import certifi

from nearby_restaurants_mcp import restaurants as r

NOMINATIM = [{"lat": "30.2672", "lon": "-97.7431", "display_name": "Austin, Travis County, Texas, United States"}]
OVERPASS = {
    "elements": [
        {"type": "node", "id": 1, "lat": 30.2680, "lon": -97.7431,
         "tags": {"amenity": "fast_food", "name": "McDonald's", "brand": "McDonald's", "cuisine": "burger",
                  "addr:housenumber": "100", "addr:street": "Congress Ave", "addr:city": "Austin", "addr:state": "TX", "addr:postcode": "78701"}},
        {"type": "way", "id": 2, "center": {"lat": 30.2700, "lon": -97.7431},
         "tags": {"amenity": "restaurant", "name": "Joe's Tacos", "cuisine": "mexican;tex-mex"}},
        {"type": "node", "id": 3, "lat": 30.2673, "lon": -97.7431,
         "tags": {"amenity": "fast_food", "name": "Chipotle", "brand": "Chipotle", "cuisine": "mexican"}},
        {"type": "node", "id": 4, "lat": 30.2750, "lon": -97.7431,
         "tags": {"amenity": "fast_food", "name": "McDonald's", "brand": "McDonald's"}},
        {"type": "node", "id": 5, "lat": 30.2675, "lon": -97.7431, "tags": {"amenity": "restaurant"}},  # no name
    ]
}


class FakeFetch:
    def __init__(self):
        self.calls = []

    def __call__(self, url, data):
        self.calls.append((url, data))
        return NOMINATIM if "nominatim" in url else OVERPASS


class Tests(unittest.TestCase):
    def setUp(self):
        r._geocode_cache.clear()
        r._last_geocode = 0.0

    def test_search_by_location_sorted_by_distance(self):
        f = FakeFetch()
        out = r.search_nearby_restaurants(location="Austin, TX", fetch=f)
        self.assertEqual([p["name"] for p in out["restaurants"]], ["Chipotle", "McDonald's", "Joe's Tacos", "McDonald's"])
        first_mcd = out["restaurants"][1]
        self.assertEqual(first_mcd["address"], "100 Congress Ave, Austin TX 78701")
        self.assertEqual(out["restaurants"][2]["cuisine"], "mexican, tex-mex")
        self.assertEqual(out["restaurants"][2]["osm_url"], "https://www.openstreetmap.org/way/2")
        self.assertIn("OpenStreetMap", out["attribution"])

    def test_coordinates_skip_geocoding(self):
        f = FakeFetch()
        r.search_nearby_restaurants(latitude=30.2672, longitude=-97.7431, fetch=f)
        self.assertEqual(len(f.calls), 1)
        self.assertIn("overpass", f.calls[0][0])

    def test_brand_and_cuisine_filters(self):
        out = r.search_nearby_restaurants(latitude=30.2672, longitude=-97.7431, brand="mcdonald", fetch=FakeFetch())
        self.assertEqual(out["total_found"], 2)
        out = r.search_nearby_restaurants(latitude=30.2672, longitude=-97.7431, cuisine="Mexican", fetch=FakeFetch())
        self.assertEqual({p["name"] for p in out["restaurants"]}, {"Chipotle", "Joe's Tacos"})

    def test_limit_and_radius_clamped(self):
        f = FakeFetch()
        out = r.search_nearby_restaurants(latitude=30.2672, longitude=-97.7431, radius_meters=999999, limit=1, fetch=f)
        self.assertEqual(out["returned"], 1)
        self.assertEqual(out["origin"]["radius_meters"], r.MAX_RADIUS_M)
        query = urllib.parse.parse_qs(f.calls[0][1].decode())["data"][0]
        self.assertIn("around:10000,", query)
        self.assertIn("restaurant|fast_food", query)

    def test_brands_grouped(self):
        out = r.list_nearby_brands(latitude=30.2672, longitude=-97.7431, fetch=FakeFetch())
        self.assertEqual(out["brands"][0]["brand"], "McDonald's")
        self.assertEqual(out["brands"][0]["locations"], 2)
        self.assertEqual(out["independent_places"], 1)

    def test_geocode_cached_and_not_found(self):
        f = FakeFetch()
        r.geocode("Austin, TX", f)
        r.geocode("  austin,   tx ", f)
        self.assertEqual(len(f.calls), 1)
        with self.assertRaises(r.LookupError_):
            r.geocode("Nowhere", lambda u, d: [])

    def test_requires_location(self):
        with self.assertRaises(r.LookupError_):
            r.search_nearby_restaurants(fetch=FakeFetch())
        with self.assertRaises(r.LookupError_):
            r.search_nearby_restaurants(latitude=200, longitude=0, fetch=FakeFetch())



class SslTests(unittest.TestCase):
    def test_uses_certifi_bundle_by_default(self):
        with mock.patch.dict(os.environ, {}, clear=True), mock.patch("ssl.create_default_context") as cdc:
            r.make_ssl_context()
        cdc.assert_called_once_with(cafile=certifi.where())
        self.assertTrue(os.path.exists(certifi.where()))

    def test_respects_ssl_cert_file(self):
        with mock.patch.dict(os.environ, {"SSL_CERT_FILE": "/tmp/corp.pem"}, clear=True), mock.patch("ssl.create_default_context") as cdc:
            r.make_ssl_context()
        cdc.assert_called_once_with()

    def test_real_context_verifies_certificates(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            ctx = r.make_ssl_context()
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(ctx.check_hostname)
        self.assertGreater(ctx.cert_store_stats()["x509_ca"], 50)

    def test_fetch_passes_context_to_urlopen(self):
        resp = mock.MagicMock()
        resp.__enter__.return_value.read.return_value = b"[]"
        with mock.patch("urllib.request.urlopen", return_value=resp) as uo:
            r._http_fetch("https://example.invalid/x")
        self.assertIsInstance(uo.call_args.kwargs["context"], ssl.SSLContext)


if __name__ == "__main__":
    unittest.main()
