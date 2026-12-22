"""Embedded local library view. No CDN, no external image or analytics requests."""

LIBRARY_CSS = """
#team{max-width:1060px;margin:auto}
#team input,#team textarea,#team select{background:var(--bg);color:var(--text);font:inherit;padding:10px;border-radius:9px;border:1px solid var(--line);min-width:0}
#team textarea{width:100%;line-height:1.65}
#team .primary{background:var(--accent);color:#092823;font-weight:650}
#teamNote{color:var(--warn);font-size:13px}
#teamList{display:grid;gap:14px}
#relName{flex:1;min-width:180px!important}
#team .task-hint{overflow-wrap:anywhere}

#today{max-width:1010px;margin:auto}
#today input,#today textarea{font:inherit;color-scheme:dark;background:var(--bg);color:var(--text);border:1px solid var(--line);padding:9px;border-radius:8px}
#today .brief-draft textarea{width:100%;margin:10px 0;line-height:1.6}
#today button[aria-pressed=true]{color:var(--accent);border-color:var(--accent)}
#today .brief-num{font-size:18px;font-weight:650;color:var(--accent);font-variant-numeric:tabular-nums}
#today .task-line h2{margin:0}
#today .brief-reason{font-size:16px;line-height:1.6;margin:12px 0}
#today .brief-draft summary{color:var(--blue)}
#briefItems{display:grid;gap:12px;margin-top:14px}
#briefNotice{color:var(--muted);font-size:13px;margin-bottom:18px}
#today .task-card p:empty{display:none}

.memory-open{margin-top:12px;color:var(--accent)}
#memoryDialog{color:var(--text);background:var(--bg);border:1px solid var(--line);width:min(680px,95vw);max-height:88vh;padding:0;border-radius:18px}
#memoryDialog::backdrop{background:rgba(5,10,17,.76)}
#memoryDialog header{position:sticky;top:0;padding:16px 22px;background:var(--panel);margin:0;align-items:center}
#memoryBody{padding:6px 22px 20px}
#memoryBody h3{font-size:15px;border-top:1px solid var(--line);padding-top:18px;margin-top:22px}
#memoryBody p{white-space:pre-wrap;overflow-wrap:anywhere}
#memoryDialog .primary{background:var(--accent);color:#092823;font-weight:650}
.memory-row{background:var(--panel);padding:14px;margin:10px 0;border-radius:12px}
.memory-row p{margin:7px 0 11px}
.memory-editor{display:flex;align-items:center;flex-wrap:wrap;gap:8px;margin:14px 0}
.memory-editor textarea,.memory-editor select,.memory-editor input{font:inherit;color:var(--text);background:var(--bg);border:1px solid var(--line);border-radius:8px;padding:9px;color-scheme:dark}
.memory-editor textarea{width:100%}
#memoryNote:not(:empty){position:sticky;bottom:0;background:var(--panel);padding:14px}

#tasks {max-width:1000px;margin:auto}
#tasks input,#tasks select{font:inherit;color:var(--text);background:#101924;border:1px solid var(--line);border-radius:9px;padding:9px;min-width:0}
#tasks input[type=date]{color-scheme:dark}
#tasks .primary,#taskTabs button[aria-pressed=true]{color:#092823;background:var(--accent);font-weight:650}
#taskList{margin:18px 0;display:grid;gap:12px}
.task-card{padding:18px;border:1px solid var(--line);border-radius:14px;background:var(--panel);overflow-wrap:anywhere}
.task-line{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.task-date{margin-left:auto;color:var(--muted);font-size:13px}
.task-card h2{margin:12px 0 8px}
.task-card details{font-size:13px;color:var(--muted);margin-bottom:15px}
.task-card summary{cursor:pointer}
.task-card details p{white-space:pre-wrap}
.task-card input:not([type=date]){flex:1;min-width:155px!important}
.task-hint{padding:9px 12px;color:var(--accent);background:#163136;border-radius:8px}
.task-error,.task-date.late{color:var(--warn)}
.task-error:not(:empty){display:block;margin-top:10px}

[hidden]{display:none!important}
.library-nav,.lib-tools,.lib-search,.lib-pager,.lib-line{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.library-nav{margin-bottom:24px;border-bottom:1px solid var(--line)}
.library-nav button{border-radius:0;border:0;background:none;padding:12px 4px;margin-right:16px;color:var(--muted);border-bottom:3px solid transparent}
.library-nav button[aria-pressed=true]{color:var(--accent);border-color:var(--accent)}
#library input,#library textarea,#library select{font:inherit;background:#0e151c;color:var(--text);border:1px solid var(--line);border-radius:9px;padding:10px 12px;min-width:0}
#library input:focus,#library textarea:focus,#library select:focus{outline:2px solid var(--accent)}
#libQuery{flex:1;min-width:210px!important;font-size:16px!important}
#library .primary{background:var(--accent);color:#092823;font-weight:650}
.lib-tools button:disabled,#library button:disabled{opacity:.5;cursor:default}
.lib-line{justify-content:space-between;margin:14px 0}
.lib-search{margin:16px 0 0}
.lib-panels{display:grid;grid-template-columns:minmax(245px,34%) minmax(0,1fr);gap:14px}
#libList,#libDetail{max-height:57vh;min-height:280px;overflow:auto;scrollbar-width:thin}
#libList{display:flex;flex-direction:column;gap:6px}
#libList button{flex:none}
#libList strong{display:block;overflow-wrap:anywhere}
#libDetail pre{font:inherit;font-size:15px;white-space:pre-wrap;overflow-wrap:anywhere;line-height:1.8}
#libDetail h2,#sourceInfo,#intakeStatus,#uploadErrors{overflow-wrap:anywhere}
#libDetail mark{background:#ffe7a9;color:#493300;border-radius:3px}
#library summary{cursor:pointer;color:var(--blue)}
#library details{margin:10px 0}
#uploadBox{border:1px dashed var(--accent);margin:12px 0}
#libDetail textarea,#uploadBox textarea{width:100%;resize:vertical;margin:10px 0}
#intakeStatus,#uploadErrors{color:var(--warn);white-space:pre-wrap;margin:6px 0}
.lib-pager{margin-top:12px;justify-content:center}
#library .intro{margin-top:6px}
@media(max-width:720px){.lib-panels{grid-template-columns:1fr}#libList{min-height:0;max-height:32vh}#libDetail{max-height:none}#libQuery{flex-basis:100%}main{padding:16px 12px}.lib-tools{gap:5px}.lib-search{gap:6px}}
"""

