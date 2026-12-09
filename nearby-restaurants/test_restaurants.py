"""Offline tests: the map services are replaced by canned responses."""

import io
import os
import ssl
import unittest
import urllib.error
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



def http_error(code, reason, body=b""):
    return urllib.error.HTTPError("https://x.example/api", code, reason, {}, io.BytesIO(body))


class ErrorHandlingTests(unittest.TestCase):
    def setUp(self):
        r._geocode_cache.clear()
        p = mock.patch("time.sleep")
        p.start()
        self.addCleanup(p.stop)

    def test_http_error_message_names_host_status_and_body(self):
        with mock.patch("urllib.request.urlopen", side_effect=http_error(406, "Not Acceptable", b"<p>Blocked</p>")):
            with self.assertRaises(r.FetchError) as cm:
                r._http_fetch("https://overpass-api.de/api/interpreter", b"x")
        msg = str(cm.exception)
        self.assertIn("overpass-api.de returned HTTP 406 Not Acceptable", msg)
        self.assertIn("Blocked", msg)
        self.assertFalse(cm.exception.retryable)

    def test_cert_error_message_explains(self):
        err = urllib.error.URLError(ssl.SSLCertVerificationError(1, "unable to get local issuer certificate"))
        err.reason.verify_message = "unable to get local issuer certificate"
        with mock.patch("urllib.request.urlopen", side_effect=err):
            with self.assertRaises(r.FetchError) as cm:
                r._http_fetch("https://nominatim.openstreetmap.org/search?q=x")
        self.assertIn("certificate", str(cm.exception))
        self.assertIn("SSL_CERT_FILE", str(cm.exception))

    def test_non_json_body(self):
        resp = mock.MagicMock()
        resp.__enter__.return_value.read.return_value = b"<html><body>Too busy, try again</body></html>"
        with mock.patch("urllib.request.urlopen", return_value=resp):
            with self.assertRaises(r.FetchError) as cm:
                r._http_fetch("https://a.example/api")
        self.assertIn("a.example returned an error page instead of results: Too busy, try again", str(cm.exception))
        self.assertTrue(cm.exception.retryable)

    def test_overpass_xhtml_error_page_is_summarized(self):
        page = b"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Strict//EN" "http://www.w3.org/TR/xhtml1/DTD/xhtml1-strict.dtd">
<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="en" lang="en">
<head><meta http-equiv="content-type" content="text/html; charset=utf-8" lang="en"/><title>OSM3S Response</title></head>
<body>
<p>The data included in this document is from www.openstreetmap.org. The data is made available under ODbL.</p>
<p><strong style="color:#FF0000">Error</strong>: runtime error: open64: 0 Success /osm3s_osm_base Dispatcher_Client::request_read_and_idx::rate_limited. Please check /api/status for the quota of your IP address. </p>
</body></html>"""
        resp = mock.MagicMock()
        resp.__enter__.return_value.read.return_value = page
        with mock.patch("urllib.request.urlopen", return_value=resp):
            with self.assertRaises(r.FetchError) as cm:
                r._http_fetch("https://overpass.private.coffee/api/interpreter", b"x")
        msg = str(cm.exception)
        self.assertIn("Error: runtime error", msg)
        self.assertIn("rate_limited", msg)
        self.assertNotIn("DOCTYPE", msg)
        self.assertNotIn("ODbL", msg)
        self.assertTrue(cm.exception.retryable)

    def test_last_working_server_is_tried_first(self):
        r._last_good_overpass = None
        calls = []

        def fetch(url, data):
            calls.append(url)
            if url != r.OVERPASS_URLS[-1]:
                raise r.FetchError("down", retryable=False)
            return OVERPASS

        r.overpass_query("q", fetch)
        calls.clear()
        r.overpass_query("q", fetch)
        self.assertEqual(calls, [r.OVERPASS_URLS[-1]])
        r._last_good_overpass = None

    def test_overpass_falls_back_to_next_server(self):
        calls = []

        def fetch(url, data):
            calls.append(url)
            if "first" in url:
                raise r.FetchError("first.example returned HTTP 406", retryable=False)
            return OVERPASS

        out = r.overpass_query("q", fetch, urls=("https://first.example/api", "https://second.example/api"))
        self.assertEqual(out, OVERPASS)
        self.assertEqual(calls, ["https://first.example/api", "https://second.example/api"])

    def test_overpass_retries_once_on_rate_limit(self):
        calls = []

        def fetch(url, data):
            calls.append(url)
            if len(calls) == 1:
                raise r.FetchError("a.example returned HTTP 429", retryable=True)
            return OVERPASS

        self.assertEqual(r.overpass_query("q", fetch, urls=("https://a.example/api",)), OVERPASS)
        self.assertEqual(len(calls), 2)

    def test_overpass_runtime_remark_counts_as_failure(self):
        def fetch(url, data):
            if "a." in url:
                return {"elements": [], "remark": "runtime error: Query timed out"}
            return OVERPASS

        self.assertEqual(r.overpass_query("q", fetch, urls=("https://a.example/api", "https://b.example/api")), OVERPASS)

    def test_all_servers_failing_lists_every_reason(self):
        def fetch(url, data):
            raise r.FetchError(f"{urllib.parse.urlsplit(url).netloc} returned HTTP 504", retryable=True)

        with self.assertRaises(r.LookupError_) as cm:
            r.overpass_query("q", fetch, urls=("https://a.example/api", "https://b.example/api"))
        self.assertIn("a.example returned HTTP 504", str(cm.exception))
        self.assertIn("b.example returned HTTP 504", str(cm.exception))

    def test_search_surfaces_error_through_lookup_error(self):
        def fetch(url, data):
            raise r.FetchError("x returned HTTP 406", retryable=False)

        with self.assertRaises(r.LookupError_):
            r.search_nearby_restaurants(latitude=30.2, longitude=-97.7, fetch=fetch)

    def test_timeout_is_reported_and_not_retried(self):
        with mock.patch("urllib.request.urlopen", side_effect=TimeoutError("timed out")):
            with self.assertRaises(r.FetchError) as cm:
                r._http_fetch("https://slow.example/api", timeout=3)
        self.assertIn("slow.example: no answer within 3 seconds", str(cm.exception))
        self.assertFalse(cm.exception.retryable)

    def test_check_cli_prints_progress_and_result(self):
        from nearby_restaurants_mcp import server

        def fake_check(progress=None):
            progress("Checking overpass a.example...")
            return {"search_will_work": False, "services": {}}

        out = io.StringIO()
        with mock.patch.object(server.r, "check_services", side_effect=fake_check), \
                mock.patch("sys.argv", ["nearby-restaurants-mcp", "--check"]), \
                mock.patch("sys.stdout", out), self.assertRaises(SystemExit) as cm:
            server.main()
        self.assertEqual(cm.exception.code, 1)
        self.assertIn("Checking overpass a.example...", out.getvalue())
        self.assertIn("RESULT: searches will fail", out.getvalue())

    def test_check_services_reports_each_service(self):
        def fetch(url, data):
            if "nominatim" in url:
                return NOMINATIM
            if "overpass-api.de" in url:
                raise r.FetchError("overpass-api.de returned HTTP 406")
            return OVERPASS

        rep = r.check_services(fetch)
        self.assertTrue(rep["search_will_work"])
        self.assertFalse(rep["all_ok"])
        bad = [k for k, v in rep["services"].items() if not v["ok"]]
        self.assertEqual(bad, ["overpass overpass-api.de"])
        self.assertIn("ca_bundle", rep)


if __name__ == "__main__":
    unittest.main()
