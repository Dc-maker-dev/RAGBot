// Customer workspace. Network-backed collections/notes; local drafts survive errors.
const studio={
  owner:null,revision:0,data:{folders:[],notes:[]},ready:false,saving:false,dirty:false,conflict:false,
  folder:null,filter:'',panel:null,note:null,editing:false,overview:null,overviewKey:'',overviewRequest:0,
  reader:null,readerRequest:0,saveTimer:null,savePromise:null,followTail:true,overviewTimer:null,lab:false,hoverTimer:null,closeTimer:null,
  pending:new Set(),loadPromise:null,error:'',uploadFolder:null,loadEpoch:0
};
const studioBase={renderWorkspace,renderChat,renderSidebar,renderMaterials,renderParagraphs,answerActions,loadKbs,fillRealTurn,openInspector,closeInspector};
const studioBaseDialog={show:showDialog,close:closeDialog,settings:openSettings};
const studioBaseCover=renderCover;
renderCover=function(){closeStudioPanel(true);hideCitationPreview();studioBaseCover();};
let modalExit=null,modalEpoch=0;
showDialog=function(title,body){modalEpoch++;modalExit?.cancel();modalExit=null;$('#dialog')?.classList.remove('studio-closing');studioBaseDialog.show(title,body);};
closeDialog=function(){const dialog=$('#dialog');if(!dialog.open)return;if(matchMedia('(prefers-reduced-motion: reduce)').matches){studioBaseDialog.close();return;}if(modalExit)return;const epoch=++modalEpoch;dialog.classList.add('studio-closing');modalExit=dialog.animate([{opacity:1,transform:'translateY(0) scale(1)'},{opacity:0,transform:'translateY(4px) scale(.99)'}],{duration:130,easing:'cubic-bezier(.22,.68,.16,1)',fill:'forwards'});modalExit.finished.then(()=>{if(epoch!==modalEpoch)return;studioBaseDialog.close();modalExit.cancel();modalExit=null;dialog.classList.remove('studio-closing');}).catch(()=>{});};
$('#dialog').addEventListener('cancel',event=>{event.preventDefault();closeDialog();});
openSettings=function(section='home'){
  studioBaseDialog.settings(section);
  if(section==='language'){$('.settings-body').innerHTML=`<h3 class="settings-group-title">文字显示</h3><div class="settings-group"><label class="settings-info-row"><span>界面语言</span><select id="interface-language"><option value="zh" ${state.preferences.language!=='en'?'selected':''}>中文</option><option value="en" ${state.preferences.language==='en'?'selected':''}>English</option></select></label></div><p class="settings-section-note">此选项调整界面文字。文档原文、问题和回答保持原有语言。</p>`;$('#dialog-title').textContent='文字显示';}
  if(section==='home'){
    const subtitle=$('.settings-account small');if(subtitle)subtitle.textContent='资料与笔记工作空间';
    $('.settings-body [data-action="settings-tools"]')?.remove();
    const storage=$('.settings-body [data-action="settings-data"] small');if(storage)storage.textContent='账号保存与本地草稿';
    const preference=$('.settings-body [data-action="settings-answer"] small');if(preference)preference.textContent='回答风格';
    const apiRow=settingsRow('settings-api','API 接入','shield','自定义模型 Key');
    const answerRow=$('.settings-body [data-action="settings-answer"]');
    if(answerRow)answerRow.insertAdjacentHTML('afterend',settingsRow('settings-language','文字显示','book',state.preferences.language==='en'?'English':'中文')+apiRow);
    else $('.settings-body .settings-group')?.insertAdjacentHTML('beforeend',apiRow);
  }
  if(section==='answer'){
    const model=state.preferences?.model||'glm-4-flash',policy=state.preferences?.taskPolicy||'auto';
    const note={auto:'只有「列清单 / 汇总 / 跨库」这类多步需求才进任务循环，普通问答不额外等待。',always:'每条问题都走「提议 → 门禁 → 执行」多步循环，更慢、模型调用更多。',off:'只回答当前问题，不自动拆成任务。'}[policy];
    $('.settings-body').innerHTML=`<h3 class="settings-group-title">模型</h3><div class="settings-group"><label class="settings-info-row"><span>回答模型<small>${model==='glm-4-air'?'更快 · 按量计费':'免费额度'}</small></span><select id="settings-model" class="settings-select"><option value="glm-4-flash" ${model==='glm-4-flash'?'selected':''}>GLM-4-Flash</option><option value="glm-4-air" ${model==='glm-4-air'?'selected':''}>GLM-4-Air</option></select></label></div><p class="settings-section-note">GLM-4-Flash 走免费额度；GLM-4-Air 实测首字更快、整段约快 3–5 倍，按量计费。</p><h3 class="settings-group-title">回答风格</h3><div class="settings-group settings-answer-modes">${[['','默认'],['brief','简洁'],['detailed','详细分点'],['cited','逐条带出处']].map(([value,label])=>`<label><input type="radio" name="answer-style" value="${value}" ${(state.answerStyle||'')===value?'checked':''}><span>${label}</span></label>`).join('')}</div><h3 class="settings-group-title">阅读字号</h3><div class="settings-group settings-reading-size">${[['small','小'],['standard','标准'],['large','大']].map(([value,label])=>`<label><input type="radio" name="settings-reading-size" value="${value}" ${state.preferences.readingSize===value?'checked':''}><span class="reading-size-sample reading-size-${value}">Aa</span><span>${label}</span></label>`).join('')}</div><p class="settings-section-note">只调整回答正文和原文阅读的字号，不改变页面布局。</p><h3 class="settings-group-title">任务处理</h3><div class="settings-group"><label class="settings-info-row"><span>什么时候进任务循环</span><select id="settings-task-policy" class="settings-select"><option value="auto" ${policy==='auto'?'selected':''}>自动（推荐）</option><option value="always" ${policy==='always'?'selected':''}>总是</option><option value="off" ${policy==='off'?'selected':''}>关闭</option></select></label><label class="settings-info-row"><span>单次最多步数</span><select id="settings-task-steps" class="settings-select">${[4,6,8,10].map(value=>`<option value="${value}" ${state.taskSteps===value?'selected':''}>${value} 步</option>`).join('')}</select></label></div><p class="settings-section-note">${note}</p>`;
  }
  if(section==='api'){
    $('.settings-body').innerHTML=`<h3 class="settings-group-title">智谱 API</h3><form id="settings-api-form" class="dialog-form"><label class="form-label" for="settings-api-key">API Key</label><input class="field" id="settings-api-key" type="password" autocomplete="off" placeholder="粘贴你自己的智谱 API Key"><label class="form-label" for="settings-api-model">对话模型</label><select class="field" id="settings-api-model"><option value="glm-4-flash">GLM-4-Flash</option><option value="glm-4-air">GLM-4-Air</option></select><div class="dialog-actions"><button type="button" class="outline-button" data-action="settings-api-test">测试连接</button><button type="submit" class="primary">保存</button></div><p id="settings-api-status" class="dialog-note" role="status"></p></form><p class="settings-section-note">Key 只保存在本机账号数据库。普通账号必须填写自己的 Key；管理员留空时使用本机 .env 配置。填写后不会回显完整 Key。会产生调用的位置：问答与后续问题、一般解释、翻译、思维导图生成、向量化与重排；知识网络不调用模型。</p>`;
    const status=$('#settings-api-status');
    if(window.RagbotApi&&RagbotApi.llmSettings)RagbotApi.llmSettings().then(data=>{
      const input=$('#settings-api-key');if(input)input.placeholder=data.has_key?('已配置 '+data.api_key+'（留空不修改）'):'粘贴你自己的智谱 API Key';
      const model=$('#settings-api-model');if(model&&data.chat_model)model.value=data.chat_model;
      if(status)status.textContent=data.has_key?'当前使用你自己的 Key':(state.authUser?.is_admin?'当前使用本机 .env 配置':'当前还没有填写自己的 Key');
    }).catch(()=>{if(status)status.textContent='读取设置失败';});
  }
  if(section==='data')$('.settings-body').innerHTML='<div class="settings-group"><div class="settings-info-row"><span>笔记与资料夹</span><strong>按账号保存</strong></div><div class="settings-info-row"><span>聊天记录与外观</span><strong>当前浏览器</strong></div><div class="settings-info-row"><span>上传与文档维护</span><strong>由资料所有者操作</strong></div></div><p class="settings-section-note">聊天记录保存在当前浏览器。笔记与资料夹保存至服务端，网络异常时会保留本地草稿并提示同步状态。头像和昵称仍仅保存在当前浏览器。</p>';
};
const stageNames={prepare:'确认资料范围',retrieve:'检索相关资料',extract:'提取关键依据',generate:'组织回答',verify:'核对答案与出处',cache:'复用已有回答',clarify:'确认问题范围',table_query:'查询结构化资料',repair_decision:'检查回答质量',verbatim_repair:'对照原文修订',tool_request:'补充检索'};
const profileNames={policy_notice:'政策公告',literary:'文学作品',legal_contract:'法规合同',technical_doc:'技术文档',textbook:'教材资料',academic_paper:'学术论文',tabular:'结构化数据'};
const dateText=value=>value?new Date(value).toLocaleString('zh-CN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',timeZone:'Asia/Shanghai'}):'';
function studioDraftKey(){return 'ragbot-studio-v1-'+(studio.owner||'guest');}
function rememberStudio(){try{localStorage.setItem(studioDraftKey(),JSON.stringify({workspace:studio.data,baseRevision:studio.revision,dirty:studio.dirty||studio.saving,updatedAt:Date.now()}));}catch{studio.error='本地草稿空间不足，请导出笔记。';}}
async function loadStudio(){
  const owner=state.authUser?.id||'guest';
  if(studio.owner===owner&&studio.ready&&(!studio.error||studio.conflict))return;
  if(studio.owner===owner&&studio.loadPromise)return studio.loadPromise;
  studio.owner=owner;studio.ready=false;studio.revision=0;studio.dirty=false;studio.saving=false;studio.conflict=false;studio.error='';
  const epoch=++studio.loadEpoch;
  clearTimeout(studio.saveTimer);studio.data={folders:[],notes:[]};studio.note=null;studio.folder=null;
  let local=null;
  try{local=JSON.parse(localStorage.getItem(studioDraftKey())||'null');const draft=local?.workspace||local;if(draft?.folders&&draft?.notes)studio.data=draft;}catch{}
  studio.loadPromise=(async()=>{
    try{if(owner!=='guest'&&state.backendOnline){const response=await RagbotApi.request('/api/workspace');if(studio.owner!==owner||studio.loadEpoch!==epoch)return;if(local?.dirty&&local.workspace){studio.dirty=true;if(local.baseRevision!==response.revision){studio.conflict=true;studio.error='其他窗口更新了工作空间，当前草稿已保留，请导出后重载。';}}else studio.data=response.workspace;studio.revision=response.revision;rememberStudio();}}
    catch(error){studio.error='工作空间暂未同步：'+error.message;}
    finally{if(studio.owner===owner&&studio.loadEpoch===epoch){studio.ready=true;studio.loadPromise=null;if(state.page==='materials')renderMaterials();renderStudioDock();if(studio.panel==='notes')renderNotes();if(studio.dirty&&!studio.error)queueStudioSave();}}
  })();return studio.loadPromise;
}
function queueStudioSave(){studio.dirty=true;rememberStudio();clearTimeout(studio.saveTimer);studio.saveTimer=setTimeout(()=>saveStudio(),550);updateNoteStatus();}
async function saveStudio(){
  clearTimeout(studio.saveTimer);
  if(studio.saving||!studio.dirty||studio.conflict)return;
  if(studio.owner==='guest'||!state.backendOnline){studio.error='仅保存到本浏览器';updateNoteStatus();return;}
  const owner=studio.owner,epoch=studio.loadEpoch,workspace=JSON.parse(JSON.stringify(studio.data)),revision=studio.revision;
  studio.saving=true;studio.dirty=false;studio.error='';updateNoteStatus();
  try{const result=await RagbotApi.request('/api/workspace',{method:'POST',body:JSON.stringify({revision,workspace})});if(studio.owner===owner&&studio.loadEpoch===epoch)studio.revision=result.revision;}
  catch(error){if(studio.owner===owner&&studio.loadEpoch===epoch){studio.dirty=true;studio.conflict=error.status===409;studio.error=error.message;}}
  finally{if(studio.owner===owner&&studio.loadEpoch===epoch){studio.saving=false;rememberStudio();updateNoteStatus();if(studio.dirty&&!studio.error)queueStudioSave();}}
}
function updateNoteStatus(){const status=$('#note-save-status');if(status)status.textContent=studio.error||(studio.saving?'正在保存…':studio.dirty?'草稿已保留，等待同步':'已保存');const scroll=$('#studio-panel .studio-panel-scroll');if(scroll){scroll.querySelector('.studio-sync-notice')?.remove();if(studio.error)scroll.insertAdjacentHTML('afterbegin',studioSyncNotice());}}
function studioSyncNotice(){return studio.error?`<div class="studio-sync-notice" role="status"><p>${esc(studio.error)}</p>${studio.conflict?'<button data-action="export-workspace-draft">导出草稿</button><button data-action="reload-workspace">载入已保存版本</button>':''}</div>`:'';}
function ensureStudioSurfaces(){
  if(!$('#studio-dock')){const dock=document.createElement('aside');dock.id='studio-dock';dock.setAttribute('aria-label','资料概要与笔记');document.body.append(dock);}
  if(!$('#studio-panel')){const pane=document.createElement('aside');pane.id='studio-panel';pane.setAttribute('aria-label','阅读侧栏');pane.setAttribute('aria-hidden','true');pane.inert=true;document.body.append(pane);}
}
function showStudioPanel(type,markup){
  ensureStudioSurfaces();const pane=$('#studio-panel'),first=!studio.panel;
  state.kbOpen=false;const menu=$('#kb-menu');if(menu)menu.hidden=true;$('.plus-control')?.setAttribute('aria-expanded','false');$('#model-menu')?.setAttribute('hidden','');
  studio.panel=type;if(type!=='source')chatUi.drawer=null;pane.innerHTML=markup;pane.inert=false;pane.setAttribute('aria-hidden','false');pane.dataset.type=type;
  if(first){void pane.offsetWidth;}pane.classList.add('is-open');
  document.querySelectorAll('[data-action="open-notebook"]').forEach(button=>button.setAttribute('aria-pressed',String(type==='notes')));
  applyRightDock();
}
function closeStudioPanel(immediate=false){
  studio.panel=null;chatUi.drawer=null;hideCitationPreview();
  const pane=$('#studio-panel');if(!pane)return;pane.classList.remove('is-open');pane.inert=true;pane.setAttribute('aria-hidden','true');
  document.querySelectorAll('.citation-number.selected').forEach(node=>node.classList.remove('selected'));
  if(immediate)pane.classList.add('no-motion');
  if(immediate)requestAnimationFrame(()=>pane.classList.remove('no-motion'));
  document.querySelectorAll('[data-action="open-notebook"]').forEach(button=>button.setAttribute('aria-pressed','false'));
  applyRightDock();
}
function panelHeader(title,extra=''){return `<header class="studio-panel-header"><div><small>${studio.panel==='reader'?'资料 / 原文':'工作空间'}</small><h2>${esc(title)}</h2></div><div class="panel-tools">${extra}<button class="icon-button" data-action="close-studio-panel" aria-label="收起阅读侧栏">${icon('close')}</button></div></header>`;}
function decorateProductNav(){
  const nav=$('.workspace-nav');if(!nav)return;
  nav.innerHTML=`<button class="answer-search-trigger" data-action="open-answer-search" aria-label="搜索聊天回答" aria-haspopup="dialog">${icon('search')}<span>搜索</span></button><button data-action="navigate" data-page="chat" class="${state.page==='chat'?'active':''}">对话</button><button data-action="navigate" data-page="materials" class="${state.page==='materials'?'active':''}">资料</button><button data-action="navigate" data-page="mindmap" class="${(state.page==='mindmap'||state.page==='graph')?'active':''}">知识地图</button><button data-action="open-notebook" aria-pressed="${studio.panel==='notes'}">${icon('book')}<span>笔记</span></button><button class="icon-button dock-toggle" data-action="toggle-right-dock" aria-label="收起资料侧栏" aria-expanded="${!state.preferences.rightClosed}">${icon('panel')}</button><button class="icon-button lab-trigger" data-action="open-workbench-tools" aria-label="更多工作台工具" title="更多工具">${icon('more')}</button>`;
  const base=$('.materials-entry span');if(base)base.textContent=state.kbList?.length?'资料与知识库':'添加你的第一份资料';
  const form=$('.composer');if(form){$('.task-toggle')?.classList.add('advanced-control');$('.model-trigger')?.classList.add('advanced-control');}
  const footnote=$('.chat-footnote');if(footnote&&!currentSession()?.locked&&!currentSession()?.archived)footnote.textContent='回答基于所选资料，可从引用核对原文。';
  $('#studio-dock')?.classList.toggle('is-visible',state.page==='chat');
  document.body.classList.toggle('studio-chat-page',state.page==='chat');selectedLibraryLabels();applyRightDock();
}
renderWorkspace=function(){
  const prior=$('#conversation-scroll'),top=prior?.scrollTop||0,page=$('.workspace')?.dataset.page,session=$('.workspace')?.dataset.session;
  studioBase.renderWorkspace();ensureStudioSurfaces();decorateProductNav();renderStudioDock();
  if(state.page==='chat'&&$('#conversation-scroll')){const entered=!studio.initialChatRendered||page!=='chat'||session!==(state.activeId||'');studio.initialChatRendered=true;studio.followTail=entered||studio.followTail;$('#conversation-scroll').scrollTop=entered?$('#conversation-scroll').scrollHeight:top;}
  if(studio.owner!==(state.authUser?.id||'guest'))loadStudio();
};
renderSidebar=function(){studioBase.renderSidebar();for(const session of state.sessions.filter(row=>row.demo)){const button=[...document.querySelectorAll('[data-action="open-session"]')].find(node=>node.dataset.id===session.id);button?.closest('.session-row')?.remove();}};
loadKbs=async function(){await studioBase.loadKbs();await loadStudio();loadOverview();};
function overviewBody(){
  const items=studio.overview?.items||[],english=state.preferences.language==='en';
  if(!state.backendOnline)return '<p class="studio-muted">连接服务后，可在这里查看所选资料的概要。</p>';
  if(!state.authUser)return '<p class="studio-muted">登录后选择知识库，查看资料介绍并开始探索。</p>';
  if(!kbIds().length)return '<p class="studio-muted">从输入框的「＋」选择本次使用的资料。</p>';
  if(!studio.overview)return '<div class="overview-loading"><i></i><span>正在整理资料概要…</span></div>';
  return items.map(item=>`<article class="kb-summary"><div class="kb-summary-meta">${item.source_count} ${english?'sources':'份资料'}</div><h3 translate="no">${esc(item.name)}</h3><p translate="no">${esc(english?item.summary_en||item.summary:item.summary)}</p>${item.status==='processing'?'<small class="summary-status">正在结合原文整理概要…</small>':''}<button class="text-button" data-action="read-kb" data-kb="${esc(item.kb_id)}">阅读资料${icon('chevron')}</button></article>`).join('')+(studio.overview.connections||[]).map(link=>`<section class="overview-connection"><h3>${esc(link.label)}</h3><p translate="no">${esc(english?link.text_en||link.text:link.text)}</p></section>`).join('');
}

