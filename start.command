#!/bin/zsh
set -eu
cd "$(dirname "$0")"
umask 077
if [[ -x runtime/bin/python3.12 ]]; then
  exec ./runtime/bin/python3.12 -E -s -X utf8 bootstrap.py
fi
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
if [[ ! -x .venv/bin/uvicorn ]]; then
  if command -v uv >/dev/null; then
    uv venv --python 3.12
    uv pip install -r requirements.txt
  else
    python3.12 -m venv .venv
    .venv/bin/python -m pip install -r requirements.txt
  fi
fi
exec .venv/bin/python bootstrap.py
