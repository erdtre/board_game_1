/**
 * 地图 + 场景编辑器。
 *
 * 两层：
 *   地图（data/maps/*.json）：格子形状、名称、地形类型、地块标签
 *   场景（data/scenarios/*.json）：谁站在哪一格、属于哪个派系、带哪些技能
 *
 * 邻接不手填：保存地图时按"多边形边界距离 ≤ 8px"自动算。
 */

const NS = 'http://www.w3.org/2000/svg';

const svg = document.getElementById('map');
const panel = document.getElementById('panel');
const statusEl = document.getElementById('status');
const idInput = document.getElementById('map-id');
const nameInput = document.getElementById('map-name');

let MAP = null;
let SCENARIO = null;
let TERRAINS = [];
let TAGS = [];
let TEMPLATES = [];
let FACTIONS = [];
let SKILLS = [];
let terrainUrl = null;

let selectedId = null;        // 选中的格
let selectedUnitId = null;    // 选中的单位
let draft = [];
let drag = null;
let drawing = false;
let placing = false;          // 放置单位模式
let placeTemplate = null;
let placeSide = '';

// ---------------------------------------------------------------- 基础

function el(tag, attrs = {}) {
  const node = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
  return node;
}

function status(text, bad = false) {
  statusEl.textContent = text;
  statusEl.style.color = bad ? '#e08a6f' : 'var(--muted)';
}

