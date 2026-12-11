"""MCP server: find restaurants (including franchise/chain locations) near a place.

Run with:  uvx --from git+https://github.com/pradsheth/mcp-servers#subdirectory=nearby-restaurants nearby-restaurants-mcp
"""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import MCPServer

from . import google_places as g
from . import job_postings as jp
from . import restaurants as r

mcp = MCPServer(
    "nearby-restaurants",
    instructions=(
        "Finds restaurants, fast food places and cafes near a location using OpenStreetMap. "
        "Use list_restaurant_brands_nearby to see which franchises/chains operate in an area, "
        "and search_nearby_restaurants to get individual locations. Use find_job_postings with a place's "
        "website to see the openings it posted recently. OpenStreetMap results are "
        "community-mapped and may be incomplete. If GOOGLE_PLACES_API_KEY is set, searches use Google "
        "Places by default (results must not be stored)."
    ),
)


def _run(fn, **kwargs: Any) -> dict[str, Any]:
    try:
        return fn(**kwargs)
    except r.LookupError_ as e:
        return {"error": str(e)}


@mcp.tool()
def search_nearby_restaurants(
    location: str | None = None,
    latitude: float | None = None,
    longitude: float | None = None,
    radius_miles: float = 1.0,
    brand: str | None = None,
    cuisine: str | None = None,
    include_fast_food: bool = True,
    include_cafes: bool = False,
    limit: int = 25,
    provider: str = "auto",
) -> dict[str, Any]:
    """Find restaurants near a location, nearest first.

    Args:
        location: Address, city and state, or ZIP code (e.g. "Austin, TX" or "78701"). Ignored if latitude and longitude are given.
        latitude: Latitude of the center point.
        longitude: Longitude of the center point.
        radius_miles: Search radius in miles (max about 6 for OpenStreetMap, 31 for Google).
        brand: Only places whose brand or name contains this text, e.g. "McDonald's" or "Chipotle".
        cuisine: Only places whose cuisine contains this text, e.g. "pizza", "mexican", "burger".
        include_fast_food: Include fast food places (most franchises are tagged as fast food).
        include_cafes: Include cafes and coffee shops.
        limit: Maximum number of results (1-100 for OpenStreetMap, 1-20 for Google).
        provider: "auto" (Google Places if an API key is configured, otherwise OpenStreetMap), "osm", or "google".
    """
    provider = (provider or "auto").lower()
    if provider not in ("auto", "osm", "google"):
        return {"error": "provider must be 'auto', 'osm', or 'google'."}
    use_google = provider == "google" or (provider == "auto" and g.api_key())
    radius_m = round(radius_miles * r.METERS_PER_MILE)
    try:
        if use_google:
            origin = r.resolve_origin(location, latitude, longitude, r._http_fetch)
            return g.search(origin, radius_m, brand=brand, cuisine=cuisine, include_fast_food=include_fast_food,
                            include_cafes=include_cafes, limit=limit)
        out = r.search_nearby_restaurants(
            location=location, latitude=latitude, longitude=longitude, radius_meters=radius_m, brand=brand,
            cuisine=cuisine, include_fast_food=include_fast_food, include_cafes=include_cafes, limit=limit,
        )
        return {"source": (out.get("origin") or {}).pop("source", "openstreetmap"), **out}
    except r.LookupError_ as e:
        return {"error": str(e)}


@mcp.tool()
def list_restaurant_brands_nearby(
    location: str | None = None,
    latitude: float | None = None,
    longitude: float | None = None,
    radius_miles: float = 3.0,
    include_cafes: bool = True,
) -> dict[str, Any]:
    """List the restaurant franchises/chains near a location, with how many locations each has.

    Args:
        location: Address, city and state, or ZIP code. Ignored if latitude and longitude are given.
        latitude: Latitude of the center point.
        longitude: Longitude of the center point.
        radius_miles: Search radius in miles (max about 6).
        include_cafes: Include coffee chains such as Starbucks.
    """
    return _run(
        r.list_nearby_brands,
        location=location, latitude=latitude, longitude=longitude,
        radius_meters=round(radius_miles * r.METERS_PER_MILE), include_cafes=include_cafes,
    )


@mcp.tool()
def find_job_postings(
    website: str,
    business_name: str | None = None,
    latitude: float | None = None,
    longitude: float | None = None,
    radius_miles: float = 10.0,
    city: str | None = None,
    postcode: str | None = None,
    max_age_days: int = 3,
    max_pages: int = 12,
    time_budget_seconds: float = 15.0,
) -> dict[str, Any]:
    """Find job openings a business posted recently on its own website or careers site.

    Reads the schema.org JobPosting data that careers pages and hiring systems publish, on the
    website and on up to 3 careers/jobs pages it links to. Honors robots.txt. Keeps postings dated
    within max_age_days that haven't expired and, when a posting says where it is, are near the
    given point, city or ZIP code. Undated postings are left out. Openings that a site shows only
    with JavaScript can't be read; `pages_read` and `skipped` say what was checked.

    Args:
        website: The business's website, e.g. a `website` from search_nearby_restaurants.
        business_name: The business's name, used when a posting doesn't name its employer.
        latitude: Latitude of the business (or search point), to drop postings for far-away locations.
        longitude: Longitude of the business (or search point).
        radius_miles: How far from latitude/longitude a posting may be (default 10).
        city: The business's city, used when a posting has an address but no coordinates.
        postcode: The business's ZIP or postal code, used the same way.
        max_age_days: Only postings posted within this many days (default 3, max 30).
        max_pages: Most pages to read on the site (default 12, max 25).
        time_budget_seconds: Stop reading pages after this long (default 15, max 60).
    """
    return _run(
        jp.find_job_postings, website=website, business_name=business_name, latitude=latitude, longitude=longitude,
        radius_miles=radius_miles, city=city, postcode=postcode, max_age_days=max_age_days, max_pages=max_pages,
        time_budget_seconds=time_budget_seconds,
    )


@mcp.tool()
def check_map_services() -> dict[str, Any]:
    """Troubleshooting: test the connection to each OpenStreetMap service and report errors.

    Use this if a search fails, and show the user the result.
    """
    return r.check_services()


def main() -> None:
    import json
    import sys

    args = sys.argv[1:]
    if "--check" in args:
        print("nearby-restaurants-mcp: checking the map services from this computer...", flush=True)
        report = r.check_services(progress=lambda line: print(line, flush=True))
        print()
        if report.get("full_results"):
            print("RESULT: searches should work.", flush=True)
        elif report["search_will_work"]:
            print("RESULT: searches will work, but with fewer results: the main search servers are down,"
                  " so the Nominatim fallback will be used.", flush=True)
        else:
            print("RESULT: searches will fail. Share the lines above when asking for help.", flush=True)
        if "--json" in args:
            print(json.dumps(report, indent=2), flush=True)
        sys.exit(0 if report["search_will_work"] else 1)
    if args and args[0] in ("-h", "--help"):
        print("Usage: nearby-restaurants-mcp            run the MCP server (stdio; started by Claude)\n"
              "       nearby-restaurants-mcp --check    test the connection to each map service\n"
              "       nearby-restaurants-mcp --check --json   same, plus full details as JSON")
        return
    if sys.stdin.isatty():
        print("nearby-restaurants-mcp is running and waiting for an MCP client such as Claude Desktop.\n"
              "It prints nothing else here. Press Ctrl+C to stop. Run with --check to test the map services.",
              file=sys.stderr, flush=True)
    mcp.run()


if __name__ == "__main__":
    main()
