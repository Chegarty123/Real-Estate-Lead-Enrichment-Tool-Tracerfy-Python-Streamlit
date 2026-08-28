#!/bin/bash
# Double-click this file in Finder to launch the Lead Enrichment tool.
cd "$(dirname "$0")"

if ! command -v python3 &>/dev/null; then
  echo "Python 3 isn't installed on this Mac."
  echo "Install it from https://www.python.org/downloads/ then double-click this file again."
  read -p "Press Enter to close..."
  exit 1
fi

if [ ! -d ".venv" ]; then
  echo "First-time setup, this may take a minute..."
  python3 -m venv .venv
fi

source .venv/bin/activate
pip install -q -r requirements.txt

echo "Starting the app... your browser will open automatically."
echo "To stop it, close this window or press Ctrl+C."
streamlit run app.py