async function api(path, body) {
  const options = body === undefined
    ? {}
    : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
  const res = await fetch(path, options);
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

function toSvg(evt) {
  const pt = svg.createSVGPoint();
  pt.x = evt.clientX;
  pt.y = evt.clientY;
  const m = svg.getScreenCTM();
  if (!m) return { x: 0, y: 0 };
  const p = pt.matrixTransform(m.inverse());
  return { x: Math.round(p.x * 10) / 10, y: Math.round(p.y * 10) / 10 };
}

function centroid(poly) {
  const n = poly.length;
  const sx = poly.reduce((s, p) => s + p[0], 0);
  const sy = poly.reduce((s, p) => s + p[1], 0);
  return [Math.round((sx / n) * 10) / 10, Math.round((sy / n) * 10) / 10];
}

function selectedCell() {
  return MAP ? MAP.cells.find((c) => c.id === selectedId) || null : null;
}

function selectedUnit() {
  return SCENARIO ? (SCENARIO.units || []).find((u) => u.id === selectedUnitId) || null : null;
}

function factionColor(side) {
  const f = FACTIONS.find((x) => x.id === side);
  return (f && f.color) || '#8899aa';
}

// ---------------------------------------------------------------- 载入

async function boot() {
  const params = new URLSearchParams(location.search);
  const mapId = params.get('map') || 'voronoi_map';
  const scenarioFile = params.get('scenario') || 'demo';

  const [mapRes, scenRes] = await Promise.all([
    api(`/api/editor/state?map=${encodeURIComponent(mapId)}`),
    api(`/api/editor/scenario?file=${encodeURIComponent(scenarioFile)}`),
  ]);
  if (!mapRes.ok) { status(mapRes.reason || '地图载入失败', true); return; }
  if (!scenRes.ok) { status(scenRes.reason || '场景载入失败', true); return; }

  MAP = mapRes.map;
  TERRAINS = mapRes.terrains || [];
  TAGS = mapRes.tags || [];
  terrainUrl = mapRes.terrain_url;

  SCENARIO = scenRes.scenario;
  TEMPLATES = scenRes.templates || [];
  FACTIONS = scenRes.factions || [];
  SKILLS = scenRes.skills || [];
  placeSide = placeSide || (FACTIONS[0] && FACTIONS[0].id) || '';

  idInput.value = MAP.id;
  nameInput.value = MAP.name || '';
  setView();
  draw();
  drawPanel();
  status(`地图 ${MAP.cells.length} 格 · 单位 ${(SCENARIO.units || []).length} 个`);
}

function setView() {
  const bounds = MAP.terrain && MAP.terrain.bounds;
  if (bounds && bounds.length === 4) {
    view = { x: bounds[0], y: bounds[1], w: bounds[2], h: bounds[3] };
  } else {
    let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
    for (const cell of MAP.cells) {
      for (const [x, y] of cell.polygon) {
        minX = Math.min(minX, x); maxX = Math.max(maxX, x);
        minY = Math.min(minY, y); maxY = Math.max(maxY, y);
      }
    }
    if (!Number.isFinite(minX)) { minX = 0; minY = 0; maxX = 760; maxY = 520; }
    view = { x: minX - 20, y: minY - 20, w: maxX - minX + 40, h: maxY - minY + 40 };
  }
  svg.setAttribute('viewBox', `${view.x} ${view.y} ${view.w} ${view.h}`);
}

let view = { x: 0, y: 0, w: 760, h: 520 };

// ---------------------------------------------------------------- 绘制

function draw() {
  svg.replaceChildren();

  if (terrainUrl && MAP.terrain) {
    const b = MAP.terrain.bounds || [view.x, view.y, view.w, view.h];
    svg.appendChild(el('image', {
      href: terrainUrl, x: b[0], y: b[1], width: b[2], height: b[3],
      preserveAspectRatio: 'none', class: 'terrain',
    }));
  }

  const cellsG = el('g');
  for (const cell of MAP.cells) {
    const cls = ['cell'];
    if (cell.id === selectedId) cls.push('selected');
    const g = el('g', { class: cls.join(' ') });
    const poly = el('polygon', { points: cell.polygon.map(([x, y]) => `${x},${y}`).join(' ') });
    poly.addEventListener('click', (event) => {
      event.stopPropagation();
      if (drawing) { addDraftPoint(event); return; }
      if (placing) { placeUnitAt(cell.id); return; }
      selectedId = cell.id;
      selectedUnitId = null;
      draft = [];
      draw();
      drawPanel();
    });
    g.appendChild(poly);
    const title = document.createElementNS(NS, 'title');
    title.textContent = `${cell.label || cell.id}（${cell.id}）`;
    g.appendChild(title);
    cellsG.appendChild(g);
  }
  svg.appendChild(cellsG);

  // 单位层
  const unitsG = el('g');
  for (const unit of SCENARIO.units || []) {
    const cell = MAP.cells.find((c) => c.id === unit.cell);
    if (!cell) continue;
    const [cx, cy] = cell.center || centroid(cell.polygon);
    const g = el('g', {
      class: `unit${unit.id === selectedUnitId ? ' selected' : ''}`,
      transform: `translate(${cx} ${cy})`,
    });
    g.addEventListener('click', (event) => {
      event.stopPropagation();
      if (drawing || placing) return;
      selectedUnitId = unit.id;
      selectedId = null;
      draw();
      drawPanel();
    });
    g.appendChild(el('circle', { class: 'disc', r: 15, fill: factionColor(unit.side) }));
    const initial = el('text', { class: 'initial', y: 1 });
    initial.textContent = (unit.name || '?').slice(0, 1);
    g.appendChild(initial);
    unitsG.appendChild(g);
  }
  svg.appendChild(unitsG);

  if (draft.length) {
    const g = el('g', { class: 'draft' });
    if (draft.length >= 3) {
      g.appendChild(el('polygon', { points: draft.map(([x, y]) => `${x},${y}`).join(' ') }));
    } else {
      g.appendChild(el('polyline', { points: draft.map(([x, y]) => `${x},${y}`).join(' ') }));
    }
    for (const [x, y] of draft) g.appendChild(el('circle', { cx: x, cy: y, r: 4 }));
    svg.appendChild(g);
  }

  const cell = selectedCell();
  if (cell) {
    const g = el('g');
    cell.polygon.forEach(([x, y], index) => {
      const handle = el('circle', { class: 'handle', cx: x, cy: y, r: 6 });
      handle.addEventListener('click', (event) => event.stopPropagation());
      handle.addEventListener('pointerdown', (event) => {
        event.stopPropagation();
        drag = { cellId: cell.id, index };
        svg.setPointerCapture(event.pointerId);
      });
      g.appendChild(handle);
    });
    svg.appendChild(g);
  }
}

// ---------------------------------------------------------------- 交互

function addDraftPoint(event) {
  const p = toSvg(event);
  draft.push([p.x, p.y]);
  draw();
  syncButtons();
  status(`已放 ${draft.length} 个点（回车、双击或点「闭合」）`);
}

svg.addEventListener('click', (event) => {
  if (drag || !drawing) return;
  addDraftPoint(event);
});

svg.addEventListener('dblclick', (event) => {
  if (!drawing) return;
  event.preventDefault();
  finishDraft();
});

svg.addEventListener('pointermove', (event) => {
  if (!drag) return;
  const cell = MAP.cells.find((c) => c.id === drag.cellId);
  if (!cell) return;
  const p = toSvg(event);
  cell.polygon[drag.index] = [p.x, p.y];
  cell.center = centroid(cell.polygon);
  draw();
});

svg.addEventListener('pointerup', () => {
  if (drag) {
    drag = null;
    status('顶点已移动（保存后生效）');
  }
});

function finishDraft() {
  const points = [];
  for (const p of draft) {
    const last = points[points.length - 1];
    if (last && Math.hypot(last[0] - p[0], last[1] - p[1]) < 4) continue;
    points.push(p);
  }
  if (points.length < 3) {
    status('至少 3 个顶点才能成格', true);
    return;
  }
  const id = nextCellId();
  MAP.cells.push({
    id, label: '', terrain_type: '', tags: [],
    polygon: points, center: centroid(points), neighbors: [],
  });
  draft = [];
  drawing = false;
  selectedId = id;
  selectedUnitId = null;
  draw();
  drawPanel();
  syncButtons();
  status(`已新建 ${id}`);
}

function nextCellId() {
  let n = MAP.cells.length + 1;
  while (MAP.cells.some((c) => c.id === `c${String(n).padStart(2, '0')}`)) n += 1;
  return `c${String(n).padStart(2, '0')}`;
}

function nextUnitId() {
  let n = (SCENARIO.units || []).length + 1;
  while ((SCENARIO.units || []).some((u) => u.id === `u${n}`)) n += 1;
  return `u${n}`;
}

function placeUnitAt(cellId) {
  const occupied = (SCENARIO.units || []).some((u) => u.cell === cellId);
  if (occupied) { status('这一格已经有人了', true); return; }
  const tpl = TEMPLATES.find((t) => t.id === placeTemplate);
  if (!tpl) { status('先选一个模板', true); return; }
  const unit = {
    id: nextUnitId(),
    template: tpl.file,
    name: tpl.name,
    side: placeSide || (FACTIONS[0] && FACTIONS[0].id) || 'neutral',
    cell: cellId,
    skill_ids: [...(tpl.skill_ids || [])],
  };
  SCENARIO.units = SCENARIO.units || [];
  SCENARIO.units.push(unit);
  selectedUnitId = unit.id;
  selectedId = null;
  placing = false;
  draw();
  drawPanel();
  syncButtons();
  status(`已放置 ${unit.name}@${cellId}`);
}

document.addEventListener('keydown', (event) => {
  if (event.key === 'Enter' && drawing) { event.preventDefault(); finishDraft(); return; }
  if (event.key === 'Escape') {
    draft = [];
    drawing = false;
    placing = false;
    selectedId = null;
    selectedUnitId = null;
    draw();
    drawPanel();
    syncButtons();
    status('已取消');
  }
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's') {
    event.preventDefault();
    save();
  }
});

