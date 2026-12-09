"""Nearby restaurant lookup backed by OpenStreetMap (Nominatim + Overpass).

This module has no MCP dependency so it can be tested and reused on its own.
Both services are free and need no API key, but they have usage policies:
  * Nominatim: at most 1 request per second, identify your app with a User-Agent.
    https://operations.osmfoundation.org/policies/nominatim/
  * Overpass: keep queries small and infrequent.
    https://dev.overpass-api.de/overpass-doc/en/preface/commons.html
Data is (c) OpenStreetMap contributors, ODbL. Attribution is included in results.
"""

from __future__ import annotations

import json
import math
import os
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

import certifi

USER_AGENT = os.environ.get("NEARBY_RESTAURANTS_USER_AGENT", "nearby-restaurants-mcp/0.4 (+https://github.com/pradsheth/mcp-servers)")
NOMINATIM_URL = os.environ.get("NOMINATIM_URL", "https://nominatim.openstreetmap.org/search")
# Public Overpass servers, tried in order until one answers. After a success, later
# searches start with the server that last worked. VK Maps is first because it has
# no stated limits and answered reliably in real use; overpass-api.de discourages
# app traffic and often times out, so it is last.
# Override with OVERPASS_URL (one URL, or several separated by commas).
# A regional dresel.systems mirror (chosen from the search location) is tried second.
# If every Overpass server fails, searches fall back to Nominatim (see nominatim_places).
DEFAULT_OVERPASS_URLS = (
    "https://maps.vk.com/osm/tools/overpass/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://overpass-api.de/api/interpreter",
)
DRESEL_URL = "https://ovp.dresel.systems/{region}/interpreter"
OVERPASS_URLS_OVERRIDE = tuple(u.strip() for u in os.environ.get("OVERPASS_URL", "").split(",") if u.strip())
OVERPASS_URLS = OVERPASS_URLS_OVERRIDE or DEFAULT_OVERPASS_URLS
# overpass-api.de is often slow rather than down, so it gets longer than the others.
SLOW_SERVER_TIMEOUT = {"overpass-api.de": 25.0}
# Total seconds to spend on Overpass before falling back to Nominatim.
OVERPASS_BUDGET = float(os.environ.get("NEARBY_RESTAURANTS_OVERPASS_BUDGET", "40"))


def dresel_region(lat: float, lon: float) -> str:
    """Pick the dresel.systems regional endpoint that covers a point (roughly)."""
    if lon < -30:
        return "api-na" if lat >= 15 else ("api-ca" if lat >= 7 else "api-sa")
    if lon < 60:
        return "api" if lat >= 35 else "api-af"
    if lon >= 110 and lat < 0:
        return "api-oc"
    return "api-as"


def overpass_urls_for(lat: float | None = None, lon: float | None = None) -> tuple[str, ...]:
    if OVERPASS_URLS_OVERRIDE:
        return OVERPASS_URLS_OVERRIDE
    if lat is None or lon is None:
        return DEFAULT_OVERPASS_URLS
    first, *rest = DEFAULT_OVERPASS_URLS
    return (first, DRESEL_URL.format(region=dresel_region(lat, lon)), *rest)
REFERER = "https://github.com/pradsheth/mcp-servers"
RETRYABLE_STATUS = {429, 500, 502, 503, 504}
# Seconds to wait for one server before giving up on it. Keeps a full search
# (geocode + up to 3 Overpass servers) well under typical MCP client timeouts.
REQUEST_TIMEOUT = float(os.environ.get("NEARBY_RESTAURANTS_TIMEOUT", "15"))
ATTRIBUTION = "Data (c) OpenStreetMap contributors, ODbL. https://www.openstreetmap.org/copyright"

DEFAULT_RADIUS_M = 1600  # about 1 mile
MAX_RADIUS_M = 10000
MAX_LIMIT = 100
PLACE_TYPES = ("restaurant", "fast_food", "cafe")
METERS_PER_MILE = 1609.344

# A fetcher takes (url, data_or_None) and returns parsed JSON. Swappable for tests.
Fetcher = Callable[[str, bytes | None], Any]


class LookupError_(Exception):
    """A user-facing error (bad input, place not found, service unavailable)."""


class FetchError(LookupError_):
    """An HTTP request to a map service failed. The message says which host and why."""

    def __init__(self, message: str, retryable: bool = True):
        super().__init__(message)
        self.retryable = retryable


