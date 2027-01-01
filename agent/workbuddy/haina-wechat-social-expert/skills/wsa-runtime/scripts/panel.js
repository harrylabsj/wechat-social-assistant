// MCP Apps transport. Only the embedding host can deliver the tool result.
// No localhost fetches or private records in the static UI resource.
window.wsaPanel = (() => {
  const host = window.parent;
  const pending = new Map();
  let seq = 0, origin = '*', session, wake;
  const resultReady = new Promise(resolve => { wake = resolve; });
  const send = message => host.postMessage({jsonrpc:'2.0', ...message}, origin);
  const request = (method, params, timeout = 30000) => new Promise((resolve, reject) => {
    const id = ++seq;
    const timer = setTimeout(() => {
      pending.delete(id);
      reject(Error('内嵌面板未响应，请在对话中重新打开或使用备用入口。'));
    }, timeout);
    pending.set(id, result => {
      clearTimeout(timer);
      if (result.error || result.result?.isError) {
        const hint = method === 'tools/call' && params.name === 'social_workspace_read'
          ? 'WorkBuddy 未返回数据，请点击重试。若仍失败，请在对话中重新打开工作台。'
          : 'WorkBuddy 未完成操作，请检查当前状态。';
        reject(Error(result.result?.content?.[0]?.text || hint));
      } else resolve(result.result);
    });
    send({id, method, params});
  });
  window.addEventListener('message', event => {
    const msg = event.data;
    if (event.source !== host || !msg || msg.jsonrpc !== '2.0' ||
        (origin !== '*' && event.origin !== origin)) return;
    if (msg.method === 'ui/notifications/tool-result') {
      const token = msg.params?._meta?.session;
      if (typeof token === 'string') {
        session = token;
        wake();
      }
    } else if (msg.method === 'ui/resource-teardown') {
      session = null;
      send({id:msg.id, result:{}});
    } else if (!msg.method && pending.has(msg.id)) {
      if (event.origin && event.origin !== 'null') origin = event.origin;
      const callback = pending.get(msg.id);
      pending.delete(msg.id);
      callback(msg);
    }
  });
  let connecting;
  const ready = () => connecting ||= request('ui/initialize', {
    protocolVersion:'2026-01-26',
    appInfo:{name:'人脉工作台', version:'__APP_VERSION__'}, appCapabilities:{}
  }, 10000).then(async hostInfo => {
    send({method:'ui/notifications/initialized', params:{}});
    if (hostInfo?.hostCapabilities?.message) {
      document.getElementById('ask-workbuddy').hidden = false;
    }
    const size = () => send({method:'ui/notifications/size-changed',
      params:{height:Math.min(880, Math.max(480, document.body.scrollHeight))}});
    new ResizeObserver(size).observe(document.body);
    size();
    await Promise.race([resultReady, new Promise(resolve => setTimeout(resolve,10000))]);
  }).catch(error => { connecting = null; throw error; });
  return {
    async read(path,query) {
      await ready();
      if (!session) throw Error('未收到打开请求，请在对话中重新打开人脉工作台。');
      const load = async args => (await request('tools/call', {
        name:'social_workspace_read', arguments:{session,path,...(args ? {query:args} : {})}
      }))?._meta || {};
      let {status, data, chunk, cursor} = await load(query);
      if (typeof chunk === 'string') {
        const decoder = new TextDecoder('utf-8',{fatal:true});
        const parts = [];
        while (true) {
          const bytes = Uint8Array.from(atob(chunk), c => c.charCodeAt(0));
          parts.push(decoder.decode(bytes, {stream:!!cursor}));
          if (!cursor) break;
          const next = await load({_cursor:cursor});
          if (next.status !== status || typeof next.chunk !== 'string')
            throw Error('数据未完整返回，请重试。');
          ({chunk, cursor} = next);
        }
        data = JSON.parse(parts.join(''));
      }
      if (status !== 200) throw Object.assign(Error(data?.error || '资料不可用，请刷新。'), {code:data?.code});
      return data;
    },
    async ask(text) {
      await ready();
      const body = typeof text === 'string' && text.trim() ? text.trim() : '今天有哪些人值得跟进？请先列出建议，不修改资料。';
      await request('ui/message', {role:'user', content:[{type:'text',text:body}]});
    },
    async setVisibility(name, visible) {
      await ready();
      if (!session) throw Error('面板会话未就绪，请重新打开工作台。');
      const response = await request('tools/call', {
        name:'social_set_visibility',
        arguments:{session, name, visible:!!visible, confirmed:true}
      });
      const {status, data} = response?._meta || {};
      if (status !== 200) throw Error(data?.error || response?.content?.[0]?.text || '操作未完成');
      return data;
    }
  };
})();
