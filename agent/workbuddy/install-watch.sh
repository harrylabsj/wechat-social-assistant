#!/bin/bash
set -euo pipefail
umask 077
root="$(cd -- "$(dirname -- "$0")/../.." && pwd)"
target="$HOME/.workbuddy/skills/wechat-watch"
cd "$root"
# No database initialization or screenshot on installation.
db="$("$root/.venv/bin/python" -E -c 'from wsa.watch_service import login_db; from wsa.store import default_db_path; print(login_db() or default_db_path())')"
[[ "$db" = /* && "$db" != *$'\n'* && "$root" != *$'\n'* ]] || exit 2
mkdir -p "$HOME/.workbuddy/skills"
mkdir "$target"
cp -R "$root/agent/workbuddy/wechat-watch/." "$target/"
printf '%s\n' "$root" > "$target/scripts/checkout"
printf '%s\n' "$db" > "$target/scripts/database"
bash "$target/scripts/run.sh" watch_status