def make_ssl_context() -> ssl.SSLContext:
    """TLS context that works on every Python install.

    Some Pythons (notably the python.org macOS installer) ship without system CA
    certificates, which breaks HTTPS with CERTIFICATE_VERIFY_FAILED. Use certifi's
    CA bundle by default; honor SSL_CERT_FILE / SSL_CERT_DIR if the user set them
    (e.g. for a corporate proxy).
    """
    if os.environ.get("SSL_CERT_FILE") or os.environ.get("SSL_CERT_DIR"):
        return ssl.create_default_context()
    return ssl.create_default_context(cafile=certifi.where())


_ssl_context: ssl.SSLContext | None = None


def _get_ssl_context() -> ssl.SSLContext:
    global _ssl_context
    if _ssl_context is None:
        _ssl_context = make_ssl_context()
    return _ssl_context


def _http_fetch(url: str, data: bytes | None = None, timeout: float | None = None) -> Any:
    timeout = timeout or REQUEST_TIMEOUT
    host = urllib.parse.urlsplit(url).netloc
    headers = {"User-Agent": USER_AGENT, "Referer": REFERER, "Accept": "*/*"}
    req = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_get_ssl_context()) as resp:
            body = resp.read()
    except urllib.error.HTTPError as e:
        try:
            detail = " ".join(e.read(300).decode("utf-8", "replace").split())
        except Exception:
            detail = ""
        hint = {429: " (rate limited)", 406: " (request refused by the server's filters)", 504: " (server busy)"}.get(e.code, "")
        msg = f"{host} returned HTTP {e.code} {e.reason}{hint}"
        raise FetchError(msg + (f": {detail[:200]}" if detail else ""), retryable=e.code in RETRYABLE_STATUS) from e
    except urllib.error.URLError as e:
        reason = e.reason
        if isinstance(reason, ssl.SSLCertVerificationError):
            raise FetchError(
                f"{host}: TLS certificate check failed ({reason.verify_message}). "
                f"CA bundle in use: {os.environ.get('SSL_CERT_FILE') or certifi.where()}. "
                "If you're behind a company proxy, set SSL_CERT_FILE to its certificate.",
                retryable=False,
            ) from e
        if isinstance(reason, TimeoutError):
            raise FetchError(f"{host}: no answer within {timeout:g} seconds", retryable=False) from e
        raise FetchError(f"{host}: could not connect ({reason})") from e
    except TimeoutError as e:
        # Don't retry the same slow server; move on to the next one.
        raise FetchError(f"{host}: no answer within {timeout:g} seconds", retryable=False) from e
    except OSError as e:
        raise FetchError(f"{host}: {type(e).__name__} ({e})") from e
    try:
        return json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        text = body.decode("utf-8", "replace")
        message = error_page_text(text)
        # Overpass answers some errors (rate limits, timeouts, overload) with an
        # HTML page and status 200. Those are worth retrying.
        retryable = any(w in message.lower() for w in ("rate_limited", "timed out", "timeout", "too busy", "capacity", "try again"))
        raise FetchError(f"{host} returned an error page instead of results: {message}", retryable=retryable) from e


def error_page_text(text: str, limit: int = 300) -> str:
    """Pull the readable message out of an HTML/XHTML error page (e.g. Overpass's)."""
    import html as _html
    import re

    # Overpass puts its message in <p> elements; prefer those that mention an error.
    paras = [" ".join(_html.unescape(re.sub(r"<[^>]+>", " ", p)).split())
             for p in re.findall(r"<p[^>]*>(.*?)</p>", text, flags=re.S | re.I)]
    paras = [p for p in paras if p]
    errors = [p for p in paras if "error" in p.lower() or "remark" in p.lower()]
    if errors or paras:
        msg = " ".join(errors or paras)
    else:
        body = re.sub(r"(?is)<(script|style|head)[^>]*>.*?</\1>", " ", text)
        msg = " ".join(_html.unescape(re.sub(r"<[^>]+>", " ", body)).split())
    msg = msg.replace(" :", ":").replace(" .", ".")
    return (msg or "(empty response)")[:limit]


def _with_retry(fn: Callable[[], Any], attempts: int = 2, delay: float = 2.0) -> Any:
    for i in range(attempts):
        try:
            return fn()
        except FetchError as e:
            if not e.retryable or i == attempts - 1:
                raise
            time.sleep(delay * (i + 1))


_last_good_overpass: str | None = None


