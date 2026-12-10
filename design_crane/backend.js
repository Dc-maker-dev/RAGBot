// 真实后端接入（2026-11-26）
// 原 workspace.js 是纯前端预览：发送走固定样例、上传只记文件名。
// 这里在它之后加载，用同名函数覆盖（脚本里后声明的函数生效），DOM 结构与 class 保持原样。
state.kbId = state.kbId || '';
state.kbList = [];
state.backendOnline = false;
state.authUser = (window.RagbotApi && RagbotApi.authState().user) || null;
// T4：知识库从单选改多选。kbId 保留给上传/检索页当「当前库」，
// kbIds 才是问答时真正用的列表。
state.kbIds = Array.isArray(state.kbIds) ? state.kbIds : (state.kbId ? [state.kbId] : []);
// T6：回答风格档位（'' | brief | detailed | cited），存在浏览器里
try { state.answerStyle = localStorage.getItem('ragbot-crane-style') || ''; } catch { state.answerStyle = ''; }
// A2：任务模式（多步循环），默认关闭；预算步数也记在本地
try { state.taskMode = localStorage.getItem('ragbot-crane-task') === '1'; } catch { state.taskMode = false; }
try { state.taskSteps = Number(localStorage.getItem('ragbot-crane-task-steps')) || 8; } catch { state.taskSteps = 8; }
state.tools = null;

function kbIds() {
  return (state.kbIds && state.kbIds.length) ? state.kbIds : (state.kbId ? [state.kbId] : []);
}

function setKbIds(list) {
  state.kbIds = list.filter(Boolean);
  state.kbId = state.kbIds[0] || '';
}
function rememberSessionKb() {
  const session = typeof currentSession === 'function' ? currentSession() : null;
  if (session) { session.kbIds = kbIds().slice(); persist(); }
}

async function loadMe() {
  if (!window.RagbotApi || !RagbotApi.isLoggedIn()) return null;
  try { return (await RagbotApi.me()).user; } catch { return null; }
}

// 侧栏那行字：没登录说没登录，登录了说你是谁、今天还剩几次
function statusLine() {
  if (!state.backendOnline) return '后端未连接 · 演示模式';
  if (!state.authUser) return '未登录 · 点这里登录';
  const q = state.authUser.quota && state.authUser.quota.asks;
  const left = q ? (q.limit === 0 ? '不限' : `剩 ${q.remaining ?? 0} 次`) : '';
  return state.authUser.email + (left ? ` · ${left}` : '');
}

async function refreshMe() {
  if (!window.RagbotApi || !RagbotApi.isLoggedIn()) return;
  try {
    state.authUser = (await RagbotApi.me()).user;
  } catch (error) {
    if (error.status === 401) state.authUser = null;
  }
  const status = $('.sidebar-status');
  if (status) status.textContent = statusLine();
}

function kbName(kbId) {
  const kb = state.kbList.find(item => item.kb_id === kbId);
  return kb ? kb.name : '';
}

async function loadKbs() {
  if (!window.RagbotApi) return;
  const health = await RagbotApi.health();
  state.backendOnline = !!health;
  if (!state.backendOnline) return;
  state.authUser = await loadMe();
  if (!RagbotApi.isLoggedIn()) return;          // 没登录：知识库接口要 token，先别问
  try { state.kbList = (await RagbotApi.kbs()).kbs || []; } catch { state.kbList = []; }
  if (!state.kbId && state.kbList.length) {
    // 默认停在主线库（政策公告、块数最多），而不是按 id 排第一的红楼梦
    const main = state.kbList.filter(kb => kb.profile === 'policy_notice').sort((a, b) => b.chunks - a.chunks)[0];
    state.kbId = (main || state.kbList[0]).kb_id;
    state.kbIds = [state.kbId];
  }
}

function kbMenuMarkup() {
  if (!state.backendOnline) {
    return `<h3>选择知识库</h3><p class="menu-note">后端未连接 · 当前为演示回答</p><button type="button" data-action="navigate" data-page="materials">${icon('plus')}添加资料</button>`;
  }
  const chosen = kbIds();
  const items = state.kbList.map(kb => `<button type="button" class="demo-kb-choice ${chosen.includes(kb.kb_id) ? 'selected' : ''}" data-action="toggle-kb-choice" data-id="${esc(kb.kb_id)}" aria-pressed="${chosen.includes(kb.kb_id)}">${icon('library')}${esc(kb.name)}<span>${kb.chunks} 块</span>${chosen.includes(kb.kb_id) ? icon('check') : ''}</button>`).join('');
  return `<h3>选择知识库（可多选）</h3>${items || '<p class="menu-note">还没有知识库</p>'}<p class="menu-note">选多个库时各库分别检索再融合；回答依据里会标出库名。</p><button type="button" data-action="navigate" data-page="materials">${icon('plus')}添加资料</button>`;
}

function decorateChat() {
  const menu = $('#kb-menu');
  if (menu) menu.innerHTML = kbMenuMarkup();
  const status = $('.sidebar-status');
  if (status) {
    status.textContent = state.backendOnline ? statusLine() : '后端未连接 · 演示模式';
    if (state.backendOnline) {
      status.dataset.action = state.authUser ? 'account' : 'login';
      status.title = state.authUser ? '点击查看账号' : '点击登录';
    }
  }
  const trigger = $('.model-trigger');
  if (trigger) {
    const styleName = { brief: '简洁', detailed: '详细', cited: '带出处' }[state.answerStyle || ''] || '';
    trigger.innerHTML = `GLM-4-Flash <span>· ${state.answerMode === 'evidence' ? '证据契约' : '自由文本'}${styleName ? ' · ' + styleName : ''}</span>${icon('chevron')}`;
  }
  const note = $('.chat-footnote');
  if (note && !currentSession()?.locked && !currentSession()?.archived) {
    note.textContent = state.backendOnline ? '真实检索 · 回答带出处' : '界面演示 · 非真实检索结果';
  }
}

function fillRealTurn(turn, data) {
  const answer = data.answer || data.clarify || (data.mode === 'task' ? (data.stop_detail || '') : '');
  const parts = answer.split(/\n{2,}/).filter(part => part.trim());
  const count = Math.min(3, (data.evidence || []).length);
  const refs = Array.from({ length: count }, (_, index) => index + 1);
  const multiKb = (data.kb_ids || []).length > 1;
  turn.answer = answer;
  turn.demo = false;
  turn.clarify = data.clarify || '';
  turn.refused = !!data.refused;
  turn.grounded = data.grounded !== false;
  turn.commonSense = !!data.common_sense;
  turn.notice = data.notice || '';
  turn.explain = null;
  turn.style = data.style || '';
  turn.paragraphs = parts.length
    ? parts.map((text, index) => ({ text, refs: index === parts.length - 1 ? refs : [] }))
    : [{ text: answer, refs }];
  turn.evidence = (data.evidence || []).map(item => ({
    id: item.id,
    fileName: item.file || '',
    kbId: item.kb_id || data.kb_id || '',
    // 多库时把库名放进文件名，依据面板的切换器与标题都能看到是哪个库
    file: (item.file || '（未标注来源）') + (multiKb && item.kb_name ? ` · ${item.kb_name}` : ''),
    section: item.section || '',
    text: item.text || '', highlight: '',
    source: item.kb_name ? '本地知识库 · ' + item.kb_name : '本地知识库',
    charStart: item.char_start, charEnd: item.char_end, url: item.source_url || ''
  }));
  turn.metrics = {
    firstTokenMs: 0, totalMs: data.elapsed_ms || 0,
    candidates: null, hits: data.evidence_n || 0,
    evidenceCount: turn.evidence.length, tier: data.tier || '',
    cacheHit: !!data.cache_hit, strategy: data.reason || ''
  };
  turn.confidence = data.confidence || null;
  turn.table = data.table || null;
  turn.tables = data.tables || null;
  turn.turnId = data.turn_id || '';
  // A2 任务模式：把逐步 trace 和停止原因留在这一轮里，卡片上可直接展开
  turn.task = data.mode === 'task' ? {
    stop_reason: data.stop_reason || '',
    stop_detail: data.stop_detail || '',
    needs_human: !!data.needs_human,
    steps: Array.isArray(data.steps) ? data.steps : [],
    steps_done: data.steps_done || 0
  } : null;
  turn.kbIds = (data.kb_ids && data.kb_ids.length)
    ? data.kb_ids
    : (data.kb_id && data.kb_id !== 'default' ? [data.kb_id] : kbIds());
  turn.kbId = turn.kbIds.length > 1 ? turn.kbIds.join('+') : (turn.kbIds[0] || state.kbId || '');
}

