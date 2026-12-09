// Local search and preferences for the static preview.
const toolsUi={settingsSection:'home',searchReturn:null,profileDraft:null,avatarRequest:0,avatarBusy:false};
function initializePreferences(){
  state.preferences={name:'本地用户',appearance:'light',...saved.preferences};
  if(!/^data:image\/(png|jpeg|webp);base64,[A-Za-z0-9+/=]+$/.test(state.preferences.avatar||''))state.preferences.avatar='';
  if(!['light','dark','system'].includes(state.preferences.appearance))state.preferences.appearance='light';
  if(!['glm-4-flash','glm-4-air'].includes(state.preferences.model))state.preferences.model='glm-4-flash';
  if(!['auto','always','off'].includes(state.preferences.taskPolicy))state.preferences.taskPolicy='auto';
  if(!['small','standard','large'].includes(state.preferences.readingSize))state.preferences.readingSize='standard';
  applyAppearance();
  applyReadingSize();
  matchMedia('(prefers-color-scheme: dark)').addEventListener('change',()=>{if(state.preferences.appearance==='system')applyAppearance();});
}
function applyAppearance(){
  const choice=state.preferences.appearance;
  document.documentElement.dataset.theme=choice==='system'?(matchMedia('(prefers-color-scheme: dark)').matches?'dark':'light'):choice;
}
function applyReadingSize(){
  const size=['small','standard','large'].includes(state.preferences.readingSize)?state.preferences.readingSize:'standard';
  document.documentElement.dataset.readingSize=size;
}
function closeSearch(restoreFocus=false){
  $('#answer-search-panel')?.remove();
  $('[data-action="open-answer-search"]')?.setAttribute('aria-expanded','false');
  if(restoreFocus)toolsUi.searchReturn?.focus();
}
function openAnswerSearch(button){
  if($('#answer-search-panel')){closeSearch(true);return;}
  closeInspector(true);closeAnswerMenu();closeSessionMenu(false);$('#reference-menu')?.removeAttribute('open');
  toolsUi.searchReturn=button;button.setAttribute('aria-expanded','true');
  const panel=document.createElement('section');panel.id='answer-search-panel';panel.className='answer-search-panel';panel.setAttribute('role','dialog');panel.setAttribute('aria-label','搜索聊天回答');
  panel.innerHTML=`<div class="search-panel-head">${icon('search')}<input id="answer-search-input" aria-label="搜索问题或回答" placeholder="搜索问题或回答…" maxlength="200"><button class="icon-button" data-action="close-answer-search" aria-label="关闭搜索">${icon('close')}</button></div><div class="search-panel-meta"><span>当前浏览器的聊天</span><label><input id="search-include-archive" type="checkbox">包含归档</label></div><div id="answer-search-results" class="answer-search-results"></div><footer class="search-panel-foot"><span>↑ ↓ 选择 · Enter 打开</span><span>Esc 关闭</span></footer>`;
  document.body.append(panel);updateAnswerSearch();$('#answer-search-input').focus();
}
function searchExcerpt(text,query){
  const value=String(text||'').replace(/\s+/g,' '),at=value.toLocaleLowerCase().indexOf(query.toLocaleLowerCase());
  const start=at<0?0:Math.max(0,at-24),snippet=value.slice(start,start+120);
  return (start?'…':'')+snippet+(value.length>start+120?'…':'');
}
function markSearch(text,query){
  if(!query)return esc(text);let result='',rest=text;const lower=query.toLocaleLowerCase();
  while(rest){const at=rest.toLocaleLowerCase().indexOf(lower);if(at<0){result+=esc(rest);break;}result+=esc(rest.slice(0,at))+'<mark>'+esc(rest.slice(at,at+query.length))+'</mark>';rest=rest.slice(at+query.length);}
  return result;
}
function updateAnswerSearch(){
  const input=$('#answer-search-input');if(!input)return;
  const query=input.value.trim(),terms=query.toLocaleLowerCase().split(/\s+/).filter(Boolean),includeArchive=$('#search-include-archive').checked;
  const rows=[];
  for(const session of state.sessions){if(session.archived&&!includeArchive)continue;for(const turn of session.turns){const haystack=(session.title+' '+turn.question+' '+(turn.answer||'')).toLocaleLowerCase();if(terms.every(term=>haystack.includes(term)))rows.push({session,turn});}}
  $('#answer-search-results').innerHTML=rows.length?`<div class="search-result-count">${query?'找到 '+rows.length+' 条相关问答':'最近问答'}</div>${rows.slice(0,40).map(({session,turn})=>`<button class="answer-search-result" data-action="open-search-answer" data-session="${esc(session.id)}" data-turn="${esc(turn.id)}"><span class="search-result-title">${icon('chat')}<strong>${markSearch(turn.question,query)}</strong>${session.archived?'<small>已归档</small>':''}</span><span class="search-result-excerpt">${markSearch(searchExcerpt(turn.answer||'暂无回答',query),query)}</span><small>${esc(session.title)}</small></button>`).join('')}${rows.length>40?'<p class="search-empty">仅显示前 40 条，请输入更多关键词。</p>':''}`:'<div class="search-empty">没有找到相关问答<br><small>试试其他关键词，或勾选包含归档。</small></div>';
}
function settingsRow(action,label,glyph,detail=''){
  return `<button class="settings-row" data-action="${action}">${icon(glyph)}<span>${label}</span>${detail?`<small>${esc(detail)}</small>`:''}${icon('chevron')}</button>`;
}
function appearanceOptions(){return `<div class="appearance-options" role="group" aria-label="外观模式">${[['light','浅色'],['dark','深色'],['system','跟随系统']].map(([value,label])=>`<button class="appearance-choice ${state.preferences.appearance===value?'selected':''}" data-action="set-appearance" data-value="${value}" aria-pressed="${state.preferences.appearance===value}"><span class="theme-swatch theme-${value}"><i></i><i></i><b></b></span><span>${label}</span></button>`).join('')}</div>`;}
function avatarMarkup(avatar=state.preferences.avatar,name=state.preferences.name){return avatar?`<img src="${esc(avatar)}" alt="">`:esc(Array.from(name||'R')[0]);}
function syncProfileAvatar(){const avatar=$('.profile-avatar');if(avatar)avatar.innerHTML=avatarMarkup();}
function profileEditorMarkup(){
  const draft=toolsUi.profileDraft;
  return `<form id="local-profile-form" class="dialog-form"><div class="avatar-editor"><span class="settings-avatar avatar-preview" aria-label="头像预览">${avatarMarkup(draft.avatar,draft.name)}</span><button class="outline-button" type="button" data-action="choose-avatar" title="JPG、PNG 或 WebP，最大 5 MB">编辑照片</button><button class="text-button" type="button" data-action="remove-avatar" ${draft.avatar?'':'hidden'}>移除头像</button></div><input id="profile-avatar-input" type="file" accept="image/jpeg,image/png,image/webp" hidden><p id="avatar-status" role="status" class="avatar-status"></p><div class="profile-nickname"><label for="local-profile-name">昵称</label><input id="local-profile-name" maxlength="30" required value="${esc(draft.name)}" autocomplete="nickname"></div></form>`;
}
async function selectProfileAvatar(file){
  if(!file)return;
  const status=$('#avatar-status');
  if(!['image/jpeg','image/png','image/webp'].includes(file.type)){status.textContent='请选择 JPG、PNG 或 WebP 图片。';return;}
  if(file.size>5*1024*1024){status.textContent='图片大于 5 MB，请选择较小的图片。';return;}
  const request=++toolsUi.avatarRequest;toolsUi.avatarBusy=true;status.textContent='正在准备头像…';$('#save-profile').disabled=true;
  const url=URL.createObjectURL(file);
  try{
    const image=new Image();image.src=url;await image.decode();
    if(request!==toolsUi.avatarRequest||toolsUi.settingsSection!=='profile'||!$('#dialog').open)return;
    const size=Math.min(384,image.naturalWidth,image.naturalHeight),canvas=document.createElement('canvas');canvas.width=size;canvas.height=size;
    const side=Math.min(image.naturalWidth,image.naturalHeight);canvas.getContext('2d').drawImage(image,(image.naturalWidth-side)/2,(image.naturalHeight-side)/2,side,side,0,0,size,size);
    toolsUi.profileDraft.avatar=canvas.toDataURL('image/webp',.86);
    $('.avatar-preview').innerHTML=avatarMarkup(toolsUi.profileDraft.avatar,toolsUi.profileDraft.name);$('[data-action="remove-avatar"]').hidden=false;status.textContent='预览已更新，点击右上角勾选保存。';
  }catch{if(request===toolsUi.avatarRequest&&toolsUi.settingsSection==='profile'&&$('#avatar-status'))$('#avatar-status').textContent='图片无法读取，请换一张图片。';}
  finally{URL.revokeObjectURL(url);if(request===toolsUi.avatarRequest){toolsUi.avatarBusy=false;const save=$('#save-profile');if(save)save.disabled=false;}}
}
function openSettings(section='home'){
  closeSearch();closeAnswerMenu();closeSessionMenu(false);closeInspector(true);
  if(section==='profile'&&toolsUi.settingsSection!=='profile'){toolsUi.profileDraft={name:state.preferences.name,avatar:state.preferences.avatar};toolsUi.avatarBusy=false;}
  if(section!=='profile'){toolsUi.avatarRequest++;toolsUi.avatarBusy=false;}
  toolsUi.settingsSection=section;
  const name=state.preferences.name,archived=state.sessions.filter(s=>s.archived);
  let body='';
  if(section==='home')body=`<div class="settings-account"><span class="settings-avatar">${esc(name.slice(0,1))}</span><div><strong>${esc(name)}</strong><small>本地工作空间 · 前端预览</small></div></div><h3 class="settings-group-title">账号</h3><div class="settings-group">${settingsRow('settings-account','账号与安全','shield', state.authUser?state.authUser.email:'未登录')}${settingsRow('settings-tools','工具清单','layout', (state.tools&&state.tools.length)?state.tools.length+' 个工具':'')}</div><h3 class="settings-group-title">工作空间</h3><div class="settings-group">${settingsRow('settings-profile','个人资料','edit')}${settingsRow('settings-archives','已归档聊天','archive',archived.length+' 个会话')}${settingsRow('settings-data','数据与隐私','shield','本地保存')}</div><h3 class="settings-group-title">应用</h3><div class="settings-group">${settingsRow('settings-answer','问答偏好','chat','GLM-4-Flash')}${settingsRow('settings-voice','语音输入','mic')}</div><h3 class="settings-group-title">外观</h3><div class="settings-group appearance-group">${appearanceOptions()}</div><p class="settings-caption">循着自己的节奏，整理知识，继续探索。</p>`;
  if(section==='archives')body=`<p class="settings-section-note">归档的会话保留完整问答，恢复后会回到原来的项目或最近会话。</p><div class="archive-settings-list">${archived.length?archived.map(s=>`<div class="archive-settings-row"><button data-action="open-archived-chat" data-id="${esc(s.id)}">${icon('chat')}<span><strong>${esc(s.title)}</strong><small>${s.turns.length} 轮问答${s.locked?' · 只读锁定':''}</small></span></button><button class="restore-chat" data-action="restore-archived-chat" data-id="${esc(s.id)}">${icon('reset')}恢复</button></div>`).join(''):'<div class="settings-empty">'+icon('archive')+'<p>还没有已归档聊天</p><small>会话菜单中的「归档」会将聊天保存在这里。</small></div>'}</div>`;
  if(section==='profile')body=profileEditorMarkup();
  if(section==='data')body=`<div class="settings-group"><div class="settings-info-row"><span>会话存储</span><strong>当前浏览器</strong></div><div class="settings-info-row"><span>云端同步</span><strong>未接入</strong></div><div class="settings-info-row"><span>文档上传</span><strong>仅文件名预览</strong></div></div><p class="settings-section-note">本地聊天、反馈和设置不上传后端。清除浏览器站点数据会移除这些本地内容。</p>`;
  if(section==='answer')body=`<div class="settings-group"><div class="settings-info-row"><span>模型配置</span><strong>glm-4-flash</strong></div><div class="settings-info-row"><span>默认资料范围</span><strong>全部地区 · 不限年度</strong></div></div><h3 class="settings-group-title">回答模式</h3><div class="settings-group settings-answer-modes">${[['free','自由文本','默认 · 快'],['evidence','证据契约','可核验 · 慢']].map(([mode,label,note])=>`<label><input type="radio" name="settings-answer-mode" value="${mode}" ${state.answerMode===mode?'checked':''}><span>${label}<small>${note}</small></span></label>`).join('')}</div><h3 class="settings-group-title">任务模式</h3><div class="settings-group"><label class="settings-info-row"><span>在问答里启用任务模式</span><input type="checkbox" id="settings-task-mode" ${state.taskMode?'checked':''}></label><label class="settings-info-row"><span>单次最多步数</span><select id="settings-task-steps" class="field" style="min-height:36px;max-width:120px">${[4,6,8,10].map(n=>`<option value="${n}" ${state.taskSteps===n?'selected':''}>${n} 步</option>`).join('')}</select></label></div><p class="settings-section-note">任务模式走「提议 → 门禁 → 执行」的多步循环，一定会在目标达成、连续无新证据、预算耗尽或危险步骤时停下；默认关闭。</p>`;
  if(section==='voice')body=`<div class="settings-group"><div class="settings-info-row"><span>识别语言</span><strong>中文</strong></div><div class="settings-info-row"><span>自动发送</span><strong>关闭</strong></div></div><p class="settings-section-note">点击输入框的麦克风，再主动开始识别。仅在需要时请求权限，识别文字先放入输入框；支持情况由浏览器决定。</p>`;
  if(section==='account')body=(typeof accountSettingsBody==='function')?accountSettingsBody():'<p class="settings-section-note">账号设置暂不可用。</p>';
  if(section==='tools')body=(typeof toolsSettingsBody==='function')?toolsSettingsBody():'<p class="settings-section-note">工具清单暂不可用。</p>';
  const titles={home:'设置',archives:'已归档聊天',profile:'个人资料',data:'数据与隐私',answer:'问答偏好',voice:'语音输入',account:'账号与安全',tools:'工具清单',api:'API 接入',language:'文字显示'};
  showDialog(titles[section],`<div class="settings-layout"><div class="settings-body">${body}</div></div>`);
  $('#dialog').classList.add('settings-dialog');
  $('#dialog .dialog-head').innerHTML=`${section!=='home'?`<button class="settings-header-back" data-action="settings-home" aria-label="返回设置">${icon('chevron')}设置</button>`:''}<h2 id="dialog-title">${titles[section]}</h2>${section==='profile'?`<button class="icon-button settings-save" id="save-profile" data-action="save-profile" aria-label="保存资料" title="保存资料">${icon('check')}</button>`:`<button class="icon-button" data-action="close-dialog" aria-label="关闭弹窗">${icon('close')}</button>`}`;
  $('#dialog-body').scrollTop=0;
  if(section==='home')$('.settings-account .settings-avatar').innerHTML=avatarMarkup();
}
function workspaceToolsAction(button){
  const act=button.dataset.action;
  if(act==='open-answer-search'){openAnswerSearch(button);return true;}
  if(act==='close-answer-search'){closeSearch(true);return true;}
  if(act==='open-search-answer'){
    const session=state.sessions.find(s=>s.id===button.dataset.session);if(!session)return true;
    closeSearch();state.activeId=session.id;state.draft='';persist();navigate('chat');
    const target=document.getElementById('turn-'+button.dataset.turn),area=$('#conversation-scroll');if(target&&area){area.scrollTop=target.offsetTop-20;target.classList.add('jump-highlight');}return true;
  }
  if(act==='open-settings'){openSettings();return true;}
  if(act==='save-profile'){$('#local-profile-form')?.requestSubmit();return true;}
  if(act==='choose-avatar'){$('#profile-avatar-input').click();return true;}
  if(act==='remove-avatar'){toolsUi.avatarRequest++;toolsUi.avatarBusy=false;toolsUi.profileDraft.avatar='';$('.avatar-preview').innerHTML=avatarMarkup('', $('#local-profile-name').value);button.hidden=true;$('#avatar-status').textContent='保存后移除头像。';$('#save-profile').disabled=false;return true;}
  const sections={'settings-home':'home','settings-profile':'profile','settings-archives':'archives','settings-data':'data','settings-answer':'answer','settings-api':'api','settings-voice':'voice','settings-account':'account','settings-tools':'tools'};
  if(sections[act]){openSettings(sections[act]);return true;}
  if(act==='set-appearance'){state.preferences.appearance=button.dataset.value;applyAppearance();persist();$('.appearance-options').outerHTML=appearanceOptions();return true;}
  if(act==='restore-archived-chat'){
    const session=state.sessions.find(s=>s.id===button.dataset.id);if(session){session.archived=false;const project=state.projects.find(p=>p.id===session.projectId);if(project)project.open=true;persist();renderSidebar();openSettings('archives');toast('已恢复到'+(project?'「'+project.name+'」':'最近会话')+'。');}return true;
  }
  if(act==='open-archived-chat'){state.activeId=button.dataset.id;state.draft='';persist();closeDialog();navigate('chat');return true;}
  if(act==='navigate'||act==='new-chat'||act==='open-session'||act==='open-project')closeSearch();
  return false;
}
document.addEventListener('input',event=>{if(event.target.id==='answer-search-input')updateAnswerSearch();});
document.addEventListener('change',event=>{if(event.target.id==='profile-avatar-input'){selectProfileAvatar(event.target.files?.[0]);event.target.value='';}if(event.target.id==='search-include-archive')updateAnswerSearch();if(event.target.name==='settings-answer-mode'){state.answerMode=event.target.value;persist();const trigger=$('.model-trigger');if(trigger)trigger.innerHTML=`GLM-4-Flash <span>· ${state.answerMode==='evidence'?'证据契约':'自由文本'}</span>${icon('chevron')}`;}});
document.addEventListener('submit',event=>{if(event.target.id==='local-profile-form'){event.preventDefault();const name=$('#local-profile-name').value.trim();if(!name||toolsUi.avatarBusy)return;const previous={...state.preferences};state.preferences.name=name;state.preferences.avatar=toolsUi.profileDraft.avatar;if(persist()===false){state.preferences=previous;return;}syncProfileAvatar();openSettings();toast('个人资料已保存。');}});
document.addEventListener('pointerdown',event=>{
  if(chatUi.drawer&&!event.target.closest('#answer-inspector,#studio-panel,#citation-preview')&&!event.target.closest('[data-action="open-evidence"],[data-action="toggle-right-dock"]'))closeInspector();
  if($('#answer-search-panel')&&!event.target.closest('#answer-search-panel')&&!event.target.closest('[data-action="open-answer-search"]'))closeSearch();
});
document.addEventListener('keydown',event=>{
  const panel=$('#answer-search-panel');if(!panel)return;
  if(event.key==='Escape'){event.preventDefault();closeSearch(true);return;}
  if(!['ArrowDown','ArrowUp','Enter'].includes(event.key))return;
  const rows=[...panel.querySelectorAll('.answer-search-result')],at=rows.indexOf(document.activeElement);if(!rows.length)return;
  if(event.key==='Enter'){if(event.target.id==='answer-search-input'){event.preventDefault();rows[0].click();}return;}
  event.preventDefault();rows[event.key==='ArrowDown'?(at+1)%rows.length:(at<=0?rows.length-1:at-1)]?.focus();
});
