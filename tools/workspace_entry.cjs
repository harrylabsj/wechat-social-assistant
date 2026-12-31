// WorkBuddy may persist these arguments and launch from a different cwd.
// Use only fixed plugin locations, and verify the entry before importing it.
const fs = require('node:fs');
const path = require('node:path');
const { pathToFileURL } = require('node:url');
const { createHash } = require('node:crypto');
const home = process.env.WORKBUDDY_CONFIG_DIR || path.join(require('node:os').homedir(), '.workbuddy');
const root = path.resolve(home, 'plugins');
const options = [];
for (const name of ['haina-wechat-social-expert', 'haina-social-local']) {
  for (const market of ['my-experts', 'experts']) {
    const cache = path.join(root, 'cache', market, name);
    if (fs.existsSync(cache)) {
      for (const dir of fs.readdirSync(cache, { withFileTypes: true })) {
        if (dir.isDirectory() && /^\d+\.\d+\.\d+$/.test(dir.name))
          options.push(path.join(cache, dir.name));
      }
    }
    options.push(path.join(root, 'marketplaces', market, 'plugins', name));
  }
}
options.sort((a,b) => b.localeCompare(a, 'en', {numeric:true}));
const entry = options.map(dir => path.join(dir,'workspace.mjs')).find(file =>
  fs.existsSync(file) && fs.lstatSync(file).isFile() &&
  fs.realpathSync(file).startsWith(fs.realpathSync(root) + path.sep) &&
  createHash('sha256').update(fs.readFileSync(file)).digest('hex') === '__ENTRY_HASH__'
);
if (!entry) throw Error('找不到匹配的人脉工作台，请重新安装专家。');
import(pathToFileURL(entry).href);
