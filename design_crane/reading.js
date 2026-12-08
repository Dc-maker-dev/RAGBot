// Reading interactions shared by chat, citations and the right workspace.
function beijingTime(value){
  if(!value)return '';
  const english=state.preferences?.language==='en';
  return new Intl.DateTimeFormat(english?'en-GB':'zh-CN',{timeZone:'Asia/Shanghai',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false}).format(new Date(value))+(english?' · Beijing time':' · 北京时间');
}
function displayFileName(name){
  // 建库时 PDF/DOCX 会临时转成 .txt；给用户看的时候还原成上传的文件名。
  return String(name||'').replace(/\.(pdf|docx|doc)\.txt$/i,'.$1');
}
function cleanDocumentText(text){
  // 解析时注入的 Markdown 章节标记不该出现在原文阅读里。
  const CRLF=String.fromCharCode(13,10), NL=String.fromCharCode(10);
  return String(text||'').replace(/^#{1,6}[ 	]*/gm,'').split(CRLF).join(NL).split(NL+NL+NL).join(NL+NL);
}
function sourceName(source){
  if(source.fileName)return displayFileName(source.fileName);
  const suffix=' · '+(source.source||'').replace(/^本地知识库 · /,'');
  const file=source.file?.endsWith(suffix)?source.file.slice(0,-suffix.length):(source.file||'');
  return displayFileName(file);
}
function textSimilarity(left,right){
  const clean=value=>String(value).toLowerCase().replace(/[^\p{L}\p{N}]/gu,'');
  left=clean(left);right=clean(right);if(!left||!right)return 0;
  const grams=value=>new Set(Array.from({length:Math.max(0,value.length-1)},(_,i)=>value.slice(i,i+2)));
  const a=grams(left),b=grams(right);let common=0;for(const x of a)if(b.has(x))common++;
  return common/Math.max(1,Math.min(a.size,b.size));
}
function citedAnswerText(turn){
  let value=String(turn.answer||'');const evidence=turn.evidence||[];
  // 旧缓存/模型抄回来的参考资料抬头，不进正文（2026-12-08）
  value=value.replace(/^\s*\d+\s*出自《[^》]+》(?:\s*（[^）]*）)?(?:\s*【[^】]*】)?\s*$/gm,'');
  const token=index=>'\uE000cite:'+index+'\uE001';
  value=value.replace(/【\s*出\s*处\s*[：:][^】]*】/g,(mark,offset)=>{
    const name=mark.match(/《([^》]+)》/)?.[1];if(!name)return '';
    const matches=evidence.map((source,index)=>({source,index})).filter(row=>sourceName(row.source)===name||sourceName(row.source).replace(/\.[^.]+$/,'')===name.replace(/\.[^.]+$/,''));
    const context=value.slice(Math.max(0,offset-600),offset);
    matches.sort((a,b)=>textSimilarity(context,b.source.text)-textSimilarity(context,a.source.text));
    return matches.length?token(matches[0].index):'';
  });
  // 编号超出证据范围时宁可去掉，也不要在正文里留一个查不到的号码
  value=value.replace(/\[(\d{1,2})\]|【(\d{1,2})】/g,(match,a,b)=>{const index=Number(a||b)-1;return index>=0&&index<evidence.length?token(index):'';});
  return value;
}
// 一行里堆了三四个【1】【2】【3】时只留前两个，其余收进「…」，点「…」再展开。
// 参考 NotebookLM：引用少的时候一眼看完，多的时候先收起来（2026-12-08）。
function groupCitations(block){
  let run=[];
  const flush=()=>{
    if(run.length<3){run=[];return;}
    const group=document.createElement('span');group.className='citation-group';
    run[0].before(group);
    run.forEach((button,index)=>{if(index)button.classList.add('citation-extra');group.appendChild(button);});
    const more=document.createElement('button');
    more.type='button';more.className='citation-more';more.dataset.action='toggle-citations';
    more.setAttribute('aria-label','展开其余引用');more.setAttribute('aria-expanded','false');more.textContent='…';
    group.appendChild(more);run=[];
  };
  for(const node of Array.from(block.childNodes)){
    if(node.nodeType===1&&node.classList&&node.classList.contains('citation-number')){run.push(node);continue;}
    if(node.nodeType===3&&/^[\s、,，;；·]*$/.test(node.textContent))continue;
    flush();
  }
  flush();
}
function renderCitedAnswer(turn){
  const template=document.createElement('template');template.innerHTML=markdown(citedAnswerText(turn));
  for(const paragraph of template.content.querySelectorAll('p'))if(!paragraph.textContent.replace(/\uE000cite:\d+\uE001/g,'').replace(/^(?:引用来源|参考资料|参考文献|出处|来源)[：:]?/,'').replace(/[\s,，、；;：:。.!！]+/g,''))paragraph.remove();
  const walk=document.createTreeWalker(template.content,NodeFilter.SHOW_TEXT),nodes=[];let node;
  while((node=walk.nextNode()))if(!node.parentElement?.closest('pre,code,a'))nodes.push(node);
  for(const textNode of nodes){
    const pattern=/\uE000cite:(\d+)\uE001/g;let match,last=0,changed=false;const fragment=document.createDocumentFragment();
    while((match=pattern.exec(textNode.textContent))){fragment.append(document.createTextNode(textNode.textContent.slice(last,match.index)));const button=document.createElement('template');button.innerHTML=citationButton(turn,Number(match[1]));fragment.append(button.content);last=pattern.lastIndex;changed=true;}
    if(changed){fragment.append(document.createTextNode(textNode.textContent.slice(last)));textNode.replaceWith(fragment);}
  }
  // 同一段里同一个来源只留一次：模型常在一个段落里给每句话都标【2】，
  // 渲染成 ②②② 很吵，读者也分不清是几条不同依据（2026-12-07）。
  for(const block of template.content.querySelectorAll('p,li,blockquote,td')){
    const seen=new Set();
    for(const button of block.querySelectorAll('.citation-number')){
      const ref=button.getAttribute('data-ref');
      if(seen.has(ref))button.remove();else seen.add(ref);
    }
    groupCitations(block);
  }
  return template.innerHTML;
}
if(typeof document!=='undefined')document.addEventListener('click',event=>{
  const more=event.target.closest('.citation-more');if(!more)return;
  event.preventDefault();event.stopPropagation();
  const group=more.closest('.citation-group');if(!group)return;
  group.classList.toggle('open');
  more.setAttribute('aria-expanded',String(group.classList.contains('open')));
});
function readableAnswer(turn){return citedAnswerText(turn).replace(/\uE000cite:(\d+)\uE001/g,(_,index)=>'['+(Number(index)+1)+']');}

function readingPreferences(){try{return JSON.parse(localStorage.getItem('ragbot-reading-'+(studio.owner||'guest'))||'{}');}catch{return {};}}
function rememberQuestionChoice(choice){const data=readingPreferences();data[choice.intent]=(data[choice.intent]||0)+1;try{localStorage.setItem('ragbot-reading-'+(studio.owner||'guest'),JSON.stringify(data));}catch{}}
function adaptiveQuestions(turn){
  if(turn.refused||turn.stopped)return[];   // 拒答/用户停止时不再编后续问题（2026-12-06）
  const english=state.preferences?.language==='en';
  const model=turn.modelSuggestions?.[english?'en':'zh'];
  if(Array.isArray(model)&&model.length>=2){turn.recommendations=model.slice(0,2).map((text,index)=>({text,intent:turn.modelSuggestions.intents?.[index]||'explore'}));return turn.recommendations;}
  const scope=(turn.kbIds||[]).map(key=>state.kbList?.find(kb=>kb.kb_id===key)).filter(Boolean);
  const preferred=readingPreferences(),already=new Set((currentSession()?.turns||[]).filter(row=>row!==turn).flatMap(row=>(row.recommendations||[]).map(item=>item.text)));
  const libraryQuestions=(studio.overview?.items||[]).filter(item=>turn.kbIds?.includes(item.kb_id)).flatMap(item=>(item[english?'questions_en':'questions']||[]).map(text=>{const intent=/人物|性格|独立|character|independence/i.test(text)?'character':/情节|故事|成长|story|development/i.test(text)?'development':/比较|不同|compare|difference/i.test(text)?'compare':'explore';return {text,intent,score:textSimilarity(turn.question+' '+turn.answer,text)+(preferred[intent]||0)*.15-(already.has(text)?.7:0)};})).filter(item=>textSimilarity(turn.question,item.text)<.85).sort((a,b)=>b.score-a.score);
  if(libraryQuestions.length>=2){turn.recommendations=libraryQuestions.slice(0,2);return turn.recommendations;}
  const profile=scope[0]?.profile||'',title=(scope[0]?.name||'所选资料').replace(/（[^）]*）/g,'').replace(/库$/,'');
  const topic=turn.question.replace(/[?？。！!]+$/,'').replace(/^(请|能否|可以|帮我|告诉我|介绍一下|分析一下|分析|介绍)+/,'').replace(/是什么关系$/,'的关系').replace(/^(How (?:do I|does|do|can I)|What (?:is|are)|Why (?:does|do)|Can you)\s+/i,'').replace(/(?:是什么|有什么区别|有哪些|怎么样|为什么|如何|多少|多久|是什么样的)$/,'').slice(0,40);
  const catalog={
    literary:[['evidence',`${topic}在《${title.replace(/[《》]/g,'')}》中有哪些具体情节依据？`,`Which passages in ${title} support the answer about “${topic}”?`],['development',`${topic}如何影响故事后续的发展？`,`How does “${topic}” affect the later story?`],['character',`从${topic}可以看出人物怎样的性格和选择？`,`What character traits and choices are revealed by “${topic}”?`],['compare',`关于${topic}，不同人物的立场有什么差异？`,`How do the characters differ in their views on “${topic}”?`]],
    policy_notice:[['conditions',`${topic}有哪些适用条件和例外？`,`What conditions and exceptions apply to “${topic}”?`],['compare',`关于${topic}，所选资料中不同地区或年份有哪些差异？`,`How does “${topic}” differ across the regions or years in these sources?`],['action',`办理${topic}相关事项，需要哪些材料和时间节点？`,`Which documents and deadlines matter for “${topic}”?`],['evidence',`请对照原文，逐条核对${topic}的相关规定。`,`Check the original provisions about “${topic}” one by one.`]],
    legal_contract:[['conditions',`${topic}适用于哪些情形，有没有例外条款？`,`When does “${topic}” apply, and what exceptions are stated?`],['action',`${topic}涉及哪些权利、义务和办理步骤？`,`What rights, duties and procedures are involved in “${topic}”?`],['compare',`资料中与${topic}相关的条款如何相互衔接？`,`How do the source clauses about “${topic}” relate to each other?`]],
    technical_doc:[['example',`能根据资料给出${topic}的具体使用示例吗？`,`Can you give a source-based example of “${topic}”?`],['conditions',`${topic}有哪些使用限制和常见问题？`,`What limitations and common issues apply to “${topic}”?`],['compare',`${topic}与资料中的相关方案有什么区别？`,`How does “${topic}” compare with related approaches in these sources?`]],
    tabular:[['compare',`${topic}在不同年份或地区有什么变化？`,`How does “${topic}” vary across years or locations?`],['evidence',`请说明${topic}的数据口径、单位与来源。`,`What definitions, units and sources apply to “${topic}”?`],['conditions',`分析${topic}时需要注意哪些数据限制？`,`What data limitations matter when analysing “${topic}”?`]],
    textbook:[['example',`可以用资料中的例子解释${topic}吗？`,`Can you explain “${topic}” using examples from the sources?`],['compare',`${topic}与资料中的相关概念有什么联系？`,`How does “${topic}” relate to other concepts in the sources?`],['evidence',`请梳理${topic}的核心论点和论证顺序。`,`Outline the main arguments and reasoning about “${topic}”.`]],
    academic_paper:[['evidence',`论文关于${topic}的主要结论和证据是什么？`,`What are the paper's main findings and evidence on “${topic}”?`],['conditions',`论文用什么方法和数据研究${topic}？`,`Which methods and data does the paper use to study “${topic}”?`],['compare',`论文对${topic}在不同人群或地区的估计有什么差异？`,`How do the paper's estimates of “${topic}” differ across populations or regions?`],['action',`根据论文，${topic}有哪些局限和后续研究方向？`,`What limitations and future directions does the paper note for “${topic}”?`]]
  };
  const options=catalog[profile]||catalog.technical_doc,prefs=readingPreferences(),index=currentSession()?.turns.indexOf(turn)||0;
  const previous=new Set((currentSession()?.turns||[]).filter(row=>row!==turn).flatMap(row=>(row.recommendations||[]).map(q=>q.intent)));
  const history=(currentSession()?.turns||[]).slice(-8).map(row=>row.question).join(' ');
  const interest={compare:/区别|比较|对比|compare|difference/i.test(history),example:/举例|例子|示例|example/i.test(history),conditions:/限制|条件|例外|limit|condition/i.test(history),evidence:/出处|依据|原文|证据|source|evidence/i.test(history),character:/性格|人物|动机|character/i.test(history),development:/情节|后续|发展|story/i.test(history)};
  const ranked=options.map((row,i)=>({intent:row[0],text:english?row[2]:row[1],score:(prefs[row[0]]||0)*2+(interest[row[0]]?1.2:0)+((i+index)%options.length)*.3-(previous.has(row[0])?.5:0)})).sort((a,b)=>b.score-a.score).slice(0,2);
  turn.recommendations=ranked;return ranked;
}

function applyRightDock(animate=false){
  const elements=['.conversation','.chat-compose','.kb-overview-strip'].map(selector=>document.querySelector(selector)).filter(Boolean);
  const before=elements.map(node=>node.getBoundingClientRect().left);
  document.body.classList.toggle('right-dock-closed',!!state.preferences.rightClosed);
  const dock=document.querySelector('#studio-dock');if(dock){dock.inert=!!state.preferences.rightClosed;dock.setAttribute('aria-hidden',String(!!state.preferences.rightClosed));}
  if(animate&&!matchMedia('(prefers-reduced-motion: reduce)').matches)elements.forEach((node,index)=>{const distance=before[index]-node.getBoundingClientRect().left;if(distance)node.animate([{transform:`translateX(${distance}px)`},{transform:'translateX(0)'}],{duration:300,easing:'cubic-bezier(.22,.68,.16,1)'});});
  const expanded=!!studio.panel||(innerWidth>=1440&&!state.preferences.rightClosed);
  const button=document.querySelector('[data-action="toggle-right-dock"]');if(button){button.setAttribute('aria-expanded',String(expanded));button.setAttribute('aria-label',expanded?'收起资料侧栏':'展开资料侧栏');}
}
function selectedLibraryLabels(){
  const area=document.querySelector('.composer-left');if(!area)return;
  let labels=area.querySelector('.selected-libraries');if(!labels){labels=document.createElement('div');labels.className='selected-libraries';labels.setAttribute('translate','no');area.append(labels);}
  const selected=kbIds().map(key=>state.kbList?.find(kb=>kb.kb_id===key)?.name||key);
  labels.innerHTML=selected.length?selected.map(name=>`<span title="${esc(name)}">${esc(name)}</span>`).join(''):`<span>${state.preferences.language==='en'?'Choose sources':'尚未选择资料'}</span>`;
}
function chatTurnMarkup(turn){
  return `<article class="turn" id="turn-${esc(turn.id)}" data-turn="${esc(turn.id)}"><div class="user-question-group"><div class="user-turn" translate="no">${esc(turn.question)}</div></div><div class="assistant-turn"><img src="assets/feather-mark.webp" alt="羽毛"><div class="assistant-body">${turn.pending?thinkingMarkup(turn):`<div class="assistant-answer">${renderParagraphs(turn)}</div>`}${answerActions(turn)}</div></div></article>`;
}
function updateChatTurn(turn){
  const node=document.getElementById('turn-'+turn.id);if(!node)return;
  const body=node.querySelector('.assistant-body');body.innerHTML=turn.pending?thinkingMarkup(turn):`<div class="assistant-answer">${renderParagraphs(turn)}</div>`+answerActions(turn);
  if(!turn.pending&&!matchMedia('(prefers-reduced-motion: reduce)').matches)body.animate([{opacity:.45},{opacity:1}],{duration:180,easing:'ease-out'});
  if(studio.followTail){const scroll=document.querySelector('#conversation-scroll');scroll.scrollTop=scroll.scrollHeight;}
}
function appendChatTurn(turn){
  const conversation=document.querySelector('#conversation-scroll .conversation');
  if(!conversation){renderChat();decorateProductNav();}else{conversation.insertAdjacentHTML('beforeend',chatTurnMarkup(turn));const outline=document.querySelector('.thread-outline');if(outline)outline.insertAdjacentHTML('beforeend',`<button class="outline-tick" data-action="jump-turn" data-id="${esc(turn.id)}" aria-label="跳转到最新问题"></button>`);}
  const input=document.querySelector('#question');if(input){input.value='';input.style.height='';}document.querySelector('#send-button').disabled=true;
  document.querySelector('#kb-menu')?.setAttribute('hidden','');
  studio.followTail=true;const scroll=document.querySelector('#conversation-scroll');scroll.scrollTop=scroll.scrollHeight;
  const heading=document.querySelector('.current-thread strong');if(heading)heading.textContent=currentSession()?.title||'';
  renderSidebar();chatUi.renderedTurns.add(turn.id);
}
window.addEventListener('resize',()=>{if(typeof studio!=='undefined')applyRightDock();});