function renderStudioDock(){
  ensureStudioSurfaces();const dock=$('#studio-dock');dock.classList.toggle('is-visible',state.page==='chat');
  const scrollTop=dock.querySelector('.dock-scroll')?.scrollTop||0;dock.innerHTML=`<header class="dock-head"><span>${icon('library')}资料概要</span><div><small>${kbIds().length?kbIds().length+' 个知识库':''}</small><button class="icon-button" data-action="toggle-right-dock" aria-label="收起资料侧栏">${icon('panel')}</button></div></header><div class="dock-scroll">${overviewBody()}<section class="dock-notes"><div><h3>我的笔记</h3><button class="icon-button" data-action="new-note" aria-label="创建笔记">${icon('plus')}</button></div>${studio.data.notes.slice().sort((a,b)=>b.updatedAt-a.updatedAt).slice(0,3).map(note=>`<button data-action="open-note" data-id="${esc(note.id)}">${icon('file')}<span>${esc(note.title)}</span></button>`).join('')||'<p class="studio-muted">将回答保存为笔记，让有用的发现留下来。</p>'}<button class="text-button" data-action="open-notebook">打开笔记本${icon('chevron')}</button></section></div>`;
  if(dock.querySelector('.dock-scroll'))dock.querySelector('.dock-scroll').scrollTop=scrollTop;applyRightDock();
  const strip=$('#kb-overview-strip');if(strip)strip.innerHTML=`<summary>${icon('library')}<span>${esc((studio.overview?.items||[]).map(row=>row.name).join('、')||'本次资料概要')}</span>${icon('chevron')}</summary><div>${overviewBody()}</div>`;
}
async function loadOverview(force=false){
  const key=kbIds().join(',');if(!force&&studio.overviewKey===key&&studio.overview)return;
  if(studio.overviewKey!==key)studio.overview=null;studio.overviewKey=key;clearTimeout(studio.overviewTimer);renderStudioDock();
  if(!key||!state.authUser||!state.backendOnline)return;
  const request=++studio.overviewRequest;
  try{const result=await RagbotApi.request('/api/library/overview?ids='+encodeURIComponent(key));if(request!==studio.overviewRequest)return;studio.overview=result;renderStudioDock();if(state.page==='chat'&&!(currentSession()?.turns||[]).length){const row=document.querySelector('.example-row');if(row)row.outerHTML=examplesMarkup();}if(result.processing)studio.overviewTimer=setTimeout(()=>loadOverview(true),2500);}
  catch(error){if(request===studio.overviewRequest){studio.overview={items:[],connections:[]};const dock=$('#studio-dock .dock-scroll');if(dock)dock.innerHTML=`<p class="studio-muted">概要暂不可用：${esc(error.message)}</p>`;}}
}
renderChat=function(){studioBase.renderChat();selectedLibraryLabels();const scroll=$('#conversation-scroll');if(scroll){const strip=document.createElement('details');strip.id='kb-overview-strip';strip.className='kb-overview-strip';scroll.prepend(strip);}renderStudioDock();loadOverview();};
function safeInline(text){
  return esc(text).replace(/`([^`]+)`/g,'<code>$1</code>').replace(/\*\*([^*]+)\*\*/g,'<strong>$1</strong>').replace(/\*([^*]+)\*/g,'<em>$1</em>').replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g,'<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>').replace(/(?<!["'=])(https?:\/\/[^\s<"'）)，。；;]+)/g,'<a href="$1" target="_blank" rel="noopener noreferrer">$1</a>');
}
const MATH_TOKEN_RE=/m(\d+)/g;
function mathify(text){
  const store=[];
  const out=String(text||'').replace(/\$\$([\s\S]+?)\$\$|\\\[([\s\S]+?)\\\]|\$([^$\n]+?)\$|\\\((.+?)\\\)/g,(match,a,b,c,d)=>{
    const body=String(a!==undefined?a:b!==undefined?b:c!==undefined?c:(d||'')).trim();
    const display=a!==undefined||b!==undefined;
    if(!body)return match;
    if(!display&&/^[\d.,\s\-]+$/.test(body))return match;   // 金额区间不是公式
    store.push({body,display});
    return 'm'+(store.length-1)+'';
  });
  return {text:out,store};
}
function renderMath(html,store){
  if(!store.length||!html)return html;
  return html.replace(MATH_TOKEN_RE,(match,index)=>{
    const item=store[Number(index)];
    if(!item)return '';
    if(typeof katex==='undefined')return esc(item.body);
    try{
      return katex.renderToString(item.body,{
        displayMode:item.display,throwOnError:false,strict:'ignore',
        trust:ctx=>(ctx.command==='\\href'||ctx.command==='\\url')&&(ctx.protocol==='http'||ctx.protocol==='https'),
        macros:{'\\R':'\\mathbb{R}','\\N':'\\mathbb{N}','\\Z':'\\mathbb{Z}','\\Q':'\\mathbb{Q}','\\C':'\\mathbb{C}'}
      });
    }catch(error){return esc(item.body);}
  });
}
function markdown(text){
  // 先把代码围栏和公式摘出来：围栏里不做公式替换，公式不参与 **加粗** 等 Markdown 解析。
  const fences=[];
  const masked=String(text||'').replace(/```[\s\S]*?```/g,block=>{fences.push(block);return 'f'+(fences.length-1)+'';});
  const math=mathify(masked);
  const restored=math.text.replace(/f(\d+)/g,(match,index)=>fences[Number(index)]||'');
  const lines=restored.replace(/\r\n/g,'\n').split('\n');let html='',list='',code=false,paragraph=[];
  const flush=()=>{if(paragraph.length){html+='<p>'+safeInline(paragraph.join('\n')).replace(/\n/g,'<br>')+'</p>';paragraph=[];}};
  const closeList=()=>{if(list){html+='</'+list+'>';list='';}};
  for(const line of lines){
    if(/^\s*```/.test(line)){flush();closeList();html+=code?'</code></pre>':'<pre><code>';code=!code;continue;}
    if(code){html+=esc(line)+'\n';continue;}
    const heading=line.match(/^\s*(#{1,4})\s+(.+)$/),bullet=line.match(/^\s*([-*•]|\d+[.)、])\s+(.+)$/);
    if(heading){flush();closeList();const level=Math.min(4,heading[1].length+1);html+=`<h${level}>${safeInline(heading[2])}</h${level}>`;}
    else if(/^\s*([-*_])\1{2,}\s*$/.test(line)){flush();closeList();html+='<hr>';}
    else if(bullet){flush();const type=/^\d/.test(bullet[1])?'ol':'ul';if(list!==type){closeList();html+='<'+type+'>';list=type;}html+='<li>'+safeInline(bullet[2])+'</li>';}
    else if(!line.trim()){flush();}
    else if(/^>\s?/.test(line)){flush();closeList();html+='<blockquote>'+safeInline(line.replace(/^>\s?/,''))+'</blockquote>';}
    else{closeList();paragraph.push(line);}
  }
  flush();closeList();if(code)html+='</code></pre>';
  return renderMath(html,math.store);
}
function streamMarkdown(text){
  let value=String(text||'');
  // 流式输出时代码围栏常常还没闭合；先临时闭合，避免后面整段被当成代码。
  const fences=(value.match(/```/g)||[]).length;
  if(fences%2)value+=String.fromCharCode(10)+'```';
  return markdown(value);
}
function updateLiveTurn(turn){
  const node=document.getElementById('turn-'+turn.id);if(!node)return;
  const body=node.querySelector('.assistant-body');if(!body)return;
  const stage=turn.stage;
  const label=turn.stageLabel||(stage?(stage.status==='running'?(stage.label||'处理中')+'…':(stage.label||'处理中')+(stage.detail?' · '+stage.detail:'')):(turn.taskMode?'任务执行中…':'正在思考…'));
  const pending=body.querySelector('.assistant-pending');
  if(pending){const el=pending.querySelector('.thinking-label');if(el&&el.textContent!==label)el.textContent=label;}
  let live=body.querySelector('.assistant-live');
  if(!turn.stream){if(live)live.remove();return;}
  if(!live){live=document.createElement('div');live.className='assistant-live markdown-live';live.innerHTML='<div class="answer-prose"></div>';if(pending)pending.after(live);else body.append(live);}
  const prose=live.querySelector('.answer-prose')||live;
  const html=streamMarkdown(turn.stream);
  if(prose.dataset.html!==html){prose.innerHTML=html;prose.dataset.html=html;}
  if(typeof studio!=='undefined'&&studio.followTail){const area=document.querySelector('#conversation-scroll');if(area)area.scrollTop=area.scrollHeight;}
}
function answerMarkdown(turn){return renderCitedAnswer(turn);}

function citationButton(turn,index){return `<button class="citation-number" data-action="open-evidence" data-turn="${esc(turn.id)}" data-ref="${index}" aria-label="查看引用 ${index+1}">${index+1}</button>`;}
function thoughtsMarkup(turn){
  const steps=turn.processing||[];if(!steps.length)return '';
  return `<details class="thoughts-fold"><summary><span class="thoughts-dot"></span>Thoughts <small>处理记录 · ${steps.length} 步</small>${icon('chevron')}</summary><ol>${steps.map(step=>`<li class="${step.status==='error'?'step-error':''}"><span class="thoughts-node">${icon(step.step==='retrieve'?'search':step.step==='verify'?'check':'file')}</span><div><strong>${esc(step.label||stageNames[step.step]||step.step)}</strong><p>${esc(step.detail||(step.status==='error'?'此阶段未完成':'已完成'))}</p></div>${step.ms!=null?`<small>${(step.ms/1000).toFixed(1)}s</small>`:''}</li>`).join('')}</ol></details>`;
}
function nextQuestions(turn){return adaptiveQuestions(turn).map(row=>row.text);}

function translationCard(turn){
  if(turn.translationPending)return '<section class="translation-card pending">正在翻译…</section>';
  if(!turn.translation)return '';
  return `<section class="translation-card"><header><span>中文译文</span><button data-action="close-translation" data-turn="${esc(turn.id)}">收起</button></header><div class="translation-body">${esc(turn.translation).split(String.fromCharCode(10)).join('<br>')}</div></section>`;
}
renderParagraphs=function(turn){
  if(turn.error)return `<div class="answer-error"><strong>这次回答未完成</strong><p>${esc(turn.error)}</p><button class="outline-button" data-action="retry-real-answer" data-turn="${esc(turn.id)}">${icon('reset')}重新尝试</button></div>`;
  const answer=answerMarkdown(turn);
  const sources='';
  const stopped = turn.stopped ? `<p class="answer-stopped">已停止生成</p>` : '';
  const notice = turn.notice ? `<p class="answer-disclaimer">${esc(turn.notice)}</p>` : '';
  const meta = turn.demo ? '示例回答' : (turn.grounded===false ? '' : new Set((turn.evidence||[]).map(source=>source.kbId+'|'+sourceName(source))).size+' 份来源');
  return thoughtsMarkup(turn)+`<div class="answer-prose">${answer}</div>`+notice+stopped+sources+(turn.table?tableMarkup(turn.table,turn.id):'')+(turn.tables||[]).map(table=>tableMarkup(table,turn.id)).join('')+`<div class="answer-public-meta">${[meta, turn.metrics?.totalMs?(turn.metrics.totalMs/1000).toFixed(1)+' 秒':'', turn.metrics?.cacheHit?'复用已有结果':''].filter(Boolean).join(' · ')}</div>`;
};
answerActions=function(turn){
  if(turn.pending||turn.error)return '';
  const follow=nextQuestions(turn);
  return `<div class="answer-actionbar"><button class="save-note-button" data-action="save-answer-note" data-turn="${esc(turn.id)}">${icon('pin')}保存到笔记</button><button class="icon-button" data-action="copy-answer" data-turn="${esc(turn.id)}" aria-label="复制回答">${icon('copy')}</button><button class="icon-button ${turn.feedback?.verdict==='up'?'selected':''}" data-action="helpful-answer" data-turn="${esc(turn.id)}" aria-label="有帮助" aria-pressed="${turn.feedback?.verdict==='up'}">${icon('thumbUp')}</button><button class="icon-button ${turn.feedback?.verdict==='down'?'negative':''}" data-action="negative-answer" data-turn="${esc(turn.id)}" aria-label="差评反馈" aria-pressed="${turn.feedback?.verdict==='down'}">${icon('thumbDown')}</button><button class="icon-button" data-action="answer-more" data-turn="${esc(turn.id)}" aria-label="更多回答操作">${icon('more')}</button></div><div class="followup-questions" aria-label="继续探索">${follow.map((q,i)=>`<button data-action="draft-followup" data-turn="${esc(turn.id)}" data-index="${i}" title="填入输入框">${esc(q)}<span>↗</span></button>`).join('')}</div>`;
};
thinkingMarkup=function(turn){const live=turn.stream?`<div class="assistant-live markdown-live"><div class="answer-prose">${streamMarkdown(turn.stream)}</div></div>`:'';return `<div class="thinking-stage assistant-pending" role="status" aria-live="polite"><span class="stage-orbit" aria-hidden="true"><i></i><i></i><i></i><i></i></span><span class="thinking-label">${esc(turn.stageLabel||'正在连接资料服务…')}</span><button type="button" class="stop-generation" data-action="stop-generation" data-turn="${esc(turn.id)}" aria-label="停止生成">停止</button></div>${live}`;};
async function executeStudioTurn(session,turn){
  if(studio.panel==='source'&&chatUi.drawer?.turnId===turn.id)closeStudioPanel();
  studio.pending.add(session.id);turn.pending=true;turn.error='';turn.processing=[];turn.stageLabel='正在连接资料服务…';
  const selection=(turn.kbIds||kbIds()).slice(),style=turn.style??state.answerStyle;
  const policy=state.preferences?.taskPolicy||'auto';
  turn.taskMode=policy==='always';
  session.kbIds=selection.slice();
  if(state.activeId===session.id&&document.getElementById('turn-'+turn.id))updateChatTurn(turn);persist();
  const controller=new AbortController();window.__ragbotLive=controller;
  let paintedAt=0;
  const onToken=text=>{
    if(!text)return;
    turn.stream=(turn.stream||'')+text;
    const now=Date.now();
    if(now-paintedAt<40)return;
    paintedAt=now;
    if(typeof updateLiveTurn==='function')updateLiveTurn(turn);
  };
  try{
    const result=await RagbotApi.askEvents({
      question:turn.question,kb_ids:selection,style,max_steps:state.taskSteps||8,
      model:state.preferences?.model||'glm-4-flash',
      auto_task:policy!=='off',
      suggestion_preferences:Object.entries(readingPreferences()).sort((a,b)=>b[1]-a[1]).slice(0,3).map(row=>row[0])
    },event=>{
      if(event.step==='suggestions')turn.modelSuggestions=event.items;
      if(event.status==='running')turn.stageLabel=event.label||stageNames[event.step]||'正在处理资料…';
      if(event.status==='done'||event.status==='error')turn.processing.push(event);
      const element=document.getElementById('turn-'+turn.id)?.querySelector('.thinking-label');if(element&&event.status==='running')element.textContent=turn.stageLabel;
    },policy==='always',onToken,controller.signal);
    fillRealTurn(turn,result);turn.modelSuggestions=result.suggestions||turn.modelSuggestions;turn.processing=result.processing||turn.processing;refreshMe();
  }catch(error){
    if(error&&error.name==='AbortError'){
      turn.stopped=true;turn.error='';turn.answer=turn.stream||'';turn.stream='';turn.demo=false;
    }else{
      turn.error=error.message||'连接中断，请确认服务状态后重试。';turn.answer='';turn.demo=false;if(error.status===401)auth('login');
    }
  }finally{
    window.__ragbotLive=null;
    turn.pending=false;studio.pending.delete(session.id);persist();
    if(state.page==='chat'&&state.activeId===session.id)updateChatTurn(turn);
  }
}
sendQuestion=async function(){
  const current=currentSession();if(current?.locked||current?.archived){toast('请先解锁或恢复会话。');return;}
  if(current&&studio.pending.has(current.id)){toast('这条会话正在处理上一条问题。');return;}
  const q=state.draft.trim();if(!q||!/[\p{L}\p{N}]/u.test(q)){toast('请输入包含文字的问题。');return;}if(q.length>2000){toast('问题请控制在 2000 字以内。');return;}
  if(!RagbotApi.isLoggedIn()){toast('登录后即可使用你的资料提问。');auth('login');return;}
  let session=current;if(!session){session={id:id(),title:q.slice(0,36),projectId:null,turns:[],kbIds:kbIds().slice()};state.sessions.unshift(session);state.activeId=session.id;} if(Array.isArray(session.kbIds)&&session.kbIds.length&&typeof setKbIds==='function')setKbIds(session.kbIds);
  if(!session.turns.length&&session.title==='新对话')session.title=q.slice(0,36);
  const turn={id:id(),question:q,answer:'',createdAt:Date.now(),pending:true,demo:false,kbIds:kbIds().slice(),style:state.answerStyle,taskMode:!!state.taskMode,evidence:[]};
  session.turns.push(turn);state.draft='';state.kbOpen=false;persist();appendChatTurn(turn);
  await executeStudioTurn(session,turn);
};
function openSourcePanel(turnId,ref=0){
  const turn=findTurn(turnId),source=turn?.evidence?.[ref];if(!source)return;
  hideCitationPreview();const citation={turnId,ref};chatUi.drawer=citation;
  document.querySelectorAll('.citation-number').forEach(button=>button.classList.toggle('selected',button.dataset.turn===turnId&&Number(button.dataset.ref)===ref));
  openReader(source.kbId||turn.kbIds?.[0]||turn.kbId,sourceName(source),'',0,{...citation,id:source.id,quote:source.text});
}

openInspector=openSourcePanel;
closeInspector=function(immediate=false){studioBase.closeInspector(true);if(studio.panel)closeStudioPanel(immediate);};
function hideCitationPreview(){clearTimeout(studio.hoverTimer);clearTimeout(studio.closeTimer);$('#citation-preview')?.remove();}
function showCitationPreview(button){
  const turn=findTurn(button.dataset.turn),source=turn?.evidence?.[Number(button.dataset.ref)];if(!source)return;
  hideCitationPreview();const card=document.createElement('section');card.id='citation-preview';card.setAttribute('role','tooltip');card.innerHTML=`<small>引用 ${Number(button.dataset.ref)+1} · ${esc(source.source||'资料来源')}</small><h3>${esc(source.file)}</h3><blockquote>${esc(source.text||'暂无原文片段')}</blockquote><button data-action="open-evidence" data-turn="${esc(turn.id)}" data-ref="${esc(button.dataset.ref)}">查看来源 ↗</button>`;
  document.body.append(card);const rect=button.getBoundingClientRect();card.style.left=Math.max(12,Math.min(innerWidth-card.offsetWidth-12,rect.left-32))+'px';card.style.top=Math.max(12,Math.min(innerHeight-card.offsetHeight-12,rect.bottom+10))+'px';
}
function noteById(key){return studio.data.notes.find(note=>note.id===key);}
function noteTOC(note){const headings=note.body.split('\n').filter(line=>/^#{1,4}\s+/.test(line)).map(line=>line.replace(/^#+\s+/,''));return headings.slice(0,16);}
function noteText(note){return note.body+'\n\n— 创建于 '+dateText(note.createdAt)+(note.origin?.evidence?.length?'\n\n## 引用来源\n\n'+note.origin.evidence.map((source,index)=>`${index+1}. ${source.file}\n\n${source.text||''}`).join('\n\n'):'');}
function renderNotes(){
  const note=noteById(studio.note);studio.panel='notes';
  const tools=`<button class="icon-button" data-action="new-note" aria-label="创建笔记">${icon('plus')}</button>`;
  if(!note){showStudioPanel('notes',panelHeader('笔记本',tools)+`<div class="studio-panel-scroll">${studioSyncNotice()}<div class="notes-list-meta"><span>${studio.data.notes.length} 篇笔记</span><small>按最近编辑排序</small></div>${studio.data.notes.slice().sort((a,b)=>b.updatedAt-a.updatedAt).map(row=>`<button class="note-list-row" data-action="open-note" data-id="${esc(row.id)}">${icon('file')}<span><strong>${esc(row.title)}</strong><small>${esc(row.body.replace(/[#*`]/g,'').slice(0,60))}</small><time>${dateText(row.updatedAt)}</time></span>${icon('chevron')}</button>`).join('')||`<div class="notes-empty">${icon('book')}<h3>让发现成为笔记</h3><p>可以创建空白笔记，或将一条回答保存到这里。</p><button class="outline-button" data-action="new-note">创建第一篇笔记</button></div>`}</div>`);return;}
  const toc=noteTOC(note);
  showStudioPanel('notes',panelHeader('笔记',`<button class="icon-button" data-action="notes-home" aria-label="笔记目录">${icon('layout')}</button>`)+`<div class="studio-panel-scroll note-detail">${studioSyncNotice()}<div class="note-detail-top"><time>创建于 ${dateText(note.createdAt)}</time><div><button class="icon-button" data-action="export-note" aria-label="导出笔记">${icon('share')}</button><button class="icon-button" data-action="delete-note" aria-label="删除笔记">${icon('trash')}</button></div></div><input class="note-title-input" id="note-title" aria-label="笔记标题" maxlength="160" value="${esc(note.title)}"><div class="note-edit-toolbar"><button class="${studio.editing?'active':''}" data-action="toggle-note-edit">${icon('edit')}${studio.editing?'阅读笔记':'编辑笔记'}</button><span id="note-save-status"></span></div>${toc.length&&!studio.editing?`<details class="note-toc"><summary>本篇目录 · ${toc.length} 节${icon('chevron')}</summary>${toc.map((title,i)=>`<button data-action="jump-note-heading" data-index="${i}">${esc(title)}</button>`).join('')}</details>`:''}${studio.editing?`<textarea id="note-body" aria-label="笔记正文" placeholder="记录你的发现，可使用 Markdown 标题和列表…">${esc(note.body)}</textarea>`:`<article class="note-prose answer-prose">${markdown(note.body)||'<p class="studio-muted">还没有内容，点击编辑笔记开始记录。</p>'}</article>`}${note.origin?.evidence?.length?`<details class="note-snapshot-sources"><summary>保存时的引用来源 · ${note.origin.evidence.length} 条</summary>${note.origin.evidence.map((source,i)=>`<article><strong>${i+1}. ${esc(displayFileName(source.file))}</strong><p>${esc(cleanDocumentText(source.text))}</p></article>`).join('')}</details>`:''}${note.origin?`<footer class="note-origin">${icon('chat')}<div><small>来自回答</small><button data-action="return-note-origin" data-session="${esc(note.origin.sessionId)}" data-turn="${esc(note.origin.turnId)}">${esc(note.origin.question||'返回原对话')}</button></div></footer>`:''}</div>`);updateNoteStatus();
}
function createNote(turn=null){
  if(!studio.ready){toast('正在载入笔记空间，请稍后再试。');return;}
  const now=Date.now();const note={id:id(),title:turn?turn.question.slice(0,80):'未命名笔记',body:turn?readableAnswer(turn):'',createdAt:now,updatedAt:now,origin:turn?{sessionId:currentSession()?.id,turnId:turn.id,question:turn.question,evidence:turn.evidence||[]}:null};
  studio.data.notes.unshift(note);studio.note=note.id;studio.editing=!turn;queueStudioSave();renderNotes();renderStudioDock();
  const pane=$('#studio-panel');pane.classList.add('note-just-created');pane.addEventListener('animationend',()=>pane.classList.remove('note-just-created'),{once:true});toast(turn?'回答已保存到笔记':'已创建笔记');
  if(!turn)$('#note-title')?.select();
}
function unfiledKbs(){const assigned=new Set(studio.data.folders.flatMap(folder=>folder.kbIds));return state.kbList.filter(kb=>!assigned.has(kb.kb_id));}
function folderKbs(){const folder=studio.data.folders.find(row=>row.id===studio.folder);return studio.folder==='unfiled'?unfiledKbs():folder?state.kbList.filter(kb=>folder.kbIds.includes(kb.kb_id)):state.kbList;}
renderMaterials=function(){
  const root=$('#main');if(!root||state.page!=='materials')return;
  const folder=studio.data.folders.find(row=>row.id===studio.folder),inside=!!studio.folder||!studio.data.folders.length;
  const query=studio.filter.trim().toLocaleLowerCase();
  const folders=studio.data.folders.filter(row=>!query||row.name.toLocaleLowerCase().includes(query));
  const kbs=folderKbs().filter(kb=>!query||(kb.name+' '+kb.description+' '+kb.profile).toLocaleLowerCase().includes(query));
  root.innerHTML=`<div class="library-page" data-view="${inside||query?'items':'folders'}"><div class="library-page-top"><div><p class="page-eyebrow">YOUR KNOWLEDGE, CONNECTED</p><h1>${studio.folder?esc(folder?.name||'未归类资料'):'我的资料'}</h1><p class="library-subtitle">${inside?'选择资料阅读、提问，或整理它所在的位置。':'用资料夹整理知识，让每一次探索都有来处。'}</p></div><div class="library-page-actions">${studio.folder?'<button class="outline-button" data-action="library-home">返回资料夹</button>':'<button class="outline-button" data-action="create-library-folder">'+icon('folder')+'新建资料夹</button>'}<button class="primary" data-action="studio-upload">${icon('plus')}添加资料</button></div></div>${studioSyncNotice()}<div class="library-search">${icon('search')}<input id="library-filter" aria-label="搜索资料" placeholder="${inside?'搜索知识库名称与介绍…':'搜索资料夹或资料名称…'}" value="${esc(studio.filter)}"><span>${inside?kbs.length+' 个知识库':studio.data.folders.length+' 个资料夹'}</span></div>${!inside?`<div class="folder-grid"><button class="folder-card unfiled" data-action="open-library-folder" data-id="unfiled"><span>${icon('folderOpen')}</span><h2>未归类资料</h2><p>${unfiledKbs().length} 个知识库</p></button>${folders.map(row=>`<article class="folder-card"><button class="folder-card-main" data-action="open-library-folder" data-id="${esc(row.id)}"><span>${icon('folder')}</span><h2>${esc(row.name)}</h2><p>${state.kbList.filter(kb=>row.kbIds.includes(kb.kb_id)).length} 个知识库 · ${dateText(row.createdAt)}</p></button><button class="icon-button card-options" data-action="folder-options" data-id="${esc(row.id)}" aria-label="管理资料夹 ${esc(row.name)}">${icon('more')}</button></article>`).join('')}</div>${query?'<h2 class="library-section-title">相关知识库</h2>':'<div class="library-section-heading"><h2>最近可用的知识库</h2><small>选择卡片阅读解析全文</small></div>'}`:''}<div class="kb-card-grid">${kbs.map(kb=>`<article class="kb-card"><button class="kb-card-main" data-action="read-kb" data-kb="${esc(kb.kb_id)}"><span class="kb-card-icon">${icon(kb.profile==='literary'?'book':kb.profile==='tabular'?'layout':'file')}</span><small>${esc(profileNames[kb.profile]||'知识库')}${kb.shared?' · 公共':kb.mine?' · 我的':''}</small><h2>${esc(kb.name)}</h2><p>${esc(kb.description||'暂无介绍')}</p><footer><span>${kb.chunks} 个文本片段</span><span>阅读 ↗</span></footer></button>${(!kb.shared||state.authUser?.is_admin)?`<button class="icon-button card-options" data-action="move-library-kb" data-kb="${esc(kb.kb_id)}" aria-label="管理知识库 ${esc(kb.name)}">${icon('more')}</button>`:''}</article>`).join('')||`<div class="library-empty">${icon('library')}<h2>${query?'没有匹配的资料':'这里还没有资料'}</h2><p>${state.authUser?'添加文档，或从未归类资料移动已有知识库。':'登录后查看你可用的知识库。'}</p>${!state.authUser?'<button class="outline-button" data-action="login">登录</button>':''}</div>`}</div></div>`;
};
function folderDialog(key=null){
  if(!studio.ready){toast('正在载入资料空间，请稍后再试。');return;}
  const folder=studio.data.folders.find(row=>row.id===key);
  showDialog(folder?'重命名资料夹':'新建资料夹',`<form id="studio-folder-form" class="dialog-form" data-id="${esc(key||'')}"><label class="form-label" for="studio-folder-name">资料夹名称</label><input class="field" id="studio-folder-name" maxlength="60" required placeholder="例如：项目研究、政策资料…" value="${esc(folder?.name||'')}"><button class="primary" type="submit">${folder?'保存名称':'创建资料夹'}</button></form>`);$('#studio-folder-name').focus();
}
function kbRenameDialog(kbId){
  const kb=(state.kbList||[]).find(row=>row.kb_id===kbId)||{kb_id:kbId};
  showDialog('重命名资料库',`<form id="studio-kb-rename-form" class="dialog-form" data-kb="${esc(kbId)}"><label class="form-label" for="studio-kb-name">资料库名称</label><input class="field" id="studio-kb-name" maxlength="40" required placeholder="给这组资料起个名字" value="${esc(kb.name||kbId)}"><button class="primary" type="submit">保存名称</button></form>`);
  $('#studio-kb-name')?.focus();
}
function kbDeleteDialog(kbId){
  const kb=(state.kbList||[]).find(row=>row.kb_id===kbId)||{kb_id:kbId};
  showDialog('移除资料库？',`<p class="dialog-note">「${esc(kb.name||kbId)}」会从资料列表里移除。位于 data/kbs 下的资料会移进 data/kbs/_trash，可以手动找回；仓库外的资料只摘下清单，目录原地保留。</p><div class="dialog-actions"><button class="outline-button" data-action="close-dialog">取消</button><button class="danger-button" data-action="confirm-delete-kb" data-kb="${esc(kbId)}">移除资料库</button></div>`);
}
async function openReader(kbId,source='',query='',offset=0,citation=null){
  const request=++studio.readerRequest;studio.reader={kbId,source,query,offset,data:null,citation};
  if(studio.panel!=='reader')showStudioPanel('reader',panelHeader(citation?'原文定位':'阅读资料')+'<div class="studio-panel-scroll"><div class="reader-skeleton"></div><p class="studio-muted">正在打开原文…</p></div>');
  $('#studio-panel').setAttribute('aria-busy','true');if(citation)chatUi.drawer={turnId:citation.turnId,ref:citation.ref};
  try{const data=await (citation?RagbotApi.request('/api/library/locate',{method:'POST',body:JSON.stringify({kb_id:kbId,source,citation_id:citation.id||'',quote:citation.quote||''})}):RagbotApi.request('/api/library/kb/'+encodeURIComponent(kbId)+'?source='+encodeURIComponent(source)+'&q='+encodeURIComponent(query)+'&offset='+offset));if(request!==studio.readerRequest||studio.panel!=='reader')return;studio.reader.data=data;studio.reader.source=data.source;renderReader();}
  catch(error){if(request===studio.readerRequest&&studio.panel==='reader')showStudioPanel('reader',panelHeader('阅读资料')+`<div class="studio-panel-scroll"><p class="studio-muted">${esc(error.message)}</p></div>`);}
  finally{if(request===studio.readerRequest)$('#studio-panel').removeAttribute('aria-busy');}
}
function renderReader(){
  const reader=studio.reader,data=reader.data;if(!data)return;
  const current=data.documents.find(row=>row.name===data.source),focus=data.focus;
  let content=esc(typeof cleanDocumentText==='function'?cleanDocumentText(data.text):data.text);
  if(focus){const start=Math.max(0,focus.start-data.offset),end=Math.min(data.text.length,focus.end-data.offset);content=esc(data.text.slice(0,start))+`<mark id="reader-citation-focus" tabindex="-1">${esc(data.text.slice(start,end))}</mark>`+esc(data.text.slice(end));}
  else if(reader.query)content=markSearch(data.text,reader.query);
  const citation=reader.citation,turn=citation&&findTurn(citation.turnId);
  showStudioPanel('reader',panelHeader(citation?'原文定位':'原文阅读',`<button class="icon-button" data-action="expand-studio-panel" aria-label="切换宽屏阅读">${icon('panel')}</button>`)+`<div class="reader-controls"><h3 translate="no">${esc(displayFileName(data.name))}</h3>${citation?`<div class="reader-citations">${turn.evidence.map((_,i)=>`<button data-action="open-evidence" data-turn="${esc(turn.id)}" data-ref="${i}" class="${i===citation.ref?'selected':''}">${i+1}</button>`).join('')}</div><small class="reader-focus-status">${focus?'已定位引用，原文中高亮显示':'当前来源无法精确定位，展示对应文档供核对'}</small>`:''}<div class="reader-find">${icon('search')}<input id="reader-query" aria-label="搜索全文" placeholder="在这个知识库中搜索…" value="${esc(reader.query)}"><button data-action="reader-search" aria-label="搜索全文">${icon('send')}</button></div><select id="reader-source" aria-label="选择文档" translate="no">${data.documents.map(row=>`<option value="${esc(row.name)}" ${row.name===data.source?'selected':''}>${esc(displayFileName(row.name))}</option>`).join('')}</select><div class="reader-metadata"><small>${data.total_chars.toLocaleString()} ${state.preferences.language==='en'?'characters':'字'}</small>${current?`<button data-action="remove-kb-source">${icon('trash')}删除文档</button>`:''}</div></div><div class="studio-panel-scroll reader-scroll">${reader.query?`<div class="reader-matches"><h4>搜索结果 · ${data.matches.length}</h4>${data.matches.slice(0,30).map(row=>`<button data-action="reader-match" data-source="${esc(row.source)}" data-offset="${row.offset}"><small translate="no">${esc(displayFileName(row.source))}</small><span translate="no">${markSearch(row.text,reader.query)}</span></button>`).join('')||'<p class="studio-muted">没有找到匹配内容。</p>'}</div>`:''}${data.offset>0?`<button class="text-button" data-action="reader-next" data-offset="${Math.max(0,data.offset-40000)}">阅读前文</button>`:''}<article class="reader-text" translate="no">${content||'<p class="studio-muted">没有可读取的解析正文。</p>'}</article>${data.next_offset!=null?`<button class="outline-button reader-more" data-action="reader-next" data-offset="${data.next_offset}">继续阅读下一段</button>`:''}</div>`);
  if(citation)chatUi.drawer={turnId:citation.turnId,ref:citation.ref};
  if(focus)requestAnimationFrame(()=>{const target=$('#reader-citation-focus'),scroll=$('.reader-scroll');if(target&&scroll)scroll.scrollTop=Math.max(0,target.offsetTop-scroll.offsetTop-80);});
}

function openUpload(){
  if(!state.authUser){auth('login');return;}
  studio.uploadFolder=studio.folder;
  showDialog('添加资料',`<form id="studio-upload-form" class="dialog-form"><label class="studio-upload-zone" for="studio-upload-file">${icon('upload')}<strong>选择要加入的文档</strong><small>TXT、MD、CSV、PDF、DOCX · 单份不超过 25MB</small></label><input id="studio-upload-file" type="file" accept=".txt,.md,.csv,.pdf,.docx" required><label class="form-label" for="studio-upload-mode">加入方式</label><select class="field" id="studio-upload-mode"><option value="new">新建知识库</option><option value="append">追加到已有知识库</option></select><div id="studio-append-fields" hidden><label class="form-label" for="studio-append-kb">目标知识库</label><select class="field" id="studio-append-kb">${state.kbList.map(kb=>`<option value="${esc(kb.kb_id)}" ${kb.kb_id===state.kbId?'selected':''}>${esc(kb.name)}</option>`).join('')}</select></div><div id="studio-new-fields"><label class="form-label" for="studio-kb-name">知识库名称</label><input class="field" id="studio-kb-name" maxlength="40" placeholder="默认使用文件名"><label class="form-label" for="studio-doc-profile">资料类型</label><select class="field" id="studio-doc-profile"><option value="auto">自动识别</option>${Object.entries(profileNames).filter(([key])=>key!=='tabular').map(([key,label])=>`<option value="${key}">${label}</option>`).join('')}</select></div><label class="form-label" for="studio-upload-target">加入位置</label><select class="field" id="studio-upload-target"><option value="unfiled">未归类资料</option>${studio.data.folders.map(folder=>`<option value="${esc(folder.id)}" ${folder.id===studio.folder?'selected':''}>${esc(folder.name)}</option>`).join('')}</select><p id="studio-upload-status" class="dialog-note" role="status"></p><button class="primary" id="studio-upload-submit" type="submit">上传并解析</button></form>`);
}
async function submitStudioUpload(event){
  event.preventDefault();const file=$('#studio-upload-file').files?.[0];if(!file)return;
  const status=$('#studio-upload-status'),button=$('#studio-upload-submit'),target=$('#studio-upload-target').value;
  if(file.size>25*1024*1024){status.textContent='文件超过 25 MB，请选择较小的文档。';return;}
  button.disabled=true;status.textContent='正在传输文档…';
  const name=$('#studio-kb-name').value.trim(),profile=$('#studio-doc-profile').value,known=new Set(state.kbList.map(kb=>kb.kb_id)),mode=$('#studio-upload-mode').value,appendId=$('#studio-append-kb').value;
  try{const started=await RagbotApi.upload({name:file.name,content:await fileToBase64(file),mode,kb_id:mode==='append'?appendId:undefined,kb_name:name||undefined,profile});status.innerHTML='文档已接收，正在后台解析与切片<span class="wait-dots"><i></i><i></i><i></i></span>';
    for(let attempt=0;attempt<180;attempt++){
      await new Promise(resolve=>setTimeout(resolve,2000));const response=await RagbotApi.job(started.job_id),job=response.job||{};
      if($('#studio-upload-status'))$('#studio-upload-status').textContent=job.message||'正在解析与建立知识库…';
      if(job.status==='error')throw new Error(job.error||'解析失败');
      if(job.status==='done'){
        await loadKbs();const added=state.kbList.filter(kb=>!known.has(kb.kb_id)||(mode==='append'&&kb.kb_id===appendId));const folder=studio.data.folders.find(row=>row.id===target);if(folder){folder.kbIds=Array.from(new Set([...folder.kbIds,...added.map(kb=>kb.kb_id)]));queueStudioSave();}
        if($('#studio-upload-form'))closeDialog();renderMaterials();toast('资料已解析完成，可以阅读或提问。');return;
      }
    }
    if($('#studio-upload-status'))$('#studio-upload-status').textContent='后台仍在处理，可稍后重新打开资料页查看。';
  }catch(error){if($('#studio-upload-status'))$('#studio-upload-status').textContent='未完成：'+error.message;else toast('资料处理未完成：'+error.message);}
  finally{if(button.isConnected)button.disabled=false;}
}
function openWorkbenchTools(){
  showDialog('工作台工具',`<p class="dialog-note">资料问答是主要工作区，检索调试、评测和执行轨迹集中在这里。</p><div class="dialog-list">${[['retrieval','search','检索工作区'],['records','archive','问答记录与反馈'],['trace','branch','执行轨迹'],['examples','book','官方例题'],['structure','layout','卷面结构'],['trust','shield','成绩单与评测']].map(([page,glyph,label])=>`<button data-action="studio-tool-route" data-page="${page}">${icon(glyph)}${label}${icon('chevron')}</button>`).join('')}<button data-action="settings-tools">${icon('layout')}工具清单</button><button data-action="studio-demo-list">${icon('book')}历史示例会话${icon('chevron')}</button><button data-action="studio-answer-settings">${icon('layout')}回答与任务偏好${icon('chevron')}</button></div>`);
}
function studioAction(button){
  const action=button.dataset.action,turn=findTurn(button.dataset.turn);
  if(action==='open-evidence'){const ref=Number(button.dataset.ref);if(studio.panel==='reader'&&studio.reader?.citation?.turnId===button.dataset.turn&&studio.reader.citation.ref===ref)closeStudioPanel();else openSourcePanel(button.dataset.turn,ref);return true;}
  if(action==='settings-language'){openSettings('language');return true;}
  if(action==='settings-api'){openSettings('api');return true;}
  if(action==='settings-api-test'){
    const key=$('#settings-api-key')?.value.trim()||'';
    const model=$('#settings-api-model')?.value||'glm-4-flash';
    const status=$('#settings-api-status');
    const label=button.textContent;
    button.disabled=true;button.textContent='测试中…';
    if(status)status.textContent='正在测试连接…';
    RagbotApi.testLlmSettings(key||undefined,model).then(data=>{
      if(status)status.textContent='连接成功，模型回复：'+(data.reply||'可用');
    }).catch(error=>{
      if(status)status.textContent='连接失败：'+(error.message||'未知原因');
    }).finally(()=>{button.disabled=false;button.textContent=label;});
    return true;
  }
  if(action==='toggle-right-dock'){if(studio.panel){closeStudioPanel();if(innerWidth>=1440){state.preferences.rightClosed=true;persist();}applyRightDock(true);return true;}if(innerWidth<1440){if(studio.panel==='overview')closeStudioPanel();else showStudioPanel('overview',panelHeader('资料概要')+'<div class="studio-panel-scroll">'+overviewBody()+'</div>');return true;}state.preferences.rightClosed=!state.preferences.rightClosed;persist();applyRightDock(true);return true;}
  if(action==='copy-answer'&&turn){copied(readableAnswer(turn),'已复制回答。');return true;}
  if(action==='open-workbench-tools'){openWorkbenchTools();return true;}
  if(action==='studio-demo-list'){showDialog('历史示例会话',`<p class="dialog-note">这些是早期原型样例，不属于真实模型回答。</p><div class="dialog-list">${state.sessions.filter(row=>row.demo).map(row=>`<button data-action="studio-open-demo" data-id="${esc(row.id)}">${icon('chat')}${esc(row.title)}</button>`).join('')||'<p class="dialog-note">当前浏览器没有保存历史示例。</p>'}</div>`);return true;}
  if(action==='studio-open-demo'){state.activeId=button.dataset.id;closeDialog();navigate('chat');return true;}
  if(action==='export-workspace-draft'){downloadLocal('RAGBot-工作空间草稿.json',JSON.stringify(studio.data,null,2),'application/json');return true;}
  if(action==='reload-workspace'){showDialog('载入已保存版本？','<p class="dialog-note">当前草稿将另存为本地恢复副本，再载入服务端版本。建议先导出草稿。</p><div class="dialog-actions"><button class="outline-button" data-action="close-dialog">取消</button><button class="primary" data-action="confirm-reload-workspace">载入已保存版本</button></div>');return true;}
  if(action==='confirm-reload-workspace'){try{localStorage.setItem(studioDraftKey()+'-recovery',JSON.stringify(studio.data));localStorage.removeItem(studioDraftKey());}catch{toast('无法保留恢复副本，请先导出草稿。');return true;}studio.ready=false;closeDialog();loadStudio();return true;}
  if(action==='studio-tool-route'){closeDialog();closeStudioPanel(true);navigate(button.dataset.page);return true;}
  if(action==='studio-answer-settings'){openSettings('answer');return true;}
  if(action==='close-studio-panel'){closeStudioPanel();return true;}
  if(action==='open-notebook'){if(studio.panel==='notes'){closeStudioPanel();return true;}studio.note=null;studio.editing=false;renderNotes();return true;}
  if(action==='notes-home'){studio.note=null;renderNotes();return true;}
  if(action==='open-note'){studio.note=button.dataset.id;studio.editing=false;renderNotes();return true;}
  if(action==='new-note'){createNote();return true;}
  if(action==='save-answer-note'&&turn){createNote(turn);button.classList.add('note-saved');return true;}
  if(action==='toggle-note-edit'){studio.editing=!studio.editing;renderNotes();return true;}
  if(action==='expand-studio-panel'){$('#studio-panel').classList.toggle('is-wide');return true;}
  if(action==='export-note'){const note=noteById(studio.note);if(note)downloadLocal(note.title.replace(/[\\/:*?"<>|]/g,'_')+'.md',noteText(note),'text/markdown;charset=utf-8');return true;}
  if(action==='delete-note'){const note=noteById(studio.note);if(note)showDialog('删除这篇笔记？',`<p class="dialog-note">删除「${esc(note.title)}」后无法在笔记本恢复。原聊天记录不会删除。</p><div class="dialog-actions"><button class="outline-button" data-action="close-dialog">取消</button><button class="danger-button" data-action="confirm-delete-note" data-id="${esc(note.id)}">删除笔记</button></div>`);return true;}
  if(action==='confirm-delete-note'){studio.data.notes=studio.data.notes.filter(note=>note.id!==button.dataset.id);studio.note=null;queueStudioSave();closeDialog();renderNotes();renderStudioDock();return true;}
  if(action==='jump-note-heading'){const heading=$('.note-prose')?.querySelectorAll('h2,h3,h4')[Number(button.dataset.index)],scroll=$('.note-detail');if(heading&&scroll)scroll.scrollTo({top:heading.offsetTop-20,behavior:matchMedia('(prefers-reduced-motion: reduce)').matches?'instant':'smooth'});return true;}
  if(action==='return-note-origin'){closeStudioPanel();const session=state.sessions.find(row=>row.id===button.dataset.session);if(session){state.activeId=session.id;navigate('chat');const element=document.getElementById('turn-'+button.dataset.turn);if(element&&$('#conversation-scroll'))$('#conversation-scroll').scrollTop=element.offsetTop-24;}else toast('原会话已不在本浏览器中，笔记内容仍保留。');return true;}
  if(action==='draft-followup'&&turn){const choice=turn.recommendations?.[Number(button.dataset.index)];if(choice)rememberQuestionChoice(choice);state.draft=choice?.text||'';$('#question').value=state.draft;$('#send-button').disabled=false;$('#question').focus();return true;}
  if(action==='retry-real-answer'||action==='retry-answer'){if(turn){if(currentSession()?.locked||currentSession()?.archived){toast('请先解锁或恢复会话。');return true;}if(studio.pending.has(currentSession().id))return true;closeAnswerMenu();executeStudioTurn(currentSession(),turn);}return true;}
  if(action==='create-library-folder'){folderDialog();return true;}
  if(action==='library-home'){studio.folder=null;studio.filter='';renderMaterials();return true;}
  if(action==='open-library-folder'){studio.folder=button.dataset.id;studio.filter='';renderMaterials();return true;}
  if(action==='folder-options'){const folder=studio.data.folders.find(row=>row.id===button.dataset.id);if(folder)showDialog(folder.name,`<div class="dialog-list"><button data-action="rename-library-folder" data-id="${esc(folder.id)}">${icon('edit')}重命名</button><button data-action="delete-library-folder" data-id="${esc(folder.id)}">${icon('trash')}删除资料夹</button></div>`);return true;}
  if(action==='rename-library-folder'){folderDialog(button.dataset.id);return true;}
  if(action==='delete-library-folder'){showDialog('删除资料夹？',`<p class="dialog-note">资料夹删除后，其中知识库会回到「未归类资料」，不会删除文档与向量数据。</p><div class="dialog-actions"><button class="outline-button" data-action="close-dialog">取消</button><button class="danger-button" data-action="confirm-delete-library-folder" data-id="${esc(button.dataset.id)}">删除资料夹</button></div>`);return true;}
  if(action==='confirm-delete-library-folder'){studio.data.folders=studio.data.folders.filter(row=>row.id!==button.dataset.id);studio.folder=null;queueStudioSave();closeDialog();renderMaterials();return true;}
  if(action==='move-library-kb'){showDialog('移动到资料夹',`<div class="dialog-list"><button data-action="place-library-kb" data-kb="${esc(button.dataset.kb)}" data-folder="unfiled">${icon('folderOpen')}未归类资料</button>${studio.data.folders.map(folder=>`<button data-action="place-library-kb" data-kb="${esc(button.dataset.kb)}" data-folder="${esc(folder.id)}">${icon('folder')}${esc(folder.name)}</button>`).join('')}</div>`);return true;}
  if(action==='place-library-kb'){studio.data.folders.forEach(folder=>folder.kbIds=folder.kbIds.filter(key=>key!==button.dataset.kb));const folder=studio.data.folders.find(row=>row.id===button.dataset.folder);if(folder)folder.kbIds.push(button.dataset.kb);queueStudioSave();closeDialog();renderMaterials();toast('资料已移动');return true;}
  if(action==='rename-library-kb'){kbRenameDialog(button.dataset.kb);return true;}
  if(action==='delete-library-kb'){kbDeleteDialog(button.dataset.kb);return true;}
  if(action==='confirm-delete-kb'){const kbId=button.dataset.kb;button.disabled=true;RagbotApi.request('/api/kbs/delete',{method:'POST',body:JSON.stringify({kb_id:kbId,confirm:kbId})}).then(async()=>{await loadKbs();state.kbIds=(state.kbIds||[]).filter(key=>key!==kbId);if(state.kbId===kbId)state.kbId=state.kbList[0]?.kb_id||'';const s=currentSession();if(s&&Array.isArray(s.kbIds))s.kbIds=s.kbIds.filter(key=>key!==kbId);closeDialog();selectedLibraryLabels();if(state.page==='materials')renderMaterials();else renderChat();toast('资料库已移除，文件在 data/kbs/_trash 里可以找回。');}).catch(error=>{button.disabled=false;toast('移除失败：'+error.message);});return true;}
  if(action==='translate-answer'){const turn=findTurn(button.dataset.turn);if(turn&&!turn.translationPending){turn.translationPending=true;updateChatTurn(turn);RagbotApi.translate(turn.answer||'','zh').then(data=>{turn.translation=data.text||'';}).catch(error=>{toast('翻译失败：'+error.message);}).finally(()=>{turn.translationPending=false;updateChatTurn(turn);});}return true;}
  if(action==='close-translation'){const turn=findTurn(button.dataset.turn);if(turn){turn.translation='';updateChatTurn(turn);}return true;}
  if(action==='reader-translate'){const r=studio.reader;if(r&&r.data){r.translationPending=true;renderReader();RagbotApi.translate(r.data.text||'','zh').then(data=>{r.translation=data.text||'';}).catch(error=>{toast('翻译失败：'+error.message);}).finally(()=>{r.translationPending=false;renderReader();});}return true;}
  if(action==='read-kb'){openReader(button.dataset.kb);return true;}
  if(action==='source-fulltext'&&turn){const source=turn.evidence?.[Number(button.dataset.ref)];if(source){let name=source.fileName||source.file||'';const suffix=' · '+(source.source||'').replace(/^本地知识库 · /,'');if(!source.fileName&&name.endsWith(suffix))name=name.slice(0,-suffix.length);openReader(source.kbId||turn.kbIds?.[0]||turn.kbId,name);}return true;}
  if(action==='reader-search'){if(studio.reader)openReader(studio.reader.kbId,studio.reader.source,$('#reader-query').value.trim());return true;}
  if(action==='reader-match'){openReader(studio.reader.kbId,button.dataset.source,studio.reader.query,Math.max(0,Number(button.dataset.offset)-200));return true;}
  if(action==='reader-next'){openReader(studio.reader.kbId,studio.reader.source,studio.reader.query,Number(button.dataset.offset));return true;}
  if(action==='studio-upload'){openUpload();return true;}
  if(action==='remove-kb-source'){const r=studio.reader;showDialog('删除知识库文档？',`<p class="dialog-note">将从知识库移除「${esc(r.source)}」及它的检索片段，后续回答将不再使用它。</p><div class="dialog-actions"><button class="outline-button" data-action="close-dialog">取消</button><button class="danger-button" data-action="confirm-remove-kb-source" data-kb="${esc(r.kbId)}" data-source="${esc(r.source)}">确认删除</button></div>`);return true;}
  if(action==='confirm-remove-kb-source'){button.disabled=true;button.textContent='正在移除…';RagbotApi.request('/api/library/remove-source',{method:'POST',body:JSON.stringify({kb_id:button.dataset.kb,source:button.dataset.source,confirm:button.dataset.source})}).then(async()=>{closeDialog();await loadKbs();openReader(button.dataset.kb);toast('文档已从知识库移除');}).catch(error=>{button.disabled=false;toast(error.message);});return true;}
  return false;
}
const baseWorkspaceToolsAction=workspaceToolsAction;
workspaceToolsAction=function(button){return studioAction(button)||baseWorkspaceToolsAction(button);};
document.addEventListener('input',event=>{
  if(event.target.id==='library-filter'){studio.filter=event.target.value;const caret=event.target.selectionStart;renderMaterials();$('#library-filter').focus();$('#library-filter').setSelectionRange(caret,caret);}
  if(event.target.id==='note-title'||event.target.id==='note-body'){const note=noteById(studio.note);if(!note)return;if(event.target.id==='note-title')note.title=event.target.value||'未命名笔记';else note.body=event.target.value;note.updatedAt=Date.now();queueStudioSave();}
});
document.addEventListener('submit',async event=>{
  if(event.target.id==='settings-api-form'){
    event.preventDefault();
    const submit=event.target.querySelector('button[type="submit"]');
    const key=$('#settings-api-key')?.value.trim()||'';
    const model=$('#settings-api-model')?.value||'';
    const status=$('#settings-api-status');
    if(submit)submit.disabled=true;
    try{const data=await RagbotApi.saveLlmSettings(key||undefined,model);if(model){state.preferences.model=model;persist();}if(status)status.textContent=data.has_key?'已保存，之后会使用你的 Key':(state.authUser?.is_admin?'已保存，将使用本机 .env 配置':'已保存；请填写自己的 Key 才能提问');if($('#settings-api-key'))$('#settings-api-key').value='';}
    catch(error){if(status)status.textContent='保存失败：'+(error.message||'未知原因');}
    finally{if(submit)submit.disabled=false;}
    return;
  }
  if(event.target.id==='studio-kb-rename-form'){
    event.preventDefault();
    const kb=event.target.dataset.kb,name=$('#studio-kb-name').value.trim();
    if(!name)return;
    const submit=event.submitter||event.target.querySelector('button[type="submit"]');
    if(submit)submit.disabled=true;
    try{await RagbotApi.request('/api/kbs/rename',{method:'POST',body:JSON.stringify({kb_id:kb,name})});await loadKbs();closeDialog();selectedLibraryLabels();if(state.page==='materials')renderMaterials();else renderChat();toast('资料库已改名。');}
    catch(error){if(submit)submit.disabled=false;toast('改名失败：'+error.message);}
    return;
  }
  if(event.target.id==='studio-folder-form'){event.preventDefault();const name=$('#studio-folder-name').value.trim();if(!name)return;const folder=studio.data.folders.find(row=>row.id===event.target.dataset.id);if(folder)folder.name=name;else studio.data.folders.push({id:id(),name,kbIds:[],createdAt:Date.now()});queueStudioSave();closeDialog();renderMaterials();}if(event.target.id==='studio-upload-form')submitStudioUpload(event);});
function hideParagraphTranslate(){document.getElementById('para-translate-button')?.remove();document.getElementById('para-translate-card')?.remove();}
function showParagraphTranslate(range,text){
  hideParagraphTranslate();
  const rect=range.getBoundingClientRect();
  const button=document.createElement('button');
  button.id='para-translate-button';button.className='para-translate-button';button.type='button';button.textContent='译';
  button.style.left=Math.max(8,Math.min(innerWidth-46,rect.right+8))+'px';
  button.style.top=Math.max(8,rect.top-8)+'px';
  button.addEventListener('mousedown',event=>event.preventDefault());
  button.addEventListener('click',async()=>{
    const card=document.createElement('section');card.id='para-translate-card';card.className='para-translate-card';
    card.innerHTML='<header><span>中文译文</span><button type="button" data-close>×</button></header><p class="para-translate-note">正在翻译<span class="wait-dots"><i></i><i></i><i></i></span></p>';
    card.style.left=Math.max(8,Math.min(innerWidth-360,rect.left))+'px';
    card.style.top=Math.min(innerHeight-220,rect.bottom+12)+'px';
    document.body.append(card);
    card.querySelector('[data-close]').addEventListener('click',hideParagraphTranslate);
    const note=card.querySelector('.para-translate-note');let accumulated='';
    try{
      if(RagbotApi.translateEvents){
        const data=await RagbotApi.translateEvents(text,'zh',piece=>{accumulated+=piece;note.textContent=accumulated;note.classList.remove('para-translate-note');});
        note.textContent=data.text||accumulated||'没有译文。';note.classList.remove('para-translate-note');
      }else{
        const data=await RagbotApi.translate(text,'zh');note.textContent=data.text||'没有译文。';note.classList.remove('para-translate-note');
      }
    }catch(error){note.textContent='翻译失败：'+(error.message||'未知原因');}
  });
  document.body.append(button);
}
document.addEventListener('mouseup',event=>{
  const reader=event.target.closest('.reader-text');if(!reader)return;
  setTimeout(()=>{
    const selection=window.getSelection();const text=selection?selection.toString().trim():'';
    if(!text||text.length<2){hideParagraphTranslate();return;}
    const range=selection.rangeCount?selection.getRangeAt(0):null;
    if(!range||!reader.contains(range.commonAncestorContainer))return;
    showParagraphTranslate(range,text.slice(0,5000));
  },0);
});
document.addEventListener('mousedown',event=>{if(!event.target.closest('.para-translate-button,.para-translate-card'))hideParagraphTranslate();});
document.addEventListener('scroll',event=>{if(event.target.closest?.('.reader-scroll'))hideParagraphTranslate();},true);

document.addEventListener('change',event=>{if(event.target.id==='interface-language'){state.preferences.language=event.target.value;persist();renderWorkspace();openSettings('language');applyInterfaceLanguage();}if(event.target.name==='settings-reading-size'){state.preferences.readingSize=event.target.value;applyReadingSize();persist();}if(event.target.id==='studio-upload-mode'){const append=event.target.value==='append';$('#studio-append-fields').hidden=!append;$('#studio-new-fields').hidden=append;}if(event.target.id==='reader-source')openReader(studio.reader.kbId,event.target.value,studio.reader.query);});
function renderKbMenu(){
  const menu=$('#kb-menu');if(!menu)return;
  // 复用 backend.js 的知识库菜单：里面有全部库、多选状态和「添加资料」。
  if(typeof kbMenuMarkup==='function')menu.innerHTML=kbMenuMarkup();
}
document.addEventListener('click',event=>{
  if(event.target.closest('[data-action="toggle-kb"]'))setTimeout(renderKbMenu,0);
  if(event.target.closest('[data-action="toggle-kb-choice"],[data-action="select-kb"]')){selectedLibraryLabels();loadOverview();}
  if(event.target.closest('[data-action="navigate"],[data-action="open-session"],[data-action="new-chat"]'))hideCitationPreview();
});

document.addEventListener('pointerover',event=>{const button=event.target.closest('.citation-number');if(button&&!event.relatedTarget?.closest?.('#citation-preview')&&matchMedia('(hover: hover)').matches){clearTimeout(studio.hoverTimer);studio.hoverTimer=setTimeout(()=>showCitationPreview(button),180);}if(event.target.closest('#citation-preview'))clearTimeout(studio.closeTimer);});
document.addEventListener('pointerout',event=>{if(event.target.closest('.citation-number,#citation-preview')&&!event.relatedTarget?.closest?.('.citation-number,#citation-preview')){clearTimeout(studio.hoverTimer);studio.closeTimer=setTimeout(hideCitationPreview,140);}});
document.addEventListener('focusin',event=>{if(event.target.matches('.citation-number'))showCitationPreview(event.target);});
document.addEventListener('pointerdown',event=>{if(studio.panel==='source'&&!event.target.closest('#studio-panel,#citation-preview,[data-action="open-evidence"]'))closeStudioPanel();});
document.addEventListener('keydown',event=>{if(event.key==='Escape'){hideCitationPreview();if(studio.panel&&!$('#dialog').open)closeStudioPanel();}if(event.key==='Enter'&&event.target.id==='reader-query'){event.preventDefault();openReader(studio.reader.kbId,studio.reader.source,event.target.value.trim());}});
window.addEventListener('resize',hideCitationPreview);document.addEventListener('scroll',event=>{if(event.target.id==='conversation-scroll')studio.followTail=event.target.scrollHeight-event.target.scrollTop-event.target.clientHeight<60;if(!event.target.closest?.('#citation-preview'))hideCitationPreview();},true);
document.addEventListener('visibilitychange',()=>{if(document.visibilityState==='hidden')saveStudio();});
if(currentSession()?.demo){state.activeId=null;persist();}
ensureStudioSurfaces();
loadKbs().then(()=>{render();}).finally(()=>document.documentElement.classList.remove('workspace-booting'));
