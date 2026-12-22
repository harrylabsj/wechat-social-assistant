#!/bin/bash
set -euo pipefail
base="$(cd -- "$(dirname -- "$0")" && pwd)"
# Installation binds this runner to a single checkout and database. Never
# forward arbitrary CLI flags from an agent to the capture process.
case "${1:-}" in
  query_crm|get_contact_profile|update_contact_profiles|scan_crm_tasks|recent_messages|recent_captures|watch_status|watch_start|watch_pause|watch_resume|watch_stop|watch_config|get_daily_brief|record_brief_feedback|local_model_status|prepare_followup|list_handoffs|update_handoff|get_memory_card|update_memory_card|list_commitments|update_commitment|search_messages|search_contacts|search_transcripts|get_reminder|list_drafts|update_draft|review_draft|retention_preview|add_transcript|feedback) ;;
  *) echo '{"ok":false,"error":"unknown watch action"}' >&2; exit 2 ;;
esac
[[ $# -le 2 ]] || exit 2
export WSA_INTERACTION_MODE=workbuddy
if [[ -f "$base/checkout" && -f "$base/database" ]]; then
  IFS= read -r root < "$base/checkout"
  IFS= read -r db < "$base/database"
  runner="$root/.venv/bin/python"
elif [[ -d "$base/runtime/wsa" && ! -e "$base/checkout" && ! -e "$base/database" ]]; then
  root="$base/runtime"
  runner=""
  for python in /opt/homebrew/bin/python3 /usr/local/bin/python3 /usr/bin/python3; do
    if [[ -x "$python" ]] && "$python" -I -c 'import sys;sys.exit(sys.version_info<(3,11))'; then
      runner="$python"; break
    fi
  done
  if [[ -z "$runner" ]]; then
    echo '{"ok":false,"error":"需要本机 Python 3.11 或更高版本。"}'; exit 2
  fi
  cd -- "$root"
  db="$("$runner" -E -s -c 'from pathlib import Path; from wsa.watch_service import login_db; print(login_db() or Path.home()/"Library/Application Support/wechat-social-assistant/workbuddy/social.db")')"
else
  echo '{"ok":false,"error":"本地技能绑定不完整，未操作任何资料库。"}'; exit 2
fi
[[ "$root" = /* && "$db" = /* && "$db" != *$'\n'* ]] || exit 2
cd -- "$root"
exec "$runner" -E -s -m wsa.watch_service --db "$db" -- "$1" "${2:-"{}"}"
