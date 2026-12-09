"""Optional Google Places (New) provider.

Used only when GOOGLE_PLACES_API_KEY is set. Results are returned to the caller and
never stored or cached by this server: the Google Maps Platform terms allow caching
only place IDs and (for up to 30 days) coordinates, so nothing is kept at all.

Docs: https://developers.google.com/maps/documentation/places/web-service/nearby-search
"""

from __future__ import annotations

import json
import os
from typing import Any, Callable

from . import restaurants as r

NEARBY_URL = "https://places.googleapis.com/v1/places:searchNearby"
TEXT_URL = "https://places.googleapis.com/v1/places:searchText"
ATTRIBUTION = "Data from Google Maps. Results must not be stored; open google_maps_url for details."
MAX_RESULTS = 20  # Google's per-request cap

# Pro SKU fields (5,000 free calls/month at time of writing).
PRO_FIELDS = ["id", "displayName", "formattedAddress", "location", "types", "primaryType", "googleMapsUri", "businessStatus"]
# Enterprise SKU fields (1,000 free calls/month). Off unless GOOGLE_PLACES_CONTACT_DETAILS=1.
CONTACT_FIELDS = ["websiteUri", "nationalPhoneNumber", "regularOpeningHours"]

RESTAURANT_TYPES = ["restaurant", "fast_food_restaurant"]
CAFE_TYPES = ["cafe", "coffee_shop"]

# A poster takes (url, json_body, headers) and returns parsed JSON. Swappable for tests.
Poster = Callable[[str, dict[str, Any], dict[str, str]], Any]


def api_key() -> str | None:
    return os.environ.get("GOOGLE_PLACES_API_KEY") or None


def contact_details_enabled() -> bool:
    return os.environ.get("GOOGLE_PLACES_CONTACT_DETAILS", "").lower() in ("1", "true", "yes")


def _http_post(url: str, body: dict[str, Any], headers: dict[str, str]) -> Any:
    import urllib.error
    import urllib.request

    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": r.USER_AGENT, **headers})
    try:
        with urllib.request.urlopen(req, timeout=r.REQUEST_TIMEOUT, context=r._get_ssl_context()) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            err = json.loads(e.read().decode("utf-8")).get("error", {})
            detail = f"{err.get('status', '')}: {err.get('message', '')}".strip(": ")
        except Exception:
            detail = e.reason
        hint = {403: " Check that the key is valid, Places API (New) is enabled, and billing is set up.",
                429: " Quota exceeded; check your quota in Google Cloud console."}.get(e.code, "")
        raise r.LookupError_(f"Google Places returned HTTP {e.code} ({detail}).{hint}") from e
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise r.LookupError_(f"Could not reach Google Places: {getattr(e, 'reason', e)}") from e


def _hours(place: dict[str, Any]) -> str | None:
    days = (place.get("regularOpeningHours") or {}).get("weekdayDescriptions")
    return "; ".join(days) if days else None


def _to_result(place: dict[str, Any], origin: tuple[float, float]) -> dict[str, Any] | None:
    loc = place.get("location") or {}
    lat, lon = loc.get("latitude"), loc.get("longitude")
    name = (place.get("displayName") or {}).get("text")
    if lat is None or lon is None or not name:
        return None
    dist = r.haversine_m(origin[0], origin[1], lat, lon)
    primary = place.get("primaryType")
    return {
        "name": name,
        "brand": None,  # Google doesn't expose a brand/chain field
        "type": primary,
        "cuisine": primary.removesuffix("_restaurant").replace("_", " ") if primary and primary.endswith("_restaurant") and primary not in ("fast_food_restaurant",) else None,
        "address": place.get("formattedAddress"),
        "distance_meters": round(dist),
        "distance_miles": round(dist / r.METERS_PER_MILE, 2),
        "latitude": lat,
        "longitude": lon,
        "website": place.get("websiteUri"),
        "phone": place.get("nationalPhoneNumber"),
        "opening_hours": _hours(place),
        "business_status": place.get("businessStatus"),
        "google_maps_url": place.get("googleMapsUri"),
        "google_place_id": place.get("id"),
    }


def search(
    origin: dict[str, Any],
    radius_meters: int,
    brand: str | None = None,
    cuisine: str | None = None,
    include_fast_food: bool = True,
    include_cafes: bool = False,
    limit: int = 20,
    post: Poster = _http_post,
    key: str | None = None,
) -> dict[str, Any]:
    key = key or api_key()
    if not key:
        raise r.LookupError_("Google Places isn't configured. Set GOOGLE_PLACES_API_KEY, or use provider 'osm'.")
    fields = PRO_FIELDS + (CONTACT_FIELDS if contact_details_enabled() else [])
    headers = {"X-Goog-Api-Key": key, "X-Goog-FieldMask": ",".join("places." + f for f in fields)}
    lat, lon = origin["latitude"], origin["longitude"]
    radius = float(max(50, min(radius_meters, 50000)))
    circle = {"circle": {"center": {"latitude": lat, "longitude": lon}, "radius": radius}}
    types = ["restaurant"] + (["fast_food_restaurant"] if include_fast_food else []) + (CAFE_TYPES if include_cafes else [])

    if brand or cuisine:
        # Nearby Search has no keyword filter, so use Text Search biased to the circle.
        text = " ".join(x for x in (brand, cuisine, "restaurant" if not brand else None) if x)
        body = {"textQuery": text, "locationBias": circle, "pageSize": MAX_RESULTS, "rankPreference": "DISTANCE"}
        data = post(TEXT_URL, body, headers)
    else:
        body = {"includedTypes": types, "maxResultCount": MAX_RESULTS, "rankPreference": "DISTANCE",
                "locationRestriction": circle}
        data = post(NEARBY_URL, body, headers)

    o = (lat, lon)
    places = []
    for p in data.get("places", []) or []:
        res = _to_result(p, o)
        if not res or res["distance_meters"] > radius:
            continue
        if brand and brand.lower() not in res["name"].lower():
            continue
        if cuisine:
            hay = " ".join([res["name"], *(p.get("types") or [])]).lower().replace("_", " ")
            if cuisine.lower() not in hay:
                continue
        if res["business_status"] in ("CLOSED_PERMANENTLY",):
            continue
        places.append(res)
    places.sort(key=lambda x: x["distance_meters"])
    limit = max(1, min(int(limit), MAX_RESULTS))
    origin = {**origin, "radius_meters": int(radius)}
    return {
        "source": "google_places",
        "origin": origin,
        "total_found": len(places),
        "returned": min(limit, len(places)),
        "restaurants": places[:limit],
        "note": "Google returns at most 20 places per search. Brand is not available from Google; use provider 'osm' or list_restaurant_brands_nearby for franchise lists.",
        "attribution": ATTRIBUTION,
    }
