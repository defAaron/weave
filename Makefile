# Common developer and CI entry points. Python via uv; TypeScript via pnpm.
.PHONY: install lint format typecheck test generate check-generated check

install:
	uv sync --all-packages
	pnpm install --frozen-lockfile

lint:
	uv run ruff check .
	uv run ruff format --check .
	pnpm run format:check

format:
	uv run ruff check --fix .
	uv run ruff format .
	pnpm run format

typecheck:
	uv run mypy packages services
	pnpm run typecheck

test:
	uv run pytest
	pnpm run test

generate:
	./scripts/generate-contracts.sh

check-generated: generate
	git diff --exit-code -- packages/contracts/src/weave_contracts/generated packages/contracts/ts/src/generated

check: lint typecheck test
