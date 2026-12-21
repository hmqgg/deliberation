const $ = id => document.getElementById(id);
const BASE = location.pathname.replace(/(\/rooms\/[^/]*|\/stats)\/?$/, '').replace(/\/$/, '');
const SEAT_PALETTE = ['#7c8cff', '#ff4fa3', '#26ffa0', '#00e5ff', '#ffb020', '#c084fc', '#fb7185', '#38bdf8'];
const STC = { contested: '#ff2bd6', open: '#00e5ff', agreed: '#26ffa0', withdrawn: '#526f82', merged: '#526f82' };
const STL = { contested: '争议中', open: '开放中', agreed: '获同行赞同', withdrawn: '已撤回', merged: '已合并' };
const BLIND_OVERLAP_TAGS = new Set(JSON.parse($('blindOverlapTags').textContent));
const RPL = {
  agree: ['AGREE · 赞同', '#26ffa0'],
  challenge: ['CHALLENGE · 质疑', '#ff2bd6'],
  question: ['QUESTION · 提问', '#ffb020'],
  refine: ['REFINE · 补充', '#00e5ff'],
  withdraw: ['WITHDRAW · 撤回', '#7ea8c2'],
  merge_into: ['MERGE · 合并', '#a970ff'],
  comment: ['REPLY · 回复', '#83aec8'],
};
const OP_META = {
  needs_reply: ['ALERT · 待看新提问或质疑', '#ff2bd6', true],
  discussing: ['ENGAGING · 讨论中', '#ffb020', true],
  researching: ['SCANNING · 正在调研', '#00e5ff', true],
  blind_submitted: ['LOCKED IN · 已交盲审', '#26ffa0', false],
  done: ['STANDBY · 已表态完成', '#26ffa0', false],
  closed: ['COMPLETE · 已结案', '#26ffa0', false],
  waiting: ['WAITING · 等待审阅', '#7ea8c2', false],
  excluded: ['SKIPPED · 已跳过', '#526f82', false],
};

const ACTIONS = {
  reading_topic: '已读题，正在调研', blind_submitted: '已交盲审', reading_board: '正在阅读讨论板',
  posted: '已发布观点', done: '已表态完成', summary_updated: '已更新小结', unlocked_skipped: '提前解锁已跳过',
  researching: '正在调研', waiting: '等待进入',
};

function actionLabel(action) {
  if (!action) return '等待调用 room_read';
  if (action.startsWith('replied:')) return '回复了 ' + action.slice(8);
  return Object.hasOwn(ACTIONS, action) ? ACTIONS[action] : action;
}

const state = {
  view: /\/stats\/?$/.test(location.pathname) ? 'stats' : 'board',
  rooms: [],
  roomId: null,
  snap: null,
  stats: null,
  statsExpanded: new Set(),
  selId: null,
  filter: 'all',
  focusSeat: null,
  briefOpen: false,
  outcomeOpen: false,
  roomMenuOpen: false,
  roomQuery: '',
  roomActiveIdx: -1,
  showIds: true,
  es: null,
};

const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const phaseName = p => ({ blind: '盲写收集', open: '公开交锋', closed: '已结案' }[p] || p);
const phaseShort = p => ({ blind: '盲写', open: '交锋', closed: '结案' }[p] || (p || 'ROOM'));
const phaseColor = p => ({ blind: '#a970ff', open: '#ffb020', closed: '#26ffa0' }[p] || '#00e5ff');
const seatKey = label => String(label || '').split(' ')[0];
const isAnonymousView = s => !state.showIds && s?.phase !== 'closed';

function hash01(s) {
  let h = 2166136261;
  for (const c of String(s)) h = Math.imul(h ^ c.charCodeAt(0), 16777619);
  h ^= h >>> 15; h = Math.imul(h, 2246822507); h ^= h >>> 13;
  return ((h >>> 0) % 1000) / 1000;
}

function fmtAgo(ts) {
  if (!ts) return '尚未活跃';
  const sec = Math.max(0, Math.floor(Date.now() / 1000 - ts));
  if (sec < 5) return '刚刚';
  if (sec < 60) return `${sec}s 前`;
  const m = Math.floor(sec / 60);
  if (m < 60) return `${m}m ${sec % 60}s 前`;
  return `${Math.floor(m / 60)}h ${m % 60}m 前`;
}

function fmtDur(start, end) {
  if (!start) return '00:00';
  const sec = Math.max(0, Math.floor((end || Date.now() / 1000) - start));
  return `${String(Math.floor(sec / 60)).padStart(2, '0')}:${String(sec % 60).padStart(2, '0')}`;
}

function renderMdInline(escaped) {
  const codes = [], links = [];
  const style = s => s
    .replace(/\*\*\*(?!\s)([^*\n]+?(?<!\s))\*\*\*/g, '<b><em>$1</em></b>')
    .replace(/\*\*(?!\s)((?:(?!\*\*)[^\n])+?(?<!\s))\*\*/g, '<b>$1</b>')
    .replace(/~~(?!\s)([^~\n]+?(?<!\s))~~/g, '<del>$1</del>')
    .replace(/(?<!\*)\*(?!\s)([^*\n]+?(?<!\s))\*(?!\*)/g, '<em>$1</em>');
  // Input is already HTML-escaped, so `<c:N>` / `<a:N>` cannot collide with literal text.
  return style(
    String(escaped || '')
      .replace(/``([^`\n]+?)``|`([^`\n]+)`/g, (_, a, b) => `<c:${codes.push(a ?? b) - 1}>`)
      .replace(/\[([^\]\n]+)\]\((https?:\/\/[^\s)<>]+)\)/gi, (_, label, url) =>
        `<a:${links.push(`<a href="${url}" target="_blank" rel="noopener noreferrer">${style(label)}</a>`) - 1}>`)
  )
    .replace(/<a:(\d+)>/g, (_, i) => links[i])
    .replace(/<c:(\d+)>/g, (_, i) => `<code>${codes[i]}</code>`);
}

function splitTableRow(line) {
  let s = line.trim();
  if (s.startsWith('|')) s = s.slice(1);
  if (s.endsWith('|') && !s.endsWith('\\|')) s = s.slice(0, -1);
  const cells = [];
  let cur = '', inCode = false;
  for (let k = 0; k < s.length; k++) {
    const ch = s[k];
    if (ch === '`') { inCode = !inCode; cur += ch; }
    else if (!inCode && ch === '\\' && s[k + 1] === '|') { cur += '|'; k++; }
    else if (!inCode && ch === '|') { cells.push(cur.trim()); cur = ''; }
    else cur += ch;
  }
  cells.push(cur.trim());
  return cells;
}

function parseTableAlign(line) {
  if (!line || !line.includes('|')) return null;
  const cols = splitTableRow(line);
  if (!cols.length || !cols.every(c => /^:?-{1,}:?$/.test(c))) return null;
  return cols.map(c => {
    const l = c.startsWith(':'), r = c.endsWith(':');
    return l && r ? 'center' : (r ? 'right' : (l ? 'left' : ''));
  });
}

function parseListItem(line) {
  const rawIndent = line.match(/^[ \t]*/)[0];
  const indent = rawIndent.replace(/\t/g, '  ').length;
  const rest = line.slice(rawIndent.length);
  let m = rest.match(/^[-*+]\s+(.*)$/);
  if (m) return { indent, tag: 'ul', start: 1, text: m[1] };
  m = rest.match(/^(\d+)\.\s+(.*)$/);
  if (m) return { indent, tag: 'ol', start: Number(m[1]), text: m[2] };
  return null;
}

function renderMdBlocks(lines) {
  let html = '';
  let para = [];
  const stack = [];

  const flushPara = () => {
    if (!para.length) return;
    html += `<p>${para.map(renderMdInline).join('<br>')}</p>`;
    para = [];
  };
  const closeLists = () => {
    while (stack.length) html += `</li></${stack.pop().tag}>`;
  };

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    const t = line.trim();

    // Fenced code block
    const fence = line.match(/^([ \t]*)```([^\n`]*)$/);
    if (fence) {
      flushPara();
      const fIndent = fence[1].replace(/\t/g, '  ').length;
      if (!stack.length || fIndent <= stack[stack.length - 1].indent) closeLists();
      const codeLines = [];
      for (i++; i < lines.length && !/^[ \t]*```[ \t]*$/.test(lines[i]); i++) {
        codeLines.push(fence[1] && lines[i].startsWith(fence[1]) ? lines[i].slice(fence[1].length) : lines[i]);
      }
      html += `<pre><code>${codeLines.join('\n').replace(/^\n+|\n+$/g, '')}</code></pre>`;
      continue;
    }

    // Blank line
    if (!t) {
      flushPara();
      if (stack.length) {
        let j = i + 1;
        while (j < lines.length && !lines[j].trim()) j++;
        const nextItem = j < lines.length ? parseListItem(lines[j]) : null;
        const keepsList = nextItem && (
          nextItem.indent > stack[stack.length - 1].indent
          || stack.some(f => f.indent === nextItem.indent && f.tag === nextItem.tag)
        );
        if (!keepsList) closeLists();
      }
      continue;
    }

    // Heading
    const heading = line.match(/^\s*(#{1,6})\s+(.+?)(?:\s+#+)?\s*$/);
    if (heading) {
      flushPara();
      closeLists();
      const lvl = heading[1].length;
      html += `<h${lvl}>${renderMdInline(heading[2])}</h${lvl}>`;
      continue;
    }

    // Horizontal rule
    if (/^\s*([-*_])(?:\s*\1){2,}\s*$/.test(line)) {
      flushPara();
      closeLists();
      html += '<hr>';
      continue;
    }

    // Blockquote
    if (/^\s*&gt;(?:\s|$)/.test(line)) {
      flushPara();
      closeLists();
      const qLines = [];
      for (; i < lines.length && /^\s*&gt;(?:\s|$)/.test(lines[i]); i++) {
        qLines.push(lines[i].replace(/^\s*&gt;\s?/, ''));
      }
      i--;
      html += `<blockquote>${renderMdBlocks(qLines)}</blockquote>`;
      continue;
    }

    // GFM pipe table
    const align = line.includes('|') && i + 1 < lines.length ? parseTableAlign(lines[i + 1]) : null;
    if (align) {
      flushPara();
      closeLists();
      const head = splitTableRow(line);
      const cellAttr = idx => (align[idx] ? ` style="text-align:${align[idx]}"` : '');
      let tbl = '<div class="md-table-wrap"><table><thead><tr>'
        + head.map((c, idx) => `<th${cellAttr(idx)}>${renderMdInline(c)}</th>`).join('')
        + '</tr></thead><tbody>';
      for (i += 2; i < lines.length; i++) {
        const r = lines[i];
        if (!r.trim() || !r.includes('|') || /^\s*(#{1,6}\s|&gt;(?:\s|$)|```)/.test(r)) { i--; break; }
        const cells = splitTableRow(r);
        tbl += '<tr>' + head.map((_, idx) => `<td${cellAttr(idx)}>${renderMdInline(cells[idx] ?? '')}</td>`).join('') + '</tr>';
      }
      tbl += '</tbody></table></div>';
      html += tbl;
      continue;
    }

    // List item (ordered & unordered with nesting)
    const item = parseListItem(line);
    if (item) {
      flushPara();
      while (stack.length && (
        item.indent < stack[stack.length - 1].indent
        || (item.indent === stack[stack.length - 1].indent && item.tag !== stack[stack.length - 1].tag)
      )) {
        html += `</li></${stack.pop().tag}>`;
      }
      if (!stack.length || item.indent > stack[stack.length - 1].indent) {
        const startAttr = item.tag === 'ol' && item.start !== 1 ? ` start="${item.start}"` : '';
        html += `<${item.tag}${startAttr}><li>${renderMdInline(item.text)}`;
        stack.push({ tag: item.tag, indent: item.indent });
      } else {
        html += `</li><li>${renderMdInline(item.text)}`;
      }
      continue;
    }

    // Continuation line inside open list item
    if (stack.length) {
      const indent = line.match(/^[ \t]*/)[0].replace(/\t/g, '  ').length;
      if (indent > stack[stack.length - 1].indent) {
        html += `<br>${renderMdInline(t)}`;
        continue;
      }
      closeLists();
    }

    para.push(line);
  }

  flushPara();
  closeLists();
  return html;
}