LIBRARY_HTML = """
<nav class="library-nav"><button id="libraryTab" aria-pressed="true">查聊天记录</button>
<button id="crmTab" aria-pressed="false">关系面板</button><button id="tasksTab" aria-pressed="false">承诺与待办</button><button id="todayTab" aria-pressed="false">今日简报</button><button id="teamTab" aria-pressed="false">协作台</button></nav>
<section id="team" hidden>
<header><div><div id="teamActor" class="eyebrow">本机 · 协作</div><h1>关系协作台</h1></div><button id="teamRefresh">刷新任务</button></header>
<section class="panel">
<h2>准备跟进</h2>
<p class="muted small">从确认过的待办或下次交流计划提取主题。可选本机模型润色规则底稿，不发送原始聊天、姓名或图片。</p>
<form id="relForm" class="lib-tools">
<input id="relName" aria-label="联系人完整名称" placeholder="联系人完整名称（含区分备注）" maxlength="80" required>
<select id="relProvider" aria-label="改写方式"><option value="rules">规则草稿</option><option value="ollama">Ollama · 本机</option><option value="apple">Apple · 本机</option></select>
<select id="relTone" aria-label="模型语气"><option value="concise">简洁自然</option><option value="warm">温和友好</option><option value="formal">正式礼貌</option></select>
<button type="button" id="relCheck">检查可用性</button><button class="primary" type="submit">生成草稿</button>
</form><div id="relResult" role="status"></div></section>
<p id="teamNote" role="status"></p>
<div class="lib-line"><h2>协作任务</h2><span class="muted small">仅同一资料库 · 验收后仍需人工发送</span></div>
<div id="teamList"></div></section>
<section id="today" hidden>
<header><div><div id="briefDate" class="eyebrow">本机 · 主库</div><h1>今日简报</h1></div>
<div class="lib-tools"><label>每日提示 <input id="briefAt" type="time"></label><button id="briefSet">保存时间</button><button id="briefOff">关闭提示</button><button id="briefRefresh">刷新简报</button></div></header>
<p id="briefNotice" role="status"></p>
<div class="grid cards" id="briefStats"></div>
<div class="lib-line"><h2>优先跟进 · 最多三人</h2><div class="lib-tools"><button id="briefReview">核对承诺候选</button><button id="briefOpen">全部进行中</button></div></div>
<div id="briefItems"></div><p id="briefMore" class="muted small"></p>
</section>
<dialog id="memoryDialog" aria-labelledby="memoryName"><header><div><div class="eyebrow">联系人长期记忆</div><h2 id="memoryName"></h2></div><button id="memoryClose">关闭</button></header><div id="memoryBody"></div><div class="task-error" role="status" id="memoryNote"></div></dialog>
<section id="tasks" hidden>
<header><div><div class="eyebrow">主库 · 仅本机</div><h1>承诺与待办</h1>
<p class="muted" id="taskCount" aria-live="polite">正在读取…</p></div>
<div class="lib-tools"><input type="search" id="taskQuery" placeholder="查找会话、发言人或事项" aria-label="查找待办"><button id="taskReload">刷新</button></div></header>
<div class="lib-tools" id="taskTabs"></div>
<p class="muted small">请核实原话和责任人后再确认。完成线索仅供参考，不自动结单或发送消息。</p>
<div id="taskList"></div><div class="lib-pager"><button id="taskPrev">上一页</button><span id="taskPage"></span><button id="taskNext">下一页</button></div>
</section>
<section id="library">
<header><div><div class="eyebrow">微信助手 · 仅本机 <span id="libVersion"></span></div><h1>查聊天记录</h1>
<p class="muted intro">搜索已保存的片段。可按实际消息时间查找带时间的消息。月份筛选始终按采集时间。</p></div>
<div class="lib-tools"><button id="waiting" hidden></button><button id="once" class="primary">采集一屏</button><button id="historyBtn">连续补采</button>
<button id="stopIntake" hidden>停止</button><button id="openImport">导入截图或文字</button></div></header>
<p class="muted small">点击采集后，4 秒内切到微信聊天窗口。连续补采时请自己向上翻页，每屏停留几秒，最多 5 分钟。只保存识别文字及坐标，含左栏预览。</p>
<details id="retentionBox"><summary>原图保留与定期清理</summary>
<p class="muted small">默认保留 7 天。采集程序运行时每日检查，仅删除有归属凭据的到期原图，保留 OCR 文字、待办和长期记忆。导入图、历史副本和归属不明的图片跳过。填 0 关闭。</p>
<div class="lib-tools"><label>保留天数 <input id="retentionDays" type="number" min="0" max="3650" step="1"></label><button id="retentionSave">保存策略</button></div>
<p id="retentionNote" role="status" class="muted small"></p></details>
<details><summary>同名联系人采集设置</summary><label>本次窗口采集的区分备注 <input id="liveLabel" placeholder="选填，如校友" maxlength="24"></label>
<span class="muted">例如“张三〔校友〕”。本轮结束后自动清空。</span></details>
<p id="intakeStatus" role="status"></p>
<section id="uploadBox" class="panel" hidden>
<h2>导入到主库</h2>
<p class="muted">拖入多张截图或选择图片，每张最多 16 MB。不同会话请留空名称，识别失败的图片可以单独重试。</p>
<div class="lib-tools" style="margin:12px 0">
<input id="importName" placeholder="会话名称（粘贴文字时必填）" aria-label="会话名称">
<input id="importLabel" maxlength="24" placeholder="同名区分备注，如校友" aria-label="同名区分备注">
<button id="openImages">选择截图</button><input type="file" id="images" multiple accept="image/*,.heic,.heif" hidden>
<button id="retry" hidden>重试失败项</button></div>
<textarea id="pasteBody" rows="3" placeholder="也可以在这里粘贴聊天记录" aria-label="聊天记录原文"></textarea>
<div class="lib-tools"><label>消息时间（选填） <input id="messageAt" type="datetime-local"></label>
<label><input type="checkbox" id="distinct"> 相同正文另存一条</label>
<button id="importText">保存粘贴的文字</button></div><p id="uploadErrors"></p></section>
<details><summary id="sourceTitle">正在检查本机数据…</summary><div id="sourceInfo" class="muted small"></div></details>
<div class="lib-search"><input id="libQuery" type="search" autocomplete="off" spellcheck="false" aria-label="全库搜索" placeholder="输入人名、群名、备注或一句话">
<select id="libZone" aria-label="记录范围"><option value="">正文和预览</option><option>正文</option><option>左栏</option><option value="待确认">待确认归属</option><option value="消息">带时间的消息</option><option value="名称">联系人与会话线索</option></select>
<select id="libSort" aria-label="消息排序" hidden><option value="message">按消息时间</option><option value="capture">按采集时间</option></select>
<select id="libMonth" aria-label="采集月份"><option value="">全部月份</option></select>
<select id="libSource" aria-label="选择资料库"><option value="">全部资料库</option></select>
<button id="libReset">清空筛选</button></div>
<div class="lib-line"><span id="libCount" aria-live="polite"></span>
<div class="lib-tools"><button id="libReload">刷新</button><button id="libExport">导出筛选结果（隐私过滤）</button></div></div>
<div class="lib-panels"><div id="libList" aria-label="搜索结果"></div>
<article id="libDetail" class="panel" aria-label="记录详情"></article></div>
<div class="lib-pager"><button id="prevPage">上一页</button><span id="pageNum"></span><button id="nextPage">下一页</button></div>
</section>
"""