// ---- T5 超范围解释通道：拒答之后的「用常识解释一下」 ----
// 这段输出不是资料答案：不进证据、不出引用、不计置信度；卡片与声明由前端写死。
function explainMarkup(turn) {
  if (!turn.explain) return '';
  if (turn.explain.pending) return '<div class="common-sense-card pending">正在生成常识补充…</div>';
  return `<div class="common-sense-card">
    <span class="common-sense-label">常识补充 · 非资料内容</span>
    <p>${esc(turn.explain.text || '').replace(/\n/g, '<br>')}</p>
    <p class="common-sense-note">以上是模型用一般常识作出的解释，不来自知识库，不作为回答依据，也没有出处。</p>
  </div>`;
}

// ---- A2 任务模式：把逐步 trace 和停止原因画在回答下面 ----
const TASK_STOP_LABELS = {
  success: '目标达成', no_progress: '无新增证据', budget: '预算耗尽',
  needs_human: '需要人工确认', plan_rejected: '计划被拒', error: '执行出错'
};

function taskMarkup(turn) {
  if (!turn.task) return '';
  const label = TASK_STOP_LABELS[turn.task.stop_reason] || turn.task.stop_reason || '已结束';
  const steps = (turn.task.steps || []).filter(step => step && step.step && step.step !== 'stop');
  const rows = steps.map(step => `<li><span>${esc(step.step)}</span><small>${esc(step.agent || '')}${step.ms != null ? ` · ${Math.round(step.ms)} ms` : ''} · ${step.ok ? '通过' : '失败'}${step.added_evidence ? ` · +${step.added_evidence} 证据` : ''}</small></li>`).join('');
  return `<div class="task-trace">
    <span class="task-badge">任务模式 · ${esc(label)}</span>
    <span class="task-steps-n">${turn.task.steps_done || steps.length} 步</span>
    ${rows ? `<details><summary>查看执行步骤</summary><ol>${rows}</ol></details>` : ''}
    ${turn.task.stop_detail ? `<p class="task-detail">${esc(turn.task.stop_detail)}</p>` : ''}
    ${turn.task.needs_human ? '<p class="task-detail warn">下一步需要人工确认，循环已停下。</p>' : ''}
  </div>`;
}

async function explainTurn(turn) {
  if (!window.RagbotApi || !state.backendOnline) { toast('后端未连接，无法生成常识补充。'); return; }
  turn.explain = { pending: true };
  refreshChatOnly();
  try {
    const data = await RagbotApi.explain(turn.question, turn.kbIds || kbIds());
    turn.explain = { text: data.answer || '', at: Date.now() };
    refreshMe();
  } catch (error) {
    turn.explain = null;
    if (error.status === 401) { toast('请先登录。'); auth('login'); }
    else if (error.status === 429) toast(error.message || '额度已用完或问得太快。');
    else toast('常识补充没生成出来：' + (error.message || '未知原因'));
  }
  persist();
  refreshChatOnly();
}

let liveTimer = null;
window.__ragbotLive = null;   // 当前这一次问答的取消控制器（两个发送路径共用）

function scheduleLive(turn) {
  // 流式片段来得很快：只更新正文节点和阶段文字，不整段重绘动作栏。
  if (liveTimer) return;
  liveTimer = setTimeout(() => {
    liveTimer = null;
    if (turn.pending && typeof updateLiveTurn === 'function') updateLiveTurn(turn);
    else if (typeof updateChatTurn === 'function') updateChatTurn(turn);
    const area = $('#conversation-scroll');
    if (area && studio.followTail) area.scrollTop = area.scrollHeight;
  }, 45);
}

async function sendQuestion() {
  if (currentSession()?.archived) { toast('请先取消归档，再继续对话。'); return; }
  if (currentSession()?.locked) { toast('此会话已设为本地只读，请先解锁。'); return; }
  const q = state.draft.trim();
  if (!q || !/[\p{L}\p{N}]/u.test(q)) { toast('请输入包含文字的问题。'); return; }
  if (q.length > 2000) { toast('问题请控制在 2000 字以内。'); return; }
  let session = currentSession();
  if (!session) { session = { id: id(), title: '新对话', projectId: null, turns: [] }; state.sessions.unshift(session); state.activeId = session.id; }
  if (!session.turns.length && session.title === '新对话') session.title = q.slice(0, 36);
  const turn = { id: id(), question: q, answer: '', pending: true, demo: false, createdAt: Date.now(), evidence: [], metrics: null, feedback: null, kbId: state.kbId || '', kbIds: kbIds(), taskMode: !!state.taskMode };
  session.turns.push(turn);
  state.draft = '';
  state.kbOpen = false;
  persist();
  renderWorkspace();
  const scroll = () => { const area = $('#conversation-scroll'); if (area) area.scrollTop = area.scrollHeight; };
  scroll();
  try {
    if (!window.RagbotApi) throw new Error('后端未连接');
    const ids = kbIds();
    const payload = Object.assign(
      Array.isArray(ids) ? { question: q, kb_ids: ids } : { question: q, kb_id: ids || '' },
      { style: state.answerStyle || '', model: state.preferences?.model || 'glm-4-flash', session_id: session.id },
      state.preferences?.taskPolicy === 'off' ? { auto_task: false } : {}
    );
    window.__ragbotLive = new AbortController();
    const signal = window.__ragbotLive.signal;
    const onStage = event => {
      turn.stage = event;
      turn.stageLabel = event.status === 'running'
        ? (event.label || '处理中') + '…'
        : (event.label || '处理中') + (event.detail ? ' · ' + event.detail : '');
      scheduleLive(turn);
    };
    const onToken = text => { turn.stream = (turn.stream || '') + text; scheduleLive(turn); };
    const data = await RagbotApi.askEvents(payload, onStage, !!state.taskMode, onToken, signal);
    turn.stage = null;
    fillRealTurn(turn, data);
    refreshMe();
  } catch (error) {
    if (error && error.name === 'AbortError') {
      // 用户点了停止：保留已经流出来的字，不要假装回答完成
      turn.pending = false;
      turn.stopped = true;
      if (!turn.answer) turn.answer = turn.stream || '';
      turn.stream = '';
      window.__ragbotLive = null;
      persist();
      renderWorkspace();
      return;
    }
    if (error.status === 401 || error.status === 429) {
      // 这两种不是「后端没连上」：不能用演示答案糊过去
      const session = currentSession();
      if (session) {
        const index = session.turns.indexOf(turn);
        if (index >= 0) session.turns.splice(index, 1);
      }
      turn.pending = false;
      persist();
      renderWorkspace();
      if (error.status === 401) { toast('请先登录，再提问。'); auth('login'); }
      else toast(error.message || '今日额度已用完。');
      return;
    }
    Object.assign(turn, makeDemoTurn(q), { id: turn.id, pending: false, demo: true, fallback: error.message || '后端未连接' });
    toast('后端未连接，已回退到演示回答。');
  } finally {
    window.__ragbotLive = null;
  }
  turn.pending = false;
  persist();
  renderWorkspace();
  scroll();
  $('#question')?.focus();
}

renderChat = function () { renderEnhancedChat(); decorateChat(); };

function fileRows() {
  if (!state.files.length) return '';
  return state.files.map((entry, index) => {
    const name = typeof entry === 'string' ? entry : entry.name;
    return `<div class="file-row">${icon('file')}<span>${esc(name)}</span><button class="icon-button" data-action="remove-file" data-index="${index}" aria-label="移除 ${esc(name)}">${icon('close')}</button></div>`;
  }).join('');
}

function fieldNote() {
  if (!state.backendOnline) return '后端未连接：可以继续预览，但不会真正入库';
  return '上传后会在后台建库，进度显示在下方';
}