function renderMd(raw) {
  const safe = esc(String(raw || '').replace(/\r\n?/g, '\n'));
  return safe ? renderMdBlocks(safe.split('\n')) : '';
}

function actorShort(a, maskAnon) {
  if (!a) return '';
  if (maskAnon) return a.seat || '';
  return a.participant_id ? `${a.seat} · ${a.participant_id}` : (a.seat || '');
}

function actorText(a, maskAnon) {
  if (!a) return '';
  if (maskAnon) return a.seat || '';
  const m = a.model ? ` · ${a.model}${a.effort ? ' (' + a.effort + ')' : ''}` : '';
  const id = a.participant_id ? ` ${a.participant_id}` : '';
  return `${a.seat}${id}${m}`;
}

function setLive(kind, txt) {
  const el = $('livePill');
  el.className = `live-pill ${kind}`;
  $('liveTxt').textContent = txt;
}

function renderStandby() {
  $('root').innerHTML = `
    <div class="frame standby">
      <div class="radar-shell" style="width:260px;height:260px">
        <div class="radar-sweep"></div>
        <svg class="radar-svg" viewBox="-150 -150 300 300">
          <g class="outer-bezel"><circle r="134" fill="none" stroke="#00e5ff" stroke-width="1.2" stroke-dasharray="36 18 8 18" opacity=".42"/></g>
          <circle r="120" fill="none" stroke="#1e6f91" stroke-width="1.2"/>
          <circle r="76" fill="none" stroke="#185472" stroke-width="1" stroke-dasharray="3 5"/>
          <circle r="36" fill="none" stroke="#185472" stroke-width="1" stroke-dasharray="2 5"/>
          <line x1="-120" y1="0" x2="120" y2="0" stroke="#13425a" stroke-width="1"/>
          <line x1="0" y1="-120" x2="0" y2="120" stroke="#13425a" stroke-width="1"/>
          <circle r="5" fill="#00e5ff" style="filter:drop-shadow(0 0 8px #00e5ff)"/>
        </svg>
      </div>
      <h2>${state.roomId ? 'LINKING' : 'STANDBY // AWAITING ROOM_OPEN'}</h2>
      <p>${state.roomId ? '正在载入讨论室…' : '当前暂无讨论室。任意 Agent 调用 <code>room_open</code> 后，星图指挥舱将自动锁定房间并实时同步讨论进度。'}</p>
    </div>`;
}

function modelColor(name) {
  const s = String(name || '').toLowerCase();
  if (s.includes('claude') || s.includes('opus') || s.includes('sonnet')) return '#9b7cff';
  if (s.includes('gpt') || s.includes('codex') || s.includes('astra')) return '#26ffa0';
  if (s.includes('gemini') && s.includes('neon')) return '#ff4fa3';
  if (s.includes('gemini')) return '#00e5ff';
  let h = 2166136261;
  for (const c of s) h = Math.imul(h ^ c.charCodeAt(0), 16777619);
  return SEAT_PALETTE[(h >>> 0) % SEAT_PALETTE.length];
}

