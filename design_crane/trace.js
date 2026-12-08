// A4 问答轨迹：按 turn_id 回看一条真实问答的步骤、契约对象与判词。
// 只读 /api/trace/<turn_id>。不覆盖已有页面，渲染前由 backend.js 的
// renderReference 分发进来。
window.RagbotTrace = (() => {
  const ui = { turnId: '', data: null, loading: false, error: '', selected: 0 };
  const LAYERS = ['citation', 'fact_unit', 'refusal', 'alignment'];
  const LAYER_LABEL = {
    citation: '引文', fact_unit: '事实单元', refusal: '拒答', alignment: '对齐',
  };
  const STEP_LABEL = {
    retrieve: '检索', extract: '抽取', generate: '生成', verify: '审校',
    repair_decision: '回退决策', verbatim_repair: '逐字修复',
    tool_request: '补充检索', cache_replay: '缓存复述',
  };
  const CONTRACT_LABEL = {
    evidence_n: '证据数', kb_id: '知识库', filters_relaxed: '放宽过滤',
    answer_chars: '答案字数', tier: '档位', judged: '判定',
    confidence: '置信度', validation: '校验汇总', round: '轮次',
    action: '动作', reason: '原因', layer: '失败层',
    cache_hit: '缓存命中', query: '查询', tool: '工具',
    added: '新增证据', attempt: '尝试', retried: '重试',
  };

  const stepLabel = name => STEP_LABEL[name] || name || '步骤';
  const layerLabel = layer => LAYER_LABEL[layer] || '';
  const layerClass = layer => LAYERS.includes(layer) ? 'layer-' + layer : '';
  const fmtMs = ms => ms == null ? '耗时未记录'
    : (ms < 1000 ? `${Math.round(ms)} ms` : `${(ms / 1000).toFixed(2)} s`);
  const text = value => value == null ? '—' : String(value);

  function legendMarkup() {
    return `<div class="trace-legend" aria-label="判词失败层与回退标记图例">
      <span class="trace-legend-title">失败层</span>
      ${LAYERS.map(layer => `<span class="trace-legend-item ${layerClass(layer)}"><i></i>${layerLabel(layer)}</span>`).join('')}
      <span class="trace-legend-item trace-legend-fallback"><i></i>回退步骤</span>
    </div>`;
  }

  function stepButton(step, index) {
    const layer = String(step.layer || '');
    const classes = ['trace-step'];
    if (layerClass(layer)) classes.push(layerClass(layer));
    if (step.is_fallback) classes.push('is-fallback');
    if (!step.ok) classes.push('is-fail');
    if (index === ui.selected) classes.push('active');
    return `<button type="button" class="${classes.join(' ')}" data-trace-step="${index}" aria-pressed="${index === ui.selected}">
      <span class="trace-step-dot" aria-hidden="true"></span>
      <span class="trace-step-main">
        <strong>${esc(stepLabel(step.step))}</strong>
        <small>${esc(step.agent || '执行者未记录')}</small>
      </span>
      <span class="trace-step-meta">
        <small>${esc(fmtMs(step.ms))}</small>
        <b>${step.ok ? '通过' : '未通过'}</b>
      </span>
      <span class="trace-step-badges">
        ${step.is_fallback ? '<em class="trace-badge trace-badge-fallback">回退</em>' : ''}
        ${step.inferred ? '<em class="trace-badge">推断</em>' : ''}
        ${layerClass(layer) ? `<em class="trace-badge trace-badge-layer ${layerClass(layer)}">${esc(layerLabel(layer) || layer)}</em>` : ''}
      </span>
    </button>`;
  }

  function contractMarkup(contract) {
    const entries = Object.entries(contract || {});
    if (!entries.length) return '<p class="trace-muted">这一步没有额外契约字段。</p>';
    const rows = entries.map(([key, value]) => {
      const label = CONTRACT_LABEL[key] || key;
      if (value && typeof value === 'object') {
        return `<div class="trace-kv trace-kv-wide"><dt>${esc(label)}</dt><dd><pre>${esc(JSON.stringify(value, null, 2))}</pre></dd></div>`;
      }
      const shown = value === true ? '是' : value === false ? '否' : text(value);
      return `<div class="trace-kv"><dt>${esc(label)}</dt><dd>${esc(shown)}</dd></div>`;
    }).join('');
    return `<dl class="trace-kv-list">${rows}</dl>`;
  }

  function verdictMarkup(verdict) {
    const ok = !!verdict.ok;
    const layer = String(verdict.layer || '');
    const reasons = Array.isArray(verdict.reasons) ? verdict.reasons : [];
    const metrics = verdict.metrics && Object.keys(verdict.metrics).length ? verdict.metrics : null;
    return `<div class="trace-verdict ${ok ? 'is-ok' : 'is-fail'}">
      <div class="trace-verdict-head">
        <strong>${ok ? '审校通过' : '审校未通过'}</strong>
        ${layerClass(layer)
          ? `<span class="trace-tag trace-tag-layer ${layerClass(layer)}">${esc(layerLabel(layer) || layer)}</span>`
          : (ok ? '' : '<span class="trace-tag">失败层未记录</span>')}
      </div>
      ${reasons.length
        ? `<ul class="trace-reasons">${reasons.map(reason => `<li>${esc(reason)}</li>`).join('')}</ul>`
        : '<p class="trace-muted">没有附加判词理由。</p>'}
      ${metrics ? `<details class="trace-raw"><summary>校验指标</summary><pre>${esc(JSON.stringify(metrics, null, 2))}</pre></details>` : ''}
    </div>`;
  }

  function evidenceMarkup(data) {
    const ids = Array.isArray(data.evidence_ids) ? data.evidence_ids : [];
    if (!ids.length) return '<p class="trace-muted">本条轨迹没有记录证据编号。</p>';
    const total = data.evidence_n == null ? ids.length : data.evidence_n;
    return `<p class="trace-muted">共 ${esc(total)} 条证据${ids.length < total ? `，日志保留了 ${ids.length} 个编号` : ''}。</p>
      <div class="trace-evidence">${ids.map((id, index) => `<span><b>${index + 1}</b>${esc(id)}</span>`).join('')}</div>`;
  }

  function stepVerdictMarkup(step) {
    const ok = !!step.ok;
    const layer = String(step.layer || '');
    return `<div class="trace-verdict ${ok ? 'is-ok' : 'is-fail'}">
      <div class="trace-verdict-head">
        <strong>${ok ? '本步通过' : '本步未通过'}</strong>
        ${layerClass(layer)
          ? `<span class="trace-tag trace-tag-layer ${layerClass(layer)}">${esc(layerLabel(layer) || layer)}</span>`
          : (ok ? '' : '<span class="trace-tag">失败层未记录</span>')}
      </div>
      <p class="trace-muted">${ok
        ? '这一步判定通过；整轮最终结论见「整轮判词」。'
        : '这一步判定未通过；回退后的整轮结果见「整轮判词」。'}</p>
    </div>`;
  }

  function failureMarkup(step, data) {
    const verdict = data.verdict || {};
    if (!step.ok) {
      const reason = step.contract && (step.contract.reason || step.contract.reasons);
      if (reason) return `<ul class="trace-reasons">${(Array.isArray(reason) ? reason : [reason]).map(item => `<li>${esc(item)}</li>`).join('')}</ul>`;
      const layer = String(step.layer || '');
      return `<p class="trace-muted">本步未通过${layerClass(layer) ? `，失败层是「${esc(layerLabel(layer) || layer)}」` : ''}；日志没有记录更细的原因。</p>`;
    }
    if (step.is_fallback && step.contract && step.contract.reason) {
      return `<p class="trace-muted">回退动作：${esc(step.contract.reason)}</p>`;
    }
    if (verdict.ok) return '<p class="trace-muted">本步通过，整轮最终判定也通过。</p>';
    const reasons = Array.isArray(verdict.reasons) ? verdict.reasons : [];
    if (reasons.length) return `<ul class="trace-reasons">${reasons.map(reason => `<li>${esc(reason)}</li>`).join('')}</ul>`;
    if (data.judged === 'fail') return '<p class="trace-muted">日志只记录了 judged=fail，没有记录失败层与原因。</p>';
    return '<p class="trace-muted">未记录失败原因。</p>';
  }

  function detailMarkup(step, data) {
    if (!step) return '<div class="trace-detail-empty">选择一个步骤，查看它的契约对象。</div>';
    const showStepVerdict = step.step === 'verify' || !step.ok || !!step.layer;
    return `<header class="trace-detail-head">
        <div><span class="trace-detail-step">${esc(stepLabel(step.step))}</span><h3>${esc(step.agent || '执行者未记录')}</h3></div>
        <span class="trace-ok ${step.ok ? 'is-ok' : 'is-fail'}">${step.ok ? '通过' : '未通过'}</span>
      </header>
      ${step.note ? `<p class="trace-note">${esc(step.note)}</p>` : ''}
      <section class="trace-section"><h4>契约对象</h4>${contractMarkup(step.contract || {})}</section>
      ${showStepVerdict ? `<section class="trace-section"><h4>本步判词</h4>${stepVerdictMarkup(step)}</section>` : ''}
      <section class="trace-section"><h4>整轮判词</h4>${verdictMarkup(data.verdict || {})}</section>
      <section class="trace-section"><h4>证据</h4>${evidenceMarkup(data)}</section>
      <section class="trace-section"><h4>失败原因</h4>${failureMarkup(step, data)}</section>
      <details class="trace-raw"><summary>步骤原始字段</summary><pre>${esc(JSON.stringify(step, null, 2))}</pre></details>`;
  }

  function warningsMarkup(data) {
    const warnings = Array.isArray(data.warnings) ? data.warnings : [];
    if (!warnings.length) return '';
    return `<details class="trace-warnings" open>
      <summary>数据来源与推断说明（${warnings.length}）</summary>
      <ul>${warnings.map(item => `<li>${esc(item)}</li>`).join('')}</ul>
    </details>`;
  }

  function sourcesMarkup(data) {
    const sources = data.sources || {};
    const parts = [];
    if (sources.flow_log) parts.push(`flow 日志 <code>${esc(sources.flow_log)}</code>`);
    if (sources.trace) parts.push(`旧 tracing <code>${esc(sources.trace)}</code>`);
    if (sources.trace_matched_by) parts.push(`关联方式：${esc(sources.trace_matched_by)}`);
    if (!parts.length) return '';
    return `<p class="trace-sources">数据来源：${parts.join(' · ')}</p>`;
  }

  function resultMarkup(data) {
    const metrics = data.metrics || {};
    const steps = Array.isArray(data.steps) ? data.steps : [];
    const layer = String(data.failure_layer || (data.verdict && data.verdict.layer) || '');
    const calls = metrics.model_calls == null
      ? '未记录'
      : `${metrics.model_calls}${metrics.model_calls_estimated ? '（推断）' : ''}`;
    const cost = metrics.cost_yuan == null ? '未计算' : `¥ ${metrics.cost_yuan}`;
    return `<section class="trace-summary">
        <div class="trace-question">
          <span class="eyebrow">TRACE · ${esc(data.turn_id || '')}</span>
          <h2>${esc(data.question || '（未记录问题）')}</h2>
          <div class="trace-tags">
            <span class="trace-tag">${esc(data.tier || '档位未记录')}</span>
            <span class="trace-tag ${data.judged === 'pass' ? 'is-ok' : 'is-fail'}">${data.judged === 'pass' ? '判定通过' : '判定未通过'}</span>
            ${data.cache_hit ? '<span class="trace-tag">缓存命中</span>' : ''}
            ${data.evidence_n != null ? `<span class="trace-tag">证据 ${esc(data.evidence_n)} 条</span>` : ''}
            ${data.refusal_state && data.refusal_state.state ? `<span class="trace-tag">拒答三态 · ${esc(data.refusal_state.state)}</span>` : ''}
            ${layerClass(layer) ? `<span class="trace-tag trace-tag-layer ${layerClass(layer)}">失败层 · ${esc(layerLabel(layer) || layer)}</span>` : ''}
          </div>
        </div>
        <div class="trace-metrics">
          <div><span>总耗时</span><strong>${esc(fmtMs(data.latency_ms))}</strong></div>
          <div><span>模型调用次数</span><strong>${esc(calls)}</strong><small>${esc(metrics.model_calls_note || '')}</small></div>
          <div><span>成本</span><strong>${esc(cost)}</strong><small>${esc(metrics.cost_note || '')}</small></div>
        </div>
      </section>
      ${legendMarkup()}
      <div class="trace-layout">
        <section class="trace-timeline" aria-label="步骤时间轴">
          ${steps.length ? steps.map(stepButton).join('') : '<p class="trace-muted">这条轨迹没有步骤。</p>'}
        </section>
        <aside class="trace-detail" aria-live="polite">${detailMarkup(steps[ui.selected], data)}</aside>
      </div>
      ${warningsMarkup(data)}
      ${sourcesMarkup(data)}`;
  }

  function bodyMarkup() {
    if (ui.loading) {
      return '<div class="quiet-empty trace-loading"><p>正在读取轨迹…</p></div>';
    }
    if (ui.error) {
      return `<div class="trace-error"><strong>${esc(ui.error)}</strong><p>请检查 turn_id 是否来自 data/logs/trace-*.jsonl，并确认已登录。</p></div>`;
    }
    if (!ui.data) {
      return `<div class="quiet-empty trace-empty">${icon('branch')}<h2>还没有可查看的问答轨迹</h2><p>输入上方 turn_id 后，这里会显示步骤时间轴、契约对象与判词。</p></div>`;
    }
    return resultMarkup(ui.data);
  }

  function render() {
    const main = $('#main');
    if (!main) return;
    main.innerHTML = `<div class="page-content trace-page">
      <div class="page-title">
        <div><h1>问答轨迹</h1><p class="trace-sub">输入一条真实问答的 turn_id，查看每一步、契约对象与失败归因。</p></div>
        <span class="trace-status">只读</span>
      </div>
      <form id="trace-lookup-form" class="trace-lookup" autocomplete="off">
        <label class="form-label" for="trace-turn-input">turn_id</label>
        <div class="trace-lookup-row">
          <input id="trace-turn-input" class="field" name="turn_id" maxlength="64" placeholder="例如 6d42f19d181d" value="${esc(ui.turnId)}">
          <button class="primary" type="submit">查看轨迹</button>
        </div>
        <p class="trace-hint">turn_id 记录在 data/logs/trace-*.jsonl 的每一轮问答里。页面只读，不修改任何记录。</p>
      </form>
      <div id="trace-root">${bodyMarkup()}</div>
    </div>`;
    if (typeof softenScene === 'function') softenScene();
  }

  function selectStep(index) {
    if (!ui.data) return;
    const steps = ui.data.steps || [];
    if (!Number.isInteger(index) || index < 0 || index >= steps.length) return;
    ui.selected = index;
    document.querySelectorAll('[data-trace-step]').forEach(button => {
      const on = Number(button.dataset.traceStep) === index;
      button.classList.toggle('active', on);
      button.setAttribute('aria-pressed', String(on));
    });
    const detail = $('.trace-detail');
    if (detail) detail.innerHTML = detailMarkup(steps[index], ui.data);
  }

  async function lookup(turnId) {
    const value = String(turnId || '').trim();
    if (!value) {
      if (typeof toast === 'function') toast('请先输入 turn_id。');
      return;
    }
    ui.turnId = value;
    ui.loading = true;
    ui.error = '';
    ui.data = null;
    ui.selected = 0;
    render();
    if (!window.RagbotApi || typeof RagbotApi.trace !== 'function') {
      ui.loading = false;
      ui.error = '后端接口未加载，无法读取轨迹。';
      render();
      return;
    }
    try {
      const data = await RagbotApi.trace(value);
      ui.data = data;
      const steps = data.steps || [];
      let index = steps.findIndex(step => step.is_fallback);
      if (index < 0) index = steps.findIndex(step => !step.ok);
      ui.selected = index < 0 ? 0 : index;
    } catch (error) {
      if (error.status === 401) ui.error = '请先登录后查看问答轨迹。';
      else if (error.status === 404) ui.error = '找不到这条轨迹';
      else ui.error = '读取失败：' + (error.message || '未知错误');
    } finally {
      ui.loading = false;
      render();
    }
  }

  document.addEventListener('click', event => {
    const trigger = event.target.closest('[data-trace-step]');
    if (!trigger) return;
    event.preventDefault();
    selectStep(Number(trigger.dataset.traceStep));
  });

  document.addEventListener('submit', event => {
    if (event.target.id !== 'trace-lookup-form') return;
    event.preventDefault();
    const input = $('#trace-turn-input');
    lookup(input ? input.value : '');
  });

  return { render, lookup };
})();
