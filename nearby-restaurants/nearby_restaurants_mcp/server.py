"""MCP server: find restaurants (including franchise/chain locations) near a place.

Run with:  uvx --from git+https://github.com/pradsheth/mcp-servers#subdirectory=nearby-restaurants nearby-restaurants-mcp
"""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import MCPServer

from . import restaurants as r

mcp = MCPServer(
    "nearby-restaurants",
    instructions=(
        "Finds restaurants, fast food places and cafes near a location using OpenStreetMap. "
        "Use list_restaurant_brands_nearby to see which franchises/chains operate in an area, "
        "and search_nearby_restaurants to get individual locations. Results are community-mapped "
        "and may be incomplete or out of date."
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
) -> dict[str, Any]:
    """Find restaurants near a location, nearest first.

    Args:
        location: Address, city and state, or ZIP code (e.g. "Austin, TX" or "78701"). Ignored if latitude and longitude are given.
        latitude: Latitude of the center point.
        longitude: Longitude of the center point.
        radius_miles: Search radius in miles (max about 6).
        brand: Only places whose brand or name contains this text, e.g. "McDonald's" or "Chipotle".
        cuisine: Only places whose cuisine contains this text, e.g. "pizza", "mexican", "burger".
        include_fast_food: Include fast food places (most franchises are tagged as fast food).
        include_cafes: Include cafes and coffee shops.
        limit: Maximum number of results (1-100).
    """
    return _run(
        r.search_nearby_restaurants,
        location=location, latitude=latitude, longitude=longitude,
        radius_meters=round(radius_miles * r.METERS_PER_MILE), brand=brand, cuisine=cuisine,
        include_fast_food=include_fast_food, include_cafes=include_cafes, limit=limit,
    )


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
def check_map_services() -> dict[str, Any]:
    """Troubleshooting: test the connection to each OpenStreetMap service and report errors.

    Use this if a search fails, and show the user the result.
    """
    return r.check_services()


def main() -> None:
    import json
    import sys

    if "--check" in sys.argv[1:]:
        report = r.check_services()
        print(json.dumps(report, indent=2))
        sys.exit(0 if report["search_will_work"] else 1)
    mcp.run()


if __name__ == "__main__":
    main()
