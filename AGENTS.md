# Contributing to tg-mcp

Use Python 3.12 and uv in the repository root. Run `uv sync --locked --python 3.12`,
`uv run --locked ruff check`, `uv run --locked ruff format --check`,
`uv run --locked python -m pytest -q` and `uv build --wheel`. CI runs these on Windows.
Keep tests synthetic. Never read a real profile in tests or expose Telegram data in logs.
Review tool schemas, session ownership, cache boundaries, pagination and error redaction
when changing the API. Authentication belongs in the local CLI. MCP must have no Telegram
write operations, generic RPC interface, arbitrary file paths or unrestricted URL fetching.
