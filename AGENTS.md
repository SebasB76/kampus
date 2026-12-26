# kampus

A student's Canvas or Moodle as a CLI (`kampus`) and a stdio MCP server (`kampus mcp`). Published on PyPI as
`kampus`. Python 3.11+, managed with uv.

## Rules

- Read-only, always. Canvas is only read with GET; the only writes, all in `renewal.py`, touch the student's
  own token (renewing it on packs with `token_lifetime_minutes`, deleting it on logout). Moodle calls go through `READ_FUNCTIONS` in `moodle.py`; never add a function
  that writes or marks anything as read or seen.
- The token goes only to the university's host. Never log it, put it in a URL or follow a redirect with it.
- English everywhere: code, CLI output, JSON keys, docs. Spanish stays only in test fixtures that mimic real
  course data.

## Layout

- `src/kampus/cli.py`: every command; `tools.py` exposes the same reads as MCP tools; `mcp.py` is the server.
- `canvas.py` / `moodle.py`: the LMS clients. `sync.py` / `moodle_sync.py` write both into the same SQLite
  copy (`store.py`), so `queries.py` reads one schema whatever the LMS.
- `materials.py`, `extract.py`, `ocr.py`, `search.py`: download, text extraction and full-text search.
- `universities/*.toml`: one pack per university that needs one; `universities/__init__.py` searches packs,
  then Canvas's public school directory.
- `SKILL.md`: the Claude Code skill, printed by `kampus skill`. Keep it in step with the commands.

## Checks

```bash
uvx ruff check .
uv run pytest -q        # E2E only, against the fake Canvas and Moodle in tests/e2e
```

Tests are E2E: drive the CLI against `tests/e2e/fake_canvas.py` or `fake_moodle.py`. No unit tests.

To run the real thing, use Moodle's public demo with throwaway folders:

```bash
export KAMPUS_HOME=$(mktemp -d) KAMPUS_DATA=$(mktemp -d)
printf 'moodle26\n' | uv run kampus login --url https://school.moodledemo.net --username student --stdin --no-schedule
uv run kampus assignments --days 60
```

## Release

Bump `version` in `pyproject.toml`, merge, then `gh release create vX.Y.Z`. `.github/workflows/publish.yml`
publishes to PyPI with Trusted Publishing (no token).
