const $ = (s, root=document) => root.querySelector(s);
const icons={
  chat:'<path d="M20 11a8 8 0 0 1-8 8H5l-3 3V11a9 9 0 0 1 18 0Z"/><path d="M7 9h9m-9 4h6"/>',
  history:'<path d="M3 11a9 9 0 1 1 2 7M3 4v7h7M12 7v6l4 2"/>',
  upload:'<path d="M12 16V3m-4 4 4-4 4 4M4 15v5h16v-5"/>',
  library:'<path d="M3 4h5v16H3ZM11 4v16M15 5l4-1 4 15-4 1Z"/>',
  search:'<circle cx="10.5" cy="10.5" r="6.5"/><path d="m16 16 5 5"/>',
  book:'<path d="M12 5C9 3 6 3 3 4v15c3-1 6-1 9 1 3-2 6-2 9-1V4c-3-1-6-1-9 1Zm0 0v15"/>',
  layout:'<rect x="3" y="3" width="18" height="18" rx="2"/><path d="M3 9h18M9 9v12"/>',
  shield:'<path d="m12 2 9 4v6c0 5-9 10-9 10S3 17 3 12V6Zm-4 10 3 3 5-6"/>',
  chevron:'<path d="m8 10 4 4 4-4"/>',
  close:'<path d="m6 6 12 12M6 18 18 6"/>',
  menu:'<path d="M4 6h16M4 12h16M4 18h16"/>',
  file:'<path d="M14 2H5v20h14V7ZM14 2v6h5M8 12h8M8 16h6"/>',
  link:'<path d="m10 14 4-4M8 16l-2 2a4 4 0 0 1-6-6l4-4a4 4 0 0 1 6 0m4 0 2-2a4 4 0 0 0-6-6L6 4" transform="translate(3 2)"/>',
  info:'<circle cx="12" cy="12" r="9"/><path d="M12 11v6m0-10v1"/>',
  attach:'<path d="m8 12 7-7a4 4 0 0 1 6 6L10 22a6 6 0 0 1-8-8L13 3m-7 13 10-10"/>',
  send:'<path d="m5 12 7-7 7 7M12 5v15"/>',
  download:'<path d="M12 3v12m-4-4 4 4 4-4M4 17v4h16v-4"/>',
  settings:'<path d="M4 6h16M4 12h16M4 18h16"/><circle cx="9" cy="6" r="2"/><circle cx="16" cy="12" r="2"/><circle cx="8" cy="18" r="2"/>',
  reset:'<path d="M20 8a8 8 0 1 0 0 8M20 3v5h-5"/>',
  brain:'<path d="M12 4a4 4 0 0 0-7 2 4 4 0 0 0-2 7 4 4 0 0 0 3 6 3 3 0 0 0 6 1V4Zm0 0a4 4 0 0 1 7 2 4 4 0 0 1 2 7 4 4 0 0 1-3 6 3 3 0 0 1-6 1"/>',
};
const icon = name => `<svg viewBox="0 0 24 24" aria-hidden="true">${icons[name]||icons.file}</svg>`;
const esc = text => String(text??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const pages=[
  {id:'chat',title:'知识问答',icon:'chat',group:'常用'},
  {id:'history',title:'问答记录',icon:'history',group:'常用'},
  {id:'upload',title:'文档上传',icon:'upload',group:'资料'},
  {id:'libraries',title:'知识库管理',icon:'library',group:'资料'},
  {id:'retrieval',title:'检索工作区',icon:'search',group:'工具'},
  {id:'examples',title:'官方例题',icon:'book',group:'参考'},
  {id:'structure',title:'卷面结构',icon:'layout',group:'参考'},
  {id:'trust',title:'成绩单 / 信任页',icon:'shield',group:'参考'},
  {id:'trace',title:'问答轨迹',icon:'search',group:'参考'},
  {id:'legacy',title:'旧单库入口',icon:'chat',group:'参考'},
];
const state={page:pages.some(p=>p.id===location.hash.slice(1))?location.hash.slice(1):'chat',draft:'',uploadMode:'new',libraryName:'',file:null,filters:{feedback:'all',date:'all'},referencesOpen:false};
let toastTimer;
function toast(message){$('#toast').textContent=message;$('#toast').hidden=false;clearTimeout(toastTimer);toastTimer=setTimeout(()=>$('#toast').hidden=true,3200);}
function showModal(title,body){$('#modal-title').textContent=title;$('#modal-body').innerHTML=body;if(!$('#modal').open)$('#modal').showModal();}
function syncMenu(){const closed=innerWidth<768&&!document.body.classList.contains('menu-open');$('#sidebar').inert=closed;$('#sidebar').setAttribute('aria-hidden',String(closed));}
function closeMenu(){document.body.classList.remove('menu-open');$('#menu-backdrop').hidden=true;$('#menu-button').setAttribute('aria-expanded','false');syncMenu();}
function renderNavigation(){
  const item=p=>`<button class="nav-link ${state.page===p.id?'active':''}" data-action="navigate" data-page="${p.id}" ${state.page===p.id?'aria-current="page"':''}>${icon(p.icon)}<span>${p.title}</span></button>`;
  $('#navigation').innerHTML=['常用','资料','工具'].map(group=>`<div class="nav-group"><span class="nav-group-label">${group}</span>${pages.filter(p=>p.group===group).map(item).join('')}</div>`).join('')+`<details id="reference-navigation" class="nav-group" ${state.referencesOpen||pages.find(p=>p.id===state.page).group==='参考'?'open':''}><summary class="reference-toggle">参考${icon('chevron')}</summary>${pages.filter(p=>p.group==='参考').map(item).join('')}</details>`;
  $('#current-title').textContent=pages.find(p=>p.id===state.page).title;
}
function navigate(page){if(!pages.some(p=>p.id===page))return;state.page=page;history.replaceState(null,'',`#${page}`);closeMenu();renderNavigation();renderPage();window.scrollTo(0,0);}
function heading(eyebrow,title,description,extra=''){return `<div class="page-heading"><div><div class="eyebrow">${eyebrow}</div><h1>${title}</h1><p>${description}</p></div>${extra}</div>`;}
function notice(text){return `<div class="notice">${icon('info')}<span>${text}</span></div>`;}
function empty(symbol,title,text,button=''){return `<div class="empty-state"><span class="empty-art">${icon(symbol)}</span><h2>${title}</h2><p>${text}</p>${button}</div>`;}
function picker(label='选择知识库'){return `<label class="library-picker">${icon('library')}<select disabled aria-label="${label}"><option>知识库待连接</option></select></label>`;}
function drawHero(){return `<section class="hero" aria-labelledby="hero-title"><div class="hero-copy"><div class="eyebrow">KNOWLEDGE IN MOTION</div><h1 id="hero-title">让每个答案，<br>都有<span>来处</span>。</h1><p class="hero-description">带着问题出发，沿着证据找到答案。<br>让散落的知识，汇成清晰的方向。</p></div><div class="hero-art" aria-hidden="true"><svg class="route-map" viewBox="0 0 540 340"><circle cx="282" cy="169" r="127"/><circle cx="282" cy="169" r="114" stroke-dasharray="1 8" opacity=".45"/><path d="M12 305 504 22M282 24v36M282 283v36M134 169h36m224 0h42M44 303h30m-15-15v30M467 270h25m-12-12v25"/><path d="M104 258c87-105 180-164 342-146" stroke-dasharray="3 6" opacity=".55"/><circle class="accent-node" cx="388" cy="98" r="3.5"/><circle class="blue-node" cx="197" cy="264" r="2.5"/></svg><img src="assets/crane-hero.webp" data-fallback="assets/crane-fallback.svg" alt=""><span class="art-caption">FOLLOW THE SOURCE</span></div></section>`;}
function renderChat(){
  $('#main').innerHTML=`<div class="chat-page">${drawHero()}<section aria-label="提问工作区"><form id="question-form" class="ask-panel"><div class="ask-panel-head">${picker()}<span class="context-empty">当前上下文：暂无</span></div><textarea id="question" aria-label="输入你想了解的问题" placeholder="输入你想了解的问题…" maxlength="2000">${esc(state.draft)}</textarea><div class="ask-panel-bottom"><div class="input-tools"><button class="icon-button" type="button" data-action="navigate" data-page="upload" aria-label="上传材料">${icon('attach')}</button><span class="tool-rule"></span><span class="input-tool-label">仅在所选知识库中查找</span><button class="icon-button" type="button" data-action="clear-draft" aria-label="清空输入草稿">${icon('reset')}</button><span id="draft-counter" class="draft-counter" hidden></span></div><button class="ask-button" disabled aria-describedby="ask-disabled-reason" type="submit">开始提问${icon('send')}</button></div></form><div class="input-caption"><span id="ask-disabled-reason">${icon('info')}知识库尚未连接，提问功能暂不可用；可先体验输入与页面布局。</span><span>输入内容仅保留在当前页面</span></div></section><section class="workflow" aria-label="知识探索流程"><div class="workflow-item"><span class="workflow-icon">${icon('chat')}</span><div><h2>带着问题出发</h2><p>选定知识范围，提出具体问题。<br>让探索有一个清楚的起点。</p></div></div><button class="workflow-item" data-action="citation-layout"><span class="workflow-icon">${icon('link')}</span><span><h2>沿着引用溯源</h2><p>从回答回到出处，核对原文依据。<br>查看引用详情布局。</p></span></button><button class="workflow-item" data-action="navigate" data-page="history"><span class="workflow-icon">${icon('history')}</span><span><h2>让所知有所留存</h2><p>回看每次提问，整理探索记录。<br>为下一次追问积累线索。</p></span></button></section><section aria-labelledby="my-libraries"><div class="section-heading"><h2 id="my-libraries">我的知识库 <span class="section-subtitle">YOUR KNOWLEDGE COLLECTION</span></h2><button class="text-button" data-action="navigate" data-page="libraries">管理知识库${icon('settings')}</button></div><div class="collection-empty"><span class="document-stack" aria-hidden="true">${icon('file')}</span><div><h3>给知识一个可以抵达的地方</h3><p>连接知识库后，你的资料与来源将在这里呈现。</p></div><button class="ghost-button" data-action="navigate" data-page="upload">${icon('upload')}上传材料</button></div></section></div>`;
}
function renderHistory(){
  $('#main').innerHTML=`<div class="page-content">${heading('CONVERSATION ARCHIVE','问答记录','回看回答、查看依据并整理反馈。',`<button class="ghost-button" disabled aria-describedby="history-export-note">${icon('download')}导出记录</button>`)}<div class="filters"><label>知识库<select class="field" disabled><option>知识库待连接</option></select></label><label>反馈<select class="field" id="feedback-filter"><option value="all">全部反馈</option><option value="down">只看差评</option></select></label><label>日期<select class="field" id="date-filter"><option value="all">全部日期</option><option value="7">最近 7 天</option><option value="30">最近 30 天</option></select></label><span class="filter-actions"><button class="text-button" data-action="reset-filters">${icon('reset')}重置筛选</button></span></div><div class="list-meta"><span>记录列表</span><span>筛选将在连接记录服务后生效</span></div><div class="panel history-panel"><div class="table-wrap"><table><thead><tr><th>问题摘要</th><th>知识库</th><th>时间</th><th>反馈</th><th>操作</th></tr></thead><tbody><tr class="table-empty"><td colspan="5">${empty('history','记录，等待下一次探索','问答记录服务尚未连接。这里将显示真实的问题、回答与依据，不填充示例记录。')}</td></tr></tbody></table></div><p class="history-footnote" id="history-export-note">导出功能暂不可用。接入后将说明后端导出条件与列表加载范围。</p></div></div>`;
  $('#feedback-filter').value=state.filters.feedback;$('#date-filter').value=state.filters.date;
}
function renderUpload(){
  $('#main').innerHTML=`<div class="page-content">${heading('GATHER YOUR SOURCES','文档上传','把分散的材料，整理成下一次提问的依据。')}<div class="stepper" aria-label="上传流程"><div class="step active" aria-current="step"><b>1</b>选择目标</div><span class="step-line"></span><div class="step"><b>2</b>选择文件</div><span class="step-line"></span><div class="step"><b>3</b>预览切片</div><span class="step-line"></span><div class="step"><b>4</b>确认处理</div></div><div class="upload-grid"><section class="panel"><div class="panel-heading"><h2>材料存放在哪里？</h2></div><div class="target-options"><label class="target-option"><input type="radio" name="upload-mode" value="new" ${state.uploadMode==='new'?'checked':''}><span><strong>新建知识库</strong><small>为一组资料建立独立空间</small></span></label><label class="target-option"><input type="radio" name="upload-mode" value="append" ${state.uploadMode==='append'?'checked':''}><span><strong>追加到已有库</strong><small>为现有知识补充新的材料</small></span></label></div>${state.uploadMode==='new'?`<label class="form-label" for="library-name">知识库名称</label><input class="field full-width" id="library-name" maxlength="60" placeholder="例如：研究资料、项目文档" value="${esc(state.libraryName)}">`:`<label class="form-label" for="upload-library">目标知识库</label><select class="field full-width" id="upload-library" disabled><option>尚未连接知识库列表</option></select>`}<label class="form-label" for="file-input">选择材料</label><input type="file" id="file-input" hidden><button class="dropzone full-width" id="dropzone" data-action="choose-file">${icon('upload')}<strong>将文件拖到这里</strong><span>或 <span class="inline-link">选择本地文件</span></span><span>当前仅预览文件名称，不读取或上传内容</span></button><div id="selected-file">${fileMarkup()}</div><div class="disabled-actions"><small id="upload-disabled-reason">解析与入库服务尚未连接</small><button class="primary-button" disabled aria-describedby="upload-disabled-reason">预览切片</button></div></section><section class="panel upload-preview"><div class="panel-heading"><h2>文档预览</h2><small>等待解析</small></div>${empty('file','让内容清晰，再开始整理','连接解析服务后，这里将呈现真实的文档切片与预览内容。')}<div class="preview-lines" aria-hidden="true"><span></span><span></span><span></span><span></span></div><p class="form-note">不生成演示切片，也不模拟构建进度。文件类型与大小限制待接入时核对。</p></section></div></div>`;
}
function fileMarkup(){return state.file?`<div class="file-selection">${icon('file')}<div><strong>${esc(state.file.name)}</strong><small>已在本地选择 · 未读取内容 · 未上传</small></div><button class="icon-button" data-action="remove-file" aria-label="移除已选文件">${icon('close')}</button></div>`:'';}
function renderLibraries(){
  $('#main').innerHTML=`<div class="page-content">${heading('KNOWLEDGE COLLECTION','知识库管理','整理资料与来源，让知识可以被找到。',`<button class="primary-button" data-action="navigate" data-page="upload" data-mode="new">＋ 新建知识库</button>`)}<div class="library-toolbar"><label><span class="form-label" style="margin-top:0">当前知识库</span><select disabled class="field full-width"><option>知识库待连接</option></select></label><button class="ghost-button" data-action="navigate" data-page="upload" data-mode="append">${icon('upload')}追加材料</button></div><div class="compact-library-summary"><div class="summary-item"><span>知识库信息</span><strong>待连接</strong><small>名称与描述由真实资料提供</small></div><div class="summary-item"><span>来源文件</span><strong>—</strong><small>尚未获取来源信息</small></div><div class="summary-item"><span>文本块</span><strong>—</strong><small>尚未获取切片数据</small></div></div><div class="section-heading"><h2>来源文件</h2><span class="status-label">数据待接入</span></div><div class="panel history-panel"><div class="table-wrap"><table><thead><tr><th>来源文件</th><th>文本块</th><th>加入时间</th><th>操作</th></tr></thead><tbody><tr class="table-empty"><td colspan="4">${empty('library','等待连接你的知识库','来源服务尚未连接，暂无可展示的来源信息。连接后可在这里管理真实文件。',`<button class="ghost-button" data-action="navigate" data-page="upload">${icon('upload')}前往上传材料</button>`)}</td></tr></tbody></table></div></div></div>`;
}
function renderRetrieval(){
  $('#main').innerHTML=`<div class="page-content">${heading('FOLLOW THE EVIDENCE','检索工作区','从问题到片段，查看检索依据与处理过程。')}${notice('检索服务尚未连接。查询、召回、重排与命中结果均保留空态。')}<div class="split-pane"><section class="panel"><div class="panel-heading"><h2>查找资料</h2></div><label class="form-label" for="retrieval-library">知识库</label><select class="field full-width" id="retrieval-library" disabled><option>知识库待连接</option></select><label class="form-label" for="retrieval-query">检索内容</label><textarea id="retrieval-query" class="field tool-area" placeholder="输入你想查找的内容…" maxlength="2000"></textarea><div class="disabled-actions"><small>结果与分数待检索服务提供</small><button class="primary-button" disabled>开始检索</button></div></section><section class="panel"><div class="panel-heading"><h2>检索结果</h2><small>等待查询</small></div>${empty('search','线索，从这里展开','接入后将展示真实命中片段与来源，不模拟检索分数或重排结果。')}</section></div></div>`;
}
function renderReference(page){
  const config={examples:['OFFICIAL EXAMPLES','官方例题','按实际资料查看官方例题与原始出处。','book','等待连接官方例题','尚未接入例题资料，题目、答案与来源均暂留空。'],structure:['EXAM STRUCTURE','卷面结构','查看真实考试科目、题型与分值信息。','layout','卷面资料待接入','尚未获取卷面结构资料，不预设考试类型、题量或分值。'],trust:['EVIDENCE & TRUST','成绩单 / 信任页','以可核对的记录，呈现系统的表现与边界。','shield','让验证，走在结论之前','评测数据与快照尚未接入。不展示虚构准确率、延迟或趋势。'],trace:['TRACE VIEWER','问答轨迹','按 turn_id 回看一条问答的步骤、证据与判词。','search','还没有可查看的问答轨迹','输入 turn_id 后显示时间轴、契约对象与判词。'],legacy:['SINGLE COLLECTION','旧单库入口','保留单库问答入口，后续沿用现有产品能力。','chat','单库问答暂未连接','当前为主题视觉预览，不连接既有问答流程。']};
  const c=config[page];$('#main').innerHTML=`<div class="page-content">${heading(c[0],c[1],c[2],'<span class="status-label">功能待接入</span>')}<section class="panel">${empty(c[3],c[4],c[5])}</section>${page==='trust'?`<details class="details-placeholder"><summary>评测口径说明<span>＋</span></summary><p>正式接入时将核对快照日期、题集、版本与统计范围；所有业务数字以实际后端和验收口径为准。</p></details>`:''}${page==='legacy'?`<button class="ghost-button" data-action="navigate" data-page="chat">返回知识问答</button>`:''}</div>`;
}
function renderPage(){
  $('#main').dataset.page=state.page;
  if(state.page==='chat')renderChat();
  else if(state.page==='history')renderHistory();
  else if(state.page==='upload')renderUpload();
  else if(state.page==='libraries')renderLibraries();
  else if(state.page==='retrieval')renderRetrieval();
  else if(state.page==='trace'&&window.RagbotTrace)window.RagbotTrace.render();
  else renderReference(state.page);
  decoratePage();
  document.querySelectorAll('img[data-fallback]').forEach(img=>img.addEventListener('error',()=>{img.src=img.dataset.fallback;delete img.dataset.fallback;},{once:true}));
}
function themeArt(kind){
  const paths={
    route:'<path d="M20 150C85 142 58 28 142 45S200 174 274 124 295 30 347 25"/><path d="M5 169C78 157 72 52 147 65S211 192 292 144" stroke-dasharray="3 6" opacity=".45"/><circle cx="98" cy="63" r="4"/><circle cx="265" cy="131" r="4"/>',
    feather:'<path d="M82 178C105 124 169 41 270 17 267 99 199 167 82 178Zm0 0L260 28M119 140l-6-35m24 17-3-43m26 19 2-42m23 19 7-35m-65 97 42 6m-20-26 45 2m-23-26 43-4m-19-22 37-9"/>',
    terrain:'<path d="M-20 155C56 51 76 174 163 104S288 1 380 65M-20 137C56 33 76 156 163 86S288-17 380 47M-20 119C56 15 76 138 163 68S288-35 380 29M-20 173C56 69 76 192 163 122S288 19 380 83M-20 191C56 87 76 210 163 140S288 37 380 101"/>',
    paper:'<path d="m90 42 116-17 19 125-116 17ZM112 19l118 6-6 124M131 57l61-9m-58 27 62-9m-58 27 43-6"/>',
  };
  return `<svg class="theme-art theme-art-${kind}" viewBox="0 0 360 200" aria-hidden="true">${paths[kind]||paths.terrain}</svg>`;
}
function decoratePage(){
  const main=$('#main');
  const header=$('.page-heading',main);
  const kind={history:'route',upload:'feather',libraries:'terrain',retrieval:'route',trust:'paper'}[state.page];
  if(header&&kind&&!$('.theme-heading-art',header))header.insertAdjacentHTML('beforeend',`<div class="theme-heading-art" aria-hidden="true">${themeArt(kind)}</div>`);
  if(state.page==='chat'){
    const formSection=$('section[aria-label="提问工作区"]',main);
    if(formSection&&!$('.chat-layout',main)){
      const layout=document.createElement('div');layout.className='chat-layout';formSection.before(layout);layout.append(formSection);
      layout.insertAdjacentHTML('beforeend',`<aside class="evidence-guide"><span class="guide-label">FOLLOW THE EVIDENCE</span>${icon('link')}<h2>好答案，<br>经得起溯源。</h2><p>从回答回到出处，让每一条依据都清晰可循。</p><button class="guide-button" data-action="citation-layout">查看引用布局 ${icon('file')}</button><small>引用服务待接入</small></aside>`);
    }
    const flow=$('.workflow',main);
    if(flow)flow.innerHTML=`<button class="workflow-item" data-action="navigate" data-page="upload"><span class="workflow-icon">${icon('upload')}</span><span><h2>收集你的资料</h2><p>从一份文档开始，<br>为新的问题准备依据。</p></span>${themeArt('feather')}</button><button class="workflow-item" data-action="navigate" data-page="history"><span class="workflow-icon">${icon('history')}</span><span><h2>重访探索航迹</h2><p>回看问题与回答，<br>让下一次追问有所承接。</p></span>${themeArt('route')}</button><button class="workflow-item" data-action="navigate" data-page="libraries"><span class="workflow-icon">${icon('library')}</span><span><h2>整理知识版图</h2><p>梳理文档和来源，<br>给知识一个清晰的归处。</p></span>${themeArt('terrain')}</button>`;
  }
  if(state.page==='history'&&!$('.history-layout',main)){
    const content=$('.page-content',main),filters=$('.filters',main),layout=document.createElement('div');layout.className='history-layout';
    filters.before(layout);layout.innerHTML=`<aside class="history-route"><span class="guide-label">REVISIT YOUR PATH</span><h2>每一次追问，<br>都留下线索。</h2><p>问题、回答与出处，<br>串联下一次探索的起点。</p>${themeArt('route')}<small>记录服务尚未连接</small></aside><div class="history-content"></div>`;
    const target=$('.history-content',layout);[...content.children].filter(n=>n!==header&&n!==layout).forEach(n=>target.append(n));
  }
  if(state.page==='upload'){
    const preview=$('.upload-preview',main);
    if(preview&&!$('.paper-composition',preview)){
      $('.empty-art',preview)?.remove();
      $('.empty-state',preview).insertAdjacentHTML('afterbegin','<div class="paper-composition" aria-hidden="true"><i></i><i></i><i><b></b><b></b><b></b><b></b></i></div>');
    }
  }
  if(state.page==='libraries'){
    document.querySelectorAll('.summary-item').forEach(n=>{if(!$('.theme-art',n))n.insertAdjacentHTML('beforeend',themeArt('terrain'));});
    const emptyArt=$('.empty-art',main);if(emptyArt)emptyArt.outerHTML=`<div class="terrain-empty" aria-hidden="true">${themeArt('terrain')}</div>`;
  }
}
function selectFile(file){if(!file)return;state.file={name:file.name};const target=$('#selected-file');if(target)target.innerHTML=fileMarkup();toast('已选择本地文件，仅展示名称；没有读取或上传。');}
function citationLayout(){showModal('引用详情',`<p class="modal-note">这里预留回答依据的阅读布局，尚无真实答案或证据。</p><dl class="placeholder-dl"><dt>来源文件</dt><dd>未提供</dd><dt>章节</dt><dd>未提供</dd></dl><div class="empty-evidence">命中片段将在连接引用定位服务后显示。</div><dl class="placeholder-dl"><dt>定位信息</dt><dd>未提供</dd><dt>在线原文</dt><dd>未提供在线原文</dd></dl><div class="modal-actions"><button class="ghost-button" data-action="close-modal">关闭</button></div>`);}
function action(button){
  const a=button.dataset.action;
  if(a==='navigate'){if(button.dataset.mode)state.uploadMode=button.dataset.mode;navigate(button.dataset.page);}
  if(a==='toggle-menu'){const open=document.body.classList.toggle('menu-open');$('#menu-backdrop').hidden=!open;$('#menu-button').setAttribute('aria-expanded',String(open));syncMenu();}
  if(a==='about')showModal('关于这份预览',`<div class="eyebrow">RAGBOT / KNOWLEDGE IN MOTION</div><p class="modal-note">依照「沙丘鹤 · 知识迁徙」设计规范制作。暖米白作为底色，灰蓝组织信息，赭橙标记关键动作。</p><p class="modal-note">当前仅用于查看前端效果。页面切换、输入草稿、筛选选择和文件名称预览可以体验；问答、引用查询、历史读取与导出、文件解析和入库等后端功能均未连接。</p><p class="modal-note">不填充示例回答、政策、记录、分数或进度。页面刷新后恢复初始状态，不写入本地业务数据。</p><div class="modal-actions"><button class="primary-button" data-action="close-modal">知道了</button></div>`);
  if(a==='close-modal')$('#modal').close();
  if(a==='citation-layout')citationLayout();
  if(a==='clear-draft'){state.draft='';$('#question').value='';$('#draft-counter').hidden=true;$('#question').focus();}
  if(a==='new-chat'){state.draft='';navigate('chat');$('#question').focus();}
  if(a==='choose-file')$('#file-input').click();
  if(a==='remove-file'){state.file=null;$('#selected-file').innerHTML='';$('#file-input').value='';}
  if(a==='reset-filters'){state.filters={feedback:'all',date:'all'};$('#feedback-filter').value='all';$('#date-filter').value='all';}
}
document.addEventListener('click',e=>{const button=e.target.closest('[data-action]');if(button){e.preventDefault();action(button);}if(e.target.id==='menu-backdrop')closeMenu();});
document.addEventListener('input',e=>{if(e.target.id==='question'){state.draft=e.target.value;$('#draft-counter').textContent=`${state.draft.length} / 2000`;$('#draft-counter').hidden=!state.draft.length;}if(e.target.id==='library-name')state.libraryName=e.target.value;});
document.addEventListener('change',e=>{const t=e.target;if(t.name==='upload-mode'){state.uploadMode=t.value;renderUpload();decoratePage();}if(t.id==='file-input')selectFile(t.files[0]);if(t.id==='feedback-filter')state.filters.feedback=t.value;if(t.id==='date-filter')state.filters.date=t.value;});
document.addEventListener('toggle',e=>{if(e.target.id==='reference-navigation')state.referencesOpen=e.target.open;},true);
document.addEventListener('submit',e=>{if(e.target.id==='question-form'){e.preventDefault();toast('知识库尚未连接，提问功能暂不可用。');}});
document.addEventListener('keydown',e=>{if((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==='k'&&!$('#modal').open){e.preventDefault();state.draft='';navigate('chat');$('#question').focus();}if(e.key==='Escape')closeMenu();});
document.addEventListener('dragover',e=>{const zone=e.target.closest('#dropzone');if(zone){e.preventDefault();zone.classList.add('dragover');}});
document.addEventListener('dragleave',e=>{const zone=e.target.closest('#dropzone');if(zone&&!zone.contains(e.relatedTarget))zone.classList.remove('dragover');});
document.addEventListener('drop',e=>{e.preventDefault();const zone=e.target.closest('#dropzone');if(zone){zone.classList.remove('dragover');selectFile(e.dataTransfer.files[0]);}});
window.addEventListener('resize',()=>{if(innerWidth>=768)closeMenu();else syncMenu();});
window.addEventListener('hashchange',()=>{const page=location.hash.slice(1);if(pages.some(p=>p.id===page))navigate(page);});
$('#menu-button').innerHTML=icon('menu');$('#about-button').innerHTML=icon('settings');$('#close-modal-button').innerHTML=icon('close');
renderNavigation();renderPage();syncMenu();
