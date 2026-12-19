#!/bin/sh
# Run the Tiny Tapeout GDS flow locally (the same LibreLane as CI) in Docker.
# Needs Docker (OrbStack/Docker Desktop), uv, ~20 GB free disk.
# The repository path must not contain spaces (tt_tool breaks on them): clone
# or copy it somewhere like /tmp/setl first.  On macOS, cairo from Homebrew.
set -e
cd "$(dirname "$0")/../.."
[ -d tt ] || git clone --depth 1 https://github.com/TinyTapeout/tt-support-tools tt
VENV=${VENV:-$HOME/.venvs/tt}
[ -d "$VENV" ] || { uv venv -p 3.11 "$VENV"; . "$VENV/bin/activate"; uv pip install -r tt/requirements.txt librelane==3.1.0rc1; }
. "$VENV/bin/activate"
export PDK_ROOT=${PDK_ROOT:-$HOME/.ciel}
export DYLD_FALLBACK_LIBRARY_PATH=/opt/homebrew/lib   # cairo; use `python`, not ./tt_tool.py (env strips DYLD_*)
python tt/tt_tool.py --create-user-config --pdk ihp-sg13cmos5l
python tt/tt_tool.py --harden --pdk ihp-sg13cmos5l 2>&1 | tee harden.log
