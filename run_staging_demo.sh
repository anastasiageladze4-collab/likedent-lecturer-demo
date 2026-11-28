#!/bin/sh
set -eu

cd "$(dirname "$0")"

if [ -z "${LIKEDENT_DEMO_GATE_USER:-}" ] || [ -z "${LIKEDENT_DEMO_GATE_PASSWORD:-}" ]; then
  echo "Staging gate credentials must be configured in the host dashboard." >&2
  exit 1
fi
if [ "${#LIKEDENT_DEMO_GATE_PASSWORD}" -lt 16 ] || [ "$LIKEDENT_DEMO_GATE_PASSWORD" = 'DemoOnly12345!' ]; then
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
