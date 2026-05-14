# Local CI parity targets.
#
# `make ci-local` runs the exact same four steps as .github/workflows/ci.yml
# in the same order, against the SAME pinned dev tools (ruff 0.8.6, mypy
# 1.14.1 etc — see pyproject.toml [project.optional-dependencies] dev).
# Use this before pushing.
#
# Two failure modes this file defends against, both seen in PR13 / PR15:
#   1. Tool version drift: a developer ran `uv pip install ruff` ad hoc and
#      picked up a newer ruff than CI ships. `make ci-deps` resets the venv
#      from uv.lock so local tools match CI bit-for-bit.
#   2. Scope drift: running `mypy src` locally skips the test files that
#      CI's bare `mypy` (with pyproject `files = ["src", "tests"]`) checks.
#      `make typecheck` runs `mypy` without args to stay in sync.
#
# This file has no dependencies beyond `uv` + the project's [dev] extras.

.PHONY: ci-local ci-deps lint format-check typecheck test

# Full local-CI parity. Run before `git push`.
ci-local: ci-deps lint format-check typecheck test

# Sync .venv from uv.lock so local tool versions match CI exactly.
# Cheap when already in sync; reinstalls only what drifted.
ci-deps:
	uv sync --extra dev

# Step 1: ruff lint (matches .github/workflows/ci.yml "Ruff (lint)").
lint:
	uv run ruff check src tests

# Step 2: ruff format check (matches "Ruff (format check)").
format-check:
	uv run ruff format --check src tests

# Step 3: mypy strict. NOTE: no args — pyproject.toml `files = ["src", "tests"]`
# defines the scope. CI runs `mypy` the same way; running `mypy src` locally
# silently skips test-file errors and is the reason PR13 / PR15 missed 27
# pre-existing mypy issues.
typecheck:
	uv run mypy

# Step 4: pytest (matches "Pytest" step, including verbose flag).
test:
	uv run pytest -v
