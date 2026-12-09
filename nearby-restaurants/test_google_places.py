"""Offline tests for the optional Google Places provider."""

import io
import json
import os
import unittest
import urllib.error
from unittest import mock

from nearby_restaurants_mcp import google_places as g
from nearby_restaurants_mcp import restaurants as r

ORIGIN = {"latitude": 30.2672, "longitude": -97.7431, "display_name": "Austin"}
PLACES = {
    "places": [
        {"id": "far", "displayName": {"text": "Taco Hut"}, "location": {"latitude": 30.2750, "longitude": -97.7431},
         "primaryType": "mexican_restaurant", "types": ["mexican_restaurant", "restaurant"], "formattedAddress": "2 B St",
         "googleMapsUri": "https://maps.google.com/?cid=2", "businessStatus": "OPERATIONAL"},
        {"id": "near", "displayName": {"text": "Chipotle Mexican Grill"}, "location": {"latitude": 30.2675, "longitude": -97.7431},
         "primaryType": "fast_food_restaurant", "types": ["fast_food_restaurant", "mexican_restaurant"],
         "formattedAddress": "1 A St", "googleMapsUri": "https://maps.google.com/?cid=1", "businessStatus": "OPERATIONAL",
         "regularOpeningHours": {"weekdayDescriptions": ["Monday: 10AM-10PM", "Tuesday: 10AM-10PM"]}},
        {"id": "closed", "displayName": {"text": "Old Diner"}, "location": {"latitude": 30.2676, "longitude": -97.7431},
         "primaryType": "diner", "types": ["diner", "restaurant"], "businessStatus": "CLOSED_PERMANENTLY"},
        {"id": "outside", "displayName": {"text": "Far Away Pizza"}, "location": {"latitude": 30.5, "longitude": -97.7431},
         "primaryType": "pizza_restaurant", "types": ["pizza_restaurant"]},
    ]
}


class FakePost:
    def __init__(self, data=PLACES):
        self.data, self.calls = data, []

    def __call__(self, url, body, headers):
        self.calls.append((url, body, headers))
        return self.data