function renderMaterials() {
  const mode = state.uploadMode;
  const kbOptions = state.kbList.map(kb => `<option value="${esc(kb.kb_id)}" ${state.kbId === kb.kb_id ? 'selected' : ''}>${esc(kb.name)}（${kb.chunks} 块）</option>`).join('');
  const libraryRows = state.kbList.length
    ? state.kbList.map(kb => `<tr><td>${esc(kb.name)}</td><td>${esc(kb.profile || '—')}</td><td>${kb.chunks}</td><td><button class="text-button" data-action="load-sources" data-id="${esc(kb.kb_id)}">管理来源</button></td></tr>`).join('')
    : '<tr><td colspan="4">暂无知识库</td></tr>';
  $('#main').innerHTML = `<div class="page-content"><div class="page-title"><h1>文档与知识库</h1></div>
  <section class="upload-section"><div class="section-heading"><h2>文档上传</h2><small>${state.backendOnline ? '已连接本地后端' : '后端未连接'}</small></div>
  <div class="upload-mode"><label class="mode-option"><input type="radio" name="upload-mode" value="new" ${mode === 'new' ? 'checked' : ''}>新建知识库</label><label class="mode-option"><input type="radio" name="upload-mode" value="append" ${mode === 'append' ? 'checked' : ''}>追加到已有库</label></div>
  <div class="upload-config">${mode === 'new' ? `<label><span class="form-label">知识库名称</span><input id="library-name" class="field" maxlength="60" placeholder="为这组资料命名" value="${esc(state.libraryName)}"></label>` : `<label><span class="form-label">目标知识库</span><select class="field" id="upload-kb">${kbOptions || '<option value="">暂无可用知识库</option>'}</select></label>`}
  ${mode === 'new' ? `<label><span class="form-label">文档类型</span><select class="field" id="upload-profile"><option value="auto" ${(state.uploadProfile||'auto')==='auto'?'selected':''}>自动识别</option><option value="policy_notice" ${state.uploadProfile==='policy_notice'?'selected':''}>政策公告</option><option value="legal_contract" ${state.uploadProfile==='legal_contract'?'selected':''}>法规合同</option><option value="literary" ${state.uploadProfile==='literary'?'selected':''}>文学</option><option value="technical_doc" ${state.uploadProfile==='technical_doc'?'selected':''}>技术文档</option><option value="textbook" ${state.uploadProfile==='textbook'?'selected':''}>教材</option><option value="academic_paper" ${state.uploadProfile==='academic_paper'?'selected':''}>学术论文</option></select></label>` : ''}</div>
  <input id="file-input" type="file" hidden multiple accept=".txt,.md,.csv,.pdf,.docx">
  <button class="dropzone" id="dropzone" data-action="choose-files">${icon('upload')}<strong>拖拽文档到这里，或选择文件</strong><small>支持 .txt / .md / .csv / .pdf / .docx，单个不超过 25MB</small></button>
  <div id="file-list">${fileRows()}</div>
  <div class="upload-actions"><small id="upload-note">${fieldNote()}</small><button class="primary" id="upload-start" ${state.files.length && state.backendOnline ? '' : 'disabled'}>开始上传</button></div>
  <div id="upload-jobs"></div></section>
  <section class="library-section"><div class="section-heading"><h2>知识库管理</h2><small>${state.kbList.length} 个库</small></div>
  <div class="table-wrap"><table><thead><tr><th>知识库</th><th>类型</th><th>文本块</th><th>操作</th></tr></thead><tbody id="library-rows">${libraryRows}</tbody></table></div>
  <div id="source-panel"></div></section></div>`;
}

function renderRetrieval() {
  const kbOptions = state.kbList.map(kb => `<option value="${esc(kb.kb_id)}" ${state.kbId === kb.kb_id ? 'selected' : ''}>${esc(kb.name)}</option>`).join('');
  $('#main').innerHTML = `<div class="page-content"><div class="page-title"><h1>检索工作区</h1></div>
  <textarea class="field tools-query" id="retrieval-query" placeholder="输入检索内容…" aria-label="检索内容" maxlength="2000"></textarea>
  <div class="tools-controls"><select class="field" id="retrieval-kb" aria-label="检索知识库">${kbOptions || '<option value="">暂无可用知识库</option>'}</select><button class="primary" id="retrieval-run">开始检索</button></div>
  <div id="retrieval-results" class="quiet-empty">${icon('search')}<p>输入问题后查看命中的片段</p></div></div>`;
}

async function runRetrieval() {
  const query = ($('#retrieval-query')?.value || '').trim();
  const kbId = $('#retrieval-kb')?.value || state.kbId;
  const box = $('#retrieval-results');
  if (!query) { toast('请先输入检索内容。'); return; }
  if (!state.backendOnline) { box.innerHTML = `<div class="quiet-empty">${icon('search')}<p>后端未连接，无法检索</p></div>`; return; }
  box.innerHTML = `<div class="quiet-empty">${icon('search')}<p>检索中…</p></div>`;
  try {
    const data = await RagbotApi.search(query, kbId, 8);
    box.innerHTML = (data.hits || []).map((hit, index) => `<article class="retrieval-hit"><header><strong>${index + 1}. ${esc(hit.file || '未标注来源')}</strong><span>${esc([hit.region, hit.year].filter(Boolean).join(' · '))}</span></header><p>${esc(hit.text || '')}</p></article>`).join('') || `<div class="quiet-empty">${icon('search')}<p>没有命中片段</p></div>`;
  } catch (error) {
    box.innerHTML = `<div class="quiet-empty">${icon('search')}<p>检索失败：${esc(error.message)}</p></div>`;
  }
}

function fileToBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(',')[1] || '');
    reader.onerror = () => reject(new Error('读取文件失败'));
    reader.readAsDataURL(file);
  });
}

async function uploadFiles() {
  if (!state.files.length) { toast('请先选择文件。'); return; }
  if (!state.backendOnline) { toast('后端未连接，无法上传。'); return; }
  const jobsBox = $('#upload-jobs');
  const mode = state.uploadMode;
  const kbId = $('#upload-kb')?.value || state.kbId;
  const kbNameInput = ($('#library-name')?.value || '').trim();
  const items = [...state.files];
  state.files = [];
  const list = $('#file-list');
  if (list) list.innerHTML = '';
  for (const item of items) {
    const file = item.file || item;
    const row = document.createElement('div');
    row.className = 'file-row';
    row.innerHTML = `${icon('file')}<span>${esc(file.name || '文件')}</span><small class="job-state">已提交，处理中…</small>`;
    jobsBox.append(row);
    try {
      const content = await fileToBase64(file);
      const profile = ($('#upload-profile')?.value || 'auto');
      const started = await RagbotApi.upload({ name: file.name, content, mode, kb_name: kbNameInput || undefined, kb_id: mode === 'append' ? kbId : undefined, profile });
      pollJob(started.job_id, row);
    } catch (error) {
      row.querySelector('.job-state').textContent = '失败：' + (error.message || '未知原因');
    }
  }
}

async function pollJob(jobId, row) {
  const label = row.querySelector('.job-state');
  for (let attempt = 0; attempt < 120; attempt++) {
    await new Promise(resolve => setTimeout(resolve, 2000));
    try {
      const data = await RagbotApi.job(jobId);
      const job = data.job || {};
      if (job.status === 'done') { label.textContent = '完成'; await loadKbs(); renderMaterials(); return; }
      if (job.status === 'error') { label.textContent = '失败：' + (job.error || '未知原因'); return; }
      label.textContent = '处理中… ' + (job.message || '');
    } catch (error) {
      label.textContent = '查询进度失败：' + error.message;
      return;
    }
  }
  label.textContent = '仍在处理，可稍后在库管理里查看';
}

