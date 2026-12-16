#!/bin/zsh
# Run the deck daemon by hand (the menu bar helper normally does this). Needs ./install.sh once.
cd "$(dirname "$0")" && exec .venv/bin/python deck.py "$@"
