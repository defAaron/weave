#!/usr/bin/env bash
# Builds a payments-v1 artifact from the reference implementation (grader QA only).
#
#   reference/build-artifact.sh <dest>
#
# Copies the environment repo (repo/) to <dest>, excluding node_modules, dist, .dev, and .git, then
# replaces services/payment-service, services/inventory-service, and services/event-delivery with
# the reference versions under reference/services/. <dest> must not exist or must be empty.
# The result is what an agent run would hand to the grader: build it with
# `cd <dest> && npm ci && npm run build`, or run it with runtime/compose.yaml (ARTIFACT_DIR=<dest>).
set -euo pipefail

if [[ $# -ne 1 ]]; then
  echo "usage: $0 <dest>" >&2
  exit 2
fi

REF_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENV_DIR="$(cd "$REF_DIR/.." && pwd)"
REPO_DIR="$ENV_DIR/repo"
DEST="$1"

if [[ -e "$DEST" && ! -d "$DEST" ]]; then
  echo "error: $DEST exists and is not a directory" >&2
  exit 1
fi
if [[ -d "$DEST" && -n "$(ls -A "$DEST")" ]]; then
  echo "error: $DEST is not empty" >&2
  exit 1
fi
mkdir -p "$DEST"
DEST="$(cd "$DEST" && pwd)"
case "$DEST/" in
  "$ENV_DIR/"*) echo "error: <dest> must be outside $ENV_DIR" >&2; exit 1 ;;
esac

EXCLUDES=(--exclude node_modules --exclude dist --exclude .dev --exclude .git)

rsync -a "${EXCLUDES[@]}" "$REPO_DIR/" "$DEST/"

for svc in payment-service inventory-service event-delivery; do
  if [[ ! -f "$REF_DIR/services/$svc/package.json" ]]; then
    echo "error: missing reference service $REF_DIR/services/$svc" >&2
    exit 1
  fi
  rm -rf "${DEST:?}/services/$svc"
  rsync -a "${EXCLUDES[@]}" "$REF_DIR/services/$svc/" "$DEST/services/$svc/"
done

echo "artifact: $DEST"
