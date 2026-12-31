// WorkBuddy launches Node on both platforms. Delegate to the bundled Python
// runtime without a shell, without installing anything or starting capture.
import { spawn, spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { homedir } from 'node:os';
import { join } from 'node:path';

const script = fileURLToPath(new URL('./skills/wsa-runtime/scripts/desk_mcp.py', import.meta.url));
const options = ['-I', '-B', '-S', '-X', 'utf8'];
const candidates = [
  [process.env.WSA_PYTHON],
  ...(process.platform === 'win32'
    ? [['python'], ['py', '-3'], ['python3']]
    : ['/opt/homebrew/bin/python3', '/usr/local/bin/python3', 'python3',
       join(homedir(), 'Library/Application Support/wechat-social-assistant/versions/3.19.4/.venv/bin/python')].map(p => [p]))
];
const runner = candidates.find(([exe, ...args]) => exe && spawnSync(exe,
  [...args, ...options, '-c', 'import sqlite3,sys;sys.exit(sys.version_info<(3,11))'],
  { stdio: 'ignore', windowsHide: true, timeout: 5000 }).status === 0);
if (!runner) {
  console.error('人脉工作台需要 Python 3.11+ 和 sqlite3。');
  process.exit(1);
}
const [exe, ...args] = runner;
const child = spawn(exe, [...args, ...options, script], { stdio: 'inherit', windowsHide: true });
for (const signal of ['SIGTERM', 'SIGINT']) process.once(signal, () => child.kill(signal));
child.on('exit', code => process.exit(code ?? 1));
