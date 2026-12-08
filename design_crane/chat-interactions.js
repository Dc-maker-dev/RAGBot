// Browser-only fixtures and interactions. No model, retrieval, or upload requests.
const chatUi={drawer:null,answerMenu:null,scopeOpen:false,lastSession:null,renderedTurns:new Set(),recognition:null};
const systemPreview={model:'glm-4-flash',retrievalK:12,mode:'free',region:'全部',year:'不限',allowTimeDerivation:false};
const fixtureSources=[
  {id:'guide-chat',file:'README.md',section:'页面与交互',text:'知识问答：地区/年度范围、示例问题、流式回答、独立滚动的会话区和原文核对侧栏。',highlight:'独立滚动的会话区和原文核对侧栏',source:'产品使用说明'},
  {id:'guide-citation',file:'README.md',section:'原文核对',text:'候选片段按来源文件和地区、年度、文种、机构、原始链接归组，保留检索次序，不把不同版本合并。输入查找词会在该轮已有片段中按原文筛选并高亮，空白表示全部；不会发起新的检索或模型调用。',highlight:'按来源文件和地区、年度、文种、机构、原始链接归组',source:'产品使用说明'},
  {id:'guide-mode',file:'app.py',section:'回答模式',text:'自由文本（默认 · 快）\n证据契约（可核验 · 慢）',highlight:'自由文本（默认 · 快）',source:'现有界面配置'},
];
const demoQuestions=['这个系统的基础组成是什么？','自由文本和证据契约模式有什么区别？','引用如何定位，追问又如何保留上下文？'];
function composerDefaults(){return {answerMode:state.answerMode||'free',region:state.region||'全部',year:state.year||'不限',allowTimeDerivation:!!state.allowTimeDerivation};}
function makeDemoTurn(question,index){
  const variant=index??(/模式|契约|自由文本/.test(question)?1:/引用|出处|溯源|追问|上下文/.test(question)?2:0);
  const content=[
    [{text:'可以把当前系统理解为“资料 → 检索 → 回答 → 核对”四个环节。文档与知识库负责整理资料，问答页用于连续提问，检索工作区用于查看资料片段。',refs:[1]},
     {text:'每次回答都有独立的引用依据。点击旁边的编号，可以查看这次演示的速度、命中情况和来源原文；不会自动打开右栏打断阅读。',refs:[2]},
     {text:'现有配置默认使用 glm-4-flash 和自由文本回答模式；需要对照证据时，可以切换到证据契约模式。',refs:[3]}],
    [{text:'自由文本是现有系统默认的回答模式，适合先形成一段完整、流畅的说明。界面中的原始标注是“默认 · 快”。',refs:[3]},
     {text:'证据契约模式强调输出与依据之间的核对，现有界面标注为“可核验 · 慢”。两种模式都可以在输入框旁的模式菜单中查看。',refs:[3]},
     {text:'这里的回答、耗时和命中数均为界面演示样本，没有调用模型，也不代表真实评测结果。',refs:[]}],
    [{text:'在回答里点击 ①②③ 这样的引用编号，右侧会展开本轮回答的检索快照和来源片段。切换引用只更新侧栏内容，不重新发送问题。',refs:[2]},
     {text:'资料按文件、地区、年度及来源信息组织，便于区分不同版本。阅读时可以回到对应原文进行核对。',refs:[2]},
     {text:'问题和回答保留在同一个会话中，向上滚动即可回看。当前原型将演示会话保存在本浏览器；地区和年度的默认范围分别为“全部”和“不限”。',refs:[1]}],
  ][variant];
  return {id:id(),question,answer:content.map(p=>p.text).join('\n\n'),paragraphs:content,demo:true,createdAt:Date.now(),evidence:fixtureSources.map(s=>({...s})),metrics:{firstTokenMs:[780,620,910][variant],totalMs:[1640,1380,1820][variant],candidates:12,hits:[4,3,4][variant],evidenceCount:3,tier:'L3',cacheHit:false,strategy:'混合召回 → 重排 → 回答'},feedback:null};
}
function seedDemoConversations(){
  const settings=saved.settings||{};state.answerMode=settings.answerMode==='evidence'?'evidence':'free';state.region='全部';state.year='不限';state.allowTimeDerivation=!!settings.allowTimeDerivation;
  const existing=state.sessions.find(s=>s.id==='demo-system-v4');
  if(!existing){const demo={id:'demo-system-v4',title:'演示 · 系统组成与引用溯源',projectId:null,turns:demoQuestions.map((q,i)=>makeDemoTurn(q,i)),demo:true};state.sessions.unshift(demo);if(!currentSession()||!currentSession().turns.length)state.activeId=demo.id;persist();}
}
function patchWorkspace(markup){
  const oldShell=$('.workbench'),oldWorkspace=$('.workspace');
  if(!oldShell||!oldWorkspace){$('#app').innerHTML=markup;$('.scene-backdrop').dataset.visit=id();$('.workspace').dataset.page=state.page;$('.workspace').dataset.session=state.activeId||'';return;}
  const previousPage=oldWorkspace.dataset.page,previousSession=oldWorkspace.dataset.session;
  const template=document.createElement('template');template.innerHTML=markup;const nextShell=template.content.querySelector('.workbench'),nextWorkspace=template.content.querySelector('.workspace');
  if(previousPage!==state.page){const nextBackground=nextWorkspace.querySelector('.scene-backdrop');nextBackground.dataset.visit=id();oldWorkspace.querySelector('.scene-backdrop').replaceWith(nextBackground);}
  // The background node stays connected for sends, feedback, session changes, and retries.
  oldWorkspace.className=nextWorkspace.className;oldWorkspace.dataset.scene=nextWorkspace.dataset.scene;oldWorkspace.dataset.page=state.page;oldWorkspace.dataset.session=state.activeId||'';
  oldShell.className=nextShell.className;
  const oldSidebar=oldShell.querySelector('.sidebar'),nextSidebar=nextShell.querySelector('.sidebar');
  oldSidebar.innerHTML=nextSidebar.innerHTML;oldSidebar.className=nextSidebar.className;
  oldWorkspace.querySelector('.workspace-header').replaceWith(nextWorkspace.querySelector('.workspace-header'));
  oldWorkspace.querySelector('#main').replaceWith(nextWorkspace.querySelector('#main'));
  if(!oldShell.querySelector('.menu-backdrop')){const nextBackdrop=nextShell.querySelector('.menu-backdrop');if(nextBackdrop)oldShell.append(nextBackdrop);}
  if(state.page!=='chat'||previousSession!==(state.activeId||''))closeInspector(true);else if(chatUi.drawer)oldShell.classList.add('inspector-open');
}
function renderParagraphs(turn){
  if(!Array.isArray(turn.paragraphs))return `<p>${esc(turn.answer||'').replace(/\n/g,'<br>')}</p>`;
  return turn.paragraphs.map(p=>`<p>${esc(p.text)} ${(p.refs||[]).map(ref=>`<button class="citation-number" data-action="open-evidence" data-turn="${esc(turn.id)}" data-ref="${ref-1}" aria-label="查看引用 ${ref}">${['①','②','③'][ref-1]||ref}</button>`).join('')}</p>`).join('');
}
function answerActions(turn){return `<div class="answer-actionbar" aria-label="回答操作"><button class="icon-button" data-action="copy-answer" data-turn="${esc(turn.id)}" aria-label="复制回答" title="复制回答">${icon('copy')}</button><button class="icon-button ${turn.feedback?.verdict==='up'?'selected':''}" data-action="helpful-answer" data-turn="${esc(turn.id)}" aria-label="有帮助" aria-pressed="${turn.feedback?.verdict==='up'}" title="有帮助">${icon('thumbUp')}</button><button class="icon-button ${turn.feedback?.verdict==='down'?'negative':''}" data-action="negative-answer" data-turn="${esc(turn.id)}" aria-label="差评反馈" aria-pressed="${turn.feedback?.verdict==='down'}" title="差评反馈">${icon('thumbDown')}</button><button class="icon-button" data-action="share-answer" data-turn="${esc(turn.id)}" aria-label="分享回答" title="分享回答">${icon('share')}</button><button class="icon-button" data-action="answer-more" data-turn="${esc(turn.id)}" aria-haspopup="menu" aria-label="更多回答操作" title="更多">${icon('more')}</button></div>`;}
function thinkingMarkup(turn){const stage=turn.stage;const label=stage?(stage.status==='running'?stage.label+'…':stage.label+(stage.detail?' · '+stage.detail:'')):(turn.taskMode?'任务执行中…':'正在思考…');const live=turn.stream?`<div class="assistant-live markdown-live"><div class="answer-prose">${typeof streamMarkdown==='function'?streamMarkdown(turn.stream):esc(turn.stream)}</div></div>`:'';return `<p class="assistant-pending" role="status" aria-live="polite"><span class="thinking-dots" aria-hidden="true"><i></i><i></i><i></i></span><span class="thinking-label">${esc(label)}</span></p>${live}`;}
function exampleQuestions(){
  // 优先用资料概要里已有的问题（和当前库相关）；没有就退到通用问法
  const ids=(typeof kbIds==='function'?kbIds():[])||[];
  const items=(typeof studio!=='undefined'&&studio.overview&&studio.overview.items)||[];
  const picked=items.filter(item=>!ids.length||ids.includes(item.kb_id)).flatMap(item=>item.questions||[]);
  const pool=picked.length?picked:[
    '这个库里的资料主要讲什么？',
    '2027年国家公务员考试什么时候报名？',
    '对比两个地区的报名时间'
  ];
  return pool.slice(0,3);
}
function examplesMarkup(){
  const rows=exampleQuestions();
  if(!rows.length)return '';
  return `<div class="example-row" aria-label="可以这样问">${rows.map(text=>`<button type="button" class="example-chip" data-action="use-example" data-text="${esc(text)}">${esc(text)}</button>`).join('')}</div>`;
}
function renderEnhancedChat(){
  const session=currentSession(),turns=session?.turns||[],sameSession=chatUi.lastSession===session?.id;
  const restricted=!!session?.locked||!!session?.archived;
  $('#main').innerHTML=`<div class="conversation-scroll" id="conversation-scroll">${turns.length?`<div class="conversation">${turns.map(turn=>typeof chatTurnMarkup==='function'?chatTurnMarkup(turn):'').join('')}</div>`:`<div class="chat-empty"><div class="greeting"><img src="assets/compass-mark.webp" alt="罗盘"><h1 id="greeting-text">${esc(state.greeting)}</h1><button class="icon-button shuffle-greeting" data-action="shuffle-greeting" aria-label="换一句话">${icon('reset')}</button></div>${examplesMarkup()}</div>`}</div>${turns.length?`<nav class="thread-outline" aria-label="对话快速导航">${turns.map((turn,index)=>`<button class="outline-tick" data-action="jump-turn" data-id="${esc(turn.id)}" aria-label="跳转到第 ${index+1} 条问题：${esc(turn.question)}"><span class="outline-tooltip"><strong>${esc(turn.question)}</strong><small>${esc((turn.answer||'回答待接入').slice(0,80))}</small><span>跳转到这条对话</span></span></button>`).join('')}</nav>`:''}<div class="chat-compose"><form class="composer" id="chat-form"><textarea id="question" ${restricted?'readonly':''} aria-label="输入你的问题" maxlength="2000" placeholder="从一个问题开始…" rows="2">${esc(state.draft)}</textarea><div class="composer-controls"><div class="composer-left"><button type="button" class="plus-control" data-action="toggle-kb" aria-label="选择知识库" aria-expanded="${state.kbOpen}">＋</button></div><div class="composer-right"><button type="button" class="icon-button mic-button" data-action="voice-input" aria-label="语音输入" title="语音输入" ${restricted?'disabled':''}>${icon('mic')}</button><button class="send-button" id="send-button" type="submit" aria-label="发送问题" ${state.draft.trim()&&!restricted?'':'disabled'}>${icon('send')}</button></div></div><div class="kb-menu" id="kb-menu" ${state.kbOpen?'':'hidden'}><h3>选择知识库</h3><button type="button" class="demo-kb-choice" data-action="select-demo-kb">${icon('library')}系统使用说明<span>演示</span>${icon('check')}</button><button type="button" data-action="navigate" data-page="materials">${icon('plus')}添加资料</button></div><div class="model-menu" id="model-menu" hidden>${modelOptionsMarkup()}</div></form><p class="chat-footnote">${session?.archived?'会话已归档 · 取消归档后可继续编辑':session?.locked?'本地只读锁定 · 解锁后可继续编辑':'界面演示 · 非真实检索结果'}</p></div>`;
  chatUi.lastSession=session?.id;chatUi.renderedTurns=new Set(turns.map(t=>t.id));chatUi.scopeOpen=false;
}
function modelOptionsMarkup(){return `<h3>模型与回答模式</h3><div class="model-name">glm-4-flash <span>现有系统配置</span></div><label class="model-option"><input type="radio" name="answer-mode" value="free" ${(state.answerMode||'free')==='free'?'checked':''}><span>自由文本<small>默认 · 快</small></span></label><label class="model-option"><input type="radio" name="answer-mode" value="evidence" ${state.answerMode==='evidence'?'checked':''}><span>证据契约<small>可核验 · 慢</small></span></label><details class="composer-advanced"><summary>资料范围与高级选项</summary><div class="scope-fields"><label>地区<select disabled><option>全部</option></select></label><label>年度<select disabled><option>不限</option></select></label></div><label class="time-derive"><input type="checkbox" id="allow-time-derivation" ${state.allowTimeDerivation?'checked':''}>允许从时间段推导总时长</label><p>现有问答检索配置 k=12；本原型不发起检索。</p></details>`;}
function findTurn(turnId){return currentSession()?.turns.find(t=>t.id===turnId)||null;}
function highlightQuote(source){const text=typeof cleanDocumentText==='function'?cleanDocumentText(source.text):source.text;const at=text.indexOf(source.highlight||'');if(at<0||!source.highlight)return esc(text);return esc(text.slice(0,at))+'<mark>'+esc(source.highlight)+'</mark>'+esc(text.slice(at+source.highlight.length));}
function inspectorMarkup(turn,ref){
  const source=turn.evidence?.[ref],m=turn.metrics;
  return `<header class="inspector-header"><h2>回答依据</h2><button class="icon-button" data-action="close-inspector" aria-label="关闭回答依据">${icon('close')}</button></header><div class="inspector-scroll"><span class="inspector-demo">演示快照 · 非真实请求</span><h3 class="inspector-question">${esc(turn.question)}</h3><section class="inspector-section"><h3>响应速度</h3><div class="speed-grid"><div><span>首字耗时</span><strong>${m?(m.firstTokenMs/1000).toFixed(2)+' s':'未提供'}</strong></div><div><span>总耗时</span><strong>${m?(m.totalMs/1000).toFixed(2)+' s':'未提供'}</strong></div></div></section><section class="inspector-section"><h3>检索命中</h3><dl class="evidence-metadata"><div><dt>候选片段</dt><dd>${m?m.candidates+' 条':'未提供'}</dd></div><div><dt>命中片段</dt><dd>${m?m.hits+' 条':'未提供'}</dd></div><div><dt>引用依据</dt><dd>${m?m.evidenceCount+' 条':'未提供'}</dd></div><div><dt>档位</dt><dd>${m?m.tier:'未提供'}</dd></div><div><dt>缓存</dt><dd>${m?(m.cacheHit?'命中':'未命中'):'未提供'}</dd></div></dl></section><section class="inspector-section source-section"><div class="source-section-head"><h3>引用溯源</h3><span>本轮回答</span></div><div class="source-switcher">${(turn.evidence||[]).map((s,i)=>`<button class="${i===ref?'active':''}" data-action="open-evidence" data-turn="${esc(turn.id)}" data-ref="${i}" aria-label="查看引用 ${i+1}">${['①','②','③'][i]||i+1} ${esc(typeof displayFileName==='function'?displayFileName(s.file):s.file)}</button>`).join('')}</div>${source?`<div class="source-heading">${icon('file')}<div><strong>${esc(typeof displayFileName==='function'?displayFileName(source.file):source.file)}</strong><small>${esc(source.section)}</small></div></div><blockquote class="evidence-quote">${highlightQuote(source)}</blockquote><dl class="evidence-metadata"><div><dt>来源</dt><dd>${esc(source.source)}</dd></div><div><dt>来源类别</dt><dd>本地说明摘录</dd></div><div><dt>在线原文</dt><dd>未提供在线链接</dd></div></dl>`:'<p class="source-empty">该引用暂时无法定位。</p>'}</section><details class="trace-details"><summary>检索过程</summary><p>资料范围：系统使用说明（演示）</p><p>处理路径：${esc(m?.strategy||'未提供')}</p><p>模型配置：glm-4-flash</p><p>以上是固定样例，不代表真实模型运行。</p></details></div>`;
}
function openInspector(turnId,ref=0){
  const turn=findTurn(turnId);if(!turn)return;
  chatUi.drawer={turnId,ref};clearTimeout(chatUi.inspectorTimer);
  let rail=$('.answer-inspector-rail'),pane=$('#answer-inspector');
  if(!rail){
    rail=document.createElement('div');rail.className='answer-inspector-rail';
    pane=document.createElement('aside');pane.id='answer-inspector';pane.className='answer-inspector';pane.setAttribute('aria-label','回答依据');
    rail.append(pane);$('.workbench').append(rail);
    // Establish the closed position before starting the same transition as the left rail.
    void rail.offsetWidth;
  }
  pane.classList.remove('closing');pane.inert=false;pane.removeAttribute('aria-hidden');
  pane.innerHTML=inspectorMarkup(turn,ref);rail.classList.add('is-open');$('.workbench').classList.add('inspector-open');
  document.querySelectorAll('.citation-number').forEach(n=>n.classList.toggle('selected',n.dataset.turn===turnId&&Number(n.dataset.ref)===ref));
}
function closeInspector(immediate=false){
  chatUi.drawer=null;clearTimeout(chatUi.inspectorTimer);
  const rail=$('.answer-inspector-rail'),pane=$('#answer-inspector');
  document.querySelectorAll('.citation-number.selected').forEach(n=>n.classList.remove('selected'));
  if(!rail){$('.workbench')?.classList.remove('inspector-open');return;}
  const clean=()=>{if(rail.classList.contains('is-open'))return;rail.remove();$('.workbench')?.classList.remove('inspector-open');};
  rail.classList.remove('is-open');pane.classList.add('closing');pane.inert=true;pane.setAttribute('aria-hidden','true');
  if(immediate||matchMedia('(prefers-reduced-motion: reduce)').matches){clean();return;}
  const onEnd=event=>{if((event.target!==rail&&event.target!==pane)||!['width','transform'].includes(event.propertyName))return;rail.removeEventListener('transitionend',onEnd);clean();};
  rail.addEventListener('transitionend',onEnd);chatUi.inspectorTimer=setTimeout(clean,360);
}
function closeAnswerMenu(){chatUi.answerMenu=null;$('#answer-menu')?.remove();}
function showAnswerMenu(button){const turn=findTurn(button.dataset.turn);if(!turn)return;const same=chatUi.answerMenu===turn.id;closeAnswerMenu();if(same)return;chatUi.answerMenu=turn.id;const rect=button.getBoundingClientRect(),menu=document.createElement('div');menu.id='answer-menu';menu.className='answer-menu';menu.setAttribute('role','menu');menu.setAttribute('aria-label','回答更多操作');const stamp=turn.createdAt?new Date(turn.createdAt).toLocaleTimeString('zh-CN',{hour:'2-digit',minute:'2-digit'}):'本地回答';menu.innerHTML=`<div class="answer-menu-time">${esc(stamp)} · ${turn.demo?'演示回答':'本地回答'}</div><button role="menuitem" data-action="retry-answer" data-turn="${esc(turn.id)}">${icon('reset')}重试</button><button role="menuitem" data-action="branch-answer" data-turn="${esc(turn.id)}">${icon('branch')}在新聊天中创建分支</button><button role="menuitem" data-action="answer-to-project" data-turn="${esc(turn.id)}">${icon('folder')}添加到项目来源</button>`;document.body.append(menu);menu.style.left=Math.max(12,Math.min(innerWidth-menu.offsetWidth-12,rect.left))+'px';menu.style.top=Math.max(12,Math.min(innerHeight-menu.offsetHeight-12,rect.bottom+7))+'px';menu.querySelector('button')?.focus({preventScroll:true});}
function refreshChatOnly(){const area=$('#conversation-scroll'),position=area?.scrollTop||0;renderChat();$('#conversation-scroll').scrollTop=position;}
function copied(text,message){navigator.clipboard.writeText(text).then(()=>toast(message)).catch(()=>toast('剪贴板不可用，请手动选择文字复制。'));}
function shareAnswer(turn){showDialog('分享回答',`<div class="share-preview">${esc(turn.question+'\n\n'+(turn.answer||'暂无回答'))}</div><div class="share-actions"><button class="outline-button" data-action="copy-answer-share" data-turn="${esc(turn.id)}">${icon('copy')}复制问答</button><button class="outline-button" data-action="download-answer" data-turn="${esc(turn.id)}">${icon('share')}导出文字</button></div><p class="dialog-note">仅分享本地演示内容，在线分享服务未接入。</p>`);}
function feedbackDialog(turn){showDialog('差评反馈',`<form id="answer-feedback-form" class="dialog-form" data-turn="${esc(turn.id)}"><label class="form-label" for="feedback-reason">哪里需要改进？</label><select class="field" id="feedback-reason"><option>事实有误</option><option>引用不匹配</option><option>范围不符</option><option>其他</option></select><label class="form-label" for="feedback-expected">正确答案 / 你期望的回答</label><textarea class="field feedback-text" id="feedback-expected" maxlength="2000" placeholder="可以粘贴原文，或写下需要修正的地方。">${esc(turn.feedback?.comment||'')}</textarea><p class="dialog-note">反馈只保存在本浏览器，不写入后端。</p><button class="primary" type="submit">提交差评</button></form>`);}
function voiceDialog(){const Recognition=window.SpeechRecognition||window.webkitSpeechRecognition;if(chatUi.recognition){chatUi.recognition.stop();return;}showDialog('语音输入',Recognition?`<p class="dialog-note">使用浏览器语音识别。浏览器可能向其识别服务发送音频；点击开始后才会请求麦克风权限，识别文字不会自动发送。</p><button class="primary" data-action="start-voice">开始语音输入</button>`:'<p class="dialog-note">当前浏览器暂不支持语音识别，可继续使用文字输入。</p><div class="dialog-actions"><button class="outline-button" data-action="close-dialog">知道了</button></div>');}
function startVoice(){const Recognition=window.SpeechRecognition||window.webkitSpeechRecognition;if(!Recognition)return;closeDialog();const recognition=new Recognition();recognition.lang='zh-CN';recognition.interimResults=false;recognition.continuous=false;chatUi.recognition=recognition;const mic=$('.mic-button');if(mic){mic.classList.add('recording');mic.setAttribute('aria-label','停止语音输入');}recognition.onresult=event=>{const text=event.results[0]?.[0]?.transcript;if(text&&state.page==='chat'&&!currentSession()?.locked&&!currentSession()?.archived){state.draft=(state.draft?state.draft+' ':'')+text;const input=$('#question');input.value=state.draft;$('#send-button').disabled=!state.draft.trim();input.focus();}};recognition.onerror=()=>toast('语音识别未完成，请检查麦克风权限或改用文字输入。');recognition.onend=()=>{chatUi.recognition=null;const button=$('.mic-button');if(button){button.classList.remove('recording');button.setAttribute('aria-label','语音输入');}};try{recognition.start();}catch{chatUi.recognition=null;mic?.classList.remove('recording');toast('当前浏览器无法启动语音识别。');}}
function renderProject(){renderBaseProject();if(state.page!=='project')return;const project=state.projects.find(p=>p.id===state.projectId);if(!project?.sources?.length)return;$('.page-content').insertAdjacentHTML('beforeend',`<section class="project-sources"><h2>项目来源</h2>${project.sources.map(source=>`<details><summary>${icon('file')}${esc(source.title)}</summary><div>${esc(source.answer).replace(/\n/g,'<br>')}<small>从本地演示回答添加</small></div></details>`).join('')}</section>`);}
function enhancedAction(button){
  const act=button.dataset.action,turn=findTurn(button.dataset.turn);
  if(['navigate','new-chat','new-project-chat','open-session','open-project'].includes(act)){closeAnswerMenu();if(act!=='navigate'||button.dataset.page!=='chat')closeInspector(true);}
  if(act==='select-demo-kb'){state.kbOpen=false;$('#kb-menu').hidden=true;$('.plus-control').setAttribute('aria-expanded','false');toast('已选择系统使用说明（演示知识库）。');return true;}
  if(act==='toggle-model'){const menu=$('#model-menu');menu.hidden=!menu.hidden;if(!menu.hidden){state.kbOpen=false;$('#kb-menu').hidden=true;$('.plus-control').setAttribute('aria-expanded','false');}return true;}
  if(act==='toggle-kb'){$('#model-menu')?.setAttribute('hidden','');return false;}
  if(act==='open-evidence'){const ref=Number(button.dataset.ref);if(chatUi.drawer?.turnId===button.dataset.turn&&chatUi.drawer.ref===ref)closeInspector();else openInspector(button.dataset.turn,ref);return true;}
  if(act==='close-inspector'){closeInspector();return true;}
  if(act==='answer-more'){showAnswerMenu(button);return true;}
  if(act==='voice-input'){voiceDialog();return true;}
  if(act==='start-voice'){startVoice();return true;}
  if(act==='copy-answer'&&turn){copied(turn.answer||'暂无回答','已复制回答。');return true;}
  if(act==='helpful-answer'&&turn){turn.feedback=turn.feedback?.verdict==='up'?null:{verdict:'up',at:Date.now()};persist();refreshChatOnly();toast(turn.feedback?'已标记为有帮助。':'已取消评价。');return true;}
  if(act==='negative-answer'&&turn){feedbackDialog(turn);return true;}
  if(act==='share-answer'&&turn){shareAnswer(turn);return true;}
  if(act==='copy-answer-share'&&turn){copied(turn.question+'\n\n'+turn.answer,'已复制问答。');return true;}
  if(act==='download-answer'&&turn){downloadLocal('RAGBot-演示问答.txt',turn.question+'\n\n'+turn.answer,'text/plain;charset=utf-8');return true;}
  if(act==='retry-answer'&&turn){if(currentSession()?.locked||currentSession()?.archived){toast('请先解锁或取消归档。');return true;}closeAnswerMenu();const replay=makeDemoTurn(turn.question);Object.assign(turn,replay,{id:turn.id});persist();refreshChatOnly();if(chatUi.drawer?.turnId===turn.id)openInspector(turn.id,chatUi.drawer.ref);toast('已重放演示回答，未调用模型。');return true;}
  if(act==='branch-answer'&&turn){const original=currentSession(),index=original.turns.indexOf(turn);const session={id:id(),title:'分支 · '+original.title.replace(/^分支 · /,''),projectId:original.projectId||null,turns:original.turns.slice(0,index+1).map(t=>({...JSON.parse(JSON.stringify(t)),id:id()})),branchOf:{sessionId:original.id,turnId:turn.id}};state.sessions.unshift(session);state.activeId=session.id;state.draft='';closeAnswerMenu();persist();navigate('chat');toast('已创建独立会话分支。');return true;}
  if(act==='answer-to-project'&&turn){closeAnswerMenu();showDialog('添加到项目来源',state.projects.length?`<form class="dialog-form" id="answer-source-form" data-turn="${esc(turn.id)}"><label class="form-label" for="answer-project">目标项目</label><select class="field" id="answer-project">${state.projects.map(p=>`<option value="${esc(p.id)}" ${currentSession()?.projectId===p.id?'selected':''}>${esc(p.name)}</option>`).join('')}</select><p class="dialog-note">保存这条本地问答快照，不写入知识库。</p><button class="primary" type="submit">添加来源</button></form>`:'<p class="dialog-note">请先在侧栏创建一个项目，再添加这条回答。</p>');return true;}
  return false;
}
document.addEventListener('submit',event=>{if(event.target.id==='answer-feedback-form'){event.preventDefault();const turn=findTurn(event.target.dataset.turn);if(turn){turn.feedback={verdict:'down',reason:$('#feedback-reason').value,comment:$('#feedback-expected').value,at:Date.now()};persist();closeDialog();refreshChatOnly();toast('差评反馈已保存到本浏览器。');}}if(event.target.id==='answer-source-form'){event.preventDefault();const turn=findTurn(event.target.dataset.turn),project=state.projects.find(p=>p.id===$('#answer-project').value);if(turn&&project){project.sources||=[];project.sources.push({id:id(),title:turn.question,question:turn.question,answer:turn.answer||'',evidence:turn.evidence||[],addedAt:Date.now()});persist();closeDialog();toast('已添加到「'+project.name+'」的本地来源。');}}});
document.addEventListener('change',event=>{if(event.target.name==='answer-mode'){state.answerMode=event.target.value;persist();$('.model-trigger').innerHTML=`GLM-4-Flash <span>· ${state.answerMode==='evidence'?'证据契约':'自由文本'}</span>${icon('chevron')}`;}if(event.target.id==='allow-time-derivation'){state.allowTimeDerivation=event.target.checked;persist();}});
document.addEventListener('pointerdown',event=>{if($('#answer-menu')&&!event.target.closest('#answer-menu')&&!event.target.closest('[data-action="answer-more"]'))closeAnswerMenu();if($('#model-menu')&&!event.target.closest('.composer'))$('#model-menu').hidden=true;});
document.addEventListener('keydown',event=>{if(event.key==='Escape'){if($('#answer-menu')){closeAnswerMenu();event.preventDefault();return;}const model=$('#model-menu');if(model&&!model.hidden){model.hidden=true;event.preventDefault();return;}if(chatUi.drawer&&!$('#dialog').open){closeInspector();event.preventDefault();}}const menu=$('#answer-menu');if(menu&&['ArrowDown','ArrowUp','Home','End'].includes(event.key)){event.preventDefault();const items=[...menu.querySelectorAll('button')],at=items.indexOf(document.activeElement);const next=event.key==='Home'?0:event.key==='End'?items.length-1:event.key==='ArrowDown'?(at+1)%items.length:(at-1+items.length)%items.length;items[next]?.focus();}});
window.addEventListener('resize',closeAnswerMenu);
