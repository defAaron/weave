#!/usr/bin/env bash
# Regenerate Pydantic models and TypeScript types from packages/contracts/schemas.
# The JSON Schemas are the source of truth; never edit generated files by hand.
set -euo pipefail
cd "$(dirname "$0")/../packages/contracts"

out_py=src/weave_contracts/generated
rm -rf "$out_py"
uv run --quiet datamodel-codegen \
  --input schemas --input-file-type jsonschema --output "$out_py" \
  --output-model-type pydantic_v2.BaseModel --target-python-version 3.11 \
  --use-standard-collections --use-union-operator --use-annotated \
  --use-schema-description --use-field-description --use-title-as-name \
  --field-constraints --enum-field-as-literal all --collapse-root-models \
  --extra-fields forbid --use-double-quotes --disable-timestamp --use-type-alias \
  --formatters ruff-format 2>/dev/null

pnpm --silent run generate
