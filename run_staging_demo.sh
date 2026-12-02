#!/bin/sh
set -eu

cd "$(dirname "$0")"

# The HTTP Basic access gate is optional: set BOTH variables to enable it, or neither to
# open the demo without a browser login prompt.
if [ -z "${LIKEDENT_DEMO_GATE_USER:-}" ] && [ -z "${LIKEDENT_DEMO_GATE_PASSWORD:-}" ]; then
  echo "Access gate disabled: the demo is open to anyone with the URL." >&2
elif [ -z "${LIKEDENT_DEMO_GATE_USER:-}" ] || [ -z "${LIKEDENT_DEMO_GATE_PASSWORD:-}" ]; then
  echo "Set both LIKEDENT_DEMO_GATE_USER and LIKEDENT_DEMO_GATE_PASSWORD, or neither." >&2
  exit 1
elif [ "${#LIKEDENT_DEMO_GATE_PASSWORD}" -lt 16 ] || [ "$LIKEDENT_DEMO_GATE_PASSWORD" = 'DemoOnly12345!' ]; then
  echo "Staging gate password must be at least 16 characters and distinct from the fake app password." >&2
  exit 1
fi

export LIKEDENT_DATA_DIR="${LIKEDENT_DATA_DIR:-/tmp/likedent-staging-demo}"
export LIKEDENT_ALLOWED_HOSTS="${LIKEDENT_ALLOWED_HOSTS:-*.onrender.com,localhost,127.0.0.1,testserver}"

# Seed a disposable, synthetic dataset before exposing the server. The seed
# process needs local doctor activation; the serving process never enables it.
LIKEDENT_STAGING_DEMO=0 python seed_demo.py

export LIKEDENT_STAGING_DEMO=1
export LIKEDENT_LOCAL_DOCTOR_SELF_ACTIVATE=0
export LIKEDENT_LOCAL_PASSWORD_RESET=0
exec uvicorn backend.app:app --host 0.0.0.0 --port "${PORT:-10000}" --workers 1
