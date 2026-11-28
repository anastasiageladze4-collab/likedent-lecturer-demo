#!/bin/bash
set -euo pipefail

cd "$(dirname "$0")"

if ! command -v python3.13 >/dev/null 2>&1; then
  echo "Python 3.13 is required. Install it from python.org, then run this script again."
  exit 1
fi

if [ ! -x .venv/bin/python ]; then
  python3.13 -m venv .venv
fi

.venv/bin/python -m pip install -r requirements-demo.txt

export LIKEDENT_DATA_DIR="$PWD/data-demo"
export LIKEDENT_PORT="${LIKEDENT_PORT:-8890}"
export LIKEDENT_DOCTOR_EMAIL="demo-doctor@example.org"

.venv/bin/python seed_demo.py

echo "Like Dent local demo: http://127.0.0.1:${LIKEDENT_PORT}/"
echo "Keep this Terminal open. Verification codes appear here. Use invented details only."
exec .venv/bin/python run_local.py
