#!/bin/bash
set -euo pipefail
cd -- "$(dirname -- "$0")"
args=(ui --port 0)
support="$HOME/Library/Application Support/wechat-social-assistant/data/social.db"
project="$PWD/data/social.db"
export WSA_DB="${WSA_DB:-$project}"
if [[ "$WSA_DB" == "$support" && -f "$project" ]]; then args+=(--history-db "$project"); fi
if [[ "$WSA_DB" == "$project" && -f "$support" ]]; then args+=(--history-db "$support"); fi
exec ./start.sh "${args[@]}"