class GoogleTests(unittest.TestCase):
    def test_requires_key(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(r.LookupError_):
                g.search(ORIGIN, 1600, post=FakePost())

    def test_nearby_request_shape(self):
        post = FakePost()
        with mock.patch.dict(os.environ, {"GOOGLE_PLACES_API_KEY": "k"}, clear=True):
            g.search(ORIGIN, 1600, post=post)
        url, body, headers = post.calls[0]
        self.assertEqual(url, g.NEARBY_URL)
        self.assertEqual(headers["X-Goog-Api-Key"], "k")
        self.assertIn("places.location", headers["X-Goog-FieldMask"])
        self.assertNotIn("websiteUri", headers["X-Goog-FieldMask"])  # Enterprise fields off by default
        self.assertNotIn(" ", headers["X-Goog-FieldMask"])
        self.assertEqual(body["includedTypes"], ["restaurant", "fast_food_restaurant"])
        self.assertEqual(body["maxResultCount"], 20)
        self.assertEqual(body["rankPreference"], "DISTANCE")
        self.assertEqual(body["locationRestriction"]["circle"]["radius"], 1600.0)

    def test_contact_fields_opt_in(self):
        post = FakePost()
        with mock.patch.dict(os.environ, {"GOOGLE_PLACES_API_KEY": "k", "GOOGLE_PLACES_CONTACT_DETAILS": "1"}, clear=True):
            g.search(ORIGIN, 1600, post=post, include_cafes=True)
        self.assertIn("places.websiteUri", post.calls[0][2]["X-Goog-FieldMask"])
        self.assertIn("coffee_shop", post.calls[0][1]["includedTypes"])

    def test_results_sorted_filtered_and_mapped(self):
        out = g.search(ORIGIN, 1600, post=FakePost(), key="k")
        names = [p["name"] for p in out["restaurants"]]
        self.assertEqual(names, ["Chipotle Mexican Grill", "Taco Hut"])  # closed + outside radius dropped
        first = out["restaurants"][0]
        self.assertEqual(first["google_maps_url"], "https://maps.google.com/?cid=1")
        self.assertEqual(first["opening_hours"], "Monday: 10AM-10PM; Tuesday: 10AM-10PM")
        self.assertIsNone(first["cuisine"])
        self.assertEqual(out["restaurants"][1]["cuisine"], "mexican")
        self.assertEqual(out["source"], "google_places")
        self.assertIn("Google", out["attribution"])

    def test_brand_uses_text_search_and_filters_name(self):
        post = FakePost()
        out = g.search(ORIGIN, 1600, brand="chipotle", post=post, key="k")
        url, body, _ = post.calls[0]
        self.assertEqual(url, g.TEXT_URL)
        self.assertEqual(body["textQuery"], "chipotle")
        self.assertIn("locationBias", body)
        self.assertEqual([p["name"] for p in out["restaurants"]], ["Chipotle Mexican Grill"])

    def test_cuisine_filter_matches_types(self):
        out = g.search(ORIGIN, 1600, cuisine="Mexican", post=FakePost(), key="k")
        self.assertEqual({p["name"] for p in out["restaurants"]}, {"Chipotle Mexican Grill", "Taco Hut"})

    def test_limit_capped_at_20(self):
        out = g.search(ORIGIN, 1600, limit=500, post=FakePost(), key="k")
        self.assertLessEqual(out["returned"], 20)

    def test_no_results_are_cached_between_calls(self):
        post = FakePost()
        g.search(ORIGIN, 1600, post=post, key="k")
        g.search(ORIGIN, 1600, post=post, key="k")
        self.assertEqual(len(post.calls), 2)

    def test_http_error_message(self):
        body = json.dumps({"error": {"status": "PERMISSION_DENIED", "message": "API key not valid."}}).encode()
        err = urllib.error.HTTPError(g.NEARBY_URL, 403, "Forbidden", {}, io.BytesIO(body))
        with mock.patch("urllib.request.urlopen", side_effect=err):
            with self.assertRaises(r.LookupError_) as cm:
                g._http_post(g.NEARBY_URL, {}, {})
        self.assertIn("HTTP 403 (PERMISSION_DENIED: API key not valid.)", str(cm.exception))
        self.assertIn("billing", str(cm.exception))


class ProviderSelectionTests(unittest.TestCase):
    def setUp(self):
        from nearby_restaurants_mcp import server
        self.server = server

    def test_auto_uses_osm_without_key(self):
        with mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch.object(r, "search_nearby_restaurants", return_value={"restaurants": []}) as osm, \
                mock.patch.object(g, "search") as goog:
            out = self.server.search_nearby_restaurants(latitude=30.2, longitude=-97.7)
        osm.assert_called_once()
        goog.assert_not_called()
        self.assertEqual(out["source"], "openstreetmap")

    def test_auto_uses_google_with_key(self):
        with mock.patch.dict(os.environ, {"GOOGLE_PLACES_API_KEY": "k"}, clear=True), \
                mock.patch.object(r, "search_nearby_restaurants") as osm, \
                mock.patch.object(g, "search", return_value={"source": "google_places"}) as goog:
            self.server.search_nearby_restaurants(latitude=30.2, longitude=-97.7)
        goog.assert_called_once()
        osm.assert_not_called()

    def test_osm_can_be_forced_with_key(self):
        with mock.patch.dict(os.environ, {"GOOGLE_PLACES_API_KEY": "k"}, clear=True), \
                mock.patch.object(r, "search_nearby_restaurants", return_value={}) as osm, \
                mock.patch.object(g, "search") as goog:
            self.server.search_nearby_restaurants(latitude=30.2, longitude=-97.7, provider="osm")
        osm.assert_called_once()
        goog.assert_not_called()

    def test_google_without_key_is_clear_error(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            out = self.server.search_nearby_restaurants(latitude=30.2, longitude=-97.7, provider="google")
        self.assertIn("GOOGLE_PLACES_API_KEY", out["error"])

    def test_bad_provider(self):
        self.assertIn("error", self.server.search_nearby_restaurants(latitude=1, longitude=1, provider="bing"))


if __name__ == "__main__":
    unittest.main()