function fmtSec(sec) {
  if (sec === null || sec === undefined || Number.isNaN(sec)) return '—';
  const s = Math.max(0, Math.round(sec));
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m ${s % 60}s`;
  return `${Math.floor(m / 60)}h ${m % 60}m`;
}

const relDurText = m => m.relative_duration != null ? `${Number(m.relative_duration).toFixed(2)}×` : '—';

function durTip(m) {
  if (m.relative_duration == null) return '';
  const raw = m.avg_duration_seconds != null ? ` · 原始均耗 ${fmtSec(m.avg_duration_seconds)}` : '';
  return `相对同场几何均值 ${Number(m.relative_duration).toFixed(2)}×（${m.duration_samples || 0} 场样本${raw}）`;
}

const hasSample = (m, min) => m.comparable_reviewed_points != null
  ? m.comparable_reviewed_points >= min : m.sufficient_sample;

function formatPP(value) {
  return value == null ? '—' : `${value > 0 ? '+' : ''}${Number(value).toFixed(1)} pp`;
}

function relativeBar(delta, lowerIsBetter) {
  if (delta == null) return '';
  const favorable = lowerIsBetter ? delta <= 0 : delta >= 0;
  const color = favorable ? 'ok' : 'mg';
  return `<span class="pp-bar" aria-hidden="true"><i style="left:${50 + Math.min(delta, 0) / 2}%;width:${Math.abs(delta) / 2}%;background:var(--${color})"></i></span>`;
}

function crownSets(models, min = 5) {
  const pool = models.filter(m => hasSample(m, min));
  const src = pool.length ? pool : models;
  const best = (fn, pickMax = true, candidates = src) => {
    const vals = [];
    for (const m of candidates) {
      const v = fn(m);
      if (v === null || v === undefined || Number.isNaN(v)) continue;
      vals.push([m.model, v]);
    }
    const nums = vals.map(x => x[1]);
    const hi = Math.max(...nums), lo = Math.min(...nums);
    if (vals.length < 2 || hi === lo) return new Set();
    const target = pickMax ? hi : lo;
    return new Set(vals.filter(x => x[1] === target).map(x => x[0]));
  };
  return {
    support: best(m => m.relative_support_pp),
    contested: best(m => m.relative_contested_pp, false),
    factualError: best(m => m.total_points > 0 ? m.factual_error_rate : null, false),
    adoption: best(m => m.adoption_assessed_points >= min ? m.adoption_rate : null, true, models),
    correction: best(m => m.correction_assessed_points >= min ? m.effective_correction_rate : null, true, models),
    challenge: best(m => m.replies_total > 0 ? m.challenge_rate : null),
    refine: best(m => m.replies_total > 0 ? m.refine_rate : null),
    duration: best(m => m.duration_samples > 0 ? m.relative_duration : null, false),
  };
}

function tagColor(t) {
  const s = String(t || '').trim().toLowerCase();
  if (s.includes('factual') || s.includes('retract') || s.includes('refut') || s.includes('证伪') || s.includes('撤回')) return '#ff2bd6';
  if (BLIND_OVERLAP_TAGS.has(s)) return '#a970ff';
  return '#00e5ff';
}

function tagTip(tags) {
  return Object.entries(tags || {})
    .filter(([tag]) => !BLIND_OVERLAP_TAGS.has(String(tag).trim().toLowerCase()) && tag.toLowerCase() !== 'no_blind_overlap')
    .map(([tag, n]) => `${tag}×${n}`).join(', ');
}

function renderStatsView() {
  const d = state.stats;
  if (!d) {
    $('root').innerHTML = `<div class="frame standby"><h2>LOADING FLEET TELEMETRY…</h2><p>正在汇总已结案房间的模型战绩…</p></div>`;
    return;
  }
  const models = Array.isArray(d.models) ? d.models : [];
  const minS = d.min_sample_threshold || 5;
  const crowns = crownSets(models, minS);
  const cr = (k, m, html) => crowns[k] && crowns[k].has(m.model) ? `<span class="crown">${html}</span>` : html;
  const expandable = models.map(m => m.model);
  const allExp = expandable.length > 0 && expandable.every(name => state.statsExpanded.has(name));
  const maxDur = Math.max(2.0, ...models.map(m => Number(m.relative_duration) || 0));

  function comparison(m, kind, card = false) {
    const dispute = kind === 'contested';
    const name = dispute ? '相对争议率' : '相对支持率';
    const delta = m[`relative_${kind}_pp`];
    const own = m[`matched_${kind}_rate`];
    const peers = m[`matched_peer_${kind}_rate`];
    const raw = dispute ? m.contested_rate : m.agreement_rate;
    const ci = dispute ? m.contested_rate_ci : m.agreement_rate_ci;
    const interval = ci ? `（95% CI ${ci[0]}%–${ci[1]}%）` : '';
    const detail = delta == null ? '暂无可比场次' : `本模型 ${own}% · 同场其他模型 ${peers}%`;
    const tip = `${detail} · ${m.comparable_reviewed_points || 0} 个可比观点` +
      (raw == null ? '' : ` · 按全部已复核观点汇总 ${raw}%${interval}`);
    const text = formatPP(delta);
    const bar = relativeBar(delta, dispute);
    if (card) return `<div class="ace-comparison" title="${esc(tip)}">
      <div class="sync-row"><span>${name}</span><b>${text}</b></div>
      ${bar}
      <div class="pp-detail">${detail}</div>
    </div>`;
    const value = m.model ? cr(kind, m, `<b>${text}</b>`) : text;
    const sample = delta == null ? '暂无可比场次' : `${m.comparable_rooms} 场可比`;
    return `<td class="mono" title="${esc(tip)}">${bar}<span class="pp-value">${value}</span><span class="ci-txt">${sample}</span></td>`;
  }

  function outcome(m, kind, card = false) {
    const adopted = kind === 'adoption';
    const name = adopted ? '最终采纳率' : '有效纠错率';
    const rate = adopted ? m.adoption_rate : m.effective_correction_rate;
    const count = adopted ? m.adopted_points : m.effective_corrections;
    const n = adopted ? m.adoption_assessed_points : m.correction_assessed_points;
    const small = n > 0 && n < minS;
    const sample = n ? `${count} / ${n}${small ? ' 小样本' : ' 标注'}` : '未标注';
    const pct = rate == null ? '—' : `${rate}%`;
    const color = adopted ? '#2dd4bf' : '#7dd3fc';
    const tip = adopted
      ? `最终采纳的观点 / 已标注采纳结果的观点 · 共 ${m.total_points} 条观点，已标注 ${n} 条`
      : '促成纠错的观点 / 参与评议且已标注纠错结果的观点';
    if (card) return `<div class="ace-stat" title="${tip}"><b style="color:${color}">${pct}</b><span>${name}</span><small class="${small ? 'sparse' : ''}">${sample}</small></div>`;
    const value = m.model ? cr(kind, m, `<b>${pct}</b>`) : pct;
    const bar = rate != null && m.model ? `<span class="mbar" style="--bc:${color}"><i style="width:${rate}%"></i></span>` : '';
    return `<td class="mono" title="${tip}">${bar}${value}<span class="ci-txt${small ? ' sparse' : ''}">${sample}</span></td>`;
  }

  const podiumColors = ['#ffd166', '#00e5ff', '#a970ff'];
  const leaders = models.filter(m => m.relative_support_pp != null).slice(0, 3);
  const podiumHtml = leaders.length ? `<div class="podium">${leaders.map((m, i) => {
    const pc = podiumColors[i] || '#00e5ff';
    const mc = modelColor(m.model);
    const init = String(m.model || '?').replace(/^[^a-zA-Z0-9]+/, '').charAt(0).toUpperCase() || '?';
    const err = m.factual_error_rate != null ? `${m.factual_error_rate}%` : '—';
    const awd = m.author_withdrawal_rate != null ? `${m.author_withdrawal_rate}%` : '—';
    const effs = (m.reasoning_efforts || []).map(e => `<span class="eff-tag ${esc(e.reasoning_effort)}">${esc(e.reasoning_effort)}</span>`).join('');
    const dTip = durTip(m);
    const durSub = m.relative_duration != null
      ? `<span ${dTip ? `title="${esc(dTip)}"` : ''}>耗时 ${relDurText(m)}</span>`
      : '';
    return `<div class="frame ace" style="--accent:${pc};--ac:${pc}">
      <div class="ace-head">
        <div class="portrait-wrap" style="--glow:${pc}55">
          <div class="portrait-ring" style="--ring-c:${pc}"></div>
          <div class="portrait" style="background:${mc}">${esc(init)}</div>
        </div>
        <div style="min-width:0;flex:1">
          <div class="ace-rank">RANK #0${i + 1} · ${i === 0 ? 'ACE COMMANDER' : (i === 1 ? 'VANGUARD' : 'TACTICIAN')}</div>
          <div class="ace-name" title="${esc(m.model)}">${esc(m.model)}</div>
          <div class="ace-sub"><span>${m.rooms_participated} 场 · ${m.comparable_rooms} 场可比</span>${durSub}${effs}${!hasSample(m, minS) ? `<span class="low-tag">小样本 &lt;${minS}</span>` : ''}</div>
        </div>
      </div>
      <div class="ace-comparisons">
        ${comparison(m, 'support', true)}
        ${comparison(m, 'contested', true)}
      </div>
      <div class="ace-grid">
        ${outcome(m, 'adoption', true)}
        ${outcome(m, 'correction', true)}
        <div class="ace-stat"><b style="color:#ff5478">${err}</b><span>事实错误率</span></div>
        <div class="ace-stat"><b style="color:#ff8a3d">${awd}</b><span>主动撤回率</span></div>
      </div>
    </div>`;
  }).join('')}</div>` : '';

  function overlapDetail(m, efforts) {
    function sample(row) {
      const total = row.blind_points || 0;
      if (!total) return '— · 无盲审观点';
      const n = row.blind_overlap_assessed_points || 0;
      if (!n) return `— · ${total} 条盲审观点未核对`;
      return `已核对 ${n} / ${total} · 其中 ${row.blind_overlap_points} 条重合（<b>${row.blind_overlap_rate}%</b>）`;
    }
    return `<tr class="overlap-row"><td></td><td colspan="11">
      <div class="overlap-detail"><strong>独立观点重合率</strong><span>${sample(m)}</span>
        <small>仅反映思路相似度，不参与排名。只计已核对的盲审观点。</small>
      </div>
      ${efforts.length > 1 ? `<div class="overlap-detail">${efforts.map(e =>
        `<span><span class="eff-tag ${esc(e.reasoning_effort)}">${esc(e.reasoning_effort)}</span> ${sample(e)}</span>`
      ).join('')}</div>` : ''}
    </td></tr>`;
  }

  const rowsHtml = models.length ? models.map((m, idx) => {
    const efforts = m.reasoning_efforts || [];
    const isExp = state.statsExpanded.has(m.model);
    const mc = modelColor(m.model);
    const init = String(m.model || '?').replace(/^[^a-zA-Z0-9]+/, '').charAt(0).toUpperCase() || '?';
    const lead = `<button type="button" class="exp-btn" data-exp="${esc(m.model)}" aria-expanded="${isExp}" aria-label="${esc(m.model)} 详情" title="展开或收起模型详情">${isExp ? '−' : '+'}</button>`;
    const effPill = efforts.length > 1
      ? `<span class="eff-tag">${efforts.length} 档强度</span>`
      : (efforts.length === 1 ? `<span class="eff-tag ${esc(efforts[0].reasoning_effort)}">${esc(efforts[0].reasoning_effort)}</span>` : '');
    const errTxt = m.factual_error_rate != null ? `${m.factual_error_rate}%` : '—';
    const awdTxt = m.author_withdrawal_rate != null ? `${m.author_withdrawal_rate}%` : '—';
    const chTxt = m.replies_total > 0 ? `${m.challenge_rate}%` : '—';
    const rfTxt = m.replies_total > 0 ? `${m.refine_rate}%` : '—';
    const durPct = m.relative_duration != null ? Math.min(100, Math.round((m.relative_duration / maxDur) * 100)) : 0;
    const dTip = durTip(m);
    const tip = tagTip(m.tags_received);

    const parent = `<tr class="m-row" data-model="${esc(m.model)}">
      <td class="rk-num">${m.relative_support_pp == null ? '—' : '#' + String(idx + 1).padStart(2, '0')}</td>
      <td><div class="m-cell" ${tip ? `title="结案标签：${esc(tip)}"` : ''}>${lead}<span class="m-hex" style="background:${mc}">${esc(init)}</span><b class="mono">${esc(m.model)}</b>${effPill}${m.relative_support_pp != null && !hasSample(m, minS) ? `<span class="low-tag">小样本</span>` : ''}</div></td>
      <td class="mono"><b>${m.rooms_participated} 场</b><span class="ci-txt">${m.reviewed_points} / ${m.total_points} 点</span></td>
      ${comparison(m, 'support')}
      ${comparison(m, 'contested')}
      <td class="mono" ${tip ? `title="结案标签：${esc(tip)}"` : ''}><span class="mbar" style="--bc:#ff5478"><i style="width:${m.factual_error_rate || 0}%"></i></span>${cr('factualError', m, `<b>${errTxt}</b>`)}<span class="ci-txt">${m.factual_error_tagged_points || 0} / ${m.total_points || 0} 点</span></td>
      <td class="mono"><span class="mbar" style="--bc:#ff8a3d"><i style="width:${m.author_withdrawal_rate || 0}%"></i></span><b>${awdTxt}</b><span class="ci-txt">${m.author_withdrawn_points || 0} / ${m.total_points || 0} 点</span></td>
      ${outcome(m, 'adoption')}
      ${outcome(m, 'correction')}
      <td class="mono"><span class="mbar" style="--bc:var(--am)"><i style="width:${m.challenge_rate || 0}%"></i></span>${cr('challenge', m, `<b>${chTxt}</b>`)}<span class="ci-txt">${m.challenge_replies_issued} / ${m.replies_total}<span class="reply-unit"> 同行回复</span></span></td>
      <td class="mono"><span class="mbar" style="--bc:#38bdf8"><i style="width:${m.refine_rate || 0}%"></i></span>${cr('refine', m, `<b>${rfTxt}</b>`)}<span class="ci-txt">${m.refines_issued} / ${m.replies_total}<span class="reply-unit"> 同行回复</span></span></td>
      <td class="mono" ${dTip ? `title="${esc(dTip)}"` : ''}><span class="mbar" style="--bc:#facc15"><i style="width:${durPct}%"></i></span>${cr('duration', m, `<b>${relDurText(m)}</b>`)}<span class="ci-txt">${m.duration_samples || 0} 场</span></td>
    </tr>`;
    if (!isExp) return parent;
    const detail = overlapDetail(m, efforts);
    if (efforts.length < 2) return parent + detail;
    return parent + detail + efforts.map((e, ei) => {
      const last = ei === efforts.length - 1;
      const eErr = e.factual_error_rate != null ? `${e.factual_error_rate}%` : '—';
      const eAwd = e.author_withdrawal_rate != null ? `${e.author_withdrawal_rate}%` : '—';
      const eCh = e.replies_total > 0 ? `${e.challenge_rate}%` : '—';
      const eRf = e.replies_total > 0 ? `${e.refine_rate}%` : '—';
      const eTip = tagTip(e.tags_received);
      const eDurTip = durTip(e);
      return `<tr class="e-row">
        <td></td>
        <td><span class="branch">${last ? '└' : '├'}</span><span class="eff-tag ${esc(e.reasoning_effort)}">${esc(e.reasoning_effort)}</span>${e.relative_support_pp != null && !hasSample(e, minS) ? ` <span class="low-tag">小样本</span>` : ''}</td>
        <td class="mono">${e.rooms_participated} 场<span class="ci-txt">${e.reviewed_points} / ${e.total_points} 点</span></td>
        ${comparison(e, 'support')}
        ${comparison(e, 'contested')}
        <td class="mono" ${eTip ? `title="结案标签：${esc(eTip)}"` : ''}>${eErr}<span class="ci-txt">${e.factual_error_tagged_points || 0} / ${e.total_points || 0}</span></td>
        <td class="mono">${eAwd}<span class="ci-txt">${e.author_withdrawn_points || 0} / ${e.total_points || 0}</span></td>
        ${outcome(e, 'adoption')}
        ${outcome(e, 'correction')}
        <td class="mono">${eCh}<span class="ci-txt">${e.challenge_replies_issued} / ${e.replies_total}</span></td>
        <td class="mono">${eRf}<span class="ci-txt">${e.refines_issued} / ${e.replies_total}</span></td>
        <td class="mono" ${eDurTip ? `title="${esc(eDurTip)}"` : ''}>${relDurText(e)}<span class="ci-txt">${e.duration_samples || 0} 场</span></td>
      </tr>`;
    }).join('');
  }).join('') : `<tr><td colspan="12" style="text-align:center;padding:34px 12px;color:var(--mut)">暂无已结案房间的模型战绩。</td></tr>`;

  $('root').innerHTML = `
    <div class="lb-top">
      <div class="frame mission">
        <div class="lbl">FLEET LEADERBOARD <span>CROSS-ROOM EMPIRICAL TELEMETRY</span></div>
        <h1>模型统计与实战排行榜</h1>
        <p class="stats-intro">按相对支持率排名。两项相对值逐场计算与其他模型的差，再取平均。<b>+10 pp</b> 表示高出 10 个百分点。支持率越高、争议率越低越好。</p>
        <details class="stats-guide">
          <summary>统计口径与标注说明</summary>
          <p><b>同场比较</b>　只看已结案房间的已复核观点。每场以其他模型的合计比例为基准，同一模型的所有强度都排除在自己的基准外。双方都有已复核观点才可比。可比观点少于 ${minS} 条的模型排在常规样本后，无可比场次不排名。</p>
          <p><b>相对支持率与相对争议率</b>　有同行赞同且没有未解决质疑的有效观点计为获支持。仍有质疑、已撤回或标为事实错误的观点计为争议。只有提问或补充的开放观点两项都不计入分子。悬停查看原始汇总率及置信区间。</p>
          <p><b>最终采纳率</b>　结案时确认采纳的观点占已标明采纳结果的比例。保留核心方案的修订也算采纳，即使仍有争议。</p>
          <p><b>有效纠错率</b>　只看已标明纠错结果、且本席在撤回前提出质疑、提问、补充或评论的他人观点。每席每个观点只计一次，结案时明确指向本席回复才记为有效纠错。</p>
          <p>两项结案指标都排除未知结果。<b>—</b> 表示没有可用样本，<b>0%</b> 表示有样本但没有命中。每项至少有 ${minS} 条标注才参与该项领先比较。</p>
          <p>事实错误率与主动撤回率分别按结案标记和作者撤回占全部观点的比例计算。点击模型行可查看思考强度明细和盲审观点的重合情况。</p>
          <p>质疑提出率与建设性补充只看对他人观点的回复。相对耗时的基准是同场首轮用时的几何平均数，低于 1.00× 表示更快。</p>
        </details>
        <div class="lb-actions">
          ${expandable.length ? `<button id="toggleAllExpBtn" class="tool-btn">${allExp ? '− 全部收起' : '+ 全部展开详情'}</button>` : ''}
          <button id="refreshStatsBtn" class="tool-btn">↻ 刷新统计</button>
          <button id="backBoardBtn" class="tool-btn">◆ 返回指挥舱</button>
        </div>
      </div>
      <div class="frame">
        <div class="lbl">FLEET TOTALS <span>MIN SAMPLE ≥ ${minS}</span></div>
        <div class="lb-kpis">
          <div class="kpi" style="--c:#00e5ff"><b>${d.rooms_scanned}</b><span>ROOMS</span></div>
          <div class="kpi" style="--c:#26ffa0"><b>${d.comparable_rooms ?? '—'}</b><span>可比场次</span></div>
          <div class="kpi" style="--c:#ff2bd6"><b>${d.total_reviewed_points ?? '—'}</b><span>已复核观点</span></div>
          <div class="kpi" style="--c:#ff5478"><b>${d.overall_factual_error_rate_pct ?? 0}%</b><span>FACTUAL ERROR</span></div>
          <div class="kpi" style="--c:#ff8a3d"><b>${d.overall_author_withdrawal_rate_pct ?? 0}%</b><span>WITHDRAWN</span></div>
        </div>
      </div>
    </div>
    ${podiumHtml}
    <div class="frame">
      <div class="lbl">MODEL PERFORMANCE MATRIX <span>${models.length} MODELS TRACKED</span></div>
      <div class="tbl-wrap">
        <table class="lb-tbl">
          <thead>
            <tr>
              <th>RANK</th>
              <th>MODEL / EFFORT</th>
              <th>场次 · 复核</th>
              <th>相对支持率</th>
              <th>相对争议率</th>
              <th>事实错误率</th>
              <th>主动撤回率</th>
              <th>最终采纳率</th>
              <th>有效纠错率</th>
              <th>质疑提出率</th>
              <th>建设性补充</th>
              <th>相对耗时</th>
            </tr>
          </thead>
          <tbody>${rowsHtml}</tbody>
        </table>
      </div>
    </div>
  `;

  const tbtn = $('toggleAllExpBtn');
  if (tbtn) tbtn.onclick = () => {
    if (allExp) state.statsExpanded.clear(); else expandable.forEach(n => state.statsExpanded.add(n));
    renderStatsView();
  };
  $('refreshStatsBtn').onclick = () => loadStats();
  $('backBoardBtn').onclick = () => switchView('board');
  document.querySelectorAll('tr.m-row').forEach(row => row.onclick = () => {
    const nm = row.dataset.model;
    if (state.statsExpanded.has(nm)) state.statsExpanded.delete(nm); else state.statsExpanded.add(nm);
    renderStatsView();
  });
}

async function loadStats() {
  try {
    const res = await fetch(`${BASE}/api/stats?limit_rooms=200`);
    state.stats = await res.json();
    if (!state.es) setLive('ok', 'TELEMETRY');
    if (state.view === 'stats') renderStatsView();
  } catch {
    if (state.view === 'stats') {
      $('root').innerHTML = `<div class="frame standby"><h2>STATS LOAD FAILED</h2><p>无法读取 <code>/api/stats</code>，请检查本地服务状态后重试。</p></div>`;
    }
  }
}

function switchView(nextView) {
  state.view = nextView;
  document.querySelectorAll('.ntab').forEach(b => b.classList.toggle('on', b.dataset.view === nextView));
  const isBoard = nextView === 'board';
  if (!isBoard) closeRoomMenu(false);
  $('roomSel').classList.toggle('hidden', !isBoard);
  $('revealBtn').classList.toggle('hidden', !isBoard);
  $('copyBtn').classList.toggle('hidden', !isBoard);
  if (isBoard) {
    history.replaceState(null, '', state.roomId ? `${BASE}/rooms/${state.roomId}` : `${BASE || '/'}`);
    render();
  } else {
    history.replaceState(null, '', `${BASE}/stats`);
    renderStatsView();
    loadStats();
  }
}

function isBlindHit(p) {
  return p.independent_blind_hits >= 2 || (p.tags || []).some(t => BLIND_OVERLAP_TAGS.has(String(t).trim().toLowerCase()));
}

function hasReviewIssue(p, s) {
  if (p.status === 'merged' || p.status === 'withdrawn') return false;
  return p.replies?.some(r => s.review ? s.review.unresolved?.[r.id] : s.coverage?.objections?.[r.id] === p.id);
}

function reviewLink(label, rid, color = 'var(--cy)') {
  return `<button class="chip review-link" style="color:${color}" data-reply="${esc(rid)}" title="查看原文 ${esc(rid)}">${label} ${esc(rid)}</button>`;
}

function reviewChip(p, s) {
  const evidence = s.review?.evidence?.[p.id];
  if (evidence) return reviewLink('核验依据', evidence, 'var(--ok)');
  if (s.coverage?.missing.includes(p.id)) return '<span class="chip" style="color:#ffb020">缺少同伴核验</span>';
  const ids = s.coverage?.candidates[p.id];
  if (!ids?.length) return '';
  if (ids.length === 1) return reviewLink('核验候选', ids[0]);
  return `<details><summary class="chip">核验候选 ${ids.length} 条</summary>
    ${ids.map(id => reviewLink('查看', id)).join(' ')}</details>`;
}

function matchesFilter(p) {
  if (state.filter === 'missing') return state.snap.coverage?.missing.includes(p.id);
  if (state.filter === 'issues') return hasReviewIssue(p, state.snap);
  if (state.filter === 'inactive') return p.status === 'withdrawn' || p.status === 'merged';
  return state.filter === 'all' || p.status === state.filter;
}

function operatorsHtml(s) {
  const parts = s.participants || [];
  const activeParts = parts.filter(p => !p.excluded);
  const maskAnon = isAnonymousView(s);
  const maxP = Math.max(4, ...parts.map(p => p.post_count || 0));
  const maxR = Math.max(6, ...parts.map(p => p.reply_count || 0));
  const segs = (v, max) => Array.from({ length: 10 }, (_, i) => `<i class="${i < Math.min(10, Math.round((v / max) * 10)) ? 'on' : ''}"></i>`).join('');
  const engagedCnt = activeParts.filter(p => Boolean(p.first_read_at || p.last_active_at)).length;

  const opsHtml = parts.map((p, i) => {
    const c = SEAT_PALETTE[i % SEAT_PALETTE.length];
    const [prefix, scol, isActive] = OP_META[p.state] || ['SYNC', '#00e5ff', false];
    const title = maskAnon ? p.seat.toUpperCase() : (p.participant_id || p.seat).toUpperCase();
    const sub = maskAnon ? '匿名席位 · 结案后揭晓模型' : ([p.model, p.effort].filter(Boolean).join(' · ') || p.seat);
    const badgeTxt = p.state === 'needs_reply' ? `${prefix} · ${p.unread_mentions_count}` : prefix;
    const action = actionLabel(p.last_action);
    const sum = p.final_summary || p.blind_summary;
    const isFocused = state.focusSeat === p.seat;
    const shortGlyph = p.seat.replace(/^Seat-/i, '').slice(0, 2);
    return `<div class="op ${isFocused ? 'focused' : ''}" data-seat="${esc(p.seat)}" style="--c:${c}">
      <div class="portrait-wrap" style="--glow:${isActive ? scol + '55' : c + '28'}">
        <div class="portrait-ring ${isActive ? 'pulse' : ''}" style="--ring-c:${isActive ? scol : c}"></div>
        <div class="portrait" style="background:${c}">${esc(shortGlyph)}</div>
      </div>
      <div style="min-width:0">
        <div class="op-head">
          <div class="op-nm" title="${esc(title)}">${esc(title)}</div>
          <div class="eq ${isActive ? 'live' : 'idle'}" style="--ec:${scol}"><span></span><span></span><span></span><span></span></div>
        </div>
        <div class="op-md" title="${esc(sub)}">${esc(sub)}</div>
        <div class="op-badge ${isActive ? 'active' : ''}" style="color:${scol}" title="${esc(badgeTxt)}"><i></i>${esc(badgeTxt)}</div>
        <div class="op-act">
          <span title="${esc(action)}">${esc(action)}</span>
          <time data-ago="${p.last_active_at || ''}">${fmtAgo(p.last_active_at)}</time>
        </div>
        <div class="seg"><em>POINTS</em>${segs(p.post_count || 0, maxP)}<b>${p.post_count || 0}</b></div>
        <div class="seg"><em>REPLIES</em>${segs(p.reply_count || 0, maxR)}<b>${p.reply_count || 0}</b></div>
        ${sum ? `<div class="op-sum" title="${esc(sum)}">${esc(sum)}</div>` : ''}
      </div>
    </div>`;
  }).join('');

  return `<div class="lbl">OPERATIVES <span>${engagedCnt} / ${activeParts.length} ENGAGED</span></div>
    <div>${opsHtml}</div>
    <div class="op-hint"><span>CLICK SEAT TO FOCUS SECTOR</span><span>${state.focusSeat ? 'FILTER: ' + esc(state.focusSeat.toUpperCase()) : 'ALL SECTORS'}</span></div>`;
}

function render() {
  if (state.view === 'stats') { renderStatsView(); return; }
  const s = state.snap;
  const maskAnon = isAnonymousView(s);
  const rbtn = $('revealBtn');
  rbtn.textContent = s?.phase === 'closed' ? '身份已揭晓' : (state.showIds ? '视角：模型可见' : '视角：匿名席位');
  rbtn.classList.toggle('anon', maskAnon);
  if (!s) { renderStandby(); return; }

  const parts = s.participants || [];
  const activeParts = parts.filter(p => !p.excluded);
  const points = s.points || [];

  // Seat color & angle maps for arbitrary N seats
  const seatColor = {}, seatAng = {};
  const nSeats = Math.max(1, parts.length);
  parts.forEach((p, idx) => {
    seatColor[p.seat] = SEAT_PALETTE[idx % SEAT_PALETTE.length];
    seatAng[p.seat] = -90 + (360 / nSeats) * idx;
  });

  // Status filter & selected point
  const counts = { all: points.length, contested: 0, open: 0, agreed: 0, inactive: 0 };
  for (const p of points) {
    if (p.status === 'contested') counts.contested++;
    else if (p.status === 'open') counts.open++;
    else if (p.status === 'agreed') counts.agreed++;
    else counts.inactive++;
  }
  const filters = [['all','全部',counts.all],['contested','争议',counts.contested],['open','开放',counts.open],
    ['agreed','获赞同',counts.agreed],['inactive','撤回/合并',counts.inactive]];
  if (s.coverage) {
    const issues = points.filter(p => hasReviewIssue(p, s)).length;
    if (s.coverage.missing.length) filters.push(['missing', '缺同伴核验', s.coverage.missing.length]);
    if (issues) filters.push(['issues', s.review ? '有保留异议' : '异议待核对', issues]);
  }
  if (!filters.some(([id]) => id === state.filter)) state.filter = 'all';
  const visiblePts = points.filter(matchesFilter);
  const selectablePts = visiblePts.length ? visiblePts : points;
  const selPt = selectablePts.find(p => p.id === state.selId) || selectablePts[0];
  state.selId = selPt?.id ?? null;

  // Phase header telemetry
  const phaseMeta = {
    blind: ['🔒', '#a970ff', 'BLIND · 盲写封存', s.blind ? ['now', '', ''] : ['now', '']],
    open: ['⚡', '#ffb020', 'OPEN · 公开交锋', s.blind ? ['done', 'now', ''] : ['now', '']],
    closed: ['✓', '#26ffa0', 'CLOSED · 已结案', s.blind ? ['done', 'done', 'done'] : ['done', 'done']],
  }[s.phase] || ['◆', '#00e5ff', s.phase.toUpperCase(), ['now']];
  const modeBits = [s.blind ? '先盲写' : '公开起步', s.anonymous ? '讨论期匿名' : '实名讨论'];

  // Orbital Star-Radar SVG
  const posMap = {};
  const spreadSpan = Math.min(88, Math.max(36, 260 / nSeats));
  points.forEach((p, i) => {
    const base = seatAng[p.author?.seat] ?? (i * 75);
    const spread = (hash01(p.id + 'a2') - 0.5) * spreadSpan;
    let ang = (base + spread) * Math.PI / 180;
    const bands = { contested: [44, 74], open: [108, 146], agreed: [172, 206], withdrawn: [215, 224], merged: [215, 224] };
    const [r0, r1] = bands[p.status] || bands.open;
    const r = r0 + hash01(p.id + 'r2') * (r1 - r0);
    let x = Math.cos(ang) * r, y = Math.sin(ang) * r;
    // Keep the +X ring-label corridor clear of blips
    if (x > 16 && Math.abs(y) < 22) {
      ang += (y >= 0 ? 0.28 : -0.28);
      x = Math.cos(ang) * r;
      y = Math.sin(ang) * r;
    }
    posMap[p.id] = [x, y];
  });

  let ticks = '';
  for (let deg = 0; deg < 360; deg += 10) {
    const rad = deg * Math.PI / 180, major = deg % 30 === 0;
    const r1 = major ? 215 : 221, r2 = 228;
    ticks += `<line x1="${(Math.cos(rad)*r1).toFixed(1)}" y1="${(Math.sin(rad)*r1).toFixed(1)}" x2="${(Math.cos(rad)*r2).toFixed(1)}" y2="${(Math.sin(rad)*r2).toFixed(1)}" stroke="${major ? '#34a2ca' : '#14425b'}" stroke-width="${major ? 1.4 : 1}"/>`;
  }

  let dividers = '';
  if (nSeats >= 2) {
    for (let i = 0; i < nSeats; i++) {
      const deg = -90 + (360 / nSeats) * (i + 0.5);
      const rad = deg * Math.PI / 180;
      dividers += `<line x1="0" y1="0" x2="${(Math.cos(rad)*228).toFixed(1)}" y2="${(Math.sin(rad)*228).toFixed(1)}" stroke="#16516d" stroke-width="1"/>`;
    }
  }

  let sectorGlow = '';
  if (state.focusSeat && seatAng[state.focusSeat] !== undefined && nSeats >= 2) {
    const half = 180 / nSeats;
    const a1 = (seatAng[state.focusSeat] - half) * Math.PI / 180;
    const a2 = (seatAng[state.focusSeat] + half) * Math.PI / 180;
    const large = half * 2 > 180 ? 1 : 0;
    sectorGlow = `<path d="M 0 0 L ${(Math.cos(a1)*228).toFixed(1)} ${(Math.sin(a1)*228).toFixed(1)} A 228 228 0 ${large} 1 ${(Math.cos(a2)*228).toFixed(1)} ${(Math.sin(a2)*228).toFixed(1)} Z" fill="${seatColor[state.focusSeat]}" opacity=".1"/>`;
  }

  const seatEdge = seat => {
    const rad = ((seatAng[seat] ?? -90) * Math.PI) / 180;
    return [Math.cos(rad) * 228, Math.sin(rad) * 228];
  };

  let arcs = '';
  if (selPt && posMap[selPt.id]) {
    const [sx, sy] = posMap[selPt.id];
    const st = selPt.stances || { agree: [], challenge: [], question: [] };
    const authSeat = selPt.author?.seat;
    (st.challenge || []).map(seatKey).forEach(seat => {
      const [ex, ey] = seatEdge(seat);
      arcs += `<path d="M ${ex.toFixed(1)} ${ey.toFixed(1)} Q 0 0 ${sx.toFixed(1)} ${sy.toFixed(1)}" fill="none" stroke="#ff2bd6" stroke-width="3.5" opacity=".18"/>
        <path class="beam-flow" d="M ${ex.toFixed(1)} ${ey.toFixed(1)} Q 0 0 ${sx.toFixed(1)} ${sy.toFixed(1)}" fill="none" stroke="#ff2bd6" stroke-width="1.8" stroke-dasharray="6 6" opacity=".95"/>`;
    });
    (st.agree || []).map(seatKey).filter(seat => seat !== authSeat).forEach(seat => {
      const [ex, ey] = seatEdge(seat);
      arcs += `<path d="M ${ex.toFixed(1)} ${ey.toFixed(1)} Q 0 0 ${sx.toFixed(1)} ${sy.toFixed(1)}" fill="none" stroke="#26ffa0" stroke-width="3" opacity=".14"/>
        <path class="beam-flow" d="M ${ex.toFixed(1)} ${ey.toFixed(1)} Q 0 0 ${sx.toFixed(1)} ${sy.toFixed(1)}" fill="none" stroke="#26ffa0" stroke-width="1.4" stroke-dasharray="5 7" opacity=".76"/>`;
    });
    (st.question || []).map(seatKey).forEach(seat => {
      const [ex, ey] = seatEdge(seat);
      arcs += `<path class="beam-flow" d="M ${ex.toFixed(1)} ${ey.toFixed(1)} Q 0 0 ${sx.toFixed(1)} ${sy.toFixed(1)}" fill="none" stroke="#ffb020" stroke-width="1.5" stroke-dasharray="4 6" opacity=".82"/>`;
    });
  }

  const emitters = parts.map(p => {
    const deg = seatAng[p.seat] ?? -90;
    const rad = deg * Math.PI / 180;
    const cos = Math.cos(rad), sin = Math.sin(rad);
    const ex = cos * 228, ey = sin * 228;
    const c = seatColor[p.seat] || '#00e5ff';
    const subId = (!maskAnon && p.participant_id) ? p.participant_id.toUpperCase().slice(0, 14) : '';
    let lx = cos * 264, ly = sin * 264, anchor = 'middle', y0 = ly + 4;
    if (sin > 0.2) {
      lx = cos * 252;
      y0 = ey + 26;
    } else if (sin < -0.2) {
      y0 = ey - (subId ? 24 : 14);
    } else {
      lx = cos > 0 ? ex + 16 : ex - 16;
      anchor = cos > 0 ? 'start' : 'end';
      y0 = ey - (subId ? 3 : -4);
    }
    return `<g>
      <g transform="translate(${ex.toFixed(1)},${ey.toFixed(1)})">
        <polygon points="0,-7 7,0 0,7 -7,0" fill="#04101c" stroke="${c}" stroke-width="1.6" style="filter:drop-shadow(0 0 6px ${c})"/>
        <circle r="2.3" fill="${c}"/>
      </g>
      <text x="${lx.toFixed(1)}" y="${y0.toFixed(1)}" text-anchor="${anchor}" fill="${c}" font-size="10.5" font-weight="700" font-family="ui-monospace,monospace" letter-spacing="1.6">${esc(p.seat.toUpperCase())}${subId ? `<tspan x="${lx.toFixed(1)}" dy="13" fill="#9bc7de" font-size="9.5" letter-spacing="1">${esc(subId)}</tspan>` : ''}</text>
    </g>`;
  }).join('');

  let blipsSvg = '';
  points.forEach(p => {
    const [x, y] = posMap[p.id];
    const col = STC[p.status] || '#00e5ff';
    const isSel = p.id === state.selId;
    const st = p.stances || {};
    const seatMatch = !state.focusSeat || p.author?.seat === state.focusSeat || (st.challenge || []).some(l => seatKey(l) === state.focusSeat);
    const isDim = !matchesFilter(p) || !seatMatch;
    const r = isBlindHit(p) ? 7.6 : 6;
    const lx = isSel ? 23 : r + 8;
    const ly = isSel ? -15 : 4;
    const lblW = Math.max(22, p.id.length * 8 + 8);
    blipsSvg += `<g class="blip ${isDim ? 'dimmed' : ''}" data-id="${esc(p.id)}" transform="translate(${x.toFixed(1)},${y.toFixed(1)})">
      ${p.status === 'contested' ? `<circle class="shock" r="${r + 4}" fill="none" stroke="${col}" stroke-width="1.5"/>` : ''}
      ${isBlindHit(p) ? `<circle r="${r + 5.5}" fill="none" stroke="#a970ff" stroke-width="1.4" stroke-dasharray="3 2.5"/>` : ''}
      <circle r="${(r * 1.9).toFixed(1)}" fill="${col}" opacity="0.24"/>
      <circle class="bcore" r="${r}" fill="${col}" style="filter:drop-shadow(0 0 10px ${col})"/>
      <circle r="${(r * 0.38).toFixed(1)}" fill="#ffffff" opacity="0.96"/>
      <rect x="${lx - 3}" y="${ly - 10}" width="${lblW}" height="13" rx="2" fill="#030c17" opacity=".88"/>
      <text x="${lx}" y="${ly}" fill="#f5fcff" font-size="11" font-weight="700" font-family="ui-monospace,monospace">${esc(p.id)}</text>
    </g>`;
  });

  let reticleSvg = '';
  if (selPt && posMap[selPt.id]) {
    const [sx, sy] = posMap[selPt.id];
    reticleSvg = `<g transform="translate(${sx.toFixed(1)},${sy.toFixed(1)})" style="pointer-events:none">
      <g class="reticle-ring"><circle r="19" fill="none" stroke="#ffffff" stroke-width="1.6" stroke-dasharray="9 6"/></g>
      <path d="M-28 0h9M19 0h9M0 -28v9M0 19v9" stroke="#00e5ff" stroke-width="1.8" style="filter:drop-shadow(0 0 5px #00e5ff)"/>
    </g>`;
  }

  const radarSvg = `
    <defs>
      <radialGradient id="rcore"><stop offset="0" stop-color="#00e5ff3d"/><stop offset=".52" stop-color="#00c6e814"/><stop offset="1" stop-color="#00e5ff00"/></radialGradient>
    </defs>
    <g class="outer-bezel"><circle r="239" fill="none" stroke="#00e5ff" stroke-width="1.2" stroke-dasharray="52 24 10 24" opacity=".4"/></g>
    <circle r="228" fill="url(#rcore)" stroke="#237fa3" stroke-width="1.3"/>
    ${sectorGlow}
    ${ticks}
    <circle r="90" fill="none" stroke="#ff2bd668" stroke-width="1.1" stroke-dasharray="3 5"/>
    <circle r="158" fill="none" stroke="#22799b" stroke-width="1" stroke-dasharray="2 5"/>
    <circle r="220" fill="none" stroke="#185472" stroke-width="1"/>
    <line x1="-228" y1="0" x2="228" y2="0" stroke="#13425a" stroke-width="1" stroke-dasharray="2 6"/>
    ${dividers}
    <g font-family="ui-monospace,monospace" font-size="9" font-weight="700" letter-spacing="1">
      <rect x="28" y="-15" width="44" height="14" rx="2" fill="#040d18" opacity=".88"/><text x="50" y="-5" text-anchor="middle" fill="#ff74e3">R1 争议</text>
      <rect x="102" y="-15" width="44" height="14" rx="2" fill="#040d18" opacity=".88"/><text x="124" y="-5" text-anchor="middle" fill="#46cef0">R2 开放</text>
      <rect x="167" y="-15" width="44" height="14" rx="2" fill="#040d18" opacity=".88"/><text x="189" y="-5" text-anchor="middle" fill="#3ee8a6">R3 赞同</text>
    </g>
    ${s.phase === 'blind' ? `<g opacity=".82"><polygon points="0,-32 28,-16 28,16 0,32 -28,16 -28,-16" fill="#0c1228" stroke="#a970ff" stroke-width="1.5" stroke-dasharray="4 3"/><text x="0" y="4" text-anchor="middle" fill="#cfaaff" font-size="9.5" font-weight="700" font-family="ui-monospace,monospace" letter-spacing="1.4">SEALED</text></g>` : ''}
    ${arcs}
    ${emitters}
    ${blipsSvg}
    ${reticleSvg}
  `;

  // Target Lock Panel
  let tgtHtml = `<div style="padding:26px 8px;text-align:center;color:var(--mut);font-size:13px">${
    s.phase === 'blind' ? '盲写收集进行中 — 参与者彼此隔离，等待评审提交首批观点…' : '当前房间暂无观点条目。'
  }</div>`;
  let tgtAccent = '#00e5ff';
  let tgtIdxLbl = 'NO TARGET';

  if (selPt) {
    tgtAccent = STC[selPt.status] || '#00e5ff';
    const idx = selectablePts.indexOf(selPt);
    tgtIdxLbl = `${selPt.id} · ${idx + 1} / ${selectablePts.length}`;
    const st = selPt.stances || { agree: [], challenge: [], question: [], pending: [] };
    const totalActive = Math.max(1, activeParts.length);
    const segN = 12;
    const nOk = Math.round((st.agree.length / totalActive) * segN);
    const nBad = Math.round((st.challenge.length / totalActive) * segN);
    const nQ = Math.round((st.question.length / totalActive) * segN);
    const alignSegs = Array.from({ length: segN }, (_, i) => {
      if (i < nOk) return '<i class="ok"></i>';
      if (i < nOk + nBad) return '<i class="bad"></i>';
      if (i < nOk + nBad + nQ) return '<i class="q"></i>';
      return '<i></i>';
    }).join('');

    const agreeSet = new Set((st.agree || []).map(seatKey));
    const chalSet = new Set((st.challenge || []).map(seatKey));
    const qSet = new Set((st.question || []).map(seatKey));
    const matrixHtml = activeParts.map(p => {
      let sl = '待定', sc = '#5e849d';
      if (chalSet.has(p.seat)) { sl = '质疑'; sc = '#ff2bd6'; }
      else if (qSet.has(p.seat)) { sl = '提问'; sc = '#ffb020'; }
      else if (agreeSet.has(p.seat)) { sl = '赞同'; sc = '#26ffa0'; }
      return `<div class="s-cell" style="--sc:${sc}"><b>${esc(p.seat)}</b><span>${sl}</span></div>`;
    }).join('');

    const corrections = new Set(points.flatMap(p => p.corrected_by || []));
    const repsHtml = (selPt.replies || []).length ? selPt.replies.map(r => {
      const [rl, rc] = RPL[r.stance] || ['REPLY · 回复', '#83aec8'];
      const ac = seatColor[r.author?.seat] || '#f0faff';
      const response = s.review?.evidence?.[r.id];
      const reason = s.review?.unresolved?.[r.id];
      const pending = !s.review && s.coverage?.objections?.[r.id] === selPt.id;
      return `<div class="rep-card" id="reply-${esc(r.id)}" tabindex="-1" style="--rc:${rc}">
        <div class="rep-top">
          <span class="mono">${esc(r.id)}</span>
          ${corrections.has(r.id) ? '<span class="chip" style="color:var(--ok)">有效纠错</span>' : ''}
          ${response ? reviewLink('回应', response) : ''}
          ${pending ? '<span class="chip" style="color:#ffb020">异议待核对</span>' : ''}
          <span class="rep-tag">${esc(rl)}${r.merge_target_id ? ' → ' + esc(r.merge_target_id) : ''}</span>
          <b style="color:${ac}" title="${esc(actorText(r.author, maskAnon))}">${esc(actorShort(r.author, maskAnon))}</b>
          ${r.from_point_id ? `<span class="mono">[自 ${esc(r.from_point_id)}]</span>` : ''}
          <span class="mono" style="margin-left:auto" data-ago="${r.created_at}">${fmtAgo(r.created_at)}</span>
        </div>
        <div class="md-body">${renderMd(r.body)}</div>
        ${reason ? `<div class="review-note">保留异议 · ${esc(reason)}</div>` : ''}
        ${(r.refs || []).length ? `<div class="refs-row" style="margin:6px 0 0">${r.refs.map(x => `<span class="ref-chip">${esc(x)}</span>`).join('')}</div>` : ''}
      </div>`;
    }).join('') : '<div style="font-size:12.5px;color:var(--mut)">等待其他席位跟帖回应…</div>';

    tgtHtml = `
      <div class="chips">
        <span class="chip" style="color:${tgtAccent}">${esc(STL[selPt.status] || selPt.status)}</span>
        <span class="chip" style="color:${seatColor[selPt.author?.seat] || '#00e5ff'}" title="${esc(actorText(selPt.author, maskAnon))}">${esc(actorShort(selPt.author, maskAnon))}</span>
        ${selPt.kind ? `<span class="chip" style="color:#83aec8">${esc(selPt.kind.toUpperCase())}</span>` : ''}
        ${selPt.independent_blind_hits >= 2 ? `<span class="chip" style="color:#a970ff">BLIND ×${selPt.independent_blind_hits}</span>` : ''}
        ${selPt.merged_into ? `<span class="chip" style="color:#a970ff">→ ${esc(selPt.merged_into)}</span>` : ''}
        ${reviewChip(selPt, s)}
        ${(selPt.tags || []).map(t => `<span class="chip" style="color:${tagColor(t)}">#${esc(t.toUpperCase())}</span>`).join('')}
      </div>
      <h2>${esc(selPt.title)}</h2>
      <div class="tgt-meter">
        <div class="tgt-mrow"><span>STANCE ALIGNMENT</span><b>赞同 ${st.agree.length} / ${activeParts.length} · 质疑 ${st.challenge.length} · 提问立场 ${st.question.length}</b></div>
        <div class="align-bar">${alignSegs}</div>
      </div>
      <div class="seat-matrix">${matrixHtml}</div>
      <div class="tgt-body md-body">${renderMd(selPt.body)}</div>
      ${(selPt.refs || []).length ? `<div class="refs-row">${selPt.refs.map(r => `<span class="ref-chip">${esc(r)}</span>`).join('')}</div>` : ''}
      <div class="trail-hdr">ENGAGEMENT TRAIL · ${(selPt.replies || []).length} REPLIES</div>
      <div class="trail">${repsHtml}</div>
    `;
  }

  // Comms Log
  const commsHtml = (s.recent_activity || []).length ? s.recent_activity.map(f => {
    const pid = f.parent_id || f.id;
    const isReply = Boolean(f.parent_id);
    const actWord = isReply ? (RPL[f.stance] || RPL.comment)[0] : 'POST · 提出';
    const actCol = isReply ? ((RPL[f.stance] && RPL[f.stance][1]) || '#00e5ff') : '#a970ff';
    const who = maskAnon ? f.seat : (f.seat || f.actor);
    return `<button class="term-ln ${pid === state.selId ? 'active-ln' : ''}" data-pid="${esc(pid)}">
      <span class="term-seq">[#${String(f.seq).padStart(4, '0')}]</span>
      <span class="term-who">${esc(String(who).toUpperCase())}</span>
      <span style="color:var(--dim)">&gt;&gt;</span>
      <span class="term-act" style="color:${actCol}">${esc(actWord)} ${esc(pid)}</span>
      <span class="term-txt">${esc(f.title || f.preview)}</span>
      <span class="term-ago" data-ago="${f.created_at}">${fmtAgo(f.created_at)}</span>
    </button>`;
  }).join('') : '<div style="padding:8px 6px;color:var(--mut)">尚无发言动态，等待评审提交…</div>';

  // Telemetry KPIs
  const checkedBlind = points.filter(p => p.blind_overlap != null);
  const overlapCount = checkedBlind.length ? checkedBlind.filter(p => p.blind_overlap).length : '—';
  const activePts = points.filter(p => p.status !== 'withdrawn' && p.status !== 'merged');
  const converged = activePts.filter(p => p.status === 'agreed' &&
    p.stances?.agree.length === activeParts.length && p.stances.question.length === 0).length;
  const votes = activePts.reduce((n, p) => n + (p.stances?.agree.length || 0), 0);
  const questions = activePts.reduce((n, p) => n + (p.stances?.question.length || 0), 0);
  const convPct = activePts.length ? Math.floor(100 * converged / activePts.length) : 0;
  const doneCnt = activeParts.filter(p => s.phase === 'blind' ? p.blind_done : p.done).length;
  const donePct = activeParts.length ? Math.round((doneCnt / activeParts.length) * 100) : 0;
  const progLabel = s.phase === 'blind' ? 'BLIND LOCKED IN' : 'REVIEWERS DONE';
  const fillP = Math.round((donePct / 100) * 12);
  const fillC = Math.round((convPct / 100) * 12);

  const hasLongBrief = Boolean((s.topic && (s.topic.length > 130 || s.topic.includes('\n'))) || s.guidelines);
  const decText = String(s.decision || '').replace(/\r\n?/g, '\n').trim();
  const sumText = String(s.summary || '').replace(/\r\n?/g, '\n').trim();
  const hasBlockDecision = Boolean(
    decText && (decText.includes('\n') || /^\s*(#{1,6}\s|[-*+]\s|\d+\.\s|>\s|```|[-*_]{3,}\s*$)/.test(decText))
  );
  const hasLongDecision = Boolean(decText && (decText.length > 280 || decText.split('\n').length > 4));
  const hasLongSummary = Boolean(sumText && (sumText.length > 280 || sumText.split('\n').length > 3));
  const hasLongOutcome = hasLongDecision || hasLongSummary;
  const firstTopicLine = String(s.topic || '').replace(/\s+/g, ' ').trim();

  const briefDrawerHtml = (hasLongBrief && state.briefOpen) ? `
    <div class="frame drawer">
      <div class="drawer-head">
        <div class="lbl" style="margin:0">MISSION BRIEFING // FULL CONTEXT <span>${esc(s.room_id)}</span></div>
        <button id="closeBriefBtn" class="mini-btn">收起议题 ▴</button>
      </div>
      <div class="md-body">${renderMd(s.topic)}</div>
      ${s.guidelines ? `<div class="guidelines"><div class="mono" style="font-size:10.5px;color:var(--cy);margin-bottom:4px;letter-spacing:1.2px">GUIDELINES</div><div class="md-body">${renderMd(s.guidelines)}</div></div>` : ''}
    </div>` : '';

  let outcomeHtml = '';
  if (decText || sumText) {
    const inlineDecision = Boolean(decText && !hasBlockDecision && !hasLongDecision);
    const toggleLabel = hasLongDecision
      ? (sumText
        ? (state.outcomeOpen ? '收起完整决定与总结 ▴' : '展开完整决定与总结 ▾')
        : (state.outcomeOpen ? '收起完整决定 ▴' : '展开完整决定 ▾'))
      : (state.outcomeOpen ? '收起结案总结 ▴' : '展开完整结案总结 ▾');

    const topLeft = decText
      ? (inlineDecision
        ? `<div class="outcome-title"><span class="outcome-kicker">DECISION</span><span class="outcome-inline md-body">${renderMdInline(esc(decText))}</span></div>`
        : `<div class="outcome-title"><span class="outcome-kicker">DECISION</span></div>`)
      : `<div class="outcome-title"><span class="outcome-kicker">SUMMARY</span></div>`;

    const decisionBlock = (decText && !inlineDecision)
      ? `<div class="outcome-decision md-body${hasLongDecision && !state.outcomeOpen ? ' outcome-clamped' : ''}">${renderMd(decText)}</div>`
      : '';

    let summaryBlock = '';
    if (sumText && !(hasLongDecision && !state.outcomeOpen)) {
      const showSubKicker = Boolean(decText);
      const clampSummary = !hasLongDecision && hasLongSummary && !state.outcomeOpen;
      summaryBlock = `<div class="${showSubKicker ? 'outcome-full' : 'outcome-decision'}">`
        + (showSubKicker ? '<div class="outcome-sub-kicker">SUMMARY</div>' : '')
        + `<div class="md-body${clampSummary ? ' outcome-clamped' : ''}">${renderMd(sumText)}</div></div>`;
    }

    const footBlock = (hasLongDecision && state.outcomeOpen)
      ? '<div class="outcome-foot"><button id="collapseOutcomeBtn" class="mini-btn ok">收起 ▴</button></div>'
      : '';

    outcomeHtml = `
      <div class="outcome-strip">
        <div class="outcome-top">
          ${topLeft}
          ${hasLongOutcome ? `<button id="toggleOutcomeBtn" class="mini-btn ok">${toggleLabel}</button>` : ''}
        </div>
        ${decisionBlock}
        ${summaryBlock}
        ${footBlock}
      </div>`;
  }

  const prevScroll = document.querySelector('.tgt-scroll')?.scrollTop || 0;
  const prevTermScroll = document.querySelector('.term')?.scrollTop || 0;

  $('root').innerHTML = `
    <div class="top">
      <div class="frame mission">
        <div class="lbl">MISSION BRIEFING <span>${esc(s.room_id)} · ${modeBits.join(' · ')}</span></div>
        <h1>${esc(s.title)}</h1>
        ${firstTopicLine ? `<p class="topic-clamp">${esc(firstTopicLine)}</p>` : ''}
        ${hasLongBrief ? `<div class="brief-toggles">
          <button id="toggleBriefBtn" class="mini-btn ${state.briefOpen ? 'on' : ''}">${state.briefOpen ? '收起议题与约束 ▴' : '展开完整议题与约束 ▾'}</button>
        </div>` : ''}
      </div>
      <div class="frame status-box" style="--accent:${phaseMeta[1]}">
        <div class="hex-lg-wrap" style="--hc:${phaseMeta[1]}"><div class="hex-lg" style="background:${phaseMeta[1]}">${phaseMeta[0]}</div></div>
        <div>
          <b style="color:${phaseMeta[1]}">${esc(phaseMeta[2])}</b>
          <small>${modeBits.join(' · ')} · <span id="elapsedClk">已用 ${fmtDur(s.created_at, s.closed_at)}</span></small>
          <div class="step-dots">${phaseMeta[3].map(st => `<i class="${st}"></i>`).join('')}</div>
        </div>
      </div>
      <div class="frame clock-box">
        <small>EVENT SEQ</small>
        <b>#${String(s.seq).padStart(4, '0')}</b>
        <div class="clock-sub">PRESENCE #<span id="presenceSeq">${s.presence_seq || 0}</span></div>
      </div>
    </div>
    ${briefDrawerHtml}
    ${outcomeHtml}

    <div class="stage">
      <div class="frame ops-frame" id="operators">${operatorsHtml(s)}</div>

      <div class="radar-stage">
        <div class="radar-shell">
          <div class="radar-sweep ${s.phase === 'closed' ? 'paused' : ''}"></div>
          <svg class="radar-svg" viewBox="-302 -282 604 564">${radarSvg}</svg>
        </div>
        <div class="radar-hud-bar">
          <span><i style="background:var(--mg);box-shadow:0 0 6px var(--mg)"></i>争议焦点（内环）</span>
          <span><i style="background:var(--cy);box-shadow:0 0 6px var(--cy)"></i>开放探讨（中环）</span>
          <span><i style="background:var(--ok);box-shadow:0 0 6px var(--ok)"></i>同行赞同（外环）</span>
          <span><i style="background:var(--vio);box-shadow:0 0 6px var(--vio)"></i>独立盲审×N</span>
        </div>
        <div class="filter-bar">
          ${filters
            .map(([k, lbl, n]) => `<button class="fbtn ${state.filter === k ? 'on' : ''}" data-f="${k}">${lbl} (${n})</button>`).join('')}
        </div>
        <div class="quick-bar">
          ${visiblePts.map(p => `<button class="qchip ${p.id === state.selId ? 'on' : ''}" data-id="${esc(p.id)}" style="border-left:3px solid ${STC[p.status] || '#00e5ff'}">${esc(p.id)} · ${esc(STL[p.status] || p.status)}</button>`).join('')}
        </div>
      </div>

      <div class="frame tgt-frame" style="--accent:${tgtAccent}">
        <div class="lbl">TARGET LOCK <span>${esc(tgtIdxLbl)}</span></div>
        <div class="tgt-scroll">${tgtHtml}</div>
      </div>
    </div>

    <div class="bottom">
      <div class="frame">
        <div class="lbl">COMMS LOG <span>LIVE STREAM · CLICK LINE TO LOCK TARGET</span></div>
        <div class="term">${commsHtml}<div class="term-prompt">&gt; ${s.phase === 'closed' ? 'blackboard settled' : 'monitoring live blackboard stream'}<span class="cursor"></span></div></div>
      </div>
      <div class="frame">
        <div class="lbl">BOARD TELEMETRY <span>${esc(s.phase.toUpperCase())}</span></div>
        <div class="kpis">
          <div class="kpi" style="--c:#f0faff"><b>${points.length}</b><span>TARGETS</span></div>
          <div class="kpi" style="--c:#ff2bd6"><b>${counts.contested}</b><span>CONTESTED</span></div>
          <div class="kpi" style="--c:#26ffa0"><b>${counts.agreed}</b><span>PEER SUPPORTED</span></div>
          <div class="kpi" style="--c:#a970ff"><b>${overlapCount}</b><span>重合观点</span></div>
        </div>
        <div class="sync-grid">
          <div>
            <div class="sync-row"><span>${progLabel}</span><b>${doneCnt} / ${activeParts.length}</b></div>
            <div class="track">${Array.from({ length: 12 }, (_, i) => `<i class="${i < fillP ? 'on' : ''}"></i>`).join('')}</div>
          </div>
          <div>
            <div class="sync-row"><span title="所有有效席位均赞同的观点 / 有效观点">CONVERGENCE</span><b>${convPct}%</b></div>
            <div class="clock-sub">赞同 ${votes} / ${activePts.length * activeParts.length} 票 · 提问立场 ${questions}</div>
            <div class="track">${Array.from({ length: 12 }, (_, i) => `<i class="${i < fillC ? 'on-ok' : ''}"></i>`).join('')}</div>
          </div>
        </div>
      </div>
    </div>
  `;

  const newTgt = document.querySelector('.tgt-scroll');
  if (newTgt) newTgt.scrollTop = prevScroll;
  const newTerm = document.querySelector('.term');
  if (newTerm) newTerm.scrollTop = prevTermScroll;

  const tb = $('toggleBriefBtn'), cb = $('closeBriefBtn'), ob = $('toggleOutcomeBtn'), obf = $('collapseOutcomeBtn');
  if (tb) tb.onclick = () => { state.briefOpen = !state.briefOpen; render(); };
  if (cb) cb.onclick = () => { state.briefOpen = false; render(); };
  if (ob) ob.onclick = () => { state.outcomeOpen = !state.outcomeOpen; render(); };
  if (obf) obf.onclick = () => { state.outcomeOpen = false; render(); };
  document.querySelectorAll('.blip, .qchip').forEach(el => el.onclick = () => { state.selId = el.dataset.id; render(); });
  document.querySelectorAll('.term-ln').forEach(el => el.onclick = () => { if (points.some(p => p.id === el.dataset.pid)) { state.selId = el.dataset.pid; render(); } });
  document.querySelectorAll('.fbtn').forEach(el => el.onclick = () => { state.filter = el.dataset.f; render(); });
  document.querySelectorAll('.review-link').forEach(el => el.onclick = () => {
    const rid = el.dataset.reply;
    const target = points.find(p => !p.merged_into && p.replies?.some(r => r.id === rid));
    if (!target) return;
    if (!matchesFilter(target)) state.filter = 'all';
    state.selId = target.id;
    render();
    const card = $(`reply-${rid}`);
    card?.focus({preventScroll: true});
    card?.scrollIntoView({block: 'nearest'});
  });
  $('operators').onclick = e => {
    const op = e.target.closest('.op');
    if (op) {
      state.focusSeat = state.focusSeat === op.dataset.seat ? null : op.dataset.seat;
      render();
    }
  };
}