def overpass_query(query: str, fetch: "Fetcher" = None, urls: tuple[str, ...] | None = None,
                   origin: tuple[float, float] | None = None, budget: float | None = None) -> dict[str, Any]:
    """Run an Overpass query, falling back to the next server when one fails."""
    global _last_good_overpass
    fetch = fetch or _http_fetch
    payload = urllib.parse.urlencode({"data": query}).encode()
    errors = []
    order = list(urls or overpass_urls_for(*(origin or (None, None))))
    if urls is None and _last_good_overpass in order:
        order.remove(_last_good_overpass)
        order.insert(0, _last_good_overpass)
    deadline = time.monotonic() + (budget if budget is not None else OVERPASS_BUDGET)
    for url in order:
        host = urllib.parse.urlsplit(url).netloc
        remaining = deadline - time.monotonic()
        if remaining < 3:
            errors.append(f"{host}: skipped (out of time)")
            continue
        timeout = min(SLOW_SERVER_TIMEOUT.get(host, REQUEST_TIMEOUT), remaining)
        if fetch is _http_fetch:
            call = lambda url=url, timeout=timeout: _http_fetch(url, payload, timeout=timeout)
        else:
            call = lambda url=url: fetch(url, payload)
        try:
            data = _with_retry(call, attempts=2 if remaining > timeout + 5 else 1)
        except FetchError as e:
            errors.append(str(e))
            continue
        remark = data.get("remark") if isinstance(data, dict) else None
        if remark and "error" in remark.lower() and not data.get("elements"):
            errors.append(f"{host}: {remark.strip()[:200]}")
            continue
        if urls is None:
            _last_good_overpass = url
        return data
    raise LookupError_("All OpenStreetMap search servers failed. " + " | ".join(errors))


_geocode_lock = threading.Lock()
_last_geocode = 0.0
_geocode_cache: dict[str, dict[str, Any]] = {}


def _nominatim(fetch: Fetcher, params: dict[str, Any]) -> Any:
    """Call Nominatim search, at most once per second across the whole process (its policy)."""
    global _last_geocode
    with _geocode_lock:
        wait = 1.0 - (time.monotonic() - _last_geocode)
        if wait > 0:
            time.sleep(wait)
        query = urllib.parse.urlencode(params)
        try:
            return _with_retry(lambda: fetch(f"{NOMINATIM_URL}?{query}", None), attempts=2)
        finally:
            _last_geocode = time.monotonic()


def _bbox(lat: float, lon: float, radius_m: float) -> tuple[float, float, float, float]:
    dlat = radius_m / 111_320
    dlon = radius_m / (111_320 * max(0.01, math.cos(math.radians(lat))))
    return lon - dlon, lat + dlat, lon + dlon, lat - dlat  # left, top, right, bottom


NOMINATIM_TERMS = {"restaurant": "restaurant", "fast_food": "fast food", "cafe": "cafe"}


def nominatim_places(lat: float, lon: float, radius_m: int, place_types: tuple[str, ...],
                     brand: str | None = None, fetch: Fetcher = _http_fetch) -> list[dict[str, Any]]:
    """Fallback search using Nominatim when every Overpass server is down.

    Nominatim returns at most 40 matches per query and isn't built for "everything
    nearby", so results are less complete than Overpass. Returns Overpass-style elements.
    """
    left, top, right, bottom = _bbox(lat, lon, radius_m)
    terms = [brand] if brand else [NOMINATIM_TERMS[t] for t in place_types]
    elements, seen = [], set()
    for term in terms:
        results = _nominatim(fetch, {
            "q": term, "format": "jsonv2", "limit": 40, "bounded": 1,
            "viewbox": f"{left:.6f},{top:.6f},{right:.6f},{bottom:.6f}",
            "extratags": 1, "addressdetails": 1,
        }) or []
        for res in results:
            if res.get("category") != "amenity" or res.get("type") not in place_types or not res.get("name"):
                continue
            key = (res.get("osm_type"), res.get("osm_id"))
            if key in seen:
                continue
            seen.add(key)
            addr = res.get("address") or {}
            tags = {k: v for k, v in (res.get("extratags") or {}).items() if v}
            tags.update({
                "name": res["name"], "amenity": res["type"],
                "addr:housenumber": addr.get("house_number"), "addr:street": addr.get("road"),
                "addr:city": addr.get("city") or addr.get("town") or addr.get("village") or addr.get("suburb"),
                "addr:state": addr.get("state"), "addr:postcode": addr.get("postcode"),
            })
            elements.append({"type": res.get("osm_type", "node"), "id": res.get("osm_id"),
                             "lat": float(res["lat"]), "lon": float(res["lon"]),
                             "tags": {k: v for k, v in tags.items() if v}})
    return elements


