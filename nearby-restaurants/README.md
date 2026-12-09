# Nearby restaurants MCP server

An [MCP](https://modelcontextprotocol.io) server that lets Claude look up restaurants, fast food places, and franchise/chain locations near an address, city, or ZIP code. It was built to help job seekers find hourly employers (like restaurant franchises) near them.

It uses free [OpenStreetMap](https://www.openstreetmap.org) data (Nominatim for turning a place name into coordinates and Overpass for finding restaurants), so **no API key or account is needed**.

## Tools

| Tool | What it does |
| --- | --- |
| `search_nearby_restaurants` | Restaurants near a `location` (or `latitude` + `longitude`), nearest first. Optional filters: `radius_miles` (default 1, max about 6), `brand` (e.g. "Chipotle"), `cuisine` (e.g. "pizza"), `include_fast_food`, `include_cafes`, `limit`. Each result has name, brand, type, cuisine, address, distance, coordinates, website, phone, hours, and an OpenStreetMap link. |
| `list_restaurant_brands_nearby` | The franchises and chains in an area (default 3 miles), with the number of locations and the nearest one. Handy for building a franchise list for the job board. |
| `check_map_services` | Troubleshooting: tests the connection to each map server and reports the exact error, Python version, and certificate bundle. |

Example prompts once it's connected:

- "Which restaurant franchises are within 3 miles of 78701?"
- "Find Starbucks and Chick-fil-A locations near Downtown Austin."
- "List pizza places within 2 miles of 1600 Pennsylvania Ave, Washington DC."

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

- The public OpenStreetMap services are shared and free. This server follows their policies: at most one geocoding request per second, cached repeat lookups, a radius capped at 10 km, and a User-Agent that names the app and this repo but carries no personal details. Don't use it for bulk scraping. Searches go to public Overpass servers in order (VK Maps, then private.coffee, then overpass-api.de), retrying once on rate limits, giving up on a server after 15 seconds, and moving to the next one if it fails. Later searches start with whichever server last worked. For heavy use, point `NOMINATIM_URL` and `OVERPASS_URL` (comma-separated for several) at your own instances or a paid provider. `NEARBY_RESTAURANTS_USER_AGENT` overrides the User-Agent.
- OpenStreetMap is community-mapped. Coverage is good in most US cities but can miss new or small places, and some chain locations lack a `brand` tag (they're counted as independent).
- Results include the required attribution: Data (c) OpenStreetMap contributors, ODbL.

## Optional upgrade: Google Places

If you need more complete or fresher data (ratings, current hours), you could swap the Overpass call in `restaurants.py` for the Google Places API "Nearby Search". That needs a Google Cloud account, an API key, and billing, and its terms limit how long results can be stored, so it isn't the default.

## License

MIT. See [LICENSE](LICENSE).