async function showSources(kbId) {
  const panel = $('#source-panel');
  if (!panel) return;
  panel.innerHTML = '<p class="menu-note">读取来源…</p>';
  try {
    const data = await RagbotApi.sources(kbId);
    const rows = (data.sources || []).map(source => `<tr><td>${esc(source.name || '—')}</td><td>${esc(source.index || '—')}</td><td>${esc(source.sha || '—')}</td></tr>`).join('');
    panel.innerHTML = `<div class="table-wrap"><table><thead><tr><th>来源文件</th><th>序号</th><th>摘要</th></tr></thead><tbody>${rows || '<tr><td>暂无来源</td><td>—</td><td>—</td></tr>'}</tbody></table></div>`;
  } catch (error) {
    panel.innerHTML = `<p class="menu-note">读取失败：${esc(error.message)}</p>`;
  }
}

document.addEventListener('click', event => {
  const control = event.target.closest('#upload-start, #retrieval-run');
  if (control) {
    if (control.id === 'upload-start') uploadFiles();
    else runRetrieval();
    return;
  }
  const button = event.target.closest('[data-action]');
  if (!button) return;
  const act = button.dataset.action;
  if (act === 'toggle-task') {
    state.taskMode = !state.taskMode;
    try { localStorage.setItem('ragbot-crane-task', state.taskMode ? '1' : '0'); } catch { /* 隐私模式 */ }
    renderChat();
    toast(state.taskMode ? '任务模式已开启：会跑多步循环，模型调用更多。' : '任务模式已关闭。');
    return;
  }
  if (act === 'select-kb') {
    // 兼容旧按钮：单选语义 = 只留这一个库
    setKbIds([button.dataset.id]);
    rememberSessionKb();
    state.kbOpen = false;
    const menu = $('#kb-menu');
    if (menu) menu.hidden = true;
    document.querySelectorAll('[data-action="toggle-kb"]').forEach(node => node.setAttribute('aria-expanded', 'false'));
    decorateChat();
    toast('已切换到「' + (kbName(state.kbId) || state.kbId) + '」。');
  }
  if (act === 'toggle-kb-choice') {
    const id = button.dataset.id;
    if (!id) return;
    const list = kbIds().slice();
    const at = list.indexOf(id);
    if (at >= 0) {
      if (list.length === 1) { toast('至少要保留一个知识库。'); return; }
      list.splice(at, 1);
    } else {
      if(list.length>=8){toast('单次最多选择 8 个知识库。');return;}
      list.push(id);
    }
    setKbIds(list);
    rememberSessionKb();
    // 多选时菜单保持打开，方便连着勾几个
    decorateChat();
    const names = kbIds().map(item => kbName(item) || item).join(' + ');
    toast('当前知识库：' + names);
  }
  if (act === 'explain-answer') {
    const turn = findTurn(button.dataset.turn);
    if (turn) explainTurn(turn);
  }
  if (act === 'load-sources') showSources(button.dataset.id);
  if (act === 'records-filter') { state.recordsFilter = button.dataset.filter || 'all'; renderRecords(); }
  if (act === 'export-records') exportRecords();
  if (act === 'open-record') openRecord(button.dataset.session, button.dataset.turn);
  if (act === 'trust-reload') { state.trustData = null; renderTrust(); }
  if (act === 'examples-module') {
    state.examples.module = button.dataset.module || 'all';
    loadExamples(true);
  }
  if (act === 'examples-search') {
    state.examples.q = ($('#examples-search')?.value || '').trim();
    loadExamples(true);
  }
  if (act === 'examples-more') loadExamples(false);
  if (act === 'toggle-example') {
    const card = button.closest('.example-card');
    const answer = card?.querySelector('.example-answer');
    if (answer) {
      answer.hidden = !answer.hidden;
      button.textContent = answer.hidden ? '显示答案' : '收起答案';
    }
  }
});

document.addEventListener('change', event => {
  if (event.target.id === 'file-input') {
    state.files = [...event.target.files].map(file => ({ name: file.name, file }));
    const list = $('#file-list'); if (list) list.innerHTML = fileRows();
    const start = $('#upload-start'); if (start) start.disabled = !(state.files.length && state.backendOnline);
  }
  if (event.target.name === 'upload-mode') { state.uploadMode = event.target.value; renderMaterials(); }
  if (event.target.id === 'upload-profile') { state.uploadProfile = event.target.value; }
  if (event.target.name === 'answer-style') {
    state.answerStyle = event.target.value || '';
    try { localStorage.setItem('ragbot-crane-style', state.answerStyle); } catch { /* 隐私模式 */ }
    decorateChat();
  }
  if (event.target.name === 'answer-mode') decorateChat();
  if (event.target.id === 'settings-task-mode') {
    state.taskMode = event.target.checked;
    try { localStorage.setItem('ragbot-crane-task', state.taskMode ? '1' : '0'); } catch { /* 隐私模式 */ }
  }
  if (event.target.id === 'settings-task-steps') {
    state.taskSteps = Number(event.target.value) || 8;
    try { localStorage.setItem('ragbot-crane-task-steps', String(state.taskSteps)); } catch { /* 隐私模式 */ }
  }
  if (event.target.id === 'settings-model') {
    state.preferences.model = ['glm-4-flash', 'glm-4-air'].includes(event.target.value) ? event.target.value : 'glm-4-flash';
    persist();
    toast(state.preferences.model === 'glm-4-air' ? '已切换到 GLM-4-Air：更快，按量计费。' : '已切换到 GLM-4-Flash：免费额度。');
  }
  if (event.target.id === 'settings-task-policy') {
    state.preferences.taskPolicy = ['auto', 'always', 'off'].includes(event.target.value) ? event.target.value : 'auto';
    persist();
  }
});

document.addEventListener('drop', event => {
  const zone = event.target.closest('#dropzone');
  if (!zone) return;
  event.preventDefault();
  state.files = [...event.dataTransfer.files].map(file => ({ name: file.name, file }));
  const list = $('#file-list'); if (list) list.innerHTML = fileRows();
  const start = $('#upload-start'); if (start) start.disabled = !(state.files.length && state.backendOnline);
});

// 打开「回答依据」时把演示标签换成真实来源说明（不改原 DOM 结构）
const baseOpenInspector = openInspector;
openInspector = function (turnId, ref = 0) {
  baseOpenInspector(turnId, ref);
  const turn = findTurn(turnId);
  if (!turn) return;
  const badge = $('.inspector-demo');
  if (badge) badge.textContent = turn.demo ? '演示快照 · 非真实请求' : '本轮真实检索 · 本地后端';
  document.querySelectorAll('.trace-details p').forEach(node => {
    if (node.textContent.includes('以上是固定样例')) node.textContent = '以上来自本地后端，可在会话记录中回看。';
  });
  if (turn.metrics && !turn.metrics.firstTokenMs) {
    const first = document.querySelectorAll('.speed-grid strong')[0];
    if (first) first.textContent = '未提供';
  }
};

// ======================================================================
// 问答记录 / 成绩单 / 反馈上报（2026-11-26 加）
//   反馈不再只留在浏览器：👍👎 上报 /api/feedback，落进 data/feedback/
//   「参考」里新增两页：问答记录、成绩单 / 信任页
// ======================================================================
state.recordsFilter = state.recordsFilter || 'all';
state.recordsBackend = null;
state.trustData = null;
state.examples = null;
state.structure = null;

function feedbackPayload(turn) {
  return {
    verdict: turn.feedback?.verdict || 'none',
    reason: turn.feedback?.reason || '',
    comment: turn.feedback?.comment || '',
    question: turn.question || '',
    answer: turn.answer || '',
    kb_id: turn.kbId || state.kbId || '',
    turn_id: turn.turnId || '',
    session_id: currentSession()?.id || '',
    local_turn: turn.id || '',
    evidence_files: (turn.evidence || []).map(item => item.file).filter(Boolean)
  };
}

async function syncFeedback(turn) {
  if (!turn || !window.RagbotApi || !state.backendOnline) return;
  try {
    const saved = await RagbotApi.feedback(feedbackPayload(turn));
    turn.feedbackSaved = saved.saved || 'data/feedback/';
    state.recordsBackend = null;
    persist();
  } catch (error) {
    turn.feedbackSaved = '';
    toast('反馈没写进后端：' + (error.message || '未知原因') + '（仍在浏览器里保留）');
  }
}

