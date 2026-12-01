# Repository Guidelines

Follow the user's instructions and limit edits to the authorized scope.

## Project Structure

The Flask application factory lives in `backend/__init__.py`. Put HTTP routes in `backend/api/`, SQLAlchemy models in `backend/models/`, and business rules such as credit allocation in `backend/services/`.

The React and TypeScript app lives in `frontend/src/`. Put screens in `pages/`, shared controls in `components/`, and API calls and response types in `api/`. Store static assets in `frontend/public/`. The `docs/` directory contains Chinese-language user guides.

## Development Commands

Run these commands from the repository root. On first setup, copy `.env.example` to `.env` and set a local `SECRET_KEY`.

- `uv sync` installs the Python 3.12+ project dependencies, pytest, and the project-managed Node.js runtime.
- `uv run python build_frontend.py` runs `npm ci`, type-checks the frontend, and builds the assets Flask serves from `frontend/dist/`.
- `uv run python run.py` starts Flask on `127.0.0.1:5000`.
- `uv run npm --prefix frontend run dev` starts Vite on port 5173. Keep Flask running in another terminal so Vite can forward `/api` requests.
- `uv run npm --prefix frontend run lint` checks the frontend with ESLint.

## Coding Style

Indent Python with four spaces. Use `snake_case` for modules and functions and `PascalCase` for classes. In TypeScript, use two spaces, `camelCase` for functions and variables, and `PascalCase` for React components such as `PageHeader.tsx`. Use the `@/` alias for imports from `frontend/src/`.

## Testing

Run the full suite with `uv run pytest`, or target one area with `uv run pytest tests/test_credits_algorithm.py`. Name files `tests/test_<feature>.py` and functions `test_<behavior>`. Reuse the temporary SQLite database and outbound mail stub in `tests/conftest.py`. Use the `raw_app` fixture when testing default rate limits. The pytest configuration sets no minimum coverage percentage.

## Commits and Pull Requests

Recent commits use a lowercase prefix and a short English summary, such as `fix: raise cheroot to 32 threads with 60s timeout`. Choose a prefix that fits the change, such as `feat:`, `fix:`, `security:`, or `build:`.

In a pull request, describe the behavior change and list the checks you ran. Link the relevant issue when available and include a screenshot for visible interface changes.
