# Repository Guidelines

## Project Structure & Module Organization

- `app/agent/` contains the main DeepAgent, its model setup, prompts, and subagents for web search, MySQL, and RAGFlow.
- `app/api/` contains the FastAPI server, WebSocket manager, and request-scoped session context. `app/tools/` contains agent tools; reusable helpers belong in `app/utils/`.
- `app/prompt/prompts.yml` is the source of truth for agent prompts. Runtime files under `app/output/` and `app/updated/` are ignored and must not be committed.
- `frontend/src/` contains the React/Vite application. Keep API and session logic in `lib/` and `hooks/`, and reusable UI in `components/`.
- `examples/` contains learning scripts, `docs/` contains knowledge-base assets, and `docker/` defines the local MySQL environment. Place future automated tests in `tests/`.

## Build, Test, and Development Commands

```bash
uv sync
cp .env.example .env                  # Fill in real API keys locally
docker compose -f docker/docker-compose.yaml up -d
uv run uvicorn app.api.server:app --host 0.0.0.0 --port 8000 --reload
pnpm --dir frontend install
pnpm --dir frontend dev
pnpm --dir frontend build             # Type-check and build the frontend
```

Run backend examples with `uv run python examples/<name>.py`. Before submitting, run the configured Ruff hooks via `pre-commit run --all-files` once `pre-commit` and Ruff are installed.

## Coding Style & Naming Conventions

Use Python 3.12, four-space indentation, `snake_case` functions/modules, `PascalCase` classes, and `UPPER_SNAKE_CASE` constants. Prefer type hints and absolute `from app...` imports. Keep prompt changes in `prompts.yml`.

Frontend code uses strict TypeScript, two-space indentation, double quotes, semicolons, `camelCase` functions/variables, and `PascalCase` React components. Match surrounding files; no separate JavaScript formatter is configured.

## Testing Guidelines

No automated test runner, coverage threshold, or committed tests currently exist. Do not claim tests passed when none ran. Add regression tests under `tests/` using `pytest` and `test_*.py` names; add the dependency and document any required external services. Until then, verify affected Python flows with focused examples plus `uv run python -m compileall app`, and verify UI changes with `pnpm --dir frontend build`.

## Commit & Pull Request Guidelines

Use Conventional Commit-style messages such as `feat: add report export`, `fix: handle missing upload`, `docs: update setup`, or `chore: refresh dependencies`.

Pull requests should explain the change, identify backend/frontend/config impact, list verification performed, link relevant issues, and include UI screenshots when presentation changes. Note required services or API keys explicitly.

## Security & Configuration

Never commit `.env`, API keys, uploaded files, or generated reports. Add new configuration placeholders to `.env.example`; the frontend may use `frontend/.env.local` for `VITE_API_BASE_URL` and `VITE_WS_BASE_URL`.
