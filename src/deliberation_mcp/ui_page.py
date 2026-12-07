"""Clean, high-clarity read-only Live Blackboard Web UI focused on real-time reviewer progress."""

from __future__ import annotations

UI_HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Deliberation Blackboard</title>
<style>
  :root {
    --bg: #f6f7fb; --card: #ffffff; --card2: #f1f3f8; --line: #e2e6ef;
    --fg: #141824; --mut: #5c657a; --dim: #8f98ad;
    --blue: #2563eb; --green: #0d9468; --amber: #d97706; --red: #dc2626; --purple: #7c3aed;
    --mono: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    --sans: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Hiragino Sans GB", sans-serif;
  }
  :root[data-theme="dark"] {
    --bg: #0d1017; --card: #151a24; --card2: #1c2230; --line: #273044;
    --fg: #edf0f7; --mut: #94a0b8; --dim: #64708a;
    --blue: #60a5fa; --green: #34d399; --amber: #fbbf24; --red: #f87171; --purple: #c084fc;
  }
  *, *::before, *::after { box-sizing: border-box; }
  body { margin: 0; background: var(--bg); color: var(--fg); font: 14px/1.55 var(--sans); -webkit-font-smoothing: antialiased; }
  code, .mono { font-family: var(--mono); font-size: .88em; }
  button { font: inherit; color: inherit; cursor: pointer; }
  .wrap { max-width: 1320px; margin: 0 auto; padding: 16px 20px 40px; }

  /* Top bar */
  .top { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; margin-bottom: 14px; }
  .brand { font-weight: 800; font-size: 15px; letter-spacing: -.2px; display: flex; align-items: center; gap: 8px; }
  .room-sel { flex: 1; min-width: 220px; max-width: 520px; padding: 7px 10px; border-radius: 9px; border: 1px solid var(--line); background: var(--card); color: var(--fg); font: inherit; }
  .btn { padding: 6px 11px; border-radius: 8px; border: 1px solid var(--line); background: var(--card); font-size: 12.5px; white-space: nowrap; }
  .btn:hover { border-color: var(--mut); }
  .btn.on { border-color: var(--blue); color: var(--blue); }
  .live { display: inline-flex; align-items: center; gap: 6px; font-size: 12px; color: var(--mut); margin-left: auto; }
  .dot { width: 8px; height: 8px; border-radius: 50%; background: var(--dim); display: inline-block; }
  .dot.ok { background: var(--green); box-shadow: 0 0 0 3px color-mix(in srgb, var(--green) 22%, transparent); }
  .dot.pulse { animation: pulse 1.6s infinite; }
  @keyframes pulse { 0%,100% { opacity: 1; transform: scale(1); } 50% { opacity: .45; transform: scale(.82); } }

  /* Cards & header */
  .card { background: var(--card); border: 1px solid var(--line); border-radius: 12px; padding: 14px 16px; }
  .hero { margin-bottom: 14px; }
  .hero-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
  .hero h1 { margin: 0; font-size: 18px; line-height: 1.3; }
  .badges { display: flex; gap: 6px; flex-wrap: wrap; align-items: center; }
  .tag { display: inline-flex; align-items: center; gap: 5px; padding: 2px 9px; border-radius: 999px; font-size: 12px; font-weight: 600; background: var(--card2); border: 1px solid var(--line); color: var(--mut); }
  .tag.blind { color: var(--purple); border-color: color-mix(in srgb, var(--purple) 40%, transparent); }
  .tag.open { color: var(--amber); border-color: color-mix(in srgb, var(--amber) 40%, transparent); }
  .tag.closed { color: var(--green); border-color: color-mix(in srgb, var(--green) 40%, transparent); }
  .tag.contested { color: var(--red); border-color: color-mix(in srgb, var(--red) 45%, transparent); }
  .tag.agreed { color: var(--green); border-color: color-mix(in srgb, var(--green) 45%, transparent); }
  .tag.info { color: var(--blue); border-color: color-mix(in srgb, var(--blue) 40%, transparent); }
  .topic { margin: 10px 0 0; color: var(--mut); white-space: pre-wrap; font-size: 13.5px; }
  .guidelines { margin: 8px 0 0; padding: 8px 10px; border-radius: 8px; background: var(--card2); font-size: 12.5px; color: var(--mut); white-space: pre-wrap; }
  .decision-box { margin-top: 10px; padding: 10px 12px; border-radius: 9px; border: 1px solid color-mix(in srgb, var(--green) 45%, transparent); background: color-mix(in srgb, var(--green) 8%, var(--card)); }
  .decision-box b { color: var(--green); }

  /* Stepper */
  .steps { display: flex; align-items: center; gap: 8px; margin-top: 12px; font-size: 12.5px; flex-wrap: wrap; }
  .step { display: inline-flex; align-items: center; gap: 6px; padding: 4px 10px; border-radius: 999px; background: var(--card2); color: var(--mut); border: 1px solid transparent; }
  .step.now { color: var(--fg); font-weight: 700; border-color: var(--blue); background: color-mix(in srgb, var(--blue) 12%, var(--card)); }
  .step.done { color: var(--green); }
  .sep { color: var(--dim); }
  .elapsed { margin-left: auto; font-family: var(--mono); font-size: 12px; color: var(--mut); }

  /* Reviewer live progress grid */
  .sec-title { font-size: 12px; font-weight: 700; text-transform: uppercase; letter-spacing: .6px; color: var(--mut); margin: 0 0 8px; display: flex; align-items: center; justify-content: space-between; }
  .reviewers { display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 10px; margin-bottom: 16px; }
  .rev { background: var(--card); border: 1px solid var(--line); border-radius: 11px; padding: 12px 14px; display: flex; flex-direction: column; gap: 6px; }
  .rev.state-researching, .rev.state-discussing { border-color: color-mix(in srgb, var(--blue) 50%, transparent); }
  .rev.state-needs_reply { border-color: color-mix(in srgb, var(--red) 55%, transparent); }
  .rev.state-done, .rev.state-blind_submitted { border-color: color-mix(in srgb, var(--green) 40%, transparent); }
  .rev-top { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
  .rev-who { min-width: 0; }
  .rev-who b { font-size: 13.5px; display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .rev-who span { font-size: 11.5px; color: var(--mut); font-family: var(--mono); }
  .pill { display: inline-flex; align-items: center; gap: 6px; padding: 2px 9px; border-radius: 999px; font-size: 11.5px; font-weight: 700; white-space: nowrap; background: var(--card2); color: var(--mut); }
  .pill.researching { color: var(--blue); background: color-mix(in srgb, var(--blue) 13%, var(--card)); }
  .pill.researching .dot { background: var(--blue); }
  .pill.discussing { color: var(--amber); background: color-mix(in srgb, var(--amber) 14%, var(--card)); }
  .pill.discussing .dot { background: var(--amber); }
  .pill.needs_reply { color: var(--red); background: color-mix(in srgb, var(--red) 14%, var(--card)); }
  .pill.needs_reply .dot { background: var(--red); }
  .pill.blind_submitted, .pill.done { color: var(--green); background: color-mix(in srgb, var(--green) 13%, var(--card)); }
  .pill.blind_submitted .dot, .pill.done .dot { background: var(--green); }
  .rev-action { font-size: 12.5px; color: var(--fg); display: flex; justify-content: space-between; gap: 8px; }
  .rev-meta { font-size: 11.5px; color: var(--mut); font-family: var(--mono); }
  .rev-sum { font-size: 12px; color: var(--mut); border-top: 1px dashed var(--line); padding-top: 6px; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }

  /* Main layout */
  .grid { display: grid; grid-template-columns: minmax(0, 1fr) 310px; gap: 14px; align-items: start; }
  @media (max-width: 960px) { .grid { grid-template-columns: 1fr; } }

  /* Filters & points */
  .filters { display: flex; gap: 6px; flex-wrap: wrap; margin-bottom: 10px; }
  .fbtn { border: 1px solid var(--line); background: var(--card); border-radius: 999px; padding: 4px 11px; font-size: 12px; color: var(--mut); }
  .fbtn.on { background: var(--fg); color: var(--bg); border-color: var(--fg); font-weight: 700; }
  .banner { padding: 9px 12px; border-radius: 9px; margin-bottom: 10px; font-size: 12.5px; background: color-mix(in srgb, var(--purple) 10%, var(--card)); border: 1px solid color-mix(in srgb, var(--purple) 35%, transparent); color: var(--fg); }
  .points { display: flex; flex-direction: column; gap: 10px; }
  .pt { background: var(--card); border: 1px solid var(--line); border-radius: 12px; padding: 14px 16px; }
  .pt.contested { border-left: 3px solid var(--red); }
  .pt.agreed { border-left: 3px solid var(--green); }
  .pt.withdrawn, .pt.merged { opacity: .66; }
  .pt-head { display: flex; align-items: flex-start; gap: 8px; flex-wrap: wrap; margin-bottom: 8px; }
  .pid { font-family: var(--mono); font-weight: 700; font-size: 12px; padding: 2px 7px; border-radius: 6px; background: var(--card2); border: 1px solid var(--line); }
  .pt-title { font-weight: 700; font-size: 14.5px; flex: 1; min-width: 180px; }
  .pt-body { font-size: 13.5px; line-height: 1.6; }
  .pt-body p { margin: 0 0 6px; }
  .pt-body p:last-child { margin-bottom: 0; }
  .pt-body pre { margin: 6px 0; padding: 8px 10px; border-radius: 8px; background: var(--card2); overflow-x: auto; font-size: 12px; }
  .pt-body code { background: var(--card2); padding: 1px 5px; border-radius: 4px; }
  .pt-body pre code { background: transparent; padding: 0; }
  .pt-body ul { margin: 4px 0; padding-left: 18px; }
  .refs { display: flex; gap: 6px; flex-wrap: wrap; margin-top: 8px; }
  .ref { font-family: var(--mono); font-size: 11.5px; padding: 2px 7px; border-radius: 6px; background: var(--card2); color: var(--mut); }
  .stances { display: flex; gap: 10px; flex-wrap: wrap; margin-top: 10px; padding-top: 8px; border-top: 1px solid var(--line); font-size: 12px; color: var(--mut); }
  .st-ok { color: var(--green); font-weight: 600; }
  .st-bad { color: var(--red); font-weight: 600; }
  .st-q { color: var(--amber); font-weight: 600; }

  /* Replies */
  .replies { margin-top: 10px; padding-left: 12px; border-left: 2px solid var(--line); display: flex; flex-direction: column; gap: 8px; }
  .rep { background: var(--card2); border-radius: 8px; padding: 8px 10px; font-size: 13px; }
  .rep-head { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; margin-bottom: 4px; font-size: 12px; color: var(--mut); }
  .st-badge { font-size: 11px; font-weight: 700; padding: 1px 7px; border-radius: 999px; background: var(--card); border: 1px solid var(--line); }
  .st-badge.agree { color: var(--green); border-color: color-mix(in srgb, var(--green) 45%, transparent); }
  .st-badge.challenge { color: var(--red); border-color: color-mix(in srgb, var(--red) 45%, transparent); }
  .st-badge.question { color: var(--amber); border-color: color-mix(in srgb, var(--amber) 45%, transparent); }
  .st-badge.refine { color: var(--blue); border-color: color-mix(in srgb, var(--blue) 45%, transparent); }

  /* Sidebar feed */
  .feed { display: flex; flex-direction: column; gap: 8px; max-height: 75vh; overflow-y: auto; }
  .feed-item { padding: 8px 10px; border-radius: 9px; background: var(--card2); font-size: 12.5px; }
  .feed-meta { display: flex; justify-content: space-between; gap: 6px; font-size: 11px; color: var(--mut); margin-bottom: 3px; }
  .feed-text { color: var(--fg); display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
  .empty { text-align: center; padding: 36px 16px; color: var(--mut); }
</style>
</head>
<body>
<div class="wrap">
  <div class="top">
    <div class="brand">黑板讨论室</div>
    <select id="roomSel" class="room-sel" aria-label="选择讨论室"></select>
    <button id="revealBtn" class="btn on" title="切换是否显示真实模型身份">模型可见</button>
    <button id="copyBtn" class="btn">复制 Markdown</button>
    <button id="themeBtn" class="btn">主题</button>
    <div class="live"><span id="liveDot" class="dot"></span><span id="liveTxt">连接中…</span></div>
  </div>
  <div id="root"><div class="empty">加载讨论室…</div></div>
</div>
<script>
const $ = id => document.getElementById(id);
const state = { rooms: [], roomId: null, snap: null, filter: 'all', showIds: true, es: null };

// Theme init
const savedTheme = localStorage.getItem('delib_theme') || (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light');
document.documentElement.dataset.theme = savedTheme;
$('themeBtn').onclick = () => {
  const next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
  document.documentElement.dataset.theme = next;
  localStorage.setItem('delib_theme', next);
};
$('revealBtn').onclick = () => {
  state.showIds = !state.showIds;
  $('revealBtn').textContent = state.showIds ? '模型可见' : '匿名视角';
  $('revealBtn').classList.toggle('on', state.showIds);
  render();
};
$('copyBtn').onclick = async () => {
  if (!state.snap) return;
  const s = state.snap;
  const lines = [`# ${s.title}`, '', `阶段: ${phaseLabel(s.phase)} | 条目: ${s.points.length}`];
  if (s.decision) lines.push(`决定: ${s.decision}`);
  if (s.summary) lines.push('', s.summary);
  lines.push('', '## 观点汇总');
  for (const p of s.points) {
    lines.push(`- [${p.id}] (${statusLabel(p.status)}) ${p.title} — ${actorText(p.author)}`);
  }
  await navigator.clipboard.writeText(lines.join('\n'));
  $('copyBtn').textContent = '已复制';
  setTimeout(() => $('copyBtn').textContent = '复制 Markdown', 1200);
};

const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const phaseLabel = p => ({ blind: '盲写收集', open: '公开交锋', closed: '已结案' }[p] || p);
const statusLabel = s => ({ contested: '争议中', agreed: '已达成', open: '开放中', withdrawn: '已撤回', merged: '已合并' }[s] || s);
const stanceLabel = s => ({ agree: '赞同', challenge: '质疑', refine: '补充', question: '提问', withdraw: '撤回', merge_into: '合并', comment: '回复' }[s] || s);

function actorText(a) {
  if (!a) return '';
  if (!state.showIds && state.snap?.phase !== 'closed') return a.seat || '';
  const m = a.model ? ` · ${a.model}${a.effort ? ' (' + a.effort + ')' : ''}` : '';
  const id = a.participant_id ? ` ${a.participant_id}` : '';
  return `${a.seat}${id}${m}`;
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
  if (!start) return '';
  const sec = Math.max(0, Math.floor((end || Date.now() / 1000) - start));
  const m = Math.floor(sec / 60), s = sec % 60;
  return `${String(m).padStart(2,'0')}:${String(s).padStart(2,'0')}`;
}
function renderMd(raw) {
  const safe = esc(raw || '');
  const blocks = safe.split(/```[\w-]*\n?([\s\S]*?)```/g);
  return blocks.map((part, idx) => {
    if (idx % 2 === 1) return `<pre><code>${part.trim()}</code></pre>`;
    const lines = part.split('\n');
    let html = '', inUl = false;
    for (const line of lines) {
      const t = line.trim();
      const fmt = s => s.replace(/`([^`]+)`/g, '<code>$1</code>').replace(/\*\*([^*]+)\*\*/g, '<b>$1</b>');
      if (/^[-*]\s+/.test(t)) {
        if (!inUl) { html += '<ul>'; inUl = true; }
        html += `<li>${fmt(t.replace(/^[-*]\s+/, ''))}</li>`;
      } else {
        if (inUl) { html += '</ul>'; inUl = false; }
        if (t) html += `<p>${fmt(line)}</p>`;
      }
    }
    if (inUl) html += '</ul>';
    return html;
  }).join('');
}

function render() {
  const s = state.snap;
  if (!s) { $('root').innerHTML = '<div class="empty">暂无讨论室。调用 room_open 后将自动显示实时进度。</div>'; return; }

  const stepHtml = s.blind
    ? `<span class="step ${s.phase==='blind'?'now':'done'}">1. 盲写收集</span><span class="sep">→</span>
       <span class="step ${s.phase==='open'?'now':(s.phase==='closed'?'done':'')}">2. 公开交锋</span><span class="sep">→</span>
       <span class="step ${s.phase==='closed'?'now':''}">3. 结案</span>`
    : `<span class="step ${s.phase==='open'?'now':'done'}">1. 公开讨论</span><span class="sep">→</span>
       <span class="step ${s.phase==='closed'?'now':''}">2. 结案</span>`;

  const revCards = (s.participants || []).map(p => {
    const activePulse = ['researching', 'discussing', 'needs_reply'].includes(p.state) ? 'pulse' : '';
    const who = (!state.showIds && s.phase !== 'closed')
      ? `<b>${esc(p.seat)}</b><span>匿名席位</span>`
      : `<b>${esc(p.seat)} · ${esc(p.participant_id || '')}</b><span>${esc([p.model, p.effort].filter(Boolean).join(' · ') || '未标模型')}</span>`;
    const sum = p.final_summary || p.blind_summary;
    return `<div class="rev state-${esc(p.state)}">
      <div class="rev-top">
        <div class="rev-who">${who}</div>
        <span class="pill ${esc(p.state)}"><span class="dot ${activePulse}"></span>${esc(p.state_label)}</span>
      </div>
      <div class="rev-action">
        <span>${esc(p.last_action || '等待调用 room_read')}</span>
        <span class="rev-meta" data-ago="${p.last_active_at || ''}">${fmtAgo(p.last_active_at)}</span>
      </div>
      <div class="rev-meta">观点 ${p.post_count} · 回复 ${p.reply_count}${p.unread_mentions_count ? ` · 未读质疑 ${p.unread_mentions_count}` : ''}</div>
      ${sum ? `<div class="rev-sum" title="${esc(sum)}">${esc(sum)}</div>` : ''}
    </div>`;
  }).join('');

  const counts = { all: s.points.length, contested: 0, agreed: 0, open: 0, inactive: 0 };
  for (const p of s.points) {
    if (p.status === 'contested') counts.contested++;
    else if (p.status === 'agreed') counts.agreed++;
    else if (p.status === 'open') counts.open++;
    else counts.inactive++;
  }
  const filtered = s.points.filter(p => {
    if (state.filter === 'all') return true;
    if (state.filter === 'inactive') return p.status === 'withdrawn' || p.status === 'merged';
    return p.status === state.filter;
  });

  const pointsHtml = filtered.length ? filtered.map(p => {
    const st = p.stances || { agree: [], challenge: [], question: [], pending: [] };
    const hideNames = !state.showIds && s.phase !== 'closed';
    const shortList = arr => hideNames ? arr.map(x => x.split(' ')[0]).join(', ') : arr.join(', ');
    const blindTag = p.independent_blind_hits >= 2 ? `<span class="tag info">独立盲审 ×${p.independent_blind_hits}</span>` : '';
    const kindTag = p.kind ? `<span class="tag">${esc(p.kind)}</span>` : '';
    const mergedTag = p.merged_into ? `<span class="tag">→ ${esc(p.merged_into)}</span>` : '';
    const refsHtml = (p.refs || []).length ? `<div class="refs">${p.refs.map(r => `<span class="ref">${esc(r)}</span>`).join('')}</div>` : '';
    const repsHtml = (p.replies || []).length ? `<div class="replies">${p.replies.map(r => `
      <div class="rep">
        <div class="rep-head">
          <span class="st-badge ${esc(r.stance)}">${esc(stanceLabel(r.stance))}${r.merge_target_id ? ' → ' + esc(r.merge_target_id) : ''}</span>
          <b>${esc(actorText(r.author))}</b>
          ${r.from_point_id ? `<span class="mono">[自 ${esc(r.from_point_id)}]</span>` : ''}
          <span class="mono" style="margin-left:auto" data-ago="${r.created_at}">${fmtAgo(r.created_at)}</span>
        </div>
        <div class="pt-body">${renderMd(r.body)}</div>
        ${(r.refs || []).length ? `<div class="refs">${r.refs.map(x => `<span class="ref">${esc(x)}</span>`).join('')}</div>` : ''}
      </div>`).join('')}</div>` : '';

    return `<div class="pt ${esc(p.status)}">
      <div class="pt-head">
        <span class="pid">${esc(p.id)}</span>
        ${kindTag}
        <span class="pt-title">${esc(p.title)}</span>
        ${blindTag}${mergedTag}
        <span class="tag ${esc(p.status)}">${esc(statusLabel(p.status))}</span>
        <span class="tag">${esc(actorText(p.author))}</span>
      </div>
      <div class="pt-body">${renderMd(p.body)}</div>
      ${refsHtml}
      <div class="stances">
        <span class="st-ok">赞同 ${st.agree.length}${st.agree.length ? ` (${esc(shortList(st.agree))})` : ''}</span>
        <span class="st-bad">质疑 ${st.challenge.length}${st.challenge.length ? ` (${esc(shortList(st.challenge))})` : ''}</span>
        ${st.question.length ? `<span class="st-q">提问 ${st.question.length} (${esc(shortList(st.question))})</span>` : ''}
        ${st.pending.length ? `<span>未表态 ${st.pending.length} (${esc(shortList(st.pending))})</span>` : ''}
      </div>
      ${repsHtml}
    </div>`;
  }).join('') : `<div class="card empty">${s.phase === 'blind' ? '等待评审提交首批观点…' : '当前筛选下暂无条目'}</div>`;

  const feedHtml = (s.recent_activity || []).length ? s.recent_activity.map(f => {
    const who = (!state.showIds && s.phase !== 'closed') ? f.seat : f.actor;
    const tgt = f.parent_id ? `${f.verb} ${f.parent_id}` : `${f.verb} ${f.id}`;
    return `<div class="feed-item">
      <div class="feed-meta"><span><b>${esc(who)}</b> · ${esc(tgt)}</span><span data-ago="${f.created_at}">${fmtAgo(f.created_at)}</span></div>
      <div class="feed-text">${esc(f.title || f.preview)}</div>
    </div>`;
  }).join('') : '<div class="empty" style="padding:16px">尚无发言动态</div>';

  $('root').innerHTML = `
    <div class="card hero">
      <div class="hero-head">
        <h1>${esc(s.title)}</h1>
        <div class="badges">
          <span class="tag ${esc(s.phase)}">${esc(phaseLabel(s.phase))}</span>
          <span class="tag">${s.blind ? '先盲写' : '公开起步'}</span>
          <span class="tag">${s.anonymous ? '讨论期匿名' : '实名讨论'}</span>
          <span class="tag mono">${esc(s.room_id)}</span>
        </div>
      </div>
      <div class="topic">${esc(s.topic)}</div>
      ${s.guidelines ? `<div class="guidelines"><b>附加说明：</b>${esc(s.guidelines)}</div>` : ''}
      ${(s.decision || s.summary) ? `<div class="decision-box">${s.decision ? `<div><b>结案决定：</b>${esc(s.decision)}</div>` : ''}${s.summary ? `<div style="margin-top:4px">${esc(s.summary)}</div>` : ''}</div>` : ''}
      <div class="steps">${stepHtml}<span class="elapsed" id="elapsedClk">已用 ${fmtDur(s.created_at, s.closed_at)}</span></div>
    </div>

    <div class="sec-title"><span>评审实时进度</span><span class="mono">seq ${s.seq}</span></div>
    <div class="reviewers">${revCards}</div>

    <div class="grid">
      <div>
        ${s.phase === 'blind' ? '<div class="banner">盲写收集进行中：参与者彼此不可见（当前为人类旁观视图，已提交条目会实时出现）。</div>' : ''}
        <div class="filters">
          ${[['all','全部',counts.all],['contested','争议中',counts.contested],['agreed','已达成',counts.agreed],['open','开放中',counts.open],['inactive','撤回/合并',counts.inactive]]
            .map(([k,lbl,n]) => `<button class="fbtn ${state.filter===k?'on':''}" data-f="${k}">${lbl} (${n})</button>`).join('')}
        </div>
        <div class="points">${pointsHtml}</div>
      </div>
      <div class="card">
        <div class="sec-title"><span>实时动态</span></div>
        <div class="feed">${feedHtml}</div>
      </div>
    </div>`;

  document.querySelectorAll('.fbtn').forEach(b => b.onclick = () => { state.filter = b.dataset.f; render(); });
}

function setLive(cls, txt) { $('liveDot').className = `dot ${cls}`; $('liveTxt').textContent = txt; }

const BASE = location.pathname.replace(/\/rooms\/[^/]*\/?$/, '').replace(/\/$/, '');

function connect(roomId) {
  if (state.es) { state.es.close(); state.es = null; }
  state.roomId = roomId;
  history.replaceState(null, '', `${BASE}/rooms/${roomId}`);
  setLive('pulse', '连接中…');
  const es = new EventSource(`${BASE}/api/rooms/${roomId}/stream`);
  state.es = es;
  es.addEventListener('snapshot', e => {
    state.snap = JSON.parse(e.data);
    setLive(state.snap.phase === 'closed' ? '' : 'ok pulse', state.snap.phase === 'closed' ? '已结案' : '实时同步');
    render();
  });
  es.addEventListener('settled', () => { es.close(); setLive('', '已结案'); });
  es.onerror = () => setLive('', '重连中…');
}

async function init() {
  const res = await fetch(`${BASE}/api/rooms?limit=50`);
  state.rooms = await res.json();
  const sel = $('roomSel');
  sel.innerHTML = state.rooms.length
    ? state.rooms.map(r => `<option value="${esc(r.room_id)}">[${phaseLabel(r.phase)}] ${esc(r.title)} (${r.point_count}观点/${r.reply_count}回复)</option>`).join('')
    : '<option value="">暂无讨论室</option>';
  sel.onchange = () => sel.value && connect(sel.value);
  const m = location.pathname.match(/\/rooms\/([^/]+)\/?$/);
  const target = (m && m[1]) || (state.rooms[0] && state.rooms[0].room_id);
  if (target) {
    if (!state.rooms.some(r => r.room_id === target)) sel.insertAdjacentHTML('afterbegin', `<option value="${esc(target)}">${esc(target)}</option>`);
    sel.value = target;
    connect(target);
  } else {
    setLive('', '空闲');
    render();
  }
}

setInterval(() => {
  if (!state.snap) return;
  const clk = $('elapsedClk');
  if (clk && !state.snap.closed_at) clk.textContent = `已用 ${fmtDur(state.snap.created_at, null)}`;
  document.querySelectorAll('[data-ago]').forEach(el => {
    const ts = Number(el.dataset.ago);
    if (ts) el.textContent = fmtAgo(ts);
  });
}, 1000);

init();
</script>
</body>
</html>
"""
