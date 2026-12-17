#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
docker compose up -d --build
docker compose ps
curl -sf http://localhost:8000/health | jq || true
