/**
 * 前端只做三件事：画、收集点击、把点击变成一次 API 调用。
 * **一条规则都没有**——能走哪、能打哪、扣多少行动力，全在 Python 里算好再发过来。
 */

const NS = 'http://www.w3.org/2000/svg';

const svg = document.getElementById('board');
const selBox = document.getElementById('selection');
const logBox = document.getElementById('log');
const roundEl = document.getElementById('round');
const turnEl = document.getElementById('turn');
const outcomeEl = document.getElementById('outcome');
const hintEl = document.getElementById('hint');
const toastEl = document.getElementById('toast');
const previewEl = document.getElementById('preview');
const scenarioEl = document.getElementById('scenario');

let data = null;
let selected = null;       // { kind: 'unit' | 'cell', id }
let pendingSkill = null;   // 已选技能，等待点目标
let infoSkill = null;      // 正在展开详情的技能
let infoTag = null;        // 正在展开详情的标签
let movable = new Set();   // 可移动到的格
let targets = new Set();   // 当前技能的合法目标格
let factionColor = new Map();
let unitById = new Map();
let cellById = new Map();
let busy = false;
let toastTimer = null;
let previewToken = 0;

// ---------------------------------------------------------------- 小工具

function esc(text) {
  return String(text).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
}

function el(tag, attrs = {}) {
  const node = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
  return node;
}

function toast(message, kind = 'error') {
  toastEl.textContent = message;
  toastEl.className = kind;
  toastEl.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { toastEl.hidden = true; }, 2600);
}

function hint(text) {
  hintEl.textContent = text;
}