$('revealBtn').onclick = () => {
  if (state.snap && state.snap.phase === 'closed') return;
  state.showIds = !state.showIds;
  render();
};

$('copyBtn').onclick = async () => {
  if (!state.snap) return;
  const s = state.snap;
  const maskAnon = isAnonymousView(s);
  const lines = [`# ${s.title}`, '', `阶段: ${phaseName(s.phase)} | 条目: ${s.points.length} | 房间: \`${s.room_id}\``];
  if (s.decision) {
    if (s.decision.includes('\n')) lines.push('', '## 决定', '', s.decision);
    else lines.push(`决定: ${s.decision}`);
  }
  if (s.summary) {
    if (s.decision && s.decision.includes('\n')) lines.push('', '## 总结', '', s.summary);
    else lines.push('', s.summary);
  }
  if (s.review) {
    lines.push('', '## 核验记录');
    for (const [id, reply] of Object.entries(s.review.evidence)) lines.push(`- ${id} → ${reply}`);
    for (const [id, reason] of Object.entries(s.review.unresolved)) lines.push(`- ${id} 保留异议 · ${reason}`);
  }
  lines.push('', '## 观点汇总');
  for (const p of s.points) {
    lines.push(`- [${p.id}] (${STL[p.status] || p.status}) ${p.title} — ${actorText(p.author, maskAnon)}`);
    if (p.body && p.body !== p.title) lines.push('', '  ' + p.body.replace(/\r\n?|\n/g, '\n  '));
    if (p.refs?.length) lines.push(`  - 参考 ${p.refs.join('、')}`);
  }
  const md = lines.join('\n');
  try {
    await navigator.clipboard.writeText(md);
  } catch {
    const ta = document.createElement('textarea');
    ta.value = md; ta.style.position = 'fixed'; ta.style.opacity = '0';
    document.body.appendChild(ta); ta.select(); document.execCommand('copy'); ta.remove();
  }
  $('copyBtn').textContent = '已复制 ✓';
  $('copyBtn').classList.add('ok');
  setTimeout(() => { $('copyBtn').textContent = '复制 Markdown'; $('copyBtn').classList.remove('ok'); }, 1300);
};