// 原逻辑只把评价存进 turn.feedback 并 persist()；这里在它之后补一次上报。
// 用 setTimeout(0) 是为了等原处理器先改完 turn.feedback，再读最终状态。
document.addEventListener('click', event => {
  const button = event.target.closest('[data-action="helpful-answer"]');
  if (!button) return;
  setTimeout(() => syncFeedback(findTurn(button.dataset.turn)), 0);
});

document.addEventListener('submit', event => {
  if (event.target.id !== 'answer-feedback-form') return;
  const turnId = event.target.dataset.turn;
  setTimeout(() => syncFeedback(findTurn(turnId)), 0);
});

document.addEventListener('keydown', event => {
  if (event.key !== 'Enter' || event.target.id !== 'examples-search') return;
  event.preventDefault();
  if (!state.examples) return;
  state.examples.q = event.target.value.trim();
  loadExamples(true);
});

// ---- 回答卡片补展示：证据等级、档位、依据数、耗时、结构化结果 ----
function confidenceLabel(confidence) {
  const level = confidence && confidence.level;
  return { high: '证据充分', medium: '证据有限', low: '证据不足' }[level] || '';
}

function tableMarkup(table, turnId) {
  const rows = Array.isArray(table.value) ? table.value : null;
  let body;
  if (rows && rows.length) {
    const keys = Object.keys(rows[0] || {});
    body = `<table><thead><tr>${keys.map(key => `<th>${esc(key)}</th>`).join('')}</tr></thead><tbody>${rows.map(row => `<tr>${keys.map(key => `<td>${esc(row[key])}</td>`).join('')}</tr>`).join('')}</tbody></table>`;
  } else {
    const value = table.value === null || table.value === undefined ? '' : table.value;
    body = `<p class="answer-table-value">${esc(value)}</p>`;
  }
  const action = turnId
    ? `<button class="answer-table-export" type="button" data-action="export-table" data-turn="${esc(turnId)}">导出 CSV</button>`
    : '';
  return `<div class="answer-table"><div class="answer-table-head">${action}</div>${body}</div>`;
}

function answerMetaMarkup(turn) {
  const m = turn.metrics || {};
  const bits = [];
  const level = (turn.confidence && turn.confidence.level) || '';
  const conf = confidenceLabel(turn.confidence);
  if (conf) bits.push(`<span class="answer-badge ${esc(level)}">${conf}</span>`);
  if (m.tier) bits.push(`<span>档位 ${esc(m.tier)}</span>`);
  if (m.evidenceCount) bits.push(`<span>依据 ${m.evidenceCount} 条</span>`);
  if (m.totalMs) bits.push(`<span>${(m.totalMs / 1000).toFixed(1)} 秒</span>`);
  if (m.cacheHit) bits.push('<span>命中缓存</span>');
  if (turn.feedback) bits.push(`<span>${turn.feedbackSaved ? '反馈已写入后端' : '反馈仅存本浏览器'}</span>`);
  const table = turn.table && (turn.table.agg || turn.table.value !== undefined) ? tableMarkup(turn.table, turn.id) : '';
  if (!bits.length && !table) return '';
  return `${table}<div class="answer-meta">${bits.join('')}</div>`;
}

const baseRenderParagraphs = renderParagraphs;
renderParagraphs = function (turn) {
  const body = baseRenderParagraphs(turn);
  if (turn.demo || turn.pending) return body;
  return body + answerMetaMarkup(turn) + taskMarkup(turn);
};

// T6：在「模型与回答模式」菜单里加回答风格档位。不做自由写 prompt——评测会失去可比性。
const baseModelOptionsMarkup = modelOptionsMarkup;
modelOptionsMarkup = function () {
  const styles = [['', '默认'], ['brief', '简洁 · ≤80 字'], ['detailed', '详细 · 分点'], ['cited', '带出处 · 每句标依据']];
  const extra = `<h3 class="composer-subhead">回答风格</h3><div class="style-options">${styles.map(([value, label]) => `<label class="model-option"><input type="radio" name="answer-style" value="${value}" ${(state.answerStyle || '') === value ? 'checked' : ''}><span>${label}</span></label>`).join('')}</div>`;
  return baseModelOptionsMarkup() + extra;
};

// ---- 回答依据面板：把演示文案换成真实来源 ----
const baseInspectorMarkup = inspectorMarkup;
inspectorMarkup = function (turn, ref) {
  let html = baseInspectorMarkup(turn, ref);
  if (turn.demo) return html;
  html = html.replace(/<div><dt>候选片段<\/dt><dd>[^<]*<\/dd><\/div>/, '');
  html = html.replace('<dt>来源类别</dt><dd>本地说明摘录</dd>', '<dt>来源类别</dt><dd>本地知识库原文</dd>');
  const source = (turn.evidence || [])[ref] || {};
  html = source.url
    ? html.replace('<dt>在线原文</dt><dd>未提供在线链接</dd>', `<dt>在线原文</dt><dd><a href="${esc(source.url)}" target="_blank" rel="noreferrer">打开链接</a></dd>`)
    : html.replace('<dt>在线原文</dt><dd>未提供在线链接</dd>', '<dt>在线原文</dt><dd>本地文件，无在线链接</dd>');
  html = html.replace('资料范围：系统使用说明（演示）', `资料范围：${esc((turn.kbIds || []).map(id => kbName(id) || id).join('、') || kbName(turn.kbId || state.kbId) || '本地知识库')}`);
  html = html.replace('以上是固定样例，不代表真实模型运行。', '以上来自本地后端，可在「参考 → 问答记录」里回看。');
  return html;
};

// 记录页/成绩单是密集阅读页，把背景纹样压淡，避免压字
function softenScene() {
  const workspace = document.querySelector('.workspace');
  if (workspace) workspace.classList.add('dense-page');
}

// ---- 问答记录页 ----
function recordEntries(includeDemo) {
  const rows = [];
  (state.sessions || []).forEach(session => {
    if (session.demo && !includeDemo) return;
    (session.turns || []).forEach(turn => {
      if (turn.demo && !includeDemo) return;
      rows.push({
        sessionId: session.id, sessionTitle: session.title || '',
        turnId: turn.id, question: turn.question || '', answer: turn.answer || '',
        verdict: (turn.feedback && turn.feedback.verdict) || '',
        reason: (turn.feedback && turn.feedback.reason) || '',
        comment: (turn.feedback && turn.feedback.comment) || '',
        at: turn.createdAt || 0,
        kb: turn.kbId || '',
        ms: (turn.metrics && turn.metrics.totalMs) || 0,
        demo: !!turn.demo,
        evidence: turn.evidence || []
      });
    });
  });
  return rows.sort((a, b) => b.at - a.at);
}

