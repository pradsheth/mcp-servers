# MCP servers

A collection of [Model Context Protocol](https://modelcontextprotocol.io) servers for Claude and any other MCP client. Each folder is a self-contained Python package that you can install on its own, straight from GitHub, with [uv](https://docs.astral.sh/uv/). No Node.js needed.

| Server | What it does | API key |
| --- | --- | --- |
| [nearby-restaurants](nearby-restaurants/) | Finds restaurants and franchise/chain locations near an address, city, or ZIP code, using OpenStreetMap, or Google Places if you add a key | None (Google optional) |

## Install any server

Install uv once:

```sh
# macOS / Linux
curl -LsSf https://astral.sh/uv/install.sh | sh
# Windows (PowerShell)
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

Then run a server by its folder and command name:

```sh
uvx --from "git+https://github.com/pradsheth/mcp-servers#subdirectory=<folder>" <command>
```

Each server's README has the exact command plus Claude Desktop and Claude Code setup. To pin a version, add a commit SHA or tag after `@`, for example `git+https://github.com/pradsheth/mcp-servers@79fd442#subdirectory=nearby-restaurants`.

## Adding a new server

1. Copy an existing folder as a starting point and rename the package inside it.
2. Give it a `pyproject.toml` with a `[project.scripts]` command, a README, and offline tests.
3. Add a row to the table above.

CI runs each folder's tests on every push and pull request.

## License

MIT. See [LICENSE](LICENSE).
