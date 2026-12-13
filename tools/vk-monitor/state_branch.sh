#!/usr/bin/env bash
# Compatibility entry point. Production state lives in private R2.
set -euo pipefail
exec python3 tools/vk-monitor/private_monitor.py "$@"