function recordTime(at) {
  if (!at) return '—';
  const d = new Date(at);
  const pad = n => String(n).padStart(2, '0');
  return `${d.getMonth() + 1}月${d.getDate()}日 ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function renderRecords() {
  if (state.backendOnline && state.recordsBackend === null && window.RagbotApi) {
    RagbotApi.feedbackList(200)
      .then(data => { state.recordsBackend = data || { total: 0, items: [] }; if (state.page === 'records') renderRecords(); })
      .catch(() => { state.recordsBackend = { total: 0, items: [] }; });
  }
  const entries = recordEntries(false);
  const demoCount = recordEntries(true).length - entries.length;
  const filter = state.recordsFilter || 'all';
  const shown = entries.filter(row => filter === 'all' ? true : filter === 'none' ? !row.verdict : row.verdict === filter);
  const up = entries.filter(row => row.verdict === 'up').length;
  const down = entries.filter(row => row.verdict === 'down').length;
  const synced = state.recordsBackend ? state.recordsBackend.total : '…';
  const chips = [['all', '全部'], ['up', '有帮助'], ['down', '差评'], ['none', '未评价']]
    .map(([key, label]) => `<button class="records-chip ${filter === key ? 'active' : ''}" data-action="records-filter" data-filter="${key}">${label}</button>`)
    .join('');
  const rows = shown.map(row => `<tr>
    <td>${esc(recordTime(row.at))}</td>
    <td class="records-question"><span>${esc(row.question)}</span>${row.verdict === 'down' && row.comment ? `<small>${esc(row.comment)}</small>` : ''}</td>
    <td>${esc(row.kb ? (kbName(row.kb) || row.kb) : (row.demo ? '演示' : '—'))}</td>
    <td>${row.verdict === 'up' ? '<span class="records-verdict up">👍</span>' : row.verdict === 'down' ? '<span class="records-verdict down">👎</span>' : '—'}</td>
    <td>${row.ms ? (row.ms / 1000).toFixed(1) + ' 秒' : '—'}</td>
    <td><button class="text-button" data-action="open-record" data-session="${esc(row.sessionId)}" data-turn="${esc(row.turnId)}">查看</button></td>
  </tr>`).join('');
  $('#main').innerHTML = `<div class="page-content"><div class="page-title"><h1>问答记录</h1><button class="outline-button" data-action="export-records">导出记录</button></div>
  <div class="records-summary"><div><span>提问</span><strong>${entries.length}</strong></div><div><span>有帮助</span><strong>${up}</strong></div><div><span>差评</span><strong>${down}</strong></div><div><span>已写入后端</span><strong>${synced}</strong></div></div>
  <div class="records-filters">${chips}</div>
  <div class="table-wrap"><table><thead><tr><th>时间</th><th>问题</th><th>知识库</th><th>反馈</th><th>耗时</th><th>操作</th></tr></thead><tbody>${rows || '<tr class="table-empty"><td colspan="6">还没有提问记录。到「知识问答」里问一句，这里就会留下一条。</td></tr>'}</tbody></table></div>
  <p class="menu-note">记录只存在这台机器的浏览器里；👍👎 会同时写进 data/feedback/，换浏览器也能在后端查到条数。${demoCount ? `演示会话里的 ${demoCount} 条不计入（不是真实提问）。` : ''}</p></div>`;
  decorateChat();
  softenScene();
}

function exportRecords() {
  const rows = recordEntries().map(row => JSON.stringify({
    时间: row.at ? new Date(row.at).toISOString() : '',
    会话: row.sessionTitle, 问题: row.question, 回答: row.answer,
    知识库: row.kb, 反馈: row.verdict, 差评原因: row.reason, 差评说明: row.comment,
    耗时毫秒: row.ms, 演示: row.demo,
    依据: row.evidence.map(item => item.file)
  }));
  const blob = new Blob([rows.join('\n') + '\n'], { type: 'application/jsonl;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = 'ragbot-问答记录-' + new Date().toISOString().slice(0, 10) + '.jsonl';
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
  toast('已导出 ' + rows.length + ' 条记录。');
}

function openRecord(sessionId, turnId) {
  if (sessionId) { state.activeId = sessionId; persist(); }
  navigate('chat');
  setTimeout(() => {
    const target = document.getElementById('turn-' + turnId);
    if (target) target.scrollIntoView({ block: 'start', behavior: 'smooth' });
  }, 80);
}

// ---- 设置弹窗里的新分区（2026-11-29）：账号与安全 / 工具清单 ----
// 沿用原有 .settings-dialog / .settings-group 组件，不另起一套页面。
async function loadTools() {
  if (state.tools !== null) return;
  if (!window.RagbotApi || !state.backendOnline) { state.tools = []; return; }
  try { state.tools = (await RagbotApi.tools()).tools || []; }
  catch { state.tools = []; }
  if (typeof toolsUi !== 'undefined' && toolsUi.settingsSection === 'tools' && $('#dialog')?.open) openSettings('tools');
}

function accountSettingsBody() {
  if (!window.RagbotApi || !state.backendOnline) {
    return '<p class="settings-section-note">后端未连接，账号功能暂不可用。</p>';
  }
  const user = state.authUser;
  if (!user) {
    return '<p class="settings-section-note">还没有登录。</p><button class="primary" data-action="login">去登录</button>';
  }
  const q = (user.quota && user.quota.asks) || {};
  const left = q.limit === 0 ? '不限' : `${q.remaining ?? 0} 次`;
  return `<div class="settings-account"><span class="settings-avatar">${esc((user.email || 'R')[0])}</span><div><strong>${esc(user.email)}</strong><small>今日剩余 ${left}</small></div></div>
    <h3 class="settings-group-title">修改邮箱</h3>
    <form class="dialog-form" id="settings-email-form">
      <input id="settings-email-new" class="field" type="email" required placeholder="新邮箱 name@example.com" autocomplete="email">
      <input id="settings-email-password" class="field" type="password" required placeholder="当前密码（确认是你本人）" autocomplete="current-password">
      <p class="form-error" id="settings-email-error" hidden></p>
      <button class="primary" type="submit">保存新邮箱</button>
    </form>
    <h3 class="settings-group-title">修改密码</h3>
    <form class="dialog-form" id="settings-password-form">
      <input id="settings-password-old" class="field" type="password" required placeholder="原密码" autocomplete="current-password">
      <input id="settings-password-new" class="field" type="password" required minlength="8" placeholder="新密码（至少 8 位）" autocomplete="new-password">
      <input id="settings-password-confirm" class="field" type="password" required minlength="8" placeholder="再输一次新密码" autocomplete="new-password">
      <p class="form-error" id="settings-password-error" hidden></p>
      <button class="primary" type="submit">保存新密码</button>
    </form>
    <h3 class="settings-group-title">登录</h3>
    <div class="settings-group"><button class="settings-row" data-action="logout"><span>退出登录</span><small>当前设备</small></button></div>
    <p class="settings-section-note">改完密码后，其它设备上的登录会立即失效，这台设备保持登录。</p>`;
}

function toolsSettingsBody() {
  loadTools();
  const tools = state.tools;
  if (tools === null) return '<p class="settings-section-note">正在读取工具清单…</p>';
  if (!tools.length) return '<p class="settings-section-note">还没有注册任何工具。</p>';
  return `<div class="settings-group">${tools.map(tool => `<div class="settings-info-row"><span>${esc(tool.name)} · ${esc((tool.roles || []).join('、') || '编排')}</span><strong>${esc(tool.returns || '')} / ${esc(tool.cost || '')} / 风险 ${tool.danger ?? 0}${tool.exposed ? ' / 可点名' : ''}</strong></div>`).join('')}</div>
    <p class="settings-section-note">来自 ragbot/tools.py：风险 0 = 只读；模型只能点名 retrieve。</p>`;
}

// ---- 成绩单 / 信任页 ----
function renderTrust() {
  if (!state.trustData && state.backendOnline && window.RagbotApi) {
    RagbotApi.trust()
      .then(data => { state.trustData = data; if (state.page === 'trust') renderTrust(); })
      .catch(error => {
        state.trustData = { error: error.message || '读取失败', sections: [], excluded: [], boundaries: [] };
        if (state.page === 'trust') renderTrust();
      });
  }
  const data = state.trustData;
  const head = '<div class="page-title"><h1>成绩单 / 信任页</h1><small>' + (data && data.updated ? '数据截至 ' + esc(data.updated) : '') + '</small></div>';
  if (!data) {
    $('#main').innerHTML = `<div class="page-content">${head}<div class="quiet-empty">${icon('shield')}<p>读取评测数据…</p></div></div>`;
    return;
  }
  if (data.error) {
    $('#main').innerHTML = `<div class="page-content">${head}<div class="quiet-empty">${icon('shield')}<p>读不到 data/trust/trust.json：${esc(data.error)}</p><button class="outline-button" data-action="trust-reload">重试</button></div></div>`;
    return;
  }
  const kindClass = kind => kind === '真实' ? 'real' : kind === '冻结集' ? 'frozen' : 'other';
  const sections = (data.sections || []).map(section => `<section class="trust-section">
    <div class="section-heading"><h2>${esc(section.title)}</h2></div>
    <p class="trust-caption">${esc(section.caption)}</p>
    <div class="trust-grid">${(section.items || []).map(item => `<article class="trust-item">
      <header><span class="trust-kind ${kindClass(item.kind)}">${esc(item.kind)}</span><span>${esc(item.label)}</span></header>
      <strong class="trust-metric">${esc(item.metric)}</strong>
      <small>${esc(item.detail)}</small>
      <p>${esc(item.note)}</p>
      <footer>出处：${esc(item.source)}</footer>
    </article>`).join('')}</div></section>`).join('');
  const excluded = (data.excluded || []).map(row => `<li><strong>${esc(row.metric)}</strong>——${esc(row.why)}</li>`).join('');
  const boundaries = (data.boundaries || []).map(text => `<li>${esc(text)}</li>`).join('');
  $('#main').innerHTML = `<div class="page-content">${head}
    <p class="trust-headline">${esc(data.headline || '')}</p>
    ${sections}
    <section class="trust-section"><div class="section-heading"><h2>不展示的数字</h2></div><ul class="trust-list">${excluded}</ul></section>
    <section class="trust-section"><div class="section-heading"><h2>已知边界</h2></div><ul class="trust-list">${boundaries}</ul></section>
    <p class="menu-note">页面数据来自 <code>data/trust/trust.json</code>，与 <code>03_验收与口径/数字快照_1124.md</code> 一一对应；改数字先改快照，再改这个文件。</p></div>`;
  decorateChat();
  softenScene();
}

// ---- 官方例题页 ----
const EXAM_MODULES = ['政治理论', '常识判断', '常识应用', '言语理解与表达', '数量关系', '判断推理', '资料分析'];

async function loadExamples(reset) {
  const box = state.examples;
  if (!box || box.loading) return;
  box.loading = true;
  if (reset) { box.items = []; box.offset = 0; box.loaded = false; }
  try {
    const data = await RagbotApi.examExamples(box.module, box.offset, 30, box.q || '');
    box.items = box.offset ? box.items.concat(data.items || []) : (data.items || []);
    box.total = data.total || 0;
    box.counts = data.counts || {};
    box.offset = box.items.length;
    box.loaded = true;
    box.error = '';
  } catch (error) {
    box.error = (error && error.message) || '读取失败';
  }
  box.loading = false;
  if (state.page === 'examples') renderExamples();
}

function exampleCard(item) {
  const also = (item.also_in || []).slice(0, 5).join('、');
  return `<article class="example-card" data-example="${esc(item.id)}">
    <header><span class="trust-kind other">${esc(item.module || '未标注')}</span><span class="example-origin">${esc(item.region)} ${esc(item.year)} 年大纲</span></header>
    <div class="example-question">${esc(item.question)}</div>
    <div class="example-answer" hidden><strong>答案与解析（大纲原文）</strong><p>${esc(item.answer || '大纲未给答案')}</p></div>
    <footer>
      <button class="text-button" data-action="toggle-example" data-id="${esc(item.id)}">显示答案</button>
      <span class="example-source">${esc(item.file)} · 第 ${item.char_start}–${item.char_end} 字</span>
      ${also ? `<span class="example-also">同文也出现在：${esc(also)}</span>` : ''}
    </footer>
  </article>`;
}

function renderExamples() {
  if (!state.examples) {
    state.examples = { module: 'all', offset: 0, items: [], total: 0, counts: {}, q: '', loaded: false, loading: false, error: '' };
  }
  const box = state.examples;
  if (!box.loaded && !box.loading && !box.error) loadExamples(true);
  const chips = ['all'].concat(EXAM_MODULES).map(key => {
    const label = key === 'all' ? '全部' : key;
    const count = key === 'all' ? '' : (box.counts[key] ? ` ${box.counts[key]}` : '');
    return `<button class="records-chip ${box.module === key ? 'active' : ''}" data-action="examples-module" data-module="${esc(key)}">${esc(label)}${count}</button>`;
  }).join('');
  const body = box.error
    ? `<div class="quiet-empty">${icon('book')}<p>读不到例题数据：${esc(box.error)}</p></div>`
    : box.items.length
      ? `<div class="examples-list">${box.items.map(exampleCard).join('')}</div>`
      : `<div class="quiet-empty">${icon('book')}<p>${box.loading ? '读取例题…' : '没有符合条件的例题'}</p></div>`;
  const more = !box.error && box.items.length && box.items.length < box.total
    ? `<div class="examples-more"><button class="outline-button" data-action="examples-more">加载更多（还剩 ${box.total - box.items.length} 道）</button></div>`
    : '';
  $('#main').innerHTML = `<div class="page-content"><div class="page-title"><h1>官方例题</h1><small>${box.loaded ? `共 ${box.total} 道` : ''}</small></div>
  <p class="trust-caption">以下全部摘自官方考试大纲原文（题干、选项、答案、解析逐字照抄），不是我们出的题。同一道题若被多省沿用，只在第一次出现处列出，并注明还出现在哪里。图形推理类题目的图在原文里是图片，文本抽取拿不到，这类题只剩文字描述——要看原图请打开出处文件。</p>
  <div class="examples-search"><input class="field" id="examples-search" placeholder="在题干和解析里搜关键词…" value="${esc(box.q || '')}" maxlength="60"><button class="outline-button" data-action="examples-search">搜索</button></div>
  <div class="records-filters">${chips}</div>
  ${body}${more}</div>`;
  decorateChat();
  softenScene();
}

// ---- 卷面结构页 ----
function renderStructure() {
  if (!state.structure && state.backendOnline && window.RagbotApi) {
    RagbotApi.examStructure()
      .then(data => { state.structure = data; if (state.page === 'structure') renderStructure(); })
      .catch(error => { state.structure = { error: (error && error.message) || '读取失败', docs: [] }; if (state.page === 'structure') renderStructure(); });
  }
  const data = state.structure;
  const head = '<div class="page-title"><h1>卷面结构</h1><small>' + (data && data.docs ? `${data.docs.length} 份大纲` : '') + '</small></div>';
  if (!data) {
    $('#main').innerHTML = `<div class="page-content">${head}<div class="quiet-empty">${icon('layout')}<p>读取大纲…</p></div></div>`;
    return;
  }
  if (data.error) {
    $('#main').innerHTML = `<div class="page-content">${head}<div class="quiet-empty">${icon('layout')}<p>${esc(data.error)}</p></div></div>`;
    decorateChat(); softenScene();
    return;
  }
  const docs = data.docs || [];
  const withDuration = docs.filter(doc => doc.duration_min).length;
  const withCount = docs.filter(doc => doc.question_count).length;
  const rows = docs.map(doc => `<tr>
    <td>${esc(doc.region)}</td>
    <td>${esc(doc.year)}</td>
    <td>${doc.duration_min ? doc.duration_min + ' 分钟' : '大纲未写'}</td>
    <td>${doc.full_score ? doc.full_score + ' 分' : '大纲未写'}</td>
    <td>${doc.question_count ? doc.question_count + ' 题' : '大纲未写'}</td>
    <td class="structure-modules">${(doc.modules || []).length ? doc.modules.map(name => `<span class="module-tag">${esc(name)}</span>`).join('') : '<span class="example-origin">大纲按科目整段描述，未分模块列标题</span>'}</td>
    <td class="example-source">${esc(doc.file)}</td>
  </tr>`).join('');
  $('#main').innerHTML = `<div class="page-content">${head}
  <p class="trust-caption">只列大纲原文写明的字段：${docs.length} 份大纲里 ${withDuration} 份写了考试时限，${withCount} 份写了题量，其余留空，不按经验推算。</p>
  <div class="table-wrap"><table><thead><tr><th>地区</th><th>年份</th><th>行测时限</th><th>满分</th><th>题量</th><th>模块</th><th>出处</th></tr></thead><tbody>${rows}</tbody></table></div>
  <p class="menu-note">数据来自 <code>scripts/build_exam_pages.py</code> 从 <code>data/raw/*/*/大纲_*.txt</code> 抽取；大纲改了就重跑脚本。</p></div>`;
  decorateChat();
  softenScene();
}

// 「参考」下的两个新页面接管渲染，其余三页仍走原占位
const baseRenderReference = renderReference;
renderReference = function () {
  if (state.page === 'trace') {
    if (window.RagbotTrace) return window.RagbotTrace.render();
    return baseRenderReference();
  }
  if (state.page === 'records') return renderRecords();
  if (state.page === 'trust') return renderTrust();
  if (state.page === 'examples') return renderExamples();
  if (state.page === 'graph' && window.RagbotGraph) return window.RagbotGraph.render();
  if (state.page === 'mindmap' && window.RagbotMindmap) return window.RagbotMindmap.render();
  if (state.page === 'structure') return renderStructure();
  return baseRenderReference();
};

// ---- 真实登录（覆盖 workspace.js 里那份字段全禁用的演示弹窗） ----
// 开放注册：不需要邀请码；每个部署自己用。
auth = function (mode) {
  const isRegister = mode === 'register';
  showDialog(isRegister ? '创建账户' : '欢迎回来', `
    <div class="auth-tabs">
      <button data-action="auth" data-mode="login" class="${isRegister ? '' : 'active'}">登录</button>
      <button data-action="auth" data-mode="register" class="${isRegister ? 'active' : ''}">注册</button>
    </div>
    <form class="dialog-form" id="auth-form" data-mode="${isRegister ? 'register' : 'login'}">
      <label class="form-label" for="auth-email">邮箱</label>
      <input id="auth-email" class="field" type="email" placeholder="name@example.com" autocomplete="username" required>
      <label class="form-label" for="auth-password">密码</label>
      <input id="auth-password" class="field" type="password" placeholder="${isRegister ? '至少 8 位' : '请输入密码'}" autocomplete="${isRegister ? 'new-password' : 'current-password'}" required>
      ${isRegister ? `<label class="form-label" for="auth-password-confirm">确认密码</label>
      <input id="auth-password-confirm" class="field" type="password" placeholder="再输一次密码" autocomplete="new-password" required>` : ''}
      <p class="form-error" id="auth-error" hidden></p>
      <button class="primary" type="submit">${isRegister ? '注册' : '登录'}</button>
    </form>
    <p class="dialog-note">${isRegister ? '直接注册即可；提问使用你自己的 API Key。' : '登录后提问才会计入你的每日额度。'}</p>
    <button class="text-button" data-action="enter-workspace">先看看（演示模式）</button>`);
  $('#auth-email').focus();
};

document.addEventListener('submit', async (event) => {
  if (event.target.id !== 'auth-form') return;
  event.preventDefault();
  const form = event.target;
  const mode = form.dataset.mode;
  const email = $('#auth-email').value.trim();
  const password = $('#auth-password').value;
  const confirm = $('#auth-password-confirm')?.value || '';
  const errorBox = $('#auth-error');
  const button = form.querySelector('button.primary');
  errorBox.hidden = true;
  if (mode === 'register' && password !== confirm) {
    errorBox.textContent = '两次输入的密码不一致。';
    errorBox.hidden = false;
    return;
  }
  button.disabled = true;
  try {
    const data = mode === 'register'
      ? await RagbotApi.register('', email, password)
      : await RagbotApi.login(email, password);
    state.authUser = data.user;
    closeDialog();
    toast(mode === 'register' ? '注册好了，开始提问吧。' : '已登录');
    await loadKbs();
    navigate('chat');
  } catch (error) {
    errorBox.textContent = error.message || '操作失败';
    errorBox.hidden = false;
  } finally {
    button.disabled = false;
  }
});

document.addEventListener('submit', async (event) => {
  if (event.target.id === 'settings-password-form') {
    event.preventDefault();
    const errorBox = $('#settings-password-error');
    const next = $('#settings-password-new').value;
    const confirm = $('#settings-password-confirm').value;
    errorBox.hidden = true;
    if (next !== confirm) {
      errorBox.textContent = '两次输入的新密码不一致。';
      errorBox.hidden = false;
      return;
    }
    try {
      await RagbotApi.changePassword($('#settings-password-old').value, next);
      event.target.reset();
      toast('密码已更新；其它设备需要重新登录。');
    } catch (error) {
      errorBox.textContent = error.message || '修改失败';
      errorBox.hidden = false;
    }
  }
  if (event.target.id === 'settings-email-form') {
    event.preventDefault();
    const errorBox = $('#settings-email-error');
    errorBox.hidden = true;
    try {
      const data = await RagbotApi.changeEmail($('#settings-email-password').value,
                                              $('#settings-email-new').value);
      state.authUser = data.user;
      toast('邮箱已更新。');
      openSettings('account');
    } catch (error) {
      errorBox.textContent = error.message || '修改失败';
      errorBox.hidden = false;
    }
  }
});

async function doLogout() {
  try { if (window.RagbotApi) await RagbotApi.logout(); } catch { /* 令牌本来就无效 */ }
  state.authUser = null;
  state.kbList = [];
  state.kbId = '';
  state.kbIds = [];
  closeDialog();
  toast('已退出登录');
  navigate('cover');
}

function accountDialog() {
  if (!state.authUser) { auth('login'); return; }
  const q = (state.authUser.quota && state.authUser.quota.asks) || {};
  const limit = q.limit === 0 ? '不限' : (q.limit ?? '—');
  showDialog('账号', `
    <div class="account-list">
      <div class="account-row"><span>邮箱</span><strong>${esc(state.authUser.email)}</strong></div>
      <div class="account-row"><span>今日已问</span><strong>${q.used ?? 0} / ${limit}</strong></div>
      <div class="account-row"><span>今日剩余</span><strong>${q.limit === 0 ? '不限' : `${q.remaining ?? 0} 次`}</strong></div>
    </div>
    <div class="dialog-actions"><button class="outline-button" data-action="settings-account">账号设置</button><button class="primary" data-action="logout">退出登录</button></div>`);
}

document.addEventListener('click', (event) => {
  const target = event.target.closest('[data-action]');
  if (!target) return;
  const act = target.dataset.action;
  if (act === 'logout') { event.preventDefault(); doLogout(); }
  else if (act === 'account') { event.preventDefault(); accountDialog(); }
  else if (act === 'login') { event.preventDefault(); auth('login'); }
});

// 侧栏身份行在每个页面都要更新（decorateChat 只管聊天页）
const baseRenderWorkspace = renderWorkspace;
renderWorkspace = function () {
  baseRenderWorkspace();
  const status = $('.sidebar-status');
  if (status && state.backendOnline) {
    status.textContent = statusLine();
    status.dataset.action = state.authUser ? 'account' : 'login';
    status.title = state.authUser ? '点击查看账号' : '点击登录';
  }
};

loadKbs().then(() => { render(); });


// 「停止生成」：中断当前请求；后端在下一个片段处收手，不会白跑完
document.addEventListener('click', event => {
  const button = event.target.closest && event.target.closest('[data-action="stop-generation"]');
  if (!button) return;
  event.preventDefault();
  event.stopPropagation();
  if (window.__ragbotLive) window.__ragbotLive.abort();
}, true);

// 空态示例问题：点一下填进输入框，不直接发送（用户还能改）
document.addEventListener('click', event => {
  const chip = event.target.closest && event.target.closest('[data-action="use-example"]');
  if (!chip) return;
  event.preventDefault();
  const text = chip.dataset.text || '';
  // 界面里有整页重绘的路径，只改 DOM 会被下一次重绘画回去；草稿状态一起写
  if (typeof state !== 'undefined') state.draft = text;
  const box = $('#question');
  if (!box) return;
  box.value = text;
  box.dispatchEvent(new Event('input', { bubbles: true }));
  box.focus();
}, true);


// 对比表导出 CSV（带 BOM，Excel 直接打开不乱码）
function tableCsv(table) {
  const rows = Array.isArray(table.value) ? table.value : [{ '取值': table.value ?? '' }];
  const keys = Object.keys(rows[0] || {});
  const quote = value => '"' + String(value ?? '').replace(/"/g, '""') + '"';
  const lines = [keys.map(quote).join(','), ...rows.map(row => keys.map(key => quote(row[key])).join(','))];
  return String.fromCharCode(0xFEFF) + lines.join(String.fromCharCode(13, 10));

}

document.addEventListener('click', event => {
  const button = event.target.closest && event.target.closest('[data-action="export-table"]');
  if (!button) return;
  event.preventDefault();
  const session = typeof currentSession === 'function' ? currentSession() : null;
  const turn = session ? session.turns.find(row => row.id === button.dataset.turn) : null;
  if (!turn || !turn.table) return;
  const name = '对比表-' + new Date().toISOString().slice(0, 10) + '.csv';
  downloadLocal(name, tableCsv(turn.table), 'text/csv;charset=utf-8');
  toast('对比表已导出为 CSV。');
}, true);
