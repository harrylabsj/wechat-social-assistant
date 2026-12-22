#!/bin/bash
set -euo pipefail
base="$(cd -- "$(dirname -- "$0")" && pwd)"
# Installation binds this runner to a single checkout and database. Never
# forward arbitrary CLI flags from an agent to the capture process.
IFS= read -r root < "$base/checkout"
IFS= read -r db < "$base/database"
case "${1:-}" in
  watch_status|watch_start|watch_pause|watch_resume|watch_stop|watch_config|get_daily_brief|record_brief_feedback|local_model_status|prepare_followup|list_handoffs|update_handoff|get_memory_card|update_memory_card|list_commitments|update_commitment) ;;
  *) echo '{"ok":false,"error":"unknown watch action"}' >&2; exit 2 ;;
esac
[[ $# -le 2 ]] || exit 2
cd -- "$root"
exec "$root/.venv/bin/python" -E -m wsa.watch_service --db "$db" -- "$1" "${2:-"{}"}"