LIBRARY_JS = r"""
(()=>{
const make=(tag, label='', cls='')=>{const e=document.createElement(tag);e.textContent=label;e.className=cls;return e;};
const post=async(route,data)=>{
 const res=await fetch('/api/'+route,{method:'POST',cache:'no-store',headers:{'Content-Type':'application/json','X-WSA-Token':DASHBOARD_TOKEN},body:JSON.stringify(data)});
 const obj=await res.json();if(!res.ok)throw Error(obj.error||'请重新打开面板');return obj;
};
let current=0,serial=0,delay,selected='',busy=false,failed=[],cancelled=false;
const criteria=()=>({query:$('libQuery').value.trim(),zone:$('libZone').value,sort:$('libSort').value,month:$('libMonth').value,source:$('libSource').value});
const origin=i=>i?'历史库 '+i:'主库';
const stamp=r=>(r.at?r.at.slice(0,16).replace('T',' ')+' · ':'')+origin(r.source)+(r.id?' #'+r.id:'');
const identity=r=>[r.source,r.id,r.zone,r.name,r.slot].join('-');
function options(el, opt){
 const previous=el.value;
 el.replaceChildren(el.firstElementChild,...opt.map(([name,value])=>new Option(name,value)));
 if(opt.some(pair=>pair[1]===previous))el.value=previous;
}
function editIdentity(panel,r){
 const pending=r.zone==='待确认';
 if(r.source!==0){
  if(pending)panel.append(make('p','历史库只读。请复制核对后的正文，通过“导入截图或文字”存入主库。','muted'));
  return;
 }
 const box=make('details'),line=make('div','','lib-tools');
 box.append(make('summary',pending?'确认会话和正文':r.target_id?'已合并显示 · 查看原归属或撤销':r.can_link?'修改归属或合并同一人':'指定这一屏的归属'));
 box.open=pending;
 const field=(title)=>{const el=make('input');el.setAttribute('aria-label',title);el.placeholder=title;return el;};
 const name=field('会话完整名称'),label=field('区分备注（选填）'),body=make('textarea');
 if(!pending)name.value=r.name;
 box.append(make('p',pending?'请核对下方原文，只复制属于该会话的正文。':r.target_id?'原归属 · '+r.owner+'。撤销后按原名称显示。':'原归属 · '+r.owner+'。填写不同的区分备注可以拆开同名记录。','muted'));
 if(!r.target_id)line.append(name,label);
 if(pending){body.rows=4;body.placeholder='仅粘贴确认属于此人的正文';body.setAttribute('aria-label','核对后的正文');line.append(body);}
 const note=make('p','','muted');
 function action(labelText,method){
  const btn=make('button',labelText);
  btn.onclick=async()=>{
   const target=name.value.trim()+(label.value.trim()?'〔'+label.value.trim()+'〕':'');
   if(method!=='unlink'&&!name.value.trim()){note.textContent='请填写完整名称。';return;}
   if(pending&&!body.value.trim()){note.textContent='请先粘贴核对后的正文。';return;}
   const prompt=method==='link'?'将「'+r.owner+'」的全部记录与「'+target+'」合并显示？可随时撤销。':
    method==='unlink'?'将「'+r.owner+'」恢复为独立显示？':'仅将当前这一屏归给「'+target+'」？';
   if(!confirm(prompt))return;
   btn.disabled=true;
   try{
    const result=await post('identity',{action:method,source:r.source,id:r.id,owner_id:r.owner_id,
        target_id:r.target_id,pending,name:name.value,label:label.value,body:body.value,confirmed:true});
    status(result.message);await load();
   }catch(e){note.textContent=e.message;}finally{btn.disabled=false;}
  };
  line.append(btn);
 }
 if(r.target_id)action('撤销合并','unlink');
 else{action(pending?'确认并保存':'仅修改这一屏','assign');if(r.can_link)action('合并到已有联系人','link');}
 box.append(line,note);panel.append(box);
}
function show(r,button,q){
 selected=identity(r);
 for(const b of $('libList').children)b.classList.toggle('selected',b===button);
 const panel=$('libDetail'),body=make('pre');
 panel.replaceChildren(make('h2',r.name),make('p',(r.at?'采集于 ':'')+stamp(r)+(r.reviewed?' · 已校正':' · 待核对'),'muted small'));
 if(r.zone==='名称'){
  const btn=make('button','查找相关片段');
  btn.onclick=()=>{$('libZone').value='';$('libMonth').disabled=false;$('libMonth').value='';$('libSource').value=String(r.source);$('libQuery').value=r.name;load();};
  panel.append(make('pre',r.body+'，可能包含群聊、公众号、重名或截断名称。'),btn);
  return;
 }
 if(r.zone==='消息'&&r.target_id)panel.append(make('p','原归属 · '+r.owner,'muted'));
 if(r.message_at)panel.append(make('p','消息时间 · '+r.message_at.replace('T',' '),'muted'));
 if(r.zone==='正文'||r.zone==='待确认')editIdentity(panel,r);
 if(r.zone==='左栏')panel.append(make('p','同一画面的多条会话预览，不能归给当前聊天对象。','muted'));
 const pos=q?r.body.toLowerCase().indexOf(q.toLowerCase()):-1;
 if(pos<0)body.textContent=r.body;
 else body.append(r.body.slice(0,pos),make('mark',r.body.slice(pos,pos+q.length)),r.body.slice(pos+q.length));
 panel.append(body);panel.scrollTop=0;
 const evidence=make('details');evidence.append(make('summary','核对原始识别文字（含其他会话或已校正内容）'));
 evidence.ontoggle=async()=>{
  if(!evidence.open||evidence.children.length>1)return;
  const original=make('pre','读取中…');evidence.append(original);
  try{original.textContent=(await post('library',{action:'evidence',source:r.source,id:r.id})).original;}
  catch(e){original.textContent=e.message;}
 };
 panel.append(evidence);
 const mark=body.querySelector('mark');
 if(mark)panel.scrollTop=Math.max(0,mark.getBoundingClientRect().top-panel.getBoundingClientRect().top-145);
}
async function load(page=0){
 const id=++serial,params=criteria();
 try{
  const d=await post('library',{...params,page});if(id!==serial)return;
  current=page;
  $('libVersion').textContent=d.version;
  $('waiting').hidden=!d.waiting;$('waiting').textContent='待确认 '+d.waiting;
  $('sourceTitle').textContent=d.sources.map((s,i)=>origin(i)+' · '+(s.error||s.count+' 次采集')).join('　');
  $('sourceInfo').replaceChildren(...d.sources.map((s,i)=>make('p',origin(i)+(i?'（只读）':'（新增记录写入此处）')+'　'+s.path)));
  options($('libMonth'),d.months.map(m=>[m,m]));
  options($('libSource'),d.sources.map((_,i)=>[origin(i),String(i)]));
  $('libMonth').disabled=params.zone==='名称';
  $('libSort').hidden=params.zone!=='消息';
  const captions={'名称':' 条名称线索 · 按库与来源区分，不代表好友数','待确认':' 屏待确认 · 不会生成跟进建议','消息':' 条带时间的消息 · 仅含明确录入时间或识别出时间及发言人的记录'};
  $('libCount').textContent=d.total+(captions[params.zone]||' 个匹配片段 · 正文和左栏分开计数');
  $('pageNum').textContent='第 '+(page+1)+' 页';
  $('prevPage').disabled=!page;$('nextPage').disabled=!d.more;
  $('libExport').disabled=!d.total||params.zone==='待确认';
  const list=$('libList');list.replaceChildren();
  if(!d.items.length){
   $('libDetail').replaceChildren(make('h2',d.sources.some(s=>s.count)?'没有匹配记录':'还没有可查的内容'),
    make('p',d.sources.some(s=>s.count)?'试试更短的关键词或清空筛选。':'可先导入截图或粘贴文字，无需登录微信。','muted'));
   return;
  }
  let chosen=0;
  d.items.forEach((r,i)=>{
   const b=make('button','','contact-item');
   const idx=r.body.toLowerCase().indexOf(params.query.toLowerCase());
   const shownTime=r.zone==='消息'&&r.message_at&&params.sort==='message'
       ? '消息 '+r.message_at.slice(0,16).replace('T',' ')+' · '+origin(r.source) : stamp(r);
   b.append(make('small',shownTime,'muted'),make('strong',r.name),make('span',(idx>20?'…':'')+r.body.slice(Math.max(0,idx-20),Math.max(0,idx)+100),'contact-snippet'));
   b.onclick=()=>show(r,b,params.query);list.append(b);if(selected===identity(r))chosen=i;
  });
  show(d.items[chosen],list.children[chosen],params.query);
  list.scrollTop=0;
 }catch(e){if(id===serial){$('libCount').textContent='未能读取 · '+e.message;$('libList').replaceChildren();$('libDetail').replaceChildren();}}
}
$('libQuery').oninput=()=>{clearTimeout(delay);serial++;delay=setTimeout(()=>load(),180);};
for(const id of ['libMonth','libSource','libZone','libSort'])$(id).onchange=()=>{if($('libZone').value==='名称')$('libMonth').value='';load();};
$('waiting').onclick=()=>{$('libZone').value='待确认';$('libQuery').value='';$('libMonth').value='';load();};
$('libReset').onclick=()=>{$('libSort').value='message';for(const id of ['libQuery','libMonth','libSource','libZone'])$(id).value='';load();};
$('libReload').onclick=()=>load();$('prevPage').onclick=()=>load(current-1);$('nextPage').onclick=()=>load(current+1);
$('libExport').onclick=async()=>{
 if(!confirm('导出当前匹配结果到本机 JSON。将过滤常见电话、邮箱、网址、验证码和路径，仍有姓名和私人对话。是否继续？'))return;
 const params=criteria(),rows=[];let page=0,d,snapshot;
 $('libExport').disabled=true;
 try{
  do{
   d=await post('library',{...params,export:true,page:page++,snapshot});
   snapshot=d.snapshot;
   rows.push(...d.items);
  }while(d.more);
  if(d.sources.some((s,i)=>(!params.source||params.source===String(i))&&s.error&&s.error!=='尚未采集'))throw Error('存在未读出的资料库，请先检查来源。');
  if(rows.length!==d.total)throw Error('数据有变化，请刷新后重试。');
  const a=make('a');a.href=URL.createObjectURL(new Blob([JSON.stringify(rows,null,2)],{type:'application/json'}));
  a.download='微信助手-本地片段.json';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),3000);
 }catch(e){$('libCount').textContent=e.message;}finally{$('libExport').disabled=$('libZone').value==='待确认';}
};
const status=msg=>$('intakeStatus').textContent=msg;
function working(value){
 busy=value;cancelled=false;
 for(const id of ['once','historyBtn','liveLabel','openImages','importText','retry','importName','importLabel','messageAt','distinct','pasteBody','crmTab','tasksTab','todayTab','teamTab'])$(id).disabled=value;
 $('stopIntake').hidden=!value;
}
$('stopIntake').onclick=()=>{cancelled=true;status('正在停止，已提交的一屏可能仍会保存。');};
const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
async function capture(kind){
 if(busy)return;
 working(true);let session='',added=0,repeat=0;
 try{
  for(let n=4;n>0&&!cancelled;n--){status('请切到目标微信聊天窗口 · '+n+' 秒后开始');await wait(1000);}
  const start=Date.now();
  while(!cancelled&&Date.now()-start<300000){
   status('正在识别微信窗口…');
   const r=await post('intake',{kind,session,label:$('liveLabel').value.trim()});session=r.session;
   if(r.inserted)added++;else repeat++;
   if(r.pending){status('这屏无法可靠分区，已放入待确认，补采已停止。');return;}
   status(r.name+' · 新增 '+added+' 屏 · 重复 '+repeat+' 屏');
   if(kind==='once')break;
   if(!cancelled)await wait(2000);
  }
  status('已结束 · 新增 '+added+' 屏 · 重复 '+repeat+' 屏');
 }catch(e){status('采集停止 · '+e.message+'　已新增 '+added+' 屏');}
 finally{$('liveLabel').value='';working(false);load();}
}
$('once').onclick=()=>capture('once');$('historyBtn').onclick=()=>capture('history');
$('openImport').onclick=()=>{$('uploadBox').hidden=!$('uploadBox').hidden;};
$('importText').onclick=async()=>{
 if(busy)return;working(true);
 try{
  const r=await post('intake',{kind:'text',name:$('importName').value,label:$('importLabel').value,content:$('pasteBody').value,message_at:$('messageAt').value,distinct:$('distinct').checked});
  status(r.name+(r.inserted?' · 文字已保存':' · 重复内容，未新增'));$('pasteBody').value='';$('messageAt').value='';$('distinct').checked=false;load();
 }catch(e){status(e.message);}finally{working(false);}
};
const encode=f=>new Promise((resolve,reject)=>{
 const reader=new FileReader();reader.onload=()=>resolve(reader.result.split(',')[1]);
 reader.onerror=()=>reject(Error('无法读取图片'));reader.readAsDataURL(f);
});
async function upload(files){
 if(busy||!files.length)return;
 working(true);failed=[];let added=0,repeat=0;const errors=[];
 const name=$('importName').value.trim();
 try{
  for(const [i,f] of files.entries()){
   if(cancelled){failed.push(...files.slice(i));break;}
   status('正在识别 '+(i+1)+' / '+files.length);
   try{
    if(f.size>16777216||!/\.(jpe?g|png|heic|heif|tiff?)$/i.test(f.name))throw Error('请选择 16 MB 以内的截图');
    const r=await post('intake',{kind:'image',content:await encode(f),name,label:$('importLabel').value});
    if(r.inserted)added++;else repeat++;
   }catch(e){failed.push(f);errors.push(f.name+' · '+e.message);}
  }
  $('uploadErrors').textContent=errors.join('\n');$('retry').hidden=!failed.length;
  status('新增 '+added+' 张 · 重复 '+repeat+' 张 · 待重试 '+failed.length+' 张');load();
 }finally{working(false);}
}
$('openImages').onclick=()=>$('images').click();
$('images').onchange=e=>{upload(Array.from(e.target.files));e.target.value='';};
$('retry').onclick=()=>upload(failed);
$('library').ondragover=e=>e.preventDefault();
$('library').ondrop=e=>{e.preventDefault();$('uploadBox').hidden=false;upload(Array.from(e.dataTransfer.files));};
const kinds={background:'认识背景',preference:'沟通偏好',progress:'合作进展',next:'下次交流',other:'其他'};
const memoryState={confirmed:'已确认',expired:'已过期',archived:'已归档',changed:'证据已变化'};
let memorySerial=0;
window.openMemory=async function(name){
 const dialog=$('memoryDialog'),main=$('memoryBody'),seq=++memorySerial;
 $('memoryName').textContent=name;main.replaceChildren(make('p','正在读取…'));$('memoryNote').textContent='';
 if(!dialog.open)dialog.showModal();
 try{
  const d=await post('memory',{name});
  if(seq!==memorySerial)return;
  main.replaceChildren();$('memoryName').textContent=d.name;
  main.append(make('p',(d.members.length>1?'关联名称 · '+d.members.join('、')+'　':'')+
    '最近互动 · '+(d.last_interaction_at?fmtTime(d.last_interaction_at):'暂无可靠时间'),'muted small'));
  if(d.do_not_contact)main.append(make('p','已设置不联系，暂停跟进建议。','task-hint'));
  else if(d.suggestion)main.append(make('p',d.suggestion,'task-hint'));
  if(!d.do_not_contact&&d.suggestion){
   const prepare=make('button','到协作台准备跟进','primary');
   prepare.onclick=()=>{dialog.close();setPlanContact(d.name);};main.append(prepare);
  }
  const section=label=>main.append(make('h3',label));
  const item=(label,content)=>{
   const box=make('div','','memory-row');box.append(make('div',label,'muted small'),make('p',content));main.append(box);return box;
  };
  async function changeMemory(values){
   const verb={add:'新增',edit:'更新',archive:'归档',restore:'恢复',remove:'永久移除'}[values.action];
   if(!confirm(verb+'「'+values.name+'」的这条记忆？'+(values.content?'\n'+values.content:'')))return;
   try{await post('memory',{...values,confirmed:true,confirmation_text:'update contact memory'});await openMemory(name);}
   catch(e){$('memoryNote').textContent=e.message;}
  }
  function editor(parent,source=null,existing=null){
   const form=make('form','','memory-editor'),kind=make('select'),field=make('textarea'),date=make('input');
   for(const [value,label] of Object.entries(kinds))kind.append(new Option(label,value));
   field.setAttribute('aria-label','记忆内容');kind.setAttribute('aria-label','记忆分类');date.setAttribute('aria-label','有效期至');
   date.type='date';field.required=true;field.maxLength=500;field.rows=2;field.placeholder='请写下核实过的内容，例如沟通偏好';
   if(existing){field.value=existing.content;kind.value=existing.category;date.value=existing.expires_on||'';}
   const submit=make('button','确认保存','primary'),cancel=make('button','取消');
   cancel.type='button';cancel.onclick=()=>form.remove();
   form.append(field,kind,make('span','有效期至（可选）','muted small'),date,submit,cancel);
   form.onsubmit=e=>{
    e.preventDefault();
    const values={name:existing?.owner||source?.owner||d.name,action:existing?'edit':'add',
                  category:kind.value,content:field.value.trim(),expires_on:date.value};
    if(existing){values.memory_id=existing.id;values.revision=existing.revision;}
    if(source)values.capture_id=source.capture_id;
    if(values.content)changeMemory(values);
   };
   parent.querySelector('.memory-editor')?.remove();parent.append(form);field.focus();
  }
  function fact(r){
   const box=item([kinds[r.category],memoryState[r.state],r.owner,r.expires_on?'有效期至 '+r.expires_on:'',
                   r.capture_id?'采集 #'+r.capture_id:'手动记录'].filter(Boolean).join(' · '),r.content);
   if(r.excerpt)box.append(make('p','证据 · '+r.excerpt,'muted small'));
   const tools=make('div','','lib-tools');box.append(tools);
   if(r.state!=='changed'&&r.state!=='archived'){
    const edit=make('button','编辑');edit.onclick=()=>editor(box,null,r);tools.append(edit);
   }
   for(const action of [r.archived?'restore':'archive','remove']){
    const button=make('button',{archive:'归档',restore:'恢复',remove:'移除'}[action]);
    button.onclick=()=>changeMemory({action,name:r.owner,memory_id:r.id,revision:r.revision});
    tools.append(button);
   }
  }
  section('已确认的长期记忆 · '+d.confirmed.length);
  const add=make('button','＋ 新增记忆','primary'),holder=make('div');holder.append(add);main.append(holder);
  add.onclick=()=>editor(holder);
  d.confirmed.forEach(fact);
  if(d.profile.length){
   section('已有档案');
   const labels={category:'分类',company:'公司',role:'职位',context:'认识场景',tags:'标签',notes:'备注',next_followup:'跟进计划'};
   d.profile.forEach(r=>item(r.owner+' · '+r.source,Object.entries(r.fields).map(([k,v])=>labels[k]+' · '+v).join('\n')));
  }
  section('未完成事项 · '+d.open_tasks.length);
  if(!d.open_tasks.length)main.append(make('p','暂无已确认的待办。','muted'));
  d.open_tasks.forEach(t=>item((t.actor==='me'?'我负责':'等对方')+' · '+(t.due||'未设日期')+' · 采集 #'+t.capture_id,t.title));
  section('近期记录 · 待核实');
  main.append(make('p','截取最近 8 条记录，仅作线索。确认来源和内容后再保存。','muted small'));
  d.recent.forEach(r=>{
   const box=item((r.message_at?'消息 '+fmtTime(r.message_at):'采集 '+fmtTime(r.at))+' · '+r.owner+' · #'+r.capture_id,r.excerpt);
   const pin=make('button','引用为记忆');pin.onclick=()=>editor(box,r);box.append(pin);
  });
  if(d.inactive.length){section('过期、归档或需重新核对');d.inactive.forEach(fact);}
 }catch(e){if(seq===memorySerial)main.replaceChildren(make('p',e.message,'task-error'));}
};
$('memoryClose').onclick=()=>$('memoryDialog').close();
async function retentionSettings(save){
 const note=$('retentionNote'),days=$('retentionDays'),n=Number(days.value);
 if(save){
  if(!days.value||!Number.isInteger(n)||n<0||n>3650){note.textContent='请输入 0 至 3650 的整数';return;}
  if(!confirm(n?'保存后，运行中的采集程序会定期删除超过 '+n+' 天、归属已核实的原图。保留文字、记忆和待办。':'关闭原图自动清理？'))return;
 }
 try{
  const r=await post('retention',save?{retention_days:n,confirmed:true,confirmation_text:'watch config'}:{});
  days.value=r.days;
  note.textContent=(save?'设置已保存。':'')+(r.days?'当前可清理 '+r.eligible+' 张，约 '+(r.bytes/1048576).toFixed(2)+' MB。跳过 '+r.skipped+' 条。':'自动清理已关闭。')+
   (r.last?' 上次检查 '+fmtTime(r.last.checked_at)+'，已删除 '+r.last.removed+' 张，失败 '+r.last.failed+' 张。':'');
 }catch(e){note.textContent=e.message;}
}
$('retentionBox').ontoggle=()=>{if($('retentionBox').open)retentionSettings(false);};
$('retentionSave').onclick=()=>retentionSettings(true);

let taskPage=1, taskFilter='all', taskSerial=0;
const taskStates={all:'全部',candidate:'待确认',open:'进行中',done:'已完成',ignored:'已忽略'};
const taskActions={confirm:'确认待办',complete:'标记完成',postpone:'延期',ignore:'忽略',reopen:'重新核对'};
function taskCard(r){
 const card=make('article','','task-card');
 const head=make('div','','task-line'), line=make('div','','lib-tools');
 const actor=r.actor==='me'?'我负责':r.actor==='other'?'等对方':'责任人待确认';
 head.append(make('strong',r.name),make('span',taskStates[r.status],'pill '+(r.status==='open'?'good':'')),
             make('span',actor,'muted small'));
 const date=r.due?'截止 '+r.due:'未设截止日';
 head.append(make('span',(r.overdue?'已逾期 · ':'')+date,r.overdue?'task-date late':'task-date'));
 card.append(head,make('h2',r.title));
 const detail=make('details'), meta=[r.event_at?'消息 / 互动 '+r.event_at.slice(0,16).replace('T',' '):'消息时间未知',
   r.speaker?'发言人 '+r.speaker:'发言人未识别','采集 #'+r.capture_id+' · '+r.source_count+' 份证据'];
 detail.append(make('summary',meta.join('　')),make('p',r.evidence));
 if(r.owner!==r.name)detail.append(make('p','原归属 · '+r.owner,'muted'));
 card.append(detail);
 if(r.hint)card.append(make('p','可能已完成，请核对采集 #'+r.hint.capture_id+' · '+r.hint.excerpt,'task-hint'));
 const title=make('input'),due=make('input'),who=make('select'),note=make('span','','task-error');
 due.type='date';due.value=r.due||'';due.setAttribute('aria-label','截止日期');
 title.value=r.title;title.maxLength=220;title.setAttribute('aria-label','待办事项');
 who.setAttribute('aria-label','责任人');
 who.append(new Option('选择责任人',''),new Option('我负责','me'),new Option('对方负责','other'));
 function button(action){
  const b=make('button',taskActions[action],action==='confirm'||action==='complete'?'primary':'');
  b.onclick=async()=>{
   const data={operation:'update',task_id:r.id,revision:r.revision,action,confirmed:true,confirmation_text:'update local commitment'};
   let target=r.title;
   if(action==='confirm'){
    if(!who.value||!title.value.trim()){note.textContent='请填写事项并选择责任人。';return;}
    data.actor=who.value;data.due=due.value;
    if(title.value.trim()!==r.title)data.title=title.value.trim();
    target=title.value.trim()+' · '+who.selectedOptions[0].text+' · '+(due.value||'未设截止日');
   }else if(action==='postpone'){
    if(!due.value||due.value<=(r.due||'')){note.textContent='请选择晚于原截止日的日期。';return;}
    data.due=due.value;target+=' → '+due.value;
   }
   if(!confirm(taskActions[action]+'？\n'+r.name+' · '+target))return;
   b.disabled=true;
   try{await post('tasks',data);await loadTasks(taskPage);}
   catch(e){note.textContent=e.message;b.disabled=false;}
  };
  line.append(b);
 }
 if(r.status==='candidate'){line.append(title,who,due);button('confirm');button('ignore');}
 else if(r.status==='open'){button('complete');line.append(due);button('postpone');button('ignore');}
 else button('reopen');
 card.append(line,note);
 return card;
}
async function loadTasks(page=1){
 const request=++taskSerial;
 try{
  const d=await post('tasks',{status:taskFilter,query:$('taskQuery').value.trim(),page});
  if(request!==taskSerial)return;
  if(!d.items.length&&page>1)return loadTasks(page-1);
  taskPage=page;
  $('taskCount').textContent=d.counts.open+' 项进行中 · '+d.overdue+' 项逾期 · '+d.counts.candidate+' 项待确认';
  $('taskTabs').replaceChildren(...Object.entries(taskStates).map(([k,label])=>{
   const count=k==='all'?Object.values(d.counts).reduce((a,b)=>a+b,0):d.counts[k];
   const b=make('button',label+' '+count);b.setAttribute('aria-pressed',String(k===taskFilter));
   b.onclick=()=>{taskFilter=k;loadTasks();};return b;
  }));
  $('taskList').replaceChildren(...d.items.map(taskCard));
  if(!d.items.length)$('taskList').append(make('p','暂无匹配事项。仅明确的承诺语句会进入待确认列表。','muted'));
  $('taskPrev').disabled=page===1;$('taskNext').disabled=!d.more;$('taskPage').textContent='第 '+page+' 页';
 }catch(e){if(request===taskSerial){$('taskCount').textContent=e.message;$('taskList').replaceChildren();}}
}
$('taskPrev').onclick=()=>loadTasks(taskPage-1);$('taskNext').onclick=()=>loadTasks(taskPage+1);
$('taskReload').onclick=()=>loadTasks(taskPage);
let taskDelay;
$('taskQuery').oninput=()=>{clearTimeout(taskDelay);taskSerial++;taskDelay=setTimeout(()=>loadTasks(),180);};
let dailySeq=0;
const moves={tomorrow:'明天再看',week:'一周后再看',dismiss:'不再提示此条',gentler:'语气轻一点',useful:'草稿合适'};
function goTasks(filter,name=''){
 taskFilter=filter;$('taskQuery').value=name;mode('tasks');
}
function dailyCard(r,index){
 const card=make('article','','task-card brief-item');
 const head=make('div','','task-line');
 head.append(make('span',String(index+1).padStart(2,'0'),'brief-num'),make('h2',r.name),make('span',r.action,'pill good'));
 if(r.actor)head.append(make('span',r.actor==='me'?'我负责':'等对方','pill blue'));
 if(r.due)head.append(make('span',r.due,'task-date'));
 card.append(head,make('p',r.reason,'brief-reason'));
 const proof=make('details'),labels=[r.kind==='task'?'待办 #'+r.ref:r.kind==='memory'?'记忆 #'+r.ref:'最近互动'];
 if(r.capture_id)labels.push('采集 #'+r.capture_id);
 if(r.event_at)labels.push(fmtTime(r.event_at));
 if(r.owner!==r.name)labels.push('原归属 '+r.owner);
 proof.append(make('summary',labels.join(' · ')),make('p',r.evidence));card.append(proof);
 const tools=make('div','','lib-tools'),note=make('p','','muted small');
 function button(label,callback,box=tools){
  const b=make('button',label);b.onclick=callback;box.append(b);return b;
 }
 function feedback(action,box=tools){
  const b=button(moves[action],async()=>{
   if(!confirm(r.name+' · '+moves[action]+'？\n只调整简报，不改变原始记录或待办状态。'))return;
   b.disabled=true;
   try{
    await post('today',{key:r.key,action,confirmed:true,confirmation_text:'record brief feedback'});
    await loadDaily('已记录 · '+moves[action]);
   }catch(e){note.textContent=e.message;b.disabled=false;}
  },box);
  if(r.tone===action)b.setAttribute('aria-pressed','true');
 }
 if(r.draft){
  const draft=make('details');draft.className='brief-draft';
  const field=make('textarea');field.setAttribute('aria-label','手动发送草稿');field.rows=2;field.value=r.draft;
  const actions=make('div','','lib-tools');
  draft.append(make('summary','查看和编辑草稿 · 仅供手动发送'),field,actions);
  button('复制草稿',async()=>{
   try{await navigator.clipboard.writeText(field.value);note.textContent='已复制，未发送。';}
   catch(e){field.focus();field.select();note.textContent='已选中文字，请自行复制。';}
  },actions);
  feedback('gentler',actions);feedback('useful',actions);
  card.append(draft);
 }
 if(r.kind==='task')button('查看待办',()=>goTasks('open',r.owner));
 button('记忆卡片',()=>openMemory(r.name));
 feedback('tomorrow');feedback('week');
 if(r.kind!=='task')feedback('dismiss');
 card.append(tools,note);
 return card;
}
async function loadDaily(message=''){
 const request=++dailySeq;
 try{
  const d=await post('today',{});if(request!==dailySeq)return;
  $('briefDate').textContent=d.date+' · 本地简报';
  $('briefAt').value=d.brief_at==='off'?'':d.brief_at;
  $('briefNotice').textContent=message||(d.brief_at==='off'?'菜单栏提示已关闭':'菜单栏从 '+d.brief_at+' 起提示，打开后当天不再提示');
  const c=d.counts;
  $('briefStats').replaceChildren(...[['已逾期',c.overdue],['今天到期',c.due_today],['等对方',c.waiting],['需核对回复',c.replies]].map(([label,n])=>{
   const box=make('div','','card');box.append(make('div',label,'label'),make('div',String(n),'value'+(n&&label==='已逾期'?' warn':'')));return box;
  }));
  $('briefReview').textContent='核对承诺候选 · '+c.review;
  $('briefItems').replaceChildren(...d.items.map(dailyCard));
  if(!d.items.length)$('briefItems').append(make('p','当前没有优先建议。可查看已确认的待办，或先核实承诺候选。','panel muted'));
  $('briefMore').textContent='每位联系人只展示一项。另有 '+d.remaining+' 位可跟进，'+d.deferred+' 条已暂缓或忽略。统计可重叠，未采集的消息不在范围内。';
 }catch(e){if(request===dailySeq){$('briefNotice').textContent=e.message;$('briefItems').replaceChildren();}}
}
async function setBrief(value){
 if(!value||!confirm(value==='off'?'关闭每日菜单栏提示？':'将本机菜单栏提示时间设为 '+value+'？'))return;
 try{await post('today',{brief_at:value,confirmed:true,confirmation_text:'watch config'});await loadDaily();}
 catch(e){$('briefNotice').textContent=e.message;}
}
$('briefSet').onclick=()=>setBrief($('briefAt').value);
$('briefOff').onclick=()=>setBrief('off');
$('briefRefresh').onclick=()=>loadDaily();
$('briefReview').onclick=()=>goTasks('candidate');
$('briefOpen').onclick=()=>goTasks('open');
$('todayTab').onclick=()=>mode('today');

const rel=(operation,params={})=>post('relationship',{operation,...params});
const stages={assigned:'待认领',claimed:'撰写中',submitted:'待验收',accepted:'已入草稿箱',cancelled:'已撤销'};
const labels={create:'发起协作',claim:'认领',submit:'提交审核',return:'退回修改',accept:'存入人工草稿箱',cancel:'撤销'};
let planRequest=0,queueRequest=0;
function setPlanContact(name){
 $('relName').value=name;$('relResult').replaceChildren();planRequest++;mode('team');
}
async function mutate(data,message){
 if(!confirm(labels[data.action]+'？\n'+message+'\n本操作不会发送微信。'))return;
 const result=await rel('update_handoff',{...data,confirmed:true,confirmation_text:'change relationship handoff'});
 await loadQueue('协作 #'+result.id+' · '+stages[result.state]);
 return result;
}
function modelNote(d){
 if(d.fallback_reason)return '本地模型未采用（'+d.fallback_reason+'），已保留规则草稿。';
 return d.provider==='rules'?'规则草稿 · 仅供人工审核':'本机润色 · '+d.model+' · 请核实措辞';
}
function buttonIn(parent,title,fn){
 const b=make('button',title);b.onclick=async()=>{
  b.disabled=true;try{await fn();}catch(e){$('teamNote').textContent=e.message;}finally{b.disabled=false;}
 };parent.append(b);return b;
}
$('relCheck').onclick=async()=>{
 const provider=$('relProvider').value;
 $('teamNote').textContent='检查中…';
 try{
  const d=await rel('local_model_status',{provider});
  $('teamNote').textContent=d.available?'可用 · '+d.model:'当前不可用 · '+d.reason+'。可继续使用规则草稿。';
 }catch(e){$('teamNote').textContent=e.message;}
};
$('relName').oninput=()=>{planRequest++;$('relResult').replaceChildren();};
$('relForm').onsubmit=async e=>{
 e.preventDefault();
 const name=$('relName').value.trim(), provider=$('relProvider').value,tone=$('relTone').value;
 const seq=++planRequest,box=$('relResult');
 box.replaceChildren(make('p','正在核对跟进依据…','muted'));
 try{
  const d=await rel('prepare_followup',{name,provider,tone});
  if(seq!==planRequest)return;
  box.replaceChildren(make('h3',d.name+' · '+d.goal),make('p',(d.source==='task'?'已确认待办':'下次交流计划')+' #'+d.source_id+' · '+modelNote(d),'muted small'));
  box.append(make('p',d.draft,'task-hint'));
  const tools=make('div','','lib-tools'),to=make('input');
  to.placeholder='接收方 Agent 标识';to.setAttribute('aria-label',to.placeholder);to.value='workbuddy';tools.append(to);
  const request=crypto.randomUUID();
  buttonIn(tools,'发起协作',async()=>{
   const assignee=to.value.trim();
   const done=await mutate({action:'create',name,assignee,context_key:d.context_key,request_id:request},
      d.name+' → '+assignee+'\n接收方将看到联系人、依据编号和以下规则底稿：\n'+d.seed);
   if(done)box.replaceChildren();
  }).className='primary';
  buttonIn(tools,'查看记忆卡片',()=>openMemory(name));box.append(tools);
  box.append(make('p','分派只提供规则底稿。接收方可在本地改写再提交。','muted small'));
 }catch(err){if(seq===planRequest)box.replaceChildren(make('p',err.message,'task-error'));}
};
function jobCard(job,agent){
 const card=make('article','','task-card');
 const row=make('div','','task-line');
 row.append(make('span','#'+job.id,'muted'),make('strong',job.name),make('span',stages[job.state],'pill good'),
            make('span',job.requester+' → '+job.assignee,'muted small'));
 card.append(row,make('h2',job.goal));
 if(job.stale)card.append(make('p','证据或联系设置已变化，请发起人撤销并重新核对。','task-error'));
 if(job.draft||job.seed)card.append(make('p',job.draft||job.seed,'task-hint'));
 const controls=make('div','','lib-tools');
 function action(op,field){
  return buttonIn(controls,labels[op],()=>mutate({action:op,job_id:job.id,revision:job.revision,...(field?{draft:field.value.trim()}:{})},
   '#'+job.id+' · '+job.name+'\n'+(field?field.value:job.draft||job.goal)));
 }
 if(agent===job.assignee&&!job.stale){
  if(job.state==='assigned')action('claim');
  if(job.state==='claimed'){
   const draft=make('textarea');draft.rows=3;draft.maxLength=220;draft.value=job.seed;draft.setAttribute('aria-label','协作草稿');
   const note=make('p','','muted small');card.append(draft,note);
   buttonIn(controls,'使用所选模型改写',async()=>{
    const original=draft.value;
    const d=await rel('prepare_followup',{name:job.name,provider:$('relProvider').value,tone:$('relTone').value});
    if(d.source!==job.source||d.source_id!==job.source_id||draft.value!==original){note.textContent='内容已变化，请刷新后再核对。';return;}
    if(!d.fallback_reason)draft.value=d.draft;
    note.textContent=modelNote(d);
   });
   action('submit',draft).className='primary';
  }
 }
 if(agent===job.requester){
  if(job.state==='submitted'&&!job.stale){action('accept').className='primary';action('return');}
  if(!['accepted','cancelled'].includes(job.state))action('cancel');
 }
 if(job.outreach_id)card.append(make('p','人工草稿 #'+job.outreach_id+' · 请在关系面板核对。','muted'));
 const history=make('details');history.append(make('summary','处理记录 · '+job.events.length));
 for(const ev of job.events)history.append(make('p',fmtTime(ev.at)+' · '+ev.agent+' · '+labels[ev.action]));
 card.append(history,controls);return card;
}
async function loadQueue(message=''){
 const seq=++queueRequest;
 try{
  const d=await rel('list_handoffs');
  if(seq!==queueRequest)return;
  $('teamActor').textContent='本地协作 · '+d.agent;$('teamNote').textContent=message;
  $('teamList').replaceChildren(...d.items.map(j=>jobCard(j,d.agent)));
  if(!d.items.length)$('teamList').append(make('p','尚无分配给你或由你发起的任务。','muted'));
 }catch(e){$('teamNote').textContent=e.message;}
}
$('teamRefresh').onclick=()=>loadQueue();
$('teamTab').onclick=()=>mode('team');

function mode(name){
 for(const id of ['library','crm','tasks','today','team']){
  $(id).hidden=name!==id;$(id+'Tab').setAttribute('aria-pressed',String(name===id));
 }
 if(name==='team')loadQueue();else if(name==='today')loadDaily();else if(name==='crm')refresh();else if(name==='tasks')loadTasks();else load();
}
$('libraryTab').onclick=()=>mode('library');$('crmTab').onclick=()=>mode('crm');$('tasksTab').onclick=()=>mode('tasks');
if(location.hash==='#today')mode('today');else load();
})();
"""