function roomEntries() {
  const s = state.snap;
  const list = (state.rooms || []).map(r => {
    if (s && s.room_id === r.room_id) {
      const replies = (s.points || []).reduce((n, p) => n + (p.replies?.length || 0), 0);
      return {
        ...r,
        title: s.title || r.title,
        phase: s.phase || r.phase,
        point_count: (s.points || []).length,
        reply_count: replies,
      };
    }
    return r;
  });
  if (state.roomId && !list.some(r => r.room_id === state.roomId)) {
    const isSnap = s && s.room_id === state.roomId;
    list.unshift({
      room_id: state.roomId,
      title: isSnap ? (s.title || state.roomId) : state.roomId,
      phase: isSnap ? (s.phase || '') : '',
      point_count: isSnap ? (s.points || []).length : null,
      reply_count: isSnap ? (s.points || []).reduce((n, p) => n + (p.replies?.length || 0), 0) : null,
    });
  }
  return list;
}

function filteredRooms(all = roomEntries()) {
  const q = state.roomQuery.trim().toLowerCase();
  if (!q) return all;
  return all.filter(r =>
    String(r.title || '').toLowerCase().includes(q)
    || String(r.room_id || '').toLowerCase().includes(q)
    || phaseName(r.phase).toLowerCase().includes(q)
  );
}

