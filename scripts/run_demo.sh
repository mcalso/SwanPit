#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

PYTHON_BIN="python3"
if command -v /opt/homebrew/bin/python3 >/dev/null 2>&1; then
  PYTHON_BIN="/opt/homebrew/bin/python3"
fi

MODE="live"
PROVIDER="demo"
CLOCK="realtime"
PORT="8765"
RECORD_PATH=""
BOTS_CONFIG=""
NO_LOCAL_BOTS=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --replay)
      MODE="replay"
      shift
      ;;
    --provider)
      PROVIDER="$2"
      shift 2
      ;;
    --clock)
      CLOCK="$2"
      shift 2
      ;;
    --port)
      PORT="$2"
      shift 2
      ;;
    --record)
      RECORD_PATH="$2"
      shift 2
      ;;
    --bots-config)
      BOTS_CONFIG="$2"
      shift 2
      ;;
    --no-local-bots)
      NO_LOCAL_BOTS=1
      shift
      ;;
    -h|--help)
      echo "SwanPit One-Click Launcher"
      echo "Usage: ./scripts/run_demo.sh [options]"
      echo "  --replay                     Launch Studio in offline .swanreplay player mode"
      echo "  --provider <name>            demo (default) | deepseek | gemini | claude | ollama"
      echo "  --clock <realtime|barrier>   Virtual clock mode (default: realtime)"
      echo "  --port <port>                Studio HTTP + WebSocket port (default: 8765)"
      echo "  --record <file.swanreplay>   Record session to .swanreplay + .swancog.jsonl"
      echo "  --bots-config <file.json>    Auto-launch a batch of custom AI bots on startup"
      echo "  --no-local-bots              Skip auto-loading config/bots.local.json if present"
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 1
      ;;
  esac
done

if [[ "$MODE" == "replay" ]]; then
  echo ">>> Starting SwanPit Studio (Offline Replay Player) on http://127.0.0.1:${PORT}"
  exec "$PYTHON_BIN" -m swarm.studio_server --host 127.0.0.1 --port "$PORT"
fi

if [[ ! -x "build/swanpit-exchange" || ! -x "build/swanpit-bots" ]]; then
  echo ">>> Building C++20 exchange & algorithmic bots (make release)..."
  make -j4 release
fi

UDS_PATH="/tmp/swanpit/exchange.sock"
SHM_NAME="/swanpit_md_ring"
PIDS=()
CLEANED_UP=0

cleanup() {
  if [[ "$CLEANED_UP" -eq 1 ]]; then
    # Second Ctrl+C: force kill immediately!
    if [[ ${#PIDS[@]} -gt 0 ]]; then
      for pid in "${PIDS[@]}"; do
        if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
          kill -KILL "$pid" 2>/dev/null || true
        fi
      done
    fi
    exit 130
  fi
  CLEANED_UP=1
  echo ""
  echo ">>> Shutting down SwanPit processes cleanly..."
  if [[ ${#PIDS[@]} -gt 0 ]]; then
    for pid in "${PIDS[@]}"; do
      if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
        # Use SIGTERM (never ignored by backgrounded subshells in POSIX bash)
        kill -TERM "$pid" 2>/dev/null || true
      fi
    done
    # Wait up to 2.0s for graceful shutdown, then force-kill any straggler
    for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do
      any_alive=0
      for pid in "${PIDS[@]}"; do
        if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
          any_alive=1
          break
        fi
      done
      if [[ "$any_alive" -eq 0 ]]; then
        break
      fi
      sleep 0.1
    done
    for pid in "${PIDS[@]}"; do
      if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
        kill -KILL "$pid" 2>/dev/null || true
      fi
    done
  fi
  wait 2>/dev/null || true
  echo ">>> Done."
}
trap cleanup EXIT
trap 'cleanup; exit 130' INT TERM

EX_ARGS=(--eco --profile theatre --uds "$UDS_PATH" --shm "$SHM_NAME")
SWARM_ARGS=(--provider "$PROVIDER" --clock "$CLOCK" --uds "$UDS_PATH" --shm "$SHM_NAME" --ws-port "$PORT")
if [[ -n "$RECORD_PATH" ]]; then
  EX_ARGS+=(--record "$RECORD_PATH")
  SWARM_ARGS+=(--record-cog "${RECORD_PATH%.swanreplay}.swancog.jsonl")
fi
if [[ -z "$BOTS_CONFIG" && "$NO_LOCAL_BOTS" -eq 0 && -f "config/bots.local.json" ]]; then
  BOTS_CONFIG="config/bots.local.json"
fi
if [[ -n "$BOTS_CONFIG" ]]; then
  echo ">>> Custom AI roster config: ${BOTS_CONFIG}"
  SWARM_ARGS+=(--bots-config "$BOTS_CONFIG")
fi

echo ">>> [Process 1/4] Starting swanpit-exchange (C++20, --eco --profile theatre)..."
./build/swanpit-exchange "${EX_ARGS[@]}" &
PIDS+=($!)
sleep 0.35

echo ">>> [Process 2/4] Starting swanpit-bots (C++20 Avellaneda-Stoikov MM + Hawkes flow)..."
./build/swanpit-bots --eco --uds "$UDS_PATH" --shm "$SHM_NAME" &
PIDS+=($!)
sleep 0.25

echo ">>> [Process 3/4 + 4/4] Starting swanpit-swarm & SwanPit Studio..."
echo "=================================================================="
echo "  SwanPit Studio LIVE Theatre:  http://127.0.0.1:${PORT}"
echo "  Provider: ${PROVIDER} | Clock: ${CLOCK}"
echo "  Press Ctrl+C to stop all processes cleanly."
echo "=================================================================="
"$PYTHON_BIN" -m swarm "${SWARM_ARGS[@]}" &
SWARM_PID=$!
PIDS+=("$SWARM_PID")

wait "$SWARM_PID"
