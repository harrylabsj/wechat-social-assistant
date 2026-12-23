#!/bin/bash
set -euo pipefail
umask 077
base="$(cd -- "$(dirname -- "$0")" && pwd)"
export WSA_INTERACTION_MODE=workbuddy
for runner in /opt/homebrew/bin/python3 /usr/local/bin/python3 /usr/bin/python3 "$HOME/Library/Application Support/wechat-social-assistant/versions/2.2.2/.venv/bin/python" "$HOME/Library/Application Support/wechat-social-assistant/versions/2.2.1/.venv/bin/python" "$HOME/Library/Application Support/wechat-social-assistant/versions/2.2.0/.venv/bin/python" "$HOME/Library/Application Support/wechat-social-assistant/versions/2.1.4/.venv/bin/python" "$HOME/Library/Application Support/wechat-social-assistant/versions/2.1.3/.venv/bin/python" "$HOME/Library/Application Support/wechat-social-assistant/versions/2.1.2/.venv/bin/python" "$HOME/Library/Application Support/wechat-social-assistant/versions/2.1.1/.venv/bin/python" "$HOME/Library/Application Support/wechat-social-assistant/versions/2.1.0/.venv/bin/python" "$HOME/Library/Application Support/wechat-social-assistant/versions/2.0.0/.venv/bin/python" "$HOME/Library/Application Support/haina-wsa-expert/envs/wsa-1.5.0/bin/python"; do
  if [[ -x "$runner" ]] && "$runner" -I -B -S -c 'import sys,sqlite3;sys.exit(sys.version_info<(3,11))' 2>/dev/null; then
    exec "$runner" -I -B -S "$base/bridge.py" "$@"
  fi
done
echo '{"ok":false,"code":"PYTHON_REQUIRED","error":"需要 Python 3.11 或更高版本。未安装软件或更改资料。"}'
exit 70
