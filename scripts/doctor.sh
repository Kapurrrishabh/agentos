#!/usr/bin/env zsh
set -euo pipefail

cd "$(dirname "$0")/../backend"
.venv/bin/python -m app doctor
