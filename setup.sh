#!/bin/zsh
# Interactive setup wizard: discovers your Nest Hub and writes ~/Library/Application Support/Deck/config.json.
set -euo pipefail
cd "$(dirname "$0")"
if [[ ! -x .venv/bin/python ]]; then
  echo "Python environment not found. Run ./install.sh first." >&2
  exit 1
fi
exec .venv/bin/python setup.py "$@"