def geocode(location: str, fetch: Fetcher = _http_fetch) -> dict[str, Any]:
    """Turn an address, city, or ZIP code into coordinates using Nominatim."""
    key = " ".join(location.lower().split())
    if not key:
        raise LookupError_("Location is empty.")
    if key in _geocode_cache:
        return _geocode_cache[key]
    results = _nominatim(fetch, {"q": location, "format": "jsonv2", "limit": 1})
    if not results:
        raise LookupError_(f"Could not find a place called '{location}'. Try a fuller address or a city and state.")
    top = results[0]
    place = {"latitude": float(top["lat"]), "longitude": float(top["lon"]), "display_name": top.get("display_name", location)}
    _geocode_cache[key] = place
    return place


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371008.8
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def build_overpass_query(lat: float, lon: float, radius_m: int, place_types: tuple[str, ...]) -> str:
    types = "|".join(place_types)
    return (
        "[out:json][timeout:20];"
        f'nwr(around:{radius_m},{lat:.6f},{lon:.6f})["amenity"~"^({types})$"]["name"];'
        "out center tags;"
    )


def _address(tags: dict[str, str]) -> str | None:
    street = " ".join(p for p in (tags.get("addr:housenumber"), tags.get("addr:street")) if p)
    city_line = " ".join(p for p in (tags.get("addr:city"), tags.get("addr:state"), tags.get("addr:postcode")) if p)
    parts = [p for p in (street, tags.get("addr:unit") and f"Unit {tags['addr:unit']}", city_line) if p]
    return ", ".join(parts) or tags.get("addr:full")


def _matches(value: str | None, needle: str | None) -> bool:
    return needle is None or (value is not None and needle.lower() in value.lower())


def _to_place(el: dict[str, Any], origin: tuple[float, float]) -> dict[str, Any] | None:
    tags = el.get("tags") or {}
    lat = el.get("lat", (el.get("center") or {}).get("lat"))
    lon = el.get("lon", (el.get("center") or {}).get("lon"))
    if lat is None or lon is None or not tags.get("name"):
        return None
    dist = haversine_m(origin[0], origin[1], lat, lon)
    return {
        "name": tags["name"],
        "brand": tags.get("brand"),
        "type": tags.get("amenity"),
        "cuisine": tags.get("cuisine", "").replace(";", ", ") or None,
        "address": _address(tags),
        "distance_meters": round(dist),
        "distance_miles": round(dist / METERS_PER_MILE, 2),
        "latitude": lat,
        "longitude": lon,
        "website": tags.get("website") or tags.get("contact:website"),
        "phone": tags.get("phone") or tags.get("contact:phone"),
        "opening_hours": tags.get("opening_hours"),
        "osm_url": f"https://www.openstreetmap.org/{el.get('type', 'node')}/{el.get('id')}",
    }


def resolve_origin(location: str | None, latitude: float | None, longitude: float | None, fetch: Fetcher) -> dict[str, Any]:
    if latitude is not None and longitude is not None:
        if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
            raise LookupError_("Latitude must be between -90 and 90 and longitude between -180 and 180.")
        return {"latitude": latitude, "longitude": longitude, "display_name": f"{latitude:.5f}, {longitude:.5f}"}
    if location:
        return geocode(location, fetch)
    raise LookupError_("Give either a location (address, city, or ZIP) or both latitude and longitude.")


