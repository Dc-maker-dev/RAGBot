// 思维导图：由模型按概念层级生成（缓存），点击节点看摘要与相关资料。
window.RagbotMindmap = (() => {
  const st = { kb: '', data: null, loading: false, error: '', expand: {}, peek: null,
    mindNodes: {}, mindLayout: null, mindView: null, mindPrevPos: null, mindApi: null };
  const api = () => window.RagbotApi;
  const MIND_ROW = 64, MIND_H = 42, MIND_GAP = 120;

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

  async function load(refresh) {
    const kb = currentKb();
    if (!kb) { st.error = '还没有可用的知识库。'; render(); return; }
    st.kb = kb; st.loading = true; st.error = ''; st.peek = null; st.expand = {};
    st.mindView = null; st.mindPrevPos = null;
    render();
    try {
      const params = new URLSearchParams({ kb });
      if (refresh) params.set('refresh', '1');
      const data = await api().request('/api/mindmap?' + params.toString());
      let seq = 0;
      const prep = node => {
        node.path = { id: 'm' + (++seq) };
        node.count = (node.children || []).length;
        (node.children || []).forEach(prep);
        return node;
      };
      const root = prep(data.tree);
      st.expand = {};
      (root.children || []).forEach(node => {
        if ((node.children || []).length) {
          st.expand[pathKey(node)] = true;
          (node.children || []).forEach(child => { if ((child.children || []).length) st.expand[pathKey(child)] = true; });
        }
      });
      st.data = { root, cached: data.cached, kb_name: data.kb_name };
    } catch (error) {
      const message = (error && error.message) || '生成思维导图失败';
      st.error = message;
    }
    st.loading = false;
    render();
  }

  function mindWidth(label) {
    return Math.round(Math.min(320, Math.max(110, 36 + String(label || '').length * 14.4 + 26)));
  }
  function mindLabel(node) {
    const text = String((node && node.title) || '');
    return text.length > 18 ? text.slice(0, 17) + '…' : text;
  }
  function pathKey(node) { return JSON.stringify((node && node.path) || {}); }

  function layoutOf(root) {
    const nodes = [], links = [];
    let cursor = 0;
    const isOpen = (node, depth) => depth === 0 || !!st.expand[pathKey(node)];
    const place = (node, depth, parent) => {
      const key = pathKey(node);
      const kids = (isOpen(node, depth) && node.children && node.children.length) ? node.children : [];
      let y;
      if (kids.length) {
        const ys = kids.map(kid => {
          const childY = place(kid, depth + 1, node);
          links.push({ from: key, to: pathKey(kid) });
          return childY;
        });
        y = (ys[0] + ys[ys.length - 1]) / 2;
      } else {
        y = cursor * MIND_ROW + MIND_ROW / 2;
        cursor++;
      }
      nodes.push({ key, node, depth, y: Math.round(y), parent: parent ? pathKey(parent) : '',
        w: mindWidth(mindLabel(node)), open: kids.length > 0,
        hasKids: !!(node.children && node.children.length) });
      return y;
    };
    place(root, 0, null);
    const widths = [];
    for (const row of nodes) widths[row.depth] = Math.max(widths[row.depth] || 0, row.w);
    const xs = [0];
    for (let depth = 1; depth < widths.length; depth++) xs[depth] = xs[depth - 1] + widths[depth - 1] + MIND_GAP;
    for (const row of nodes) row.x = Math.round(xs[row.depth]);
    const height = Math.max(MIND_ROW, cursor * MIND_ROW) + 48;
    const width = (xs[widths.length - 1] || 0) + (widths[widths.length - 1] || 0) + 70;
    return { nodes, links, width, height, byKey: Object.fromEntries(nodes.map(row => [row.key, row])) };
  }

  function markup() {
    const root = st.data.root;
    const layout = layoutOf(root);
    st.mindLayout = layout;
    st.mindNodes = {};
    const parts = [];
    for (const link of layout.links) {
      const a = layout.byKey[link.from], b = layout.byKey[link.to];
      if (!a || !b) continue;
      const x1 = a.x + a.w + (a.hasKids ? 32 : 10), y1 = a.y;
      const x2 = b.x - 10, y2 = b.y, mid = (x1 + x2) / 2;
      parts.push(`<path class="mind-link" data-from="${esc(link.from)}" data-to="${esc(link.to)}" d="M${x1} ${y1} C${mid} ${y1}, ${mid} ${y2}, ${x2} ${y2}"/>`);
    }
    for (const row of layout.nodes) {
      const { node, key, depth, x, y, w } = row;
      st.mindNodes[key] = node;
      const toggle = row.hasKids
        ? `<g class="mind-toggle" data-action="mind-toggle" data-key="${esc(key)}" transform="translate(${w + 17} 0)" role="button" tabindex="0" aria-label="${row.open ? '收起' : '展开'} ${esc(mindLabel(node))}"><circle r="10"/><text y="1" text-anchor="middle">${row.open ? '‹' : '›'}</text></g>`
        : '';
      parts.push(`<g class="mind-node" data-action="mind-open" data-key="${esc(key)}" data-depth="${depth}" transform="translate(${x} ${y})">` +
        `<title>${esc(node.title || '')}</title>` +
        `<rect class="mind-pill" x="0" y="${-MIND_H / 2}" width="${w}" height="${MIND_H}" rx="12"/>` +
        `<text class="mind-title" x="19" y="5">${esc(mindLabel(node))}</text>` +
        toggle + `</g>`);
    }
    return `<div class="mindmap-stage"><svg class="mind" viewBox="0 0 ${layout.width} ${layout.height}" role="img" aria-label="知识导图"><g id="mind-viewport">${parts.join('')}</g></svg>` +
      `<div class="mind-controls"><button data-action="mind-fit" aria-label="适应画布">⤢</button><button data-action="mind-zoom" data-delta="1" aria-label="放大">+</button><button data-action="mind-zoom" data-delta="-1" aria-label="缩小">−</button></div></div>`;
  }

  function panelMarkup() {
    if (!st.peek) return '<p class="mind-panel-empty"></p>';
    if (st.peek.loading) return `<section class="mind-panel"><h2>${esc(st.peek.title)}</h2><p class="mind-panel-note">正在查找相关资料…</p></section>`;
    const items = (st.peek.items || []).map(row => `<article><small>${esc(displayFileName(row.source || ''))}</small><p>${esc(cleanDocumentText(row.text || '').slice(0, 220))}</p></article>`).join('');
    return `<section class="mind-panel"><header><h2>${esc(st.peek.title)}</h2><button data-action="mind-close" aria-label="关闭">×</button></header>` +
      `${st.peek.summary ? `<p class="mind-summary">${esc(st.peek.summary)}</p>` : ''}` +
      `<div class="mind-related">${items || '<p class="mind-panel-note">资料里没有找到相关片段。</p>'}</div></section>`;
  }

  function bindMind() {
    const svg = document.querySelector('.mindmap-stage svg.mind');
    if (!svg || !st.mindLayout) return;
    const viewport = svg.querySelector('#mind-viewport');
    const layout = st.mindLayout;
    const rect = svg.getBoundingClientRect();
    const vw = Math.max(320, Math.round(rect.width) || 900);
    const vh = Math.max(280, Math.round(rect.height) || 560);
    svg.setAttribute('viewBox', `0 0 ${vw} ${vh}`);
    const fitView = () => {
      const scale = Math.min(1, (vw - 60) / layout.width, (vh - 52) / layout.height);
      st.mindView = { scale, vw, tx: (vw - layout.width * scale) / 2, ty: (vh - layout.height * scale) / 2 };
    };
    if (!st.mindView || Math.abs((st.mindView.vw || 0) - vw) > 40) fitView();
    const apply = () => viewport.setAttribute('transform', `translate(${st.mindView.tx} ${st.mindView.ty}) scale(${st.mindView.scale})`);
    apply();

    const reduce = matchMedia('(prefers-reduced-motion: reduce)').matches;
    if (!reduce) {
      const els = [...viewport.querySelectorAll('.mind-node')];
      const prev = st.mindPrevPos;
      layout.nodes.forEach((row, i) => {
        const el = els[i];
        if (!el) return;
        const old = prev && prev[row.key];
        if (old) {
          const dx = old.x - row.x, dy = old.y - row.y;
          if (Math.abs(dx) > .5 || Math.abs(dy) > .5) {
            el.animate([{ transform: `translate(${dx}px, ${dy}px)` }, { transform: 'translate(0px, 0px)' }],
              { duration: 380, easing: 'cubic-bezier(.22,.68,.16,1)' });
          }
        } else {
          const parent = prev && row.parent ? prev[row.parent] : null;
          const fromX = parent ? parent.x - row.x : -22;
          const fromY = parent ? parent.y - row.y : 0;
          el.animate([{ opacity: 0, transform: `translate(${fromX}px, ${fromY}px) scale(.9)` },
            { opacity: 1, transform: 'translate(0px, 0px) scale(1)' }],
            { duration: 320, delay: Math.min(140, row.depth * 28), easing: 'cubic-bezier(.22,.68,.16,1)', fill: 'backwards' });
        }
      });
      viewport.querySelectorAll('.mind-link').forEach(path => path.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 360, easing: 'ease-out', fill: 'backwards' }));
    }
    st.mindPrevPos = Object.fromEntries(layout.nodes.map(row => [row.key, { x: row.x, y: row.y }]));

    const toBox = event => {
      const box = svg.getBoundingClientRect(), base = svg.viewBox.baseVal;
      return { x: (event.clientX - box.left) * base.width / box.width, y: (event.clientY - box.top) * base.height / box.height };
    };
    const zoomAt = (point, factor) => {
      const view = st.mindView;
      const next = Math.min(3, Math.max(0.25, view.scale * factor));
      view.tx = point.x - (point.x - view.tx) * (next / view.scale);
      view.ty = point.y - (point.y - view.ty) * (next / view.scale);
      view.scale = next;
      apply();
    };
    svg.addEventListener('wheel', event => { event.preventDefault(); zoomAt(toBox(event), event.deltaY < 0 ? 1.12 : 0.89); }, { passive: false });
    let drag = null;
    svg.addEventListener('pointerdown', event => {
      if (event.target.closest('.mind-node')) return;
      const point = toBox(event);
      drag = { x: point.x, y: point.y, tx: st.mindView.tx, ty: st.mindView.ty };
      svg.setPointerCapture(event.pointerId);
      svg.style.cursor = 'grabbing';
    });
    svg.addEventListener('pointermove', event => {
      if (!drag) return;
      const point = toBox(event);
      st.mindView.tx = drag.tx + (point.x - drag.x);
      st.mindView.ty = drag.ty + (point.y - drag.y);
      apply();
    });
    const stop = () => { drag = null; svg.style.cursor = ''; };
    svg.addEventListener('pointerup', stop);
    svg.addEventListener('pointercancel', stop);
    st.mindApi = { zoom: delta => zoomAt({ x: vw / 2, y: vh / 2 }, delta > 0 ? 1.18 : 0.85), fit: () => { fitView(); apply(); } };

    const chainOf = key => {
      const out = [];
      let row = layout.byKey[key];
      while (row) { out.push(row.key); row = row.parent ? layout.byKey[row.parent] : null; }
      return new Set(out);
    };
    svg.addEventListener('pointerover', event => {
      const node = event.target.closest('.mind-node');
      if (!node) return;
      const active = chainOf(node.dataset.key);
      viewport.querySelectorAll('.mind-node').forEach(item => item.classList.toggle('dim', !active.has(item.dataset.key)));
      viewport.querySelectorAll('.mind-link').forEach(item => item.classList.toggle('dim', !(active.has(item.dataset.from) && active.has(item.dataset.to))));
    });
    svg.addEventListener('pointerout', event => {
      if (event.target.closest('.mind-node') && !event.relatedTarget?.closest?.('.mind-node')) {
        viewport.querySelectorAll('.mind-node.dim,.mind-link.dim').forEach(item => item.classList.remove('dim'));
      }
    });
  }

  async function openNode(node) {
    st.peek = { title: node.title || '', summary: node.summary || '', items: [], loading: true };
    render();
    try {
      const data = await api().search(node.title || '', currentKb(), 5);
      st.peek = { title: node.title || '', summary: node.summary || '', items: data.hits || [], loading: false };
    } catch (error) {
      st.peek = { title: node.title || '', summary: node.summary || '', items: [], loading: false };
    }
    render();
  }

  function render() {
    const main = $('#main');
    if (!main) return;
    const options = kbs().map(item => {
      const id = item.kb_id || item.id || item.name;
      return `<option value="${esc(id)}" ${id === currentKb() ? 'selected' : ''}>${esc(item.name || item.title || id)}</option>`;
    }).join('');
    const body = st.loading
      ? '<div class="generation-wait"><span class="stage-orbit" aria-hidden="true"><i></i><i></i><i></i><i></i></span><p>正在生成思维导图<span class="wait-dots"><i></i><i></i><i></i></span></p></div>'
      : st.error
        ? `<div class="quiet-empty"><p>${esc(st.error)}</p><button class="outline-button" data-action="mind-retry">重试</button></div>`
        : st.data && st.data.root ? markup() + panelMarkup()
          : '<div class="quiet-empty"><p>这个知识库还没有内容。</p></div>';
    main.innerHTML = `<div class="page-content mindmap-page${st.peek ? ' has-panel' : ''}">
      <div class="page-title"><h1>思维导图</h1></div>
      <div class="map-tabs"><button data-action="map-tab" data-page="mindmap" class="active">思维导图</button><button data-action="map-tab" data-page="graph">知识网络</button></div>
      <div class="mindmap-toolbar"><select class="field mindmap-kb" aria-label="选择知识库">${options}</select><button class="outline-button" data-action="mind-refresh">重新生成</button></div>
      ${body}
    </div>`;
    if (!st.loading && !st.error && st.data && st.data.root) bindMind();
  }

  function bind() {
    document.addEventListener('change', event => {
      if (event.target.classList.contains('mindmap-kb')) { st.kb = event.target.value; st.mindView = null; load(false); }
    });
    document.addEventListener('click', event => {
      const target = event.target.closest('[data-action]');
      const action = target && target.dataset.action;
      if (action === 'map-tab') { if (typeof navigate === 'function') navigate(target.dataset.page); return; }
      if (action === 'mind-retry') load(false);
      if (action === 'mind-refresh') load(true);
      if (action === 'mind-toggle') {
        event.preventDefault();
        const key = target.dataset.key, node = st.mindNodes[key];
        if (!node || !(node.children || []).length) return;
        st.expand[key] = !st.expand[key];
        st.mindView = null;
        render();
      }
      if (action === 'mind-open') {
        event.preventDefault();
        const node = st.mindNodes[target.dataset.key];
        if (node) openNode(node);
      }
      if (action === 'mind-close') { st.peek = null; render(); }
      if (action === 'mind-fit') { if (st.mindApi) st.mindApi.fit(); }
      if (action === 'mind-zoom') { if (st.mindApi) st.mindApi.zoom(Number(target.dataset.delta)); }
    });
  }

  let bound = false;
  return {
    render() {
      if (!bound) { bind(); bound = true; }
      if (!st.data && !st.loading) { load(false); return; }
      render();
    },
  };
})();
