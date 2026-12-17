#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

# Detect Python >= 3.10 cleanly (avoids macOS Xcode Python 3.9 failing on dataclass(slots=True))
PYTHON_BIN=""
for cand in "${PYTHON:-}" /opt/homebrew/bin/python3 /usr/local/bin/python3 python3.14 python3.13 python3.12 python3.11 python3.10 python3; do
  [[ -z "$cand" ]] && continue
  if command -v "$cand" >/dev/null 2>&1; then
    if "$cand" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
      PYTHON_BIN="$cand"
      break
    fi
  fi
done
if [[ -z "$PYTHON_BIN" ]]; then
  echo "Error: Python >= 3.10 is required (set PYTHON=/path/to/python3)." >&2
  exit 1
fi

MODE="live"
PROVIDER="demo"
CLOCK="realtime"
PORT="8765"
RECORD_PATH=""
BOTS_CONFIG=""

require_arg() {
  if [[ "$2" -lt 2 || -z "${3:-}" ]]; then
    echo "Error: option $1 requires a value" >&2
    exit 1
  fi
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --replay)
      MODE="replay"
      shift
      ;;
    --provider)
      require_arg "$1" "$#" "${2:-}"
      PROVIDER="$2"
      shift 2
      ;;
    --clock)
      require_arg "$1" "$#" "${2:-}"
      CLOCK="$2"
      shift 2
      ;;
    --port)
      require_arg "$1" "$#" "${2:-}"
      PORT="$2"
      shift 2
      ;;
    --record)
      require_arg "$1" "$#" "${2:-}"
      RECORD_PATH="$2"
      shift 2
      ;;
    --bots-config)
      require_arg "$1" "$#" "${2:-}"
      BOTS_CONFIG="$2"
      shift 2
      ;;
    -h|--help)
      echo "SwanPit One-Click Launcher"
      echo "Usage: ./scripts/run_demo.sh [options]"
      echo "  --replay                     Launch Studio in offline .swanreplay player mode"
      echo "  --provider <name>            demo (default) | deepseek | openai | gemini | claude | ollama"
      echo "  --clock <realtime|barrier>   Virtual clock mode (default: realtime)"
      echo "  --port <port>                Studio HTTP + WebSocket port (default: 8765)"
      echo "  --record <file.swanreplay>   Record session to .swanreplay + .swancog.jsonl"
      echo "  --bots-config <file.json>    Optional: explicitly load a JSON bot roster on startup"
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 1
      ;;
  esac
done

if ! [[ "$PORT" =~ ^[0-9]+$ ]] || [[ "$PORT" -lt 1 || "$PORT" -gt 65535 ]]; then
  echo "Error: invalid --port '$PORT' (expected 1..65535)" >&2
  exit 1
fi

if [[ "$MODE" == "replay" ]]; then
  echo ">>> Starting SwanPit Studio (Offline Replay Player) on http://127.0.0.1:${PORT}"
  exec "$PYTHON_BIN" -m swarm.studio_server --host 127.0.0.1 --port "$PORT"
fi

if [[ ! -x "build/swanpit-exchange" || ! -x "build/swanpit-bots" ]]; then
  echo ">>> Building C++20 exchange & algorithmic bots (make release)..."
  make -j4 release
fi

# Per-port IPC isolation so multiple --port instances never hijack each other's UDS/SHM!
mkdir -p /tmp/swanpit
if [[ "$PORT" == "8765" ]]; then
  UDS_PATH="/tmp/swanpit/exchange.sock"
  SHM_NAME="/swanpit_md_ring"
else
  UDS_PATH="/tmp/swanpit/exchange_${PORT}.sock"
  SHM_NAME="/swanpit_md_ring_${PORT}"
fi

EXCHANGE_PID=""
BOTS_PID=""
SWARM_PID=""
CLEANED_UP=0

stop_pid_gracefully() {
  local pid="$1"
  local max_tenths="${2:-15}"
  [[ -z "$pid" ]] && return 0
  if ! kill -0 "$pid" 2>/dev/null; then
    return 0
  fi
  kill -TERM "$pid" 2>/dev/null || true
  local i=0
  while [[ "$i" -lt "$max_tenths" ]]; do
    if ! kill -0 "$pid" 2>/dev/null; then
      return 0
    fi
    sleep 0.1
    i=$((i + 1))
  done
  kill -KILL "$pid" 2>/dev/null || true
}

force_kill_all() {
  for pid in "$SWARM_PID" "$BOTS_PID" "$EXCHANGE_PID"; do
    if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
      kill -KILL "$pid" 2>/dev/null || true
    fi
  done
  exit 130
}

cleanup() {
  if [[ "$CLEANED_UP" -eq 1 ]]; then
    return
  fi
  CLEANED_UP=1
  trap force_kill_all INT TERM
  echo ""
  echo ">>> Shutting down SwanPit processes cleanly (swarm -> bots -> exchange)..."
  # Strict reverse dependency order: swarm flushes autopsy, bots detach cleanly, exchange flushes WAL
  stop_pid_gracefully "$SWARM_PID" 15
  stop_pid_gracefully "$BOTS_PID" 10
  stop_pid_gracefully "$EXCHANGE_PID" 15
  wait 2>/dev/null || true
  echo ">>> Done."
}

trap cleanup EXIT
trap 'exit 130' INT TERM

EX_ARGS=(--eco --profile theatre --uds "$UDS_PATH" --shm "$SHM_NAME")
SWARM_ARGS=(--provider "$PROVIDER" --clock "$CLOCK" --uds "$UDS_PATH" --shm "$SHM_NAME" --ws-port "$PORT")
if [[ -n "$RECORD_PATH" ]]; then
  mkdir -p "$(dirname "$RECORD_PATH")"
  EX_ARGS+=(--record "$RECORD_PATH")
  SWARM_ARGS+=(--record-cog "${RECORD_PATH%.swanreplay}.swancog.jsonl")
fi
if [[ -n "$BOTS_CONFIG" ]]; then
  echo ">>> Custom AI roster config: ${BOTS_CONFIG}"
  SWARM_ARGS+=(--bots-config "$BOTS_CONFIG")
fi

echo ">>> [Process 1/4] Starting swanpit-exchange (C++20, --eco --profile theatre)..."
./build/swanpit-exchange "${EX_ARGS[@]}" &
EXCHANGE_PID=$!
sleep 0.35

echo ">>> [Process 2/4] Starting swanpit-bots (C++20 Avellaneda-Stoikov MM + Hawkes flow)..."
./build/swanpit-bots --eco --uds "$UDS_PATH" --shm "$SHM_NAME" &
BOTS_PID=$!
sleep 0.25

echo ">>> [Process 3/4 + 4/4] Starting swanpit-swarm & SwanPit Studio..."
echo "=================================================================="
echo "  SwanPit Studio LIVE Theatre:  http://127.0.0.1:${PORT}"
echo "  Provider: ${PROVIDER} | Clock: ${CLOCK}"
echo "  UDS: ${UDS_PATH} | SHM: ${SHM_NAME}"
echo "  Press Ctrl+C to stop all processes cleanly."
echo "=================================================================="
"$PYTHON_BIN" -m swarm "${SWARM_ARGS[@]}" &
SWARM_PID=$!

wait "$SWARM_PID"
