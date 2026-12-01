#!/usr/bin/env bash
# Start the KiCad co-pilot stack (branch `kicad`) -- the files-first counterpart of start-all.sh.
# No bridge and no EasyEDA here: the agent writes .kicad_* files and kicad-cli judges them.
#   1. repo venv first on PATH, AGENT_CACHE_DIR -> the KiCad caches, KICAD_CLI if found
#   2. bootstrap   (deps; the KiCad live panel on :3838 -- schematic + board)
#   3. kicadcheck  (health, sync, parity) for the board given, or the toolchain alone
#
# Idempotent: anything already running is left alone. Run from anywhere:
#   bash scripts/start-kicad.sh                          # start, check the toolchain
#   bash scripts/start-kicad.sh --board 555-astable-kicad
#   bash scripts/start-kicad.sh --no-open                # do not open the panel in a browser
# To get the same environment in your own shell:  source scripts/start-kicad.sh --env-only
set -u

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

BOARD=""
OPEN_PANEL=1
ENV_ONLY=0
while [ $# -gt 0 ]; do
  case "$1" in
    --board)    BOARD="${2:-}"; shift ;;
    --no-open)  OPEN_PANEL=0 ;;
    --env-only) ENV_ONLY=1 ;;
    -h|--help)  sed -n '2,13p' "${BASH_SOURCE[0]}"; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
  shift
done

# ---- 1. environment ---------------------------------------------------------
# Scripts call plain `python`: put the repo venv first (the bare `python` on this
# machine is the Microsoft Store stub).
if [ -x "$ROOT/.venv/Scripts/python.exe" ]; then
  export PATH="$ROOT/.venv/Scripts:$PATH"
fi
export AGENT_CACHE_DIR=".claude/scripts/cache-kicad"

# kicadcli.py looks in .../KiCad/10.0/bin; KICAD_CLI overrides that when set.
for c in \
  "$(cygpath -u "${LOCALAPPDATA:-}" 2>/dev/null)/Programs/KiCad/10.0/bin/kicad-cli.exe" \
  "/c/Program Files/KiCad/10.0/bin/kicad-cli.exe"; do
  if [ -f "$c" ]; then export KICAD_CLI="$(cygpath -w "$c")"; break; fi
done

[ "$ENV_ONLY" -eq 1 ] && return 0 2>/dev/null
cd "$ROOT" || exit 1
mkdir -p .tmp

say() { printf '\n== %s\n' "$*"; }

if [ -z "${KICAD_CLI:-}" ]; then
  echo "WARNING: KiCad 10.0 not found -- this branch needs kicad-cli 10.0.x" >&2
  echo "         (installed elsewhere? export KICAD_CLI=<path to kicad-cli.exe>)" >&2
fi

# ---- 2. bootstrap (deps, KiCad live panel :3838) ----------------------------
say "bootstrap (deps, KiCad live panel)"
node .claude/scripts/bootstrap.mjs

# ---- 3. chain check ---------------------------------------------------------
say "kicadcheck${BOARD:+ --board $BOARD}"
if [ -n "$BOARD" ]; then
  python .claude/scripts/kicadcheck.py --board "$BOARD" 2>&1 | head -40
else
  python .claude/scripts/kicadcheck.py 2>&1 | head -40
fi

if [ "$OPEN_PANEL" -eq 1 ]; then
  start "" "http://localhost:3838" 2>/dev/null || cmd.exe //c start "" "http://localhost:3838" 2>/dev/null || true
fi
echo
echo "KiCad live panel: http://localhost:3838"