def find_places(
    location: str | None = None,
    latitude: float | None = None,
    longitude: float | None = None,
    radius_meters: int = DEFAULT_RADIUS_M,
    brand: str | None = None,
    cuisine: str | None = None,
    include_fast_food: bool = True,
    include_cafes: bool = False,
    fetch: Fetcher = _http_fetch,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Return (origin, places sorted by distance)."""
    radius = max(50, min(int(radius_meters), MAX_RADIUS_M))
    origin = resolve_origin(location, latitude, longitude, fetch)
    types = ("restaurant",) + (("fast_food",) if include_fast_food else ()) + (("cafe",) if include_cafes else ())
    o = (origin["latitude"], origin["longitude"])
    query = build_overpass_query(o[0], o[1], radius, types)
    try:
        elements = overpass_query(query, fetch, origin=o).get("elements", [])
        origin["source"] = "openstreetmap (overpass)"
    except LookupError_ as overpass_error:
        try:
            elements = nominatim_places(o[0], o[1], radius, types, brand=brand, fetch=fetch)
        except LookupError_ as e:
            raise LookupError_(f"{overpass_error} | Nominatim fallback also failed: {e}") from e
        origin["source"] = "openstreetmap (nominatim fallback)"
        origin["note"] = ("The main OpenStreetMap search servers were unavailable, so these results come from "
                          "Nominatim, which returns fewer places (at most 40 per type). Try again later for a fuller list.")
    places, seen = [], set()
    for el in elements:
        p = _to_place(el, o)
        if not p or p["osm_url"] in seen:
            continue
        if brand and not (_matches(p["brand"], brand) or _matches(p["name"], brand)):
            continue
        if not _matches(p["cuisine"], cuisine):
            continue
        seen.add(p["osm_url"])
        places.append(p)
    places.sort(key=lambda p: p["distance_meters"])
    origin["radius_meters"] = radius
    return origin, places


def search_nearby_restaurants(limit: int = 25, **kwargs: Any) -> dict[str, Any]:
    origin, places = find_places(**kwargs)
    limit = max(1, min(int(limit), MAX_LIMIT))
    return {
        "origin": origin,
        "total_found": len(places),
        "returned": min(limit, len(places)),
        "restaurants": places[:limit],
        "attribution": ATTRIBUTION,
    }


def list_nearby_brands(**kwargs: Any) -> dict[str, Any]:
    """Group nearby places by brand (franchise/chain), most locations first."""
    origin, places = find_places(**kwargs)
    groups: dict[str, dict[str, Any]] = {}
    for p in places:
        if not p["brand"]:
            continue
        g = groups.setdefault(p["brand"].casefold(), {"brand": p["brand"], "locations": 0, "nearest_miles": p["distance_miles"], "types": set()})
        g["locations"] += 1
        g["types"].add(p["type"])
    brands = sorted(groups.values(), key=lambda g: (-g["locations"], g["nearest_miles"]))
    for g in brands:
        g["types"] = sorted(g["types"])
    return {
        "origin": origin,
        "brands": brands,
        "independent_places": sum(1 for p in places if not p["brand"]),
        "note": "Brands come from the OpenStreetMap 'brand' tag. Some chain locations may be untagged and counted as independent.",
        "attribution": ATTRIBUTION,
    }


def check_services(fetch: Fetcher = _http_fetch, progress: Callable[[str], None] | None = None) -> dict[str, Any]:
    """Try each map service once and report what happened. For troubleshooting.

    progress, if given, is called with a line of text as each step starts and ends.
    """
    say = progress or (lambda _msg: None)
    import platform
    import sys

    report: dict[str, Any] = {
        "python": f"{platform.python_implementation()} {sys.version.split()[0]} ({sys.executable})",
        "platform": platform.platform(),
        "ca_bundle": os.environ.get("SSL_CERT_FILE") or certifi.where(),
        "proxy": {k: v for k, v in os.environ.items() if k.lower() in ("https_proxy", "http_proxy", "all_proxy")} or None,
        "services": {},
    }

    say(f"Python: {report['python']}")
    say(f"Certificates: {report['ca_bundle']}")

    def probe(name: str, fn: Callable[[], Any]) -> None:
        say(f"Checking {name} (up to {REQUEST_TIMEOUT:g}s)...")
        t = time.monotonic()
        try:
            out = fn()
            report["services"][name] = {"ok": True, "seconds": round(time.monotonic() - t, 2), "result": out}
            say(f"  OK in {report['services'][name]['seconds']}s: {out}")
        except Exception as e:  # report everything, this is a diagnostic
            report["services"][name] = {"ok": False, "seconds": round(time.monotonic() - t, 2), "error": f"{type(e).__name__}: {e}"}
            say(f"  FAILED: {e}")

    probe("nominatim " + urllib.parse.urlsplit(NOMINATIM_URL).netloc,
          lambda: fetch(f"{NOMINATIM_URL}?{urllib.parse.urlencode({'q': 'Austin, TX', 'format': 'jsonv2', 'limit': 1})}", None)[0]["display_name"])
    q = build_overpass_query(30.2672, -97.7431, 300, ("restaurant", "fast_food"))
    payload = urllib.parse.urlencode({"data": q}).encode()
    for url in overpass_urls_for(30.2672, -97.7431):
        probe("overpass " + urllib.parse.urlsplit(url).netloc,
              lambda url=url: f"{len(fetch(url, payload).get('elements', []))} places found")
    probe("nominatim fallback search",
          lambda: f"{len(nominatim_places(30.2672, -97.7431, 800, ('restaurant',), fetch=fetch))} places found")
    report["all_ok"] = all(s["ok"] for s in report["services"].values())
    svc = report["services"]
    geocode_ok = list(svc.values())[0]["ok"]
    overpass_ok = any(s["ok"] for k, s in svc.items() if k.startswith("overpass"))
    report["search_will_work"] = geocode_ok and (overpass_ok or svc["nominatim fallback search"]["ok"])
    report["full_results"] = geocode_ok and overpass_ok
    return report
