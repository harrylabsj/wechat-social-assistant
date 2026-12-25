#!/bin/bash
set -euo pipefail
umask 077
base="$(cd -- "$(dirname -- "$0")" && pwd)"
export WSA_INTERACTION_MODE=workbuddy
# Prefer the host's configured interpreter, then installed and PATH candidates.
for runner in "${WSA_PYTHON:-}" "${VIRTUAL_ENV:-}/bin/python" /opt/homebrew/bin/python3 /usr/local/bin/python3 /usr/bin/python3 "$HOME/Library/Application Support/wechat-social-assistant/versions/2.2.8/.venv/bin/python" "$HOME/Library/Application Support/wechat-social-assistant/versions/2.2.7/.venv/bin/python" "$HOME/Library/Application Support/wechat-social-assistant/versions/2.2.6/.venv/bin/python" "$HOME/Library/Application Support/wechat-social-assistant/versions/2.2.5/.venv/bin/python" "$HOME/Library/Application Support/wechat-social-assistant/versions/2.2.4/.venv/bin/python" "$HOME/Library/Application Support/wechat-social-assistant/versions/2.2.2/.venv/bin/python" "$HOME/Library/Application Support/wechat-social-assistant/versions/2.2.1/.venv/bin/python" "$HOME/Library/Application Support/wechat-social-assistant/versions/2.2.0/.venv/bin/python" "$HOME/Library/Application Support/wechat-social-assistant/versions/2.1.4/.venv/bin/python" "$HOME/Library/Application Support/wechat-social-assistant/versions/2.1.3/.venv/bin/python" "$HOME/Library/Application Support/wechat-social-assistant/versions/2.1.2/.venv/bin/python" "$HOME/Library/Application Support/wechat-social-assistant/versions/2.1.1/.venv/bin/python" "$HOME/Library/Application Support/wechat-social-assistant/versions/2.1.0/.venv/bin/python" "$HOME/Library/Application Support/wechat-social-assistant/versions/2.0.0/.venv/bin/python" "$HOME/Library/Application Support/haina-wsa-expert/envs/wsa-1.5.0/bin/python" "$(type -P python3 || :)" "$(type -P python || :)" "$(type -P python.exe || :)"; do
  if [[ -n "$runner" && -f "$runner" && -x "$runner" ]] && "$runner" -I -B -S -X utf8 -c 'import sys,sqlite3;sys.exit(sys.version_info<(3,11))' 2>/dev/null; then
    exec "$runner" -I -B -S -X utf8 "$base/bridge.py" "$@"
  fi
done
echo '{"ok":false,"code":"PYTHON_REQUIRED","error":"请探测 WorkBuddy 托管的 Python 3.11+ 与 sqlite3，使用同包 bridge.py 入口。未安装软件或更改资料。"}'
exit 70