function scrollActiveRoom() {
  const el = $('roomList').querySelector?.('.room-opt.active, .room-opt.on');
  el?.scrollIntoView?.({ block: 'nearest' });
}

function renderRoomPicker() {
  const all = roomEntries();
  const cur = all.find(r => r.room_id === state.roomId) || null;
  const btnTxt = $('roomBtnTxt');
  if (cur) {
    const pc = phaseColor(cur.phase);
    const meta = cur.point_count != null ? `<span class="room-btn-meta">${cur.point_count}观点/${cur.reply_count ?? 0}回复</span>` : '';
    btnTxt.innerHTML = `<span class="room-dot" style="--pc:${pc}"></span>`
      + (cur.phase ? `<span class="room-btn-phase" style="color:${pc}">${esc(phaseShort(cur.phase))}</span>` : '')
      + `<span class="room-btn-title">${esc(cur.title || cur.room_id)}</span>${meta}`;
  } else {
    btnTxt.innerHTML = `<span class="room-btn-empty">${all.length ? '选择讨论室…' : '暂无讨论室（等待 room_open…）'}</span>`;
  }

  $('roomSel').classList.toggle('open', state.roomMenuOpen);
  $('roomMenu').classList.toggle('hidden', !state.roomMenuOpen);
  $('roomBtn').setAttribute?.('aria-expanded', String(state.roomMenuOpen));
  if (!state.roomMenuOpen) return;

  const items = filteredRooms(all);
  if (state.roomActiveIdx >= items.length) state.roomActiveIdx = items.length - 1;
  if (state.roomActiveIdx < 0 && items.length) state.roomActiveIdx = 0;
  $('roomCount').textContent = state.roomQuery.trim()
    ? `${items.length} / ${all.length} ROOMS`
    : `${all.length} ROOMS`;
  $('roomList').innerHTML = items.length
    ? items.map((r, idx) => {
      const pc = phaseColor(r.phase);
      const isSel = r.room_id === state.roomId;
      const isAct = idx === state.roomActiveIdx;
      const counts = r.point_count != null ? `<span>${r.point_count} 观点 · ${r.reply_count ?? 0} 回复</span>` : '';
      return `<button type="button" class="room-opt${isSel ? ' on' : ''}${isAct ? ' active' : ''}" role="option" aria-selected="${isSel}" data-rid="${esc(r.room_id)}">
        <div class="room-opt-top">
          ${r.phase ? `<span class="room-tag" style="--pc:${pc}">${esc(phaseName(r.phase))}</span>` : ''}
          <span class="room-opt-title">${esc(r.title || r.room_id)}</span>
          ${isSel ? '<span class="room-opt-mark" aria-hidden="true">◆</span>' : ''}
        </div>
        <div class="room-opt-meta">
          <span>${esc(r.room_id)}</span>
          ${r.participants_total != null ? `<span>${r.participants_total} 席</span>` : ''}
          ${counts}
          ${r.created_at ? `<span class="room-opt-ago" data-ago="${r.created_at}">${fmtAgo(r.created_at)}</span>` : ''}
        </div>
      </button>`;
    }).join('')
    : `<div class="room-empty">${all.length ? '无匹配的讨论室' : '暂无讨论室（等待 room_open…）'}</div>`;
}