// ---------------------------------------------------------------- 面板

function drawPanel() {
  const cell = selectedCell();
  const unit = selectedUnit();

  let html = '';
  if (unit) html += unitEditor(unit);
  else if (cell) html += cellEditor(cell);
  else html += `<h2>选中一格或一个单位</h2>
      <p class="muted">地图 ${MAP ? MAP.cells.length : 0} 格 · 单位 ${SCENARIO ? (SCENARIO.units || []).length : 0} 个</p>`;

  html += unitSection();
  html += scenarioSection();
  panel.innerHTML = html;
  bindPanel();
}

function cellEditor(cell) {
  const terrainOptions = ['<option value="">（未指定）</option>']
    .concat(TERRAINS.map((t) => `<option value="${t.id}"${cell.terrain_type === t.id ? ' selected' : ''}>${t.label}</option>`))
    .join('');
  const chips = TAGS.map((tag) => {
    const on = (cell.tags || []).includes(tag.id) ? ' on' : '';
    const tip = (tag.turn_start || []).join('；');
    return `<span class="chip${on}" data-cell-tag="${tag.id}" title="${tip.replace(/"/g, '&quot;')}">${tag.label}</span>`;
  }).join('');

  return `
    <h2>格 ${cell.id}</h2>
    <div class="row"><span>名称</span><input id="cell-label" value="${(cell.label || '').replace(/"/g, '&quot;')}" placeholder="如 河流"></div>
    <div class="row"><span>地形</span><select id="cell-terrain">${terrainOptions}</select></div>
    <div class="row" style="display:block">
      <div class="muted" style="margin-bottom:6px">地块标签（点击切换）</div>
      <div class="chips" id="cell-tags">${chips || '<span class="muted">没有可用的地块标签</span>'}</div>
    </div>
    <div class="row" style="display:block"><div class="muted">邻接：${(cell.neighbors || []).join('、') || '（保存后自动计算）'}</div></div>
    <div class="row"><button type="button" class="danger" id="btn-delete-cell">删除这个格</button></div>
  `;
}

