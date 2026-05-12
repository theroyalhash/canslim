# Changelog

All notable changes to this project are documented here.
Format: Keep a Changelog. This project follows Semantic Versioning at the
package level (`src/canslim/__init__.py`).

## [Unreleased] — Phase 1 Skeleton

### Added
- Monorepo skeleton per SPEC: `src/canslim/{data,universe,strategy,backtest,portfolio,live,tg,audit}`.
- `config/canon.yaml` with full set of canonical parameters (book values).
- `config/local.yaml.example` and `.env.example` templates.
- `pyproject.toml` with pinned runtime + dev dependencies (uv-managed).
- Ruff (lint + format) and mypy `--strict` configuration.
- pytest scaffolding with smoke tests covering: package import, canon YAML load,
  gate stub signatures, position sizing helper, Calmar helper.
- `infra/Dockerfile` (multi-stage, non-root, uv-based) and
  `infra/docker-compose.yml` (app + postgres + redis with healthchecks).
- `.github/workflows/ci.yml` — ruff + format + mypy strict + pytest on push/PR.
- Stub modules for all SPEC components with typed signatures and
  `NotImplementedError`/`False` returns. No business logic.
- `SPEC.md` checked in as the source of truth.
- `README.md` with roadmap + status tracker.

### Notes
- Branch protection on `main` is not enforced server-side: GitHub free tier
  does not support branch protection or rulesets on private personal repos.
  PR-only discipline is enforced by process between owner and agent.
- canon.yaml currently lists 107 fields; SPEC says 84. Extras are pattern
  sub-fields and rating thresholds expanded for clarity. To be reconciled
  with owner before Phase 2.
- Package layout uses `src/canslim/strategy/` instead of SPEC's
  `src/canslim/canslim/` to avoid double-nested package paths. Same modules,
  cleaner imports. To be confirmed by owner in this PR review.

### Phase 1 GATE
- CI green (ruff + format + mypy strict + pytest).
- Repo structure matches SPEC (with two flagged deviations above).
- Owner merges this PR -> Phase 1 done.
