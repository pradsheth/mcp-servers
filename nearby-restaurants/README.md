# Nearby restaurants MCP server

An [MCP](https://modelcontextprotocol.io) server that lets Claude look up restaurants, fast food places, and franchise/chain locations near an address, city, or ZIP code. It was built to help job seekers find hourly employers (like restaurant franchises) near them.

It uses free [OpenStreetMap](https://www.openstreetmap.org) data (Nominatim for turning a place name into coordinates and Overpass for finding restaurants), so **no API key or account is needed**.

## Tools

| Tool | What it does |
| --- | --- |
| `search_nearby_restaurants` | Restaurants near a `location` (or `latitude` + `longitude`), nearest first. Optional filters: `radius_miles` (default 1), `brand` (e.g. "Chipotle"), `cuisine` (e.g. "pizza"), `include_fast_food`, `include_cafes`, `limit`, and `provider` (`auto`, `osm`, or `google`). Each result has name, brand, type, cuisine, address, distance, coordinates, website, phone, hours, and an OpenStreetMap link. |
| `list_restaurant_brands_nearby` | The franchises and chains in an area (default 3 miles), with the number of locations and the nearest one. Handy for building a franchise list for the job board. |
| `find_job_postings` | Job openings a business posted recently on its own `website` (for example, a `website` from `search_nearby_restaurants`). Reads the schema.org JobPosting data that careers pages and hiring systems publish, on the site and on up to 3 careers or jobs pages it links to. Keeps postings dated within `max_age_days` (default 3) that haven't expired and, when a posting says where it is, are near `latitude`/`longitude` (within `radius_miles`), `city`, or `postcode`. Each posting has title, employer, date posted, age in days, employment type, pay, locations, and a link. |
| `check_map_services` | Troubleshooting: tests the connection to each map server and reports the exact error, Python version, and certificate bundle. |

Example prompts once it's connected:

- "Which restaurant franchises are within 3 miles of 78701?"
- "Find Starbucks and Chick-fil-A locations near Downtown Austin."
- "List pizza places within 2 miles of 1600 Pennsylvania Ave, Washington DC."
- "Which cafes near 78701 posted job openings in the last 3 days?"

### How `find_job_postings` reads a website

- It honors each site's robots.txt. If robots.txt can't be read because of a server error, the site is skipped.
- It only reads public web addresses. Private, loopback, and link-local addresses are refused, including after a redirect, because websites come from map data that anyone can edit.
- It reads at most `max_pages` pages (default 12) within `time_budget_seconds` (default 15), and at most 2 MB per page.
- Postings without a date are left out, because their age can't be shown. `skipped` counts what was left out and why.
- Openings that a site only shows with JavaScript, with no JobPosting data in the page, can't be found. `pages_read` lists what was checked.

## Install (anyone, any OS)

You need [uv](https://docs.astral.sh/uv/), which installs Python and the dependencies for you. Node.js is not required.

```sh
# macOS / Linux
curl -LsSf https://astral.sh/uv/install.sh | sh
# Windows (PowerShell)
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

Find the full path to `uvx` (Claude Desktop needs it): `which uvx` on macOS/Linux, for example `/Users/you/.local/bin/uvx`.

The server runs straight from this GitHub repo with:

```sh
uvx --from "git+https://github.com/pradsheth/mcp-servers#subdirectory=nearby-restaurants" nearby-restaurants-mcp
```

### Claude Desktop

Open **Claude > Settings > Developer > Edit Config** and add this to `claude_desktop_config.json` (replace the `uvx` path with yours):

```json
{
  "mcpServers": {
    "nearby-restaurants": {
      "command": "/Users/you/.local/bin/uvx",
      "args": [
        "--from",
        "git+https://github.com/pradsheth/mcp-servers#subdirectory=nearby-restaurants",
        "nearby-restaurants-mcp"
      ]
    }
  }
}
```

Restart Claude Desktop. The tools appear under the tools (slider) icon in the chat box.

### Claude Code

```sh
claude mcp add nearby-restaurants -- uvx --from "git+https://github.com/pradsheth/mcp-servers#subdirectory=nearby-restaurants" nearby-restaurants-mcp
```

### From a local checkout

```sh
cd nearby-restaurants
python3 -m venv .venv && .venv/bin/pip install .
```

Then use `/full/path/to/nearby-restaurants/.venv/bin/nearby-restaurants-mcp` as the `command` with no `args`.

## Troubleshooting

If a search fails, run the built-in check in Terminal:

```sh
uvx --refresh --from "git+https://github.com/pradsheth/mcp-servers#subdirectory=nearby-restaurants" nearby-restaurants-mcp --check
```

It prints a line as it tries each map server (up to 15 seconds each) and says what happened, such as an HTTP status, a certificate problem, or a timeout. In Claude you can also ask it to "run check_map_services". After updating, quit and reopen Claude Desktop so it starts the new version.

## Tests

```sh
cd nearby-restaurants
python3 -m venv .venv && .venv/bin/pip install .
.venv/bin/python -m unittest -v test_restaurants
```

The tests use canned responses, so they don't hit the network.

## Usage limits and data quality

- The public OpenStreetMap services are shared and free. This server follows their policies: at most one geocoding request per second, cached repeat lookups, a radius capped at 10 km, and a User-Agent that names the app and this repo but carries no personal details. Don't use it for bulk scraping. Searches go to public Overpass servers in order: VK Maps, a regional dresel.systems mirror for the search area, private.coffee, then overpass-api.de. The server retries once on rate limits, gives up on a server after 15 seconds (25 for the often-slow overpass-api.de), and moves to the next one if a server fails. It spends at most 40 seconds on Overpass in total. Later searches start with whichever server last worked. If every Overpass server is down, it falls back to Nominatim search. That still works, but returns fewer places (up to 40 per type), and results are labelled `openstreetmap (nominatim fallback)`. For heavy use, point `NOMINATIM_URL` and `OVERPASS_URL` (comma-separated for several) at your own instances or a paid provider. `NEARBY_RESTAURANTS_USER_AGENT` overrides the User-Agent.
- OpenStreetMap is community-mapped. Coverage is good in most US cities but can miss new or small places, and some chain locations lack a `brand` tag (they're counted as independent).
- Results include the required attribution: Data (c) OpenStreetMap contributors, ODbL.

## Optional: Google Places

OpenStreetMap is the default and needs no setup. If you want Google's data instead (often more complete and current, with open/closed status), give the server a Google Places API key. With a key set, `search_nearby_restaurants` uses Google automatically. Pass `provider: "osm"` to use OpenStreetMap for a single search. `list_restaurant_brands_nearby` always uses OpenStreetMap, because Google doesn't say which places belong to a chain.

### Get a key

1. Sign in to the [Google Cloud console](https://console.cloud.google.com/) and create a project.
2. Turn on billing for the project. Google requires a billing account even for free usage. New accounts get a trial credit.
3. Enable **Places API (New)** under **APIs & Services > Library**.
4. Create a key under **APIs & Services > Credentials > Create credentials > API key**. Then click the key and, under **API restrictions**, limit it to Places API (New).
5. Optionally, set a daily quota under **APIs & Services > Places API (New) > Quotas** so a runaway loop can't run up a bill.

### Cost

Each search is one billable call. By default the server asks only for fields in Google's **Pro** tier (name, address, location, type, Maps link, open/closed status), which includes about 5,000 free calls a month. Setting `GOOGLE_PLACES_CONTACT_DETAILS=1` also returns website, phone and opening hours. That moves each call to the **Enterprise** tier, which has about 1,000 free calls a month. Check [current pricing](https://mapsplatform.google.com/pricing/) before relying on these numbers.

### Add the key to Claude Desktop

```json
{
  "mcpServers": {
    "nearby-restaurants": {
      "command": "/Users/you/.local/bin/uvx",
      "args": [
        "--from",
        "git+https://github.com/pradsheth/mcp-servers#subdirectory=nearby-restaurants",
        "nearby-restaurants-mcp"
      ],
      "env": {
        "GOOGLE_PLACES_API_KEY": "paste-your-key-here"
      }
    }
  }
}
```

For Claude Code: `claude mcp add nearby-restaurants -e GOOGLE_PLACES_API_KEY=your-key -- uvx --from "git+https://github.com/pradsheth/mcp-servers#subdirectory=nearby-restaurants" nearby-restaurants-mcp`

Keep the key out of git and shared files. Anyone with it can spend against your billing account.

### Terms to know

- The [Google Maps Platform terms](https://cloud.google.com/maps-platform/terms/maps-service-terms) allow caching only place IDs, and coordinates for up to 30 days. This server stores nothing from Google, and every search is a fresh call. If you copy results into the job board or another app, save at most the `google_place_id` and look up details again when you need them.
- Show Google attribution wherever you display the results. Each result includes a `google_maps_url` link back to Google Maps.
- Google returns at most 20 places per search, and it has no brand/chain field, so `brand` and `cuisine` filters match on the place name and type.

## License

MIT. See [LICENSE](LICENSE).
