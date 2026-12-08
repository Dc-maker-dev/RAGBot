// 知识网络：把片段里反复一起出现的术语连成一张可拖拽的图。
// 数据来自后端 /api/graph（真实片段共现），不是模型现编的概念图。
window.RagbotGraph = (() => {
  const st = { kb: '', data: null, loading: false, error: '', limit: 70, selected: '', view: null,
    nodes: [], links: [], alpha: 0, raf: 0, dragging: null, hover: '' };

  const api = () => window.RagbotApi;
  function kbs() {
    const list = (typeof state !== 'undefined' && Array.isArray(state.kbList)) ? state.kbList : [];
    return list.map(item => typeof item === 'string' ? { kb_id: item, name: item } : item);
  }
  function currentKb() {
    if (st.kb) return st.kb;
    if (typeof state !== 'undefined' && state.kbId) return state.kbId;
    const first = kbs()[0];
    return first ? (first.kb_id || first.id || first.name) : '';
  }
  function currentKbName() {
    const item = kbs().find(row => (row.kb_id || row.id || row.name) === currentKb());
    return (item && (item.name || item.title)) || currentKb() || '资料库';
  }

  async function load(refresh) {
    const kb = currentKb();
    if (!kb) { st.error = '还没有可用的知识库。'; render(); return; }
    st.kb = kb; st.loading = true; st.error = ''; st.selected = '';
    render();
    try {
      const params = new URLSearchParams({ kb, limit: String(st.limit) });
      if (refresh) params.set('refresh', '1');
      st.data = await api().request('/api/graph?' + params.toString());
    } catch (error) {
      const message = (error && error.message) || '读取知识网络失败';
      st.error = /Failed to fetch|NetworkError|Load failed/i.test(message)
        ? '读不到服务：后端可能没启动。重启 design_crane/start.ps1 后再试。'
        : message;
    }
    st.loading = false;
    render();
  }

  function radiusOf(node) {
    const count = node.count || 1;
    return Math.min(11, Math.max(5, 3.6 + Math.sqrt(count) * 0.72));
  }

  function layout() {
    const data = st.data || { nodes: [], edges: [] };
    const n = data.nodes.length;
    st.nodes = data.nodes.map((node, i) => {
      const angle = i * 2.399963;
      const radius = 40 + Math.sqrt(i + 1) * 22;
      return { ...node, x: Math.cos(angle) * radius, y: Math.sin(angle) * radius,
        vx: 0, vy: 0, r: radiusOf(node), rank: i };
    });
    const index = new Map(st.nodes.map((node, i) => [node.id, i]));
    st.links = (data.edges || []).map(edge => ({
      source: index.get(edge.source), target: index.get(edge.target), weight: edge.weight,
    })).filter(edge => edge.source != null && edge.target != null);
    st.alpha = 1; st.fittedOnce = false;
  }

  function fit(stage, svg) {
    if (!st.nodes.length) return;
    const rect = svg.getBoundingClientRect();
    const width = Math.max(320, rect.width || 900), height = Math.max(280, rect.height || 560);
    const xs = st.nodes.map(n => n.x), ys = st.nodes.map(n => n.y);
    const minX = Math.min(...xs) - 50, maxX = Math.max(...xs) + 50;
    const minY = Math.min(...ys) - 50, maxY = Math.max(...ys) + 50;
    const scale = Math.min(1.6, Math.max(0.25, Math.min(width / (maxX - minX), height / (maxY - minY))));
    st.view = { scale, tx: (width - (minX + maxX) * scale) / 2, ty: (height - (minY + maxY) * scale) / 2 };
    applyView(svg);
  }

  function applyView(svg) {
    const viewport = svg && svg.querySelector('#graph-viewport');
    if (!viewport || !st.view) return;
    viewport.setAttribute('transform',
      `translate(${st.view.tx} ${st.view.ty}) scale(${st.view.scale})`);
    labelVisibility(svg);
  }

  function labelVisibility(svg) {
    if (!svg) return;
    const scale = st.view ? st.view.scale : 1;
    svg.querySelectorAll('.graph-node').forEach(element => {
      const rank = Number(element.dataset.rank || 0);
      const text = element.querySelector('text');
      if (!text) return;
      const show = scale >= 1.25 || rank < 20 || element.classList.contains('active') || element.classList.contains('hover');
      text.style.opacity = show ? '1' : '0';
    });
  }

  function simulate(update,onSettle,onFit) {
    cancelAnimationFrame(st.raf);
    const nodes = st.nodes, links = st.links;
    const step = () => {
      const alpha = Math.max(0.002, st.alpha);
      // 斥力：节点之间保持可读的距离
      for (let i = 0; i < nodes.length; i++) {
        const a = nodes[i];
        for (let j = i + 1; j < nodes.length; j++) {
          const b = nodes[j];
          let dx = a.x - b.x, dy = a.y - b.y;
          let dist2 = dx * dx + dy * dy;
          if (dist2 < 1) { dx = (Math.random() - .5) * 2; dy = (Math.random() - .5) * 2; dist2 = dx * dx + dy * dy + .1; }
          const force = Math.min(11, 1400 / dist2);
          const dist = Math.sqrt(dist2) || 1;
          a.vx += (dx / dist) * force; a.vy += (dy / dist) * force;
          b.vx -= (dx / dist) * force; b.vy -= (dy / dist) * force;
        }
      }
      // 弹簧：共享片段的术语互相拉近
      for (const link of links) {
        const a = nodes[link.source], b = nodes[link.target];
        if (!a || !b) continue;
        const dx = b.x - a.x, dy = b.y - a.y;
        const dist = Math.sqrt(dx * dx + dy * dy) || 1;
        const desired = 148 + Math.min(80, 240 / Math.max(1, link.weight));
        const force = (dist - desired) * 0.012;
        a.vx += (dx / dist) * force; a.vy += (dy / dist) * force;
        b.vx -= (dx / dist) * force; b.vy -= (dy / dist) * force;
      }
      // 向心 + 碰撞 + 积分
      for (const node of nodes) {
        if (node.fixed) continue;
        node.vx += (0 - node.x) * 0.0008;
        node.vy += (0 - node.y) * 0.0008;
        node.x += node.vx * alpha;
        node.y += node.vy * alpha;
        node.vx *= 0.86; node.vy *= 0.86;
      }
      for (let i = 0; i < nodes.length; i++) {
        const a = nodes[i];
        for (let j = i + 1; j < nodes.length; j++) {
          const b = nodes[j];
          let dx = b.x - a.x, dy = b.y - a.y;
          const dist = Math.sqrt(dx * dx + dy * dy) || 1;
          const min = Math.max(a.r + b.r + 14, Math.min(96, (a.label.length + b.label.length) * 3.2));
          if (dist < min) {
            const push = (min - dist) / 2;
            dx /= dist; dy /= dist;
            if (!a.fixed) { a.x -= dx * push; a.y -= dy * push; }
            if (!b.fixed) { b.x += dx * push; b.y += dy * push; }
          }
        }
      }
      update();
      st.alpha *= 0.95;
      if (st.alpha < 0.22 && !st.fittedOnce) { st.fittedOnce = true; if (onFit) onFit(); }
      if (st.alpha > 0.02 || st.dragging) st.raf = requestAnimationFrame(step);
      else if (onSettle) onSettle();
    };
    st.raf = requestAnimationFrame(step);
  }

  function draw() {
    const stage = document.querySelector('#graph-stage');
    if (!stage) return;
    if (!st.nodes.length) { stage.innerHTML = '<div class="graph-empty">这个库里还没有足够的共现术语。</div>'; return; }
    const width = Math.max(320, stage.clientWidth || 900);
    const height = Math.max(320, stage.clientHeight || 560);
    stage.innerHTML =
      `<svg class="graph-svg" viewBox="0 0 ${width} ${height}" role="img" aria-label="知识网络图">` +
      `<g id="graph-viewport"><g class="graph-links"></g><g class="graph-nodes"></g></g></svg>` +
      `<div class="graph-controls"><button data-action="graph-fit" aria-label="适应画布">⤢</button>` +
      `<button data-action="graph-zoom" data-delta="1" aria-label="放大">+</button>` +
      `<button data-action="graph-zoom" data-delta="-1" aria-label="缩小">−</button></div>`;
    const svg = stage.querySelector('svg');
    const viewport = svg.querySelector('#graph-viewport');
    const linksGroup = viewport.querySelector('.graph-links');
    const nodesGroup = viewport.querySelector('.graph-nodes');
    const maxDegree = Math.max(1, ...st.nodes.map(n => n.degree || 1));
    const lineElements = st.links.map(link => {
      const line = document.createElementNS('http://www.w3.org/2000/svg', 'line');
      line.setAttribute('class', 'graph-link');
      line.setAttribute('stroke-width', String(0.6 + Math.log1p(link.weight || 1) * 0.6));
      line.setAttribute('opacity', String(0.28 + Math.min(0.42, (link.weight || 1) / 40)));
      linksGroup.append(line);
      return line;
    });
    const nodeElements = st.nodes.map((node, index) => {
      const group = document.createElementNS('http://www.w3.org/2000/svg', 'g');
      group.setAttribute('class', 'graph-node');
      group.dataset.id = node.id;
      group.dataset.rank = String(node.rank);
      group.dataset.index = String(index);
      const strength = Math.min(1, (node.degree || 0) / maxDegree);
      const circle = document.createElementNS('http://www.w3.org/2000/svg', 'circle');
      circle.setAttribute('r', String(node.r));
      circle.setAttribute('fill', `hsl(168 ${22 + Math.round(strength * 8)}% ${46 - Math.round(strength * 10)}%)`);
      circle.setAttribute('class', 'graph-dot');
      const text = document.createElementNS('http://www.w3.org/2000/svg', 'text');
      text.setAttribute('class', 'graph-label');
      text.setAttribute('y', String(node.r + 15));
      text.setAttribute('text-anchor', 'middle');
      text.textContent = node.label.length > 16 ? node.label.slice(0, 15) + '…' : node.label;
      group.append(circle, text);
      nodesGroup.append(group);
      return { group, circle, text };
    });
    const update = () => {
      st.links.forEach((link, i) => {
        const a = st.nodes[link.source], b = st.nodes[link.target];
        const line = lineElements[i];
        if (!a || !b || !line) return;
        line.setAttribute('x1', a.x); line.setAttribute('y1', a.y);
        line.setAttribute('x2', b.x); line.setAttribute('y2', b.y);
      });
      st.nodes.forEach((node, i) => {
        const element = nodeElements[i];
        if (!element) return;
        element.group.setAttribute('transform', `translate(${node.x} ${node.y})`);
      });
    };
    update();
    fit(stage, svg);
    st.settled=false;
    simulate(update,()=>{if(!st.settled){st.settled=true;fit(stage,svg);}},()=>fit(stage,svg));

    // 入场：节点逐个淡入，别一下糊上来
    if (!matchMedia('(prefers-reduced-motion: reduce)').matches) {
      nodeElements.forEach((element, i) => element.group.animate(
        [{ opacity: 0, transform: 'translate(0px, 0px) scale(.2)' }, { opacity: 1 }],
        { duration: 360, delay: Math.min(420, i * 12), easing: 'cubic-bezier(.22,.68,.16,1)', fill: 'backwards' }));
    }
    bind(stage, svg, applyView);
    updatePanel();
  }

  function neighborsOf(id) {
    const set = new Set();
    for (const link of st.links) {
      const a = st.nodes[link.source], b = st.nodes[link.target];
      if (!a || !b) continue;
      if (a.id === id) set.add(b.id);
      if (b.id === id) set.add(a.id);
    }
    return [...set];
  }

  function select(id) {
    st.selected = st.selected === id ? '' : id;
    document.querySelector('.graph-page')?.classList.toggle('has-selection', !!st.selected);
    const active = st.selected ? new Set([st.selected, ...neighborsOf(st.selected)]) : null;
    document.querySelectorAll('.graph-node').forEach(element => {
      const on = !active || active.has(element.dataset.id);
      element.classList.toggle('dim', !!active && !on);
      element.classList.toggle('active', element.dataset.id === st.selected);
    });
    document.querySelectorAll('.graph-link').forEach((line, i) => {
      const link = st.links[i];
      const a = link && st.nodes[link.source], b = link && st.nodes[link.target];
      const on = !active || (a && active.has(a.id) && b && active.has(b.id));
      line.style.opacity = on ? '' : '.06';
    });
    updatePanel();
  }

  function updatePanel() {
    const panel = document.querySelector('#graph-panel');
    if (!panel) return;
    const node = st.nodes.find(row => row.id === st.selected);
    if (!node) { panel.innerHTML = ''; return; }
    const neighbors = neighborsOf(node.id).slice(0, 12).map(id => st.nodes.find(row => row.id === id)).filter(Boolean);
    panel.innerHTML = `<header><h2>${esc(node.label)}</h2><button data-action="graph-clear" aria-label="清除选择">×</button></header>` +
      `<p class="graph-panel-meta">出现在 ${node.count} 个片段 · 连接 ${node.degree} 个概念</p>` +
      `<div class="graph-neighbor-list">${neighbors.map(row => `<button data-action="graph-select" data-term="${esc(row.id)}">${esc(row.label)}<small>${row.degree}</small></button>`).join('') || '<p class="graph-panel-empty">暂时没有相连的概念。</p>'}</div>` +
      `<button class="outline-button graph-ask" data-action="graph-ask" data-term="${esc(node.label)}">围绕它提问</button>`;
  }

  function bind(stage, svg, applyView) {
    let drag = null;
    const toBox = event => {
      const rect = svg.getBoundingClientRect(), box = svg.viewBox.baseVal;
      return { x: (event.clientX - rect.left) * box.width / rect.width,
        y: (event.clientY - rect.top) * box.height / rect.height };
    };
    svg.addEventListener('wheel', event => {
      event.preventDefault();
      if (!st.view) return;
      const point = toBox(event);
      const next = Math.min(3.2, Math.max(0.25, st.view.scale * (event.deltaY < 0 ? 1.12 : 0.89)));
      st.view.tx = point.x - (point.x - st.view.tx) * (next / st.view.scale);
      st.view.ty = point.y - (point.y - st.view.ty) * (next / st.view.scale);
      st.view.scale = next;
      applyView(svg);
    }, { passive: false });
    svg.addEventListener('pointerdown', event => {
      const nodeElement = event.target.closest('.graph-node');
      if (nodeElement) {
        const node = st.nodes[Number(nodeElement.dataset.index)];
        if (!node) return;
        drag = { node, x: node.x, y: node.y, startX: event.clientX, startY: event.clientY, moved: false };
        node.fixed = true;
        svg.setPointerCapture(event.pointerId);
        st.alpha = Math.max(st.alpha, .18);
        simulate(() => updatePositions(svg));
        return;
      }
      const point = toBox(event);
      drag = { pan: true, x: point.x, y: point.y, tx: st.view.tx, ty: st.view.ty };
      svg.setPointerCapture(event.pointerId);
      svg.style.cursor = 'grabbing';
    });
    svg.addEventListener('pointermove', event => {
      if (!drag) return;
      if (drag.pan) {
        const point = toBox(event);
        st.view.tx = drag.tx + (point.x - drag.x);
        st.view.ty = drag.ty + (point.y - drag.y);
        applyView(svg);
      } else if (drag.node) {
        const rect = svg.getBoundingClientRect();
        const dx = (event.clientX - drag.startX) / rect.width * svg.viewBox.baseVal.width / (st.view?.scale || 1);
        const dy = (event.clientY - drag.startY) / rect.height * svg.viewBox.baseVal.height / (st.view?.scale || 1);
        drag.node.x = drag.x + dx; drag.node.y = drag.y + dy;
        drag.moved = drag.moved || Math.abs(event.clientX - drag.startX) + Math.abs(event.clientY - drag.startY) > 3;
        updatePositions(svg);
      }
    });
    const stop = event => {
      if (drag && drag.node) {
        drag.node.fixed = false;
        if (!drag.moved) select(drag.node.id);
      }
      drag = null;
      svg.style.cursor = '';
    };
    svg.addEventListener('pointerup', stop);
    svg.addEventListener('pointercancel', stop);
    svg.addEventListener('pointerover', event => {
      const element = event.target.closest('.graph-node');
      if (!element) return;
      element.classList.add('hover');
      const node = st.nodes[Number(element.dataset.index)];
      if (node) {
        element.querySelector('text').style.opacity = '1';
        stage.title = `${node.label} · ${node.count} 个片段 · ${node.degree} 个连接`;
      }
    });
    svg.addEventListener('pointerout', event => {
      const element = event.target.closest('.graph-node');
      if (!element) return;
      element.classList.remove('hover');
      labelVisibility(svg);
    });
  }

  function updatePositions(svg) {
    const stage = svg && svg.closest('#graph-stage');
    if (!stage) return;
    const lines = stage.querySelectorAll('.graph-link');
    const groups = stage.querySelectorAll('.graph-node');
    st.links.forEach((link, i) => {
      const a = st.nodes[link.source], b = st.nodes[link.target], line = lines[i];
      if (!a || !b || !line) return;
      line.setAttribute('x1', a.x); line.setAttribute('y1', a.y);
      line.setAttribute('x2', b.x); line.setAttribute('y2', b.y);
    });
    st.nodes.forEach((node, i) => {
      const group = groups[i];
      if (group) group.setAttribute('transform', `translate(${node.x} ${node.y})`);
    });
  }

  function render() {
    const main = $('#main');
    if (!main) return;
    const list = kbs();
    const options = list.map(item => {
      const id = item.kb_id || item.id || item.name;
      return `<option value="${esc(id)}" ${id === currentKb() ? 'selected' : ''}>${esc(item.name || item.title || id)}</option>`;
    }).join('');
    const data = st.data || { nodes: [], edges: [], sampled: 0, total_docs: 0 };
    main.innerHTML = `<div class="page-content graph-page${st.selected?' has-selection':''}">
      <div class="page-title"><h1>知识网络</h1></div>
      <div class="map-tabs"><button data-action="map-tab" data-page="mindmap">思维导图</button><button data-action="map-tab" data-page="graph" class="active">知识网络</button></div>
      <div class="graph-toolbar">
        <select class="field graph-kb" aria-label="选择知识库">${options}</select>
        <select class="field graph-limit" aria-label="概念数量">
          <option value="40" ${st.limit === 40 ? 'selected' : ''}>40 个概念</option>
          <option value="70" ${st.limit === 70 ? 'selected' : ''}>70 个概念</option>
          <option value="100" ${st.limit === 100 ? 'selected' : ''}>100 个概念</option>
        </select>
        <button class="outline-button" data-action="graph-refresh">重新计算</button>
        <span class="graph-stats">${st.loading ? '正在整理…' : st.error ? '' : `${data.nodes.length} 个概念 · ${data.edges.length} 条连接`}</span>
      </div>
      ${st.loading ? '<div class="quiet-empty"><p>正在整理知识网络<span class="wait-dots"><i></i><i></i><i></i></span></p></div>' : st.error ? `<div class="quiet-empty"><p>${esc(st.error)}</p><button class="outline-button" data-action="graph-retry">重试</button></div>` : data.nodes.length ? '<div class="graph-stage" id="graph-stage"></div><div class="graph-panel" id="graph-panel"></div>' : '<div class="quiet-empty"><p>这个库里还没有足够的共现术语。</p></div>'}
    </div>`;
    if (!st.loading && !st.error && data.nodes.length) {
      layout();
      draw();
    }
  }

  function bindActions() {
    document.addEventListener('change', event => {
      if (event.target.classList.contains('graph-kb')) { st.kb = event.target.value; load(false); }
      if (event.target.classList.contains('graph-limit')) { st.limit = Number(event.target.value) || 70; load(false); }
    });
    document.addEventListener('click', event => {
      const target = event.target.closest('[data-action]');
      const action = target && target.dataset.action;
      if (action === 'map-tab') { if (typeof navigate === 'function') navigate(target.dataset.page); return; }
      if (action === 'graph-retry') load(false);
      if (action === 'graph-refresh') load(true);
      if (action === 'graph-clear') select('');
      if (action === 'graph-select') select(target.dataset.term || '');
      if (action === 'graph-zoom') {
        const svg = document.querySelector('.graph-svg');
        if (!svg || !st.view) return;
        const rect = svg.getBoundingClientRect();
        const point = { x: rect.width / 2, y: rect.height / 2 };
        const next = Math.min(3.2, Math.max(0.25, st.view.scale * (Number(target.dataset.delta) > 0 ? 1.18 : 0.85)));
        st.view.tx = point.x - (point.x - st.view.tx) * (next / st.view.scale);
        st.view.ty = point.y - (point.y - st.view.ty) * (next / st.view.scale);
        st.view.scale = next;
        applyView(svg);
      }
      if (action === 'graph-fit') {
        const svg = document.querySelector('.graph-svg');
        if (svg) fit(document.querySelector('#graph-stage'), svg);
      }
      if (action === 'graph-ask') {
        const term = target.dataset.term || '';
        if (typeof state !== 'undefined') state.draft = `关于「${term}」，资料里是怎么说的？`;
        if (typeof navigate === 'function') navigate('chat');
        setTimeout(() => { const input = document.querySelector('#question'); if (input) { input.value = state.draft; input.focus(); } }, 60);
      }
    });
  }

  let bound = false;
  return {
    render() {
      if (!bound) { bindActions(); bound = true; }
      if (!st.data && !st.loading) { load(false); return; }
      render();
    },
  };
})();