function openRoomMenu() {
  state.roomMenuOpen = true;
  state.roomQuery = '';
  $('roomFilter').value = '';
  const items = filteredRooms();
  const curIdx = items.findIndex(r => r.room_id === state.roomId);
  state.roomActiveIdx = curIdx >= 0 ? curIdx : (items.length ? 0 : -1);
  renderRoomPicker();
  $('roomFilter').focus?.({ preventScroll: true });
  scrollActiveRoom();
  refreshRooms(false);
}

function closeRoomMenu(restoreFocus = false) {
  if (!state.roomMenuOpen) return;
  state.roomMenuOpen = false;
  state.roomQuery = '';
  state.roomActiveIdx = -1;
  renderRoomPicker();
  if (restoreFocus) $('roomBtn').focus?.();
}

function pickRoom(roomId) {
  closeRoomMenu(false);
  if (!roomId) return;
  if (state.view !== 'board') switchView('board');
  if (roomId !== state.roomId || !state.snap) connect(roomId);
  else renderRoomPicker();
}

document.addEventListener('keydown', e => {
  if (state.roomMenuOpen) {
    if (e.key === 'Escape') {
      e.preventDefault();
      closeRoomMenu(true);
      return;
    }
    const items = filteredRooms();
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      if (!items.length) return;
      e.preventDefault();
      const delta = e.key === 'ArrowDown' ? 1 : -1;
      const cur = state.roomActiveIdx < 0 ? 0 : state.roomActiveIdx;
      state.roomActiveIdx = (cur + delta + items.length) % items.length;
      renderRoomPicker();
      scrollActiveRoom();
      return;
    }
    if (e.key === 'Enter') {
      const target = items[state.roomActiveIdx] || items[0];
      if (target) {
        e.preventDefault();
        pickRoom(target.room_id);
      }
      return;
    }
    return;
  }
  if (document.activeElement === $('roomBtn') && (e.key === 'ArrowDown' || e.key === 'ArrowUp')) {
    e.preventDefault();
    openRoomMenu();
    return;
  }
  if (state.view !== 'board' || !state.snap || !state.snap.points.length || ['INPUT', 'SELECT', 'TEXTAREA'].includes(document.activeElement?.tagName)) return;
  if (e.key !== '[' && e.key !== ']' && e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
  e.preventDefault();
  const visiblePts = state.snap.points.filter(matchesFilter);
  const pts = visiblePts.length ? visiblePts : state.snap.points;
  const idx = Math.max(0, pts.findIndex(p => p.id === state.selId));
  const delta = (e.key === '[' || e.key === 'ArrowLeft') ? -1 : 1;
  state.selId = pts[(idx + delta + pts.length) % pts.length].id;
  render();
});

