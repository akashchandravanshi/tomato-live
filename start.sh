#!/bin/sh
set -u

python -m app.modules.dispatch.worker &
WORKER_PID=$!

uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}" &
API_PID=$!

stop_children() {
    trap - INT TERM
    kill -TERM "$API_PID" "$WORKER_PID" 2>/dev/null || true
    wait "$API_PID" 2>/dev/null || true
    wait "$WORKER_PID" 2>/dev/null || true
}

handle_signal() {
    stop_children
    exit 0
}

trap handle_signal TERM INT

# Restart the container if either essential child exits unexpectedly. The
# other process is stopped and reaped before the supervisor exits.
while :; do
    if ! kill -0 "$API_PID" 2>/dev/null; then
        wait "$API_PID" 2>/dev/null || true
        stop_children
        exit 1
    fi
    if ! kill -0 "$WORKER_PID" 2>/dev/null; then
        wait "$WORKER_PID" 2>/dev/null || true
        stop_children
        exit 1
    fi
    sleep 1
done