function unitEditor(unit) {
  const tpl = TEMPLATES.find((t) => t.file === unit.template) || {};
  const sideOptions = FACTIONS.map(
    (f) => `<option value="${f.id}"${unit.side === f.id ? ' selected' : ''}>${f.name}</option>`
  ).join('');
  const skillChips = SKILLS.map((s) => {
    const on = (unit.skill_ids || []).includes(s.id) ? ' on' : '';
    return `<span class="chip${on}" data-unit-skill="${s.id}">${s.name}</span>`;
  }).join('');

  return `
    <h2>单位 ${unit.id}</h2>
    <div class="row"><span>名称</span><input id="unit-name" value="${(unit.name || '').replace(/"/g, '&quot;')}"></div>
    <div class="row"><span>派系</span><select id="unit-side">${sideOptions}</select></div>
    <div class="row" style="display:block"><div class="muted">模板：${tpl.name || unit.template} · 位于 ${unit.cell}</div></div>
    <div class="row" style="display:block">
      <div class="muted" style="margin-bottom:6px">技能（点击切换）</div>
      <div class="chips">${skillChips}</div>
    </div>
    <div class="row"><button type="button" class="danger" id="btn-delete-unit">移除此单位</button></div>
  `;
}

function unitSection() {
  const templateOptions = TEMPLATES.map(
    (t) => `<option value="${t.id}"${placeTemplate === t.id ? ' selected' : ''}>${t.name}</option>`
  ).join('');
  const sideOptions = FACTIONS.map(
    (f) => `<option value="${f.id}"${placeSide === f.id ? ' selected' : ''}>${f.name}</option>`
  ).join('');
  const list = (SCENARIO.units || [])
    .map((u) => {
      const cls = u.id === selectedUnitId ? ' on' : '';
      return `<div class="unit-row${cls}" data-unit="${u.id}">
        <span class="dot" style="background:${factionColor(u.side)}"></span>
        <span class="nm">${u.name || u.id}</span>
        <span class="at">${u.cell}</span>
      </div>`;
    })
    .join('') || '<div class="muted">还没有单位</div>';

  return `
    <h2>放置单位</h2>
    <div class="row"><span>模板</span><select id="place-template">${templateOptions}</select></div>
    <div class="row"><span>派系</span><select id="place-side">${sideOptions}</select></div>
    <div class="row"><button type="button" id="btn-place" class="${placing ? 'on' : ''}">${placing ? '点一个空格放下…' : '放置'}</button></div>
    <div class="unit-list">${list}</div>
  `;
}

function scenarioSection() {
  const sid = (SCENARIO && SCENARIO.id) || 'demo';
  return `
    <h2>场景</h2>
    <div class="row"><span>id</span><input id="scenario-id" value="${sid}"></div>
    <div class="row"><button type="button" class="primary" id="btn-save-scenario">保存场景</button></div>
    <div class="row"><a class="play" href="/?scenario=${sid}">用它开始游戏 →</a></div>
    <div class="muted">地图：${(SCENARIO && SCENARIO.map) || '—'}</div>
  `;
}