function connect(roomId) {
  state.snap = null;
  if (state.es) { state.es.close(); state.es = null; }
  state.roomId = roomId;
  state.selId = null;
  state.focusSeat = null;
  state.briefOpen = false;
  state.outcomeOpen = false;
  state.filter = 'all';
  renderRoomPicker();
  if (state.view === 'board') {
    history.replaceState(null, '', `${BASE}/rooms/${roomId}`);
    render();
  }
  setLive('warn', 'LINKING');
  const es = new EventSource(`${BASE}/api/rooms/${roomId}/stream`);
  state.es = es;
  es.addEventListener('snapshot', e => {
    if (state.es !== es) return;
    const prev = state.snap;
    const snap = JSON.parse(e.data);
    state.snap = snap;
    setLive(snap.phase === 'closed' ? '' : 'ok', snap.phase === 'closed' ? 'SETTLED' : 'LIVE · SSE');
    if (state.view !== 'board') return;
    if (prev && prev.room_id === snap.room_id && prev.seq === snap.seq && prev.phase === snap.phase) {
      if (prev.presence_seq !== snap.presence_seq) {
        $('operators').innerHTML = operatorsHtml(snap);
        $('presenceSeq').textContent = snap.presence_seq;
      }
    } else {
      renderRoomPicker();
      render();
    }
  });
  es.addEventListener('settled', () => {
    if (state.es !== es) return;
    es.close();
    setLive('', 'SETTLED');
  });
  es.addEventListener('error', e => {
    if (state.es !== es) return;
    if (e && e.data) {
      es.close();
      setLive('warn', 'NOT FOUND');
      if (state.view === 'board') {
        $('root').innerHTML = `<div class="frame standby"><h2>ROOM NOT FOUND</h2><p>讨论室 <code>${esc(roomId)}</code> 不存在或已被清理，请从顶栏选择其他房间。</p></div>`;
      }
      return;
    }
    setLive('warn', 'RECONNECT');
  });
}

async function refreshRooms(autoPick = false) {
  try {
    const res = await fetch(`${BASE}/api/rooms?limit=50`);
    state.rooms = await res.json();
    renderRoomPicker();
    if (autoPick) {
      const m = location.pathname.match(/\/rooms\/([^/]+)\/?$/);
      const target = (m && m[1]) || (state.rooms[0] && state.rooms[0].room_id);
      if (target) {
        connect(target);
      } else {
        setLive('', 'STANDBY');
        if (state.view === 'board') render();
      }
    }
  } catch {
    setLive('warn', 'OFFLINE');
  }
}

document.querySelectorAll('.ntab').forEach(b => b.onclick = () => switchView(b.dataset.view));
$('roomBtn').onclick = e => {
  e?.stopPropagation?.();
  if (state.roomMenuOpen) closeRoomMenu(false);
  else openRoomMenu();
};
$('roomList').onclick = e => {
  const opt = e?.target?.closest?.('.room-opt');
  if (opt?.dataset?.rid) pickRoom(opt.dataset.rid);
};
$('roomFilter').oninput = e => {
  state.roomQuery = e.target?.value || '';
  state.roomActiveIdx = 0;
  renderRoomPicker();
};
document.addEventListener('click', e => {
  if (state.roomMenuOpen && !$('roomSel').contains?.(e?.target)) closeRoomMenu(false);
});

let idleTicks = 0;
setInterval(() => {
  if (state.view !== 'board') return;
  if (!state.snap) {
    if (!state.roomId && (++idleTicks % 4 === 0)) refreshRooms(true);
    return;
  }
  const clk = $('elapsedClk');
  if (clk && !state.snap.closed_at) clk.textContent = `已用 ${fmtDur(state.snap.created_at, null)}`;
  document.querySelectorAll('[data-ago]').forEach(el => {
    const ts = Number(el.dataset.ago);
    if (ts) el.textContent = fmtAgo(ts);
  });
}, 1000);

if (state.view === 'stats') {
  switchView('stats');
  refreshRooms(false);
} else {
  refreshRooms(true);
}