async function api(path, body) {
  const options = body === undefined
    ? {}
    : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
  const res = await fetch(path, options);
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

// ---------------------------------------------------------------- 状态

function applyState(state) {
  data = state;
  factionColor = new Map((data.factions || []).map((f) => [f.id, f.color || '#8899aa']));
  unitById = new Map(data.units.map((u) => [u.id, u]));
  cellById = new Map(data.board.cells.map((c) => [c.id, c]));
  selected = null;
  pendingSkill = null;
  infoSkill = null;
  hidePreview();
  infoTag = null;
  movable = new Set();
  targets = new Set();
  draw();
  drawHeader();
  drawSide();
}

async function refresh() {
  // /api/state 直接返回快照；动作类接口才包一层 { ok, reason, state }
  const payload = await api('/api/state');
  applyState(payload.state || payload);
}

async function loadScenarioList() {
  const payload = await api('/api/scenarios').catch(() => null);
  if (!payload || !payload.ok) return;
  scenarioEl.innerHTML = payload.scenarios
    .map((s) => `<option value="${esc(s.file)}">${esc(s.name || s.id)}（${s.units} 单位）</option>`)
    .join('');
  scenarioEl.value = payload.current;
}

async function switchScenario(file) {
  const payload = await api('/api/scenario/load', { file }).catch((e) => ({ ok: false, reason: e.message }));
  if (!payload.ok) {
    toast(`切换失败：${payload.reason}`);
    return;
  }
  applyState(payload.state);
  toast(`已载入场景 ${file}`, 'info');
}

async function afterAction(payload, keepUnitId) {
  if (!payload.ok) {
    toast(payload.reason || '操作被拒绝');
    return;
  }
  applyState(payload.state);
  if (keepUnitId && unitById.has(keepUnitId)) await selectUnit(keepUnitId);
}

// ---------------------------------------------------------------- 动作

async function selectUnit(id) {
  const unit = unitById.get(id);
  if (!unit) return;
  selected = { kind: 'unit', id };
  pendingSkill = null;
  targets = new Set();
  const payload = await api('/api/moves', { unit_id: id }).catch(() => ({ cells: [] }));
  movable = new Set(payload.cells || []);
  draw();
  drawSide();
  if (payload.cells && payload.cells.length) hint(`点绿色格移动（1 行动力）· 或选择下方技能`);
}

async function chooseSkill(skillId) {
  if (!selected || selected.kind !== 'unit') return;
  const payload = await api('/api/targets', { caster_id: selected.id, skill_id: skillId }).catch((e) => {
    toast(`查询目标失败：${e.message}`);
    return { cells: [] };
  });
  if (!payload.cells || !payload.cells.length) {
    toast(payload.reason || '现在没有合法目标');
    return;
  }
  pendingSkill = skillId;
  targets = new Set(payload.cells);
  movable = new Set();
  draw();
  drawSide();
  hint(`已选「${skillName(skillId)}」，点红色格施放（悬停红格试算，Esc 取消）`);
  // 只有一个合法目标时直接给出试算，省得用户去"发现"悬停
  if (targets.size === 1) showPreview([...targets][0]);
}

function skillName(id) {
  const skill = data.skills[id];
  return skill ? skill.name || id : id;
}

async function castAt(cellId) {
  const unitId = selected.id;
  const payload = await api('/api/skill', {
    caster_id: unitId,
    skill_id: pendingSkill,
    target_cell: cellId,
  });
  await afterAction(payload, unitId);
}

async function moveTo(cellId) {
  const unitId = selected.id;
  const payload = await api('/api/move', { unit_id: unitId, dest: cellId });
  await afterAction(payload, unitId);
}

async function onCellClick(cellId) {
  if (busy) return;
  if (pendingSkill) {
    if (!targets.has(cellId)) {
      toast('这一格不是当前技能的合法目标');
      return;
    }
    busy = true;
    try { await castAt(cellId); } finally { busy = false; }
    return;
  }
  if (selected && selected.kind === 'unit' && movable.has(cellId)) {
    busy = true;
    try { await moveTo(cellId); } finally { busy = false; }
    return;
  }
  selected = { kind: 'cell', id: cellId };
  pendingSkill = null;
  movable = new Set();
  targets = new Set();
  draw();
  drawSide();
}

function cancelSelection() {
  pendingSkill = null;
  targets = new Set();
  hidePreview();
  draw();
  drawSide();
  hint('选中棋子 → 点绿色格移动 / 点技能后选红色格施放。Esc 取消。');
}

async function turnOp(op) {
  if (busy) return;
  busy = true;
  try {
    const payload = await api('/api/turn', { op });
    applyState(payload.state);
    toast(op === 'start_round' ? '新一轮开始' : '行动结束', 'info');
  } catch (e) {
    toast(`回合操作失败：${e.message}`);
  } finally {
    busy = false;
  }
}

// ---------------------------------------------------------------- 绘制

function bounds() {
  let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
  for (const cell of data.board.cells) {
    for (const [x, y] of cell.polygon) {
      minX = Math.min(minX, x); maxX = Math.max(maxX, x);
      minY = Math.min(minY, y); maxY = Math.max(maxY, y);
    }
  }
  if (!Number.isFinite(minX)) return { x: 0, y: 0, w: 100, h: 100 };
  const pad = 24;
  return { x: minX - pad, y: minY - pad, w: maxX - minX + pad * 2, h: maxY - minY + pad * 2 };
}

function draw() {
  const box = bounds();
  svg.setAttribute('viewBox', `${box.x} ${box.y} ${box.w} ${box.h}`);
  svg.replaceChildren();

  // 地形底图先铺：它只是背景，点击穿透由 polygon 接住
  const terrainUrl = data.board.terrain_url;
  if (terrainUrl) {
    const b = (data.board.terrain && data.board.terrain.bounds) || [box.x, box.y, box.w, box.h];
    svg.appendChild(el('image', {
      class: 'terrain',
      href: terrainUrl,
      x: b[0], y: b[1], width: b[2], height: b[3],
      preserveAspectRatio: 'none',
    }));
  }

  // 先把所有格画出来，并记住每格的 <g>。
  // 棋子待会儿挂进"它所在的那一格"里——这样鼠标从格子移到棋子上，
  // 仍在同一个 <g> 内，pointerleave 不会触发，悬停浮层不会闪。
  const cellGroups = new Map();

  for (const cell of data.board.cells) {
    const cls = ['cell'];
    if (cell.terrain_type) cls.push(`terrain-${cell.terrain_type}`);
    // 只有"会伤人的"地块标签才染暖色：判据是它有回合开始效果（如燃烧地表）
    const dangerous = (data.cell_tags[cell.id] || []).some(
      (tag) => !!(data.tags && data.tags[tag.id] && data.tags[tag.id].damaging)
    );
    if (dangerous) cls.push('danger');
    if (movable.has(cell.id)) cls.push('movable');
    if (targets.has(cell.id)) cls.push('targetable');
    if (selected && selected.kind === 'cell' && selected.id === cell.id) cls.push('selected');
    if (selected && selected.kind === 'unit' && unitById.get(selected.id)?.cell === cell.id) cls.push('selected');

    const group = el('g', { class: cls.join(' ') });
    const points = cell.polygon.map(([x, y]) => `${x},${y}`).join(' ');
    const poly = el('polygon', { points });
    poly.addEventListener('click', () => onCellClick(cell.id));
    group.appendChild(poly);

    // 格名不再画在棋盘上（会压住棋子），改为悬停提示
    const title = document.createElementNS(NS, 'title');
    title.textContent = cell.label || cell.id;
    group.appendChild(title);

    // 悬停试算挂在整格上：格子和它上面的棋子都算"悬停在这一格"
    group.addEventListener('pointerenter', () => {
      if (pendingSkill && targets.has(cell.id)) showPreview(cell.id);
    });
    group.addEventListener('pointerleave', () => hidePreview());

    cellGroups.set(cell.id, group);
    svg.appendChild(group);
  }

  for (const unit of data.units) {
    if (!unit.cell) continue;
    const cell = cellById.get(unit.cell);
    const host = cellGroups.get(unit.cell);
    if (!cell || !host) continue;
    host.appendChild(drawUnit(unit, cell.center));
  }
}

function drawUnit(unit, center) {
  const isSel = selected && selected.kind === 'unit' && selected.id === unit.id;
  const isActive = data.active_unit_id === unit.id;
  const cls = ['unit'];
  if (isSel) cls.push('selected');
  if (isActive) cls.push('active');
  if (!unit.standing) cls.push('down');

  const group = el('g', {
    class: cls.join(' '),
    transform: `translate(${center[0]} ${center[1]})`,
  });
  group.addEventListener('click', (event) => {
    event.stopPropagation();
    // 瞄准状态下，点敌方棋子 = 对它施放；不能因为圆盘抢了事件就变成"选中它"
    if (pendingSkill && unit.cell && targets.has(unit.cell)) {
      onCellClick(unit.cell);
      return;
    }
    selectUnit(unit.id);
  });

  if (isActive) group.appendChild(el('circle', { class: 'ring', cx: 0, cy: 0, r: 30 }));

  const color = factionColor.get(unit.side) || '#8899aa';
  group.appendChild(el('circle', { class: 'disc', cx: 0, cy: 0, r: 24, fill: color }));

  if (unit.image_url) {
    group.appendChild(el('image', {
      href: unit.image_url,
      x: -30, y: -30, width: 60, height: 60,
      preserveAspectRatio: 'xMidYMid meet',
    }));
  } else {
    const initial = el('text', { class: 'initial', x: 0, y: 1 });
    initial.textContent = (unit.name || '?').slice(0, 1);
    group.appendChild(initial);
  }
  return group;
}

// ---------------------------------------------------------------- 侧栏

function drawHeader() {
  roundEl.textContent = `轮 ${data.round_no}`;
  const active = data.active_unit_id ? unitById.get(data.active_unit_id) : null;
  turnEl.textContent = active ? `行动：${active.name}` : '行动：—';
  outcomeEl.textContent = data.outcome ? `胜利：${data.outcome}` : '';
  updateHistoryButtons();
}

function updateHistoryButtons() {
  const undoBtn = document.getElementById('btn-undo');
  const redoBtn = document.getElementById('btn-redo');
  undoBtn.disabled = !data.can_undo;
  redoBtn.disabled = !data.can_redo;
  undoBtn.title = data.can_undo ? `可撤销 ${data.undo_depth} 步` : '没有可撤销的操作';
}

async function historyOp(op) {
  if (busy) return;
  busy = true;
  try {
    const payload = await api(`/api/${op}`, {});
    if (!payload.ok) {
      toast(payload.reason || '操作失败');
      return;
    }
    applyState(payload.state);
    toast(op === 'undo' ? '已撤销一步' : '已重做', 'info');
  } catch (e) {
    toast(`${op} 失败：${e.message}`);
  } finally {
    busy = false;
  }
}

function damageRows(unit) {
  const entries = Object.entries(unit.damage || {});
  if (!entries.length) return '<p class="muted">无伤害积累</p>';
  return entries
    .map(([type, value]) => `<div class="dmg-row"><span class="dmg-type">${esc(type)}</span><span class="dmg-val">${value}</span></div>`)
    .join('');
}

function tagChips(tags) {
  if (!tags || !tags.length) return '<p class="muted">无</p>';
  return `<div class="chips">${tags
    .map((t) => {
      const stacks = t.stacks > 1 ? ` ×${t.stacks}` : '';
      const duration = t.duration == null ? '' : `（${t.duration} 回合）`;
      return `<span class="chip tag clickable" data-tag="${esc(t.id)}" title="查看标签定义">${esc(t.label || t.id)}${stacks}${duration}</span>`;
    })
    .join('')}</div>`;
}

function skillButtons(unit) {
  const ids = unit.skill_ids || [];
  if (!ids.length) return '<p class="muted">无技能</p>';
  const rows = ids
    .map((id) => {
      const skill = data.skills[id];
      const label = skill ? skill.name || id : id;
      const cost = skill ? `${skill.ap_cost} AP` : '';
      const affordable = skill ? unit.ap >= skill.ap_cost : true;
      const active = pendingSkill === id ? ' active' : '';
      const on = infoSkill === id ? ' on' : '';
      return `<div class="skill-row">
        <button type="button" class="skill-btn${active}${affordable ? '' : ' poor'}" data-skill="${esc(id)}"${affordable ? '' : ' disabled'}>
          ${esc(label)}<span class="cost">${esc(cost)}</span>
        </button>
        <button type="button" class="info-btn${on}" data-info="${esc(id)}" title="技能详情">i</button>
      </div>`;
    })
    .join('');
  const card = infoSkill ? skillCard(infoSkill) : '';
  return `<div class="skill-list">${rows}</div>${card}`;
}

function skillCard(id) {
  const skill = data.skills[id];
  if (!skill) return '';
  const tags = (skill.tag_ids || [])
    .map((id) => {
      const label = (data.tags && data.tags[id] && data.tags[id].label) || id;
      return `<span class="chip tag clickable" data-tag="${esc(id)}">${esc(label)}</span>`;
    })
    .join('') || '<span class="muted">无标签</span>';
  const effects = (skill.effect_text || [])
    .map((text) => `<li>${esc(text)}</li>`)
    .join('') || '<li class="muted">无效果</li>';
  return `<div class="skill-card">
    <div class="title"><strong>${esc(skill.name || id)}</strong><span class="side-tag">${skill.ap_cost} AP</span></div>
    <div class="chips">${tags}</div>
    <table class="kv" style="margin-top:8px">
      <tr><th>射程</th><td>${skill.range}</td></tr>
      <tr><th>目标</th><td>${esc(skill.target_text || '')}</td></tr>
    </table>
    <h2 style="margin-top:8px">效果</h2>
    <ol class="effects">${effects}</ol>
    ${skill.desc ? `<p class="muted desc">${esc(skill.desc)}</p>` : ''}
  </div>`;
}

function drawSide() {
  if (!selected) {
    selBox.innerHTML = '<p class="muted">点击棋盘上的棋子开始</p>';
  } else if (selected.kind === 'unit') {
    const unit = unitById.get(selected.id);
    if (!unit) {
      selBox.innerHTML = '<p class="muted">角色不在了</p>';
    } else {
      const faction = (data.factions || []).find((f) => f.id === unit.side);
      selBox.innerHTML = `
        <div class="title">
          <strong>【${esc(faction ? faction.name : unit.side)}】${esc(unit.name)}</strong>
        </div>
        <table class="kv">
          <tr><th>种类</th><td>${esc(unit.template_name || '—')}</td></tr>
          <tr><th>先攻</th><td>${unit.initiative}</td></tr>
          <tr><th>行动力</th><td>${unit.ap} / ${unit.ap_max}</td></tr>
          <tr><th>移动消耗</th><td>${unit.move_cost ?? 1} / 格</td></tr>
          <tr><th>死亡抗性</th><td>${unit.resist}%</td></tr>
          <tr><th>所在格</th><td>${esc((cellById.get(unit.cell) || {}).label || unit.cell || '—')}</td></tr>
        </table>
        <h2 style="margin-top:10px">伤害积累</h2>
        ${damageRows(unit)}
        <h2 style="margin-top:10px">角色标签</h2>
        ${tagChips(unit.tags)}
        <h2 style="margin-top:10px">技能</h2>
        ${skillButtons(unit)}
      `;
    }
  } else {
    const cell = cellById.get(selected.id);
    if (!cell) {
      selBox.innerHTML = '<p class="muted">格子不存在</p>';
    } else {
      const unit = data.units.find((u) => u.cell === cell.id);
      const neighbors = (cell.neighbors || []).map((n) => (cellById.get(n) || {}).label || n);
      selBox.innerHTML = `
        <div class="title"><strong>${esc(cell.label || cell.id)}</strong><span class="side-tag">格 ${esc(cell.id)}</span></div>
        <table class="kv">
          <tr><th>占位</th><td>${unit ? esc(unit.name) : '空'}</td></tr>
          <tr><th>相邻</th><td>${neighbors.length ? esc(neighbors.join('、')) : '无'}</td></tr>
        </table>
        <h2 style="margin-top:10px">地块标签</h2>
        ${tagChips(data.cell_tags[cell.id])}
      `;
    }
  }

  // 标签卡片统一挂在面板末尾：角色标签、地块标签、技能标签都从这里展开
  if (infoTag) selBox.insertAdjacentHTML('beforeend', tagCard(infoTag));

  const lines = (data.log_text || []).slice(-40).reverse();
  logBox.innerHTML = lines.map((line) => `<li>${esc(line)}</li>`).join('')
    || '<li class="muted">还没有动作</li>';
}

const STAT_LABELS = { resist: '死亡抗性', initiative: '先攻', ap_max: '行动力上限' };

function tagCard(id) {
  const tag = (data.tags || {})[id];
  if (!tag) return '';
  const passive = Object.entries(tag.passive_add || {}).map(
    ([k, v]) => `被动：${STAT_LABELS[k] || k} ${v > 0 ? '+' : ''}${v}`
  );
  const lines = [
    ...passive,
    ...(tag.turn_start || []).map((t) => `回合开始时：${t}`),
    ...(tag.turn_end || []).map((t) => `回合结束时：${t}`),
    ...(tag.incoming || []),
    ...(tag.reactions || []).map((r) => `${r.when} → ${(r.effects || []).join('；')}`),
  ];
  const body = lines.length
    ? lines.map((t) => `<li>${esc(t)}</li>`).join('')
    : '<li class="muted">没有被动效果，只是标记</li>';
  return `<div class="skill-card">
    <div class="title"><strong>${esc(tag.label)}</strong><span class="side-tag">标签 · ${esc(tag.id)}</span></div>
    <table class="kv">
      <tr><th>可叠层</th><td>${tag.stackable ? '是' : '否'}</td></tr>
      <tr><th>默认时限</th><td>${tag.duration_default == null ? '永久' : `${tag.duration_default} 回合`}</td></tr>
      ${tag.move_cost_add ? `<tr><th>移动消耗</th><td>+${tag.move_cost_add} 行动力 / 格</td></tr>` : ''}
      ${tag.action_cost_add ? `<tr><th>行动消耗</th><td>+${tag.action_cost_add} 行动力 / 次（移动和技能）</td></tr>` : ''}
    </table>
    <h2 style="margin-top:8px">效果</h2>
    <ol class="effects">${body}</ol>
  </div>`;
}

// ---------------------------------------------------------------- 启动

selBox.addEventListener('click', (event) => {
  const tagEl = event.target.closest('[data-tag]');
  if (tagEl) {
    infoTag = infoTag === tagEl.dataset.tag ? null : tagEl.dataset.tag;
    drawSide();
    const cards = selBox.querySelectorAll('.skill-card');
    if (cards.length) cards[cards.length - 1].scrollIntoView({ block: 'nearest' });
    return;
  }
  const info = event.target.closest('[data-info]');
  if (info) {
    infoSkill = infoSkill === info.dataset.info ? null : info.dataset.info;
    drawSide();
    // 卡片在技能列表下方，窗口矮时会落在折叠线外——展开后主动滚到可见处
    const card = selBox.querySelector('.skill-card');
    if (card) card.scrollIntoView({ block: 'nearest' });
    return;
  }
  const btn = event.target.closest('[data-skill]');
  if (btn && !btn.disabled) chooseSkill(btn.dataset.skill);
});

document.addEventListener('keydown', (event) => {
  if (event.key === 'Escape') {
    cancelSelection();
    return;
  }
  const meta = event.ctrlKey || event.metaKey;
  if (meta && event.key.toLowerCase() === 'z') {
    event.preventDefault();
    historyOp(event.shiftKey ? 'redo' : 'undo');
  } else if (meta && event.key.toLowerCase() === 'y') {
    event.preventDefault();
    historyOp('redo');
  }
});

document.getElementById('btn-undo').addEventListener('click', () => historyOp('undo'));
document.getElementById('btn-redo').addEventListener('click', () => historyOp('redo'));

document.getElementById('btn-start-round').addEventListener('click', () => turnOp('start_round'));
document.getElementById('btn-end-turn').addEventListener('click', () => turnOp('end_turn'));
document.getElementById('btn-reload').addEventListener('click', () => refresh());
document.getElementById('btn-reset').addEventListener('click', async () => {
  const payload = await api('/api/reset', {}).catch(() => null);
  if (!payload) {
    toast('重开失败');
    return;
  }
  applyState(payload.state);
  toast('已重开', 'info');
});

scenarioEl.addEventListener('change', () => switchScenario(scenarioEl.value));

(async () => {
  await loadScenarioList();
  const wanted = new URLSearchParams(location.search).get('scenario');
  if (wanted && wanted !== scenarioEl.value) await switchScenario(wanted);
  await refresh();
})().catch((err) => toast(`启动失败：${err.message}`));

// ---------------------------------------------------------------- 试算

function hidePreview() {
  previewToken += 1;
  previewEl.hidden = true;
}

async function showPreview(cellId) {
  if (!pendingSkill || !selected || selected.kind !== 'unit') return;
  const token = ++previewToken;
  const payload = await api('/api/preview', {
    caster_id: selected.id,
    skill_id: pendingSkill,
    target_cell: cellId,
  }).catch(() => null);
  if (token !== previewToken) return;   // 鼠标已经移到别处了，丢弃过期结果
  if (!payload || !payload.ok) {
    previewEl.hidden = true;
    return;
  }
  const lines = (payload.lines || [])
    .map((text) => `<li>${esc(text)}</li>`)
    .join('') || '<li class="muted">没有数值变化</li>';
  previewEl.innerHTML = `<div class="title"><strong>试算</strong><span class="side-tag">行动力 → ${payload.ap_after}</span></div>
    <ol class="effects">${lines}</ol>`;
  previewEl.hidden = false;
}