function bindPanel() {
  const cell = selectedCell();
  const unit = selectedUnit();

  if (cell) {
    document.getElementById('cell-label').addEventListener('input', (e) => { cell.label = e.target.value; });
    document.getElementById('cell-terrain').addEventListener('change', (e) => {
      applyTerrain(cell, e.target.value);
      draw(); drawPanel();
    });
    document.getElementById('cell-tags').addEventListener('click', (event) => {
      const chip = event.target.closest('[data-cell-tag]');
      if (!chip) return;
      const id = chip.dataset.cellTag;
      cell.tags = cell.tags || [];
      cell.tags = cell.tags.includes(id) ? cell.tags.filter((t) => t !== id) : [...cell.tags, id];
      drawPanel();
    });
    document.getElementById('btn-delete-cell').addEventListener('click', () => {
      MAP.cells = MAP.cells.filter((c) => c.id !== cell.id);
      selectedId = null;
      // 站在这个格上的单位一起清掉，避免场景里留下悬空引用
      const removed = (SCENARIO.units || []).filter((u) => u.cell === cell.id).length;
      SCENARIO.units = (SCENARIO.units || []).filter((u) => u.cell !== cell.id);
      draw(); drawPanel();
      status(`已删除格 ${cell.id}${removed ? `，连带移除 ${removed} 个单位` : ''}`);
    });
  }

  if (unit) {
    document.getElementById('unit-name').addEventListener('input', (e) => { unit.name = e.target.value; draw(); });
    document.getElementById('unit-side').addEventListener('change', (e) => { unit.side = e.target.value; draw(); drawPanel(); });
    panel.querySelectorAll('[data-unit-skill]').forEach((chip) => {
      chip.addEventListener('click', () => {
        const id = chip.dataset.unitSkill;
        unit.skill_ids = unit.skill_ids || [];
        unit.skill_ids = unit.skill_ids.includes(id)
          ? unit.skill_ids.filter((s) => s !== id)
          : [...unit.skill_ids, id];
        drawPanel();
      });
    });
    document.getElementById('btn-delete-unit').addEventListener('click', () => {
      SCENARIO.units = (SCENARIO.units || []).filter((u) => u.id !== unit.id);
      selectedUnitId = null;
      draw(); drawPanel();
      status('已移除单位');
    });
  }

  document.getElementById('place-template').addEventListener('change', (e) => { placeTemplate = e.target.value; });
  document.getElementById('place-side').addEventListener('change', (e) => { placeSide = e.target.value; });
  document.getElementById('btn-place').addEventListener('click', () => {
    // 直接读控件当前值：只在 change 事件里记 state 的话，
    // 用户没动过下拉框就会是空的（默认项等于没有选择）。
    placeTemplate = document.getElementById('place-template').value;
    placeSide = document.getElementById('place-side').value;
    if (!placeTemplate) { status('先选模板', true); return; }
    placing = !placing;
    drawPanel();
    syncButtons();
    status(placing ? '点一个空格放下单位' : '已取消放置');
  });

  panel.querySelectorAll('[data-unit]').forEach((row) => {
    row.addEventListener('click', () => {
      selectedUnitId = row.dataset.unit;
      selectedId = null;
      draw(); drawPanel();
    });
  });

  document.getElementById('btn-save-scenario').addEventListener('click', saveScenario);
}

function applyTerrain(cell, terrainId) {
  cell.terrain_type = terrainId;
  const terrain = TERRAINS.find((t) => t.id === terrainId);
  if (!terrain) return;
  if (!cell.label) cell.label = terrain.label;
  for (const tagId of terrain.tags || []) {
    cell.tags = cell.tags || [];
    if (!cell.tags.includes(tagId)) cell.tags.push(tagId);
  }
}

// ---------------------------------------------------------------- 按钮 / 保存

function syncButtons() {
  const newBtn = document.getElementById('btn-new');
  newBtn.classList.toggle('on', drawing);
  newBtn.textContent = drawing ? '画格子中…' : '新建格';
  const closeBtn = document.getElementById('btn-close');
  if (closeBtn) closeBtn.disabled = !(drawing && draft.length >= 3);
}

document.getElementById('btn-new').addEventListener('click', () => {
  drawing = !drawing;
  placing = false;
  draft = [];
  selectedId = null;
  selectedUnitId = null;
  syncButtons();
  draw();
  drawPanel();
  status(drawing ? '画格子：在底图上依次点顶点，回车闭合' : '已退出画格子模式');
});

document.getElementById('btn-close').addEventListener('click', () => {
  if (drawing) finishDraft();
});

async function save() {
  if (!MAP) return;
  idInput.value = idInput.value.trim();
  MAP.id = idInput.value;
  MAP.name = nameInput.value;
  try {
    const res = await api('/api/editor/save', { map: MAP });
    if (!res.ok) { status(`保存地图失败：${res.reason}`, true); return; }
    // 场景引用的地图路径跟着改
    SCENARIO.map = `maps/${MAP.id}.json`;
    status(`已保存地图 ${res.cells} 格${res.backup ? "（旧版已备份）" : ""}`);
    await boot();
  } catch (err) {
    status(`保存失败：${err.message}`, true);
  }
}

async function saveScenario() {
  if (!SCENARIO) return;
  const sid = document.getElementById('scenario-id').value.trim();
  SCENARIO.id = sid;
  SCENARIO.map = `maps/${MAP.id}.json`;
  try {
    const res = await api('/api/editor/scenario', { scenario: SCENARIO });
    if (!res.ok) { status(`保存场景失败：${res.reason}`, true); return; }
    status(`已保存场景 ${sid}（${res.units} 个单位）${res.backup ? "（旧版已备份）" : ""}`);
  } catch (err) {
    status(`保存场景失败：${err.message}`, true);
  }
}

document.getElementById('btn-save').addEventListener('click', save);
document.getElementById('btn-reload').addEventListener('click', boot);

boot().catch((err) => status(`载入失败：${err.message}`, true));
