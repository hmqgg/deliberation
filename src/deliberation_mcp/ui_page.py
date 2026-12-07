"""Self-contained zero-dependency HTML/CSS/JS Live Blackboard Web UI."""

from __future__ import annotations

UI_HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Deliberation Blackboard</title>
<style>
  :root {
    --bg: #0e1014;
    --surface: #151820;
    --surface-2: #1c202b;
    --fg: #ebedf2;
    --muted: #939bb0;
    --border: #282e3d;
    --primary: #6d8cff;
    --primary-bg: rgba(109, 140, 255, 0.14);
    --success: #34d399;
    --success-bg: rgba(52, 211, 153, 0.14);
    --warn: #fbbf24;
    --warn-bg: rgba(251, 191, 36, 0.15);
    --danger: #f87171;
    --danger-bg: rgba(248, 113, 113, 0.15);
    --info: #38bdf8;
    --info-bg: rgba(56, 189, 248, 0.14);
    --purple: #c084fc;
    --purple-bg: rgba(192, 132, 252, 0.14);
    --radius: 10px;
    --mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
    --sans: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Noto Sans SC", sans-serif;
  }
  [data-theme="light"] {
    --bg: #f5f6f8;
    --surface: #ffffff;
    --surface-2: #f0f2f6;
    --fg: #141821;
    --muted: #5a647a;
    --border: #dde2ec;
    --primary: #3b63f6;
    --primary-bg: rgba(59, 99, 246, 0.10);
    --success: #059669;
    --success-bg: rgba(5, 150, 105, 0.11);
    --warn: #b45309;
    --warn-bg: rgba(180, 83, 9, 0.11);
    --danger: #dc2626;
    --danger-bg: rgba(220, 38, 38, 0.10);
    --info: #0284c7;
    --info-bg: rgba(2, 132, 199, 0.11);
    --purple: #7c3aed;
    --purple-bg: rgba(124, 58, 237, 0.11);
  }
  *, *::before, *::after { box-sizing: border-box; }
  html, body {
    margin: 0;
    padding: 0;
    background: var(--bg);
    color: var(--fg);
    font-family: var(--sans);
    font-size: 13.5px;
    line-height: 1.55;
  }
  .mono { font-family: var(--mono); }
  .muted { color: var(--muted); }
  .hidden { display: none !important; }

  .shell {
    display: grid;
    grid-template-columns: 270px minmax(0, 1fr);
    min-height: 100vh;
  }
  @media (max-width: 900px) {
    .shell { grid-template-columns: 1fr; }
    .sidebar { border-right: none !important; border-bottom: 1px solid var(--border); max-height: 260px; }
  }

  /* Sidebar */
  .sidebar {
    background: var(--surface);
    border-right: 1px solid var(--border);
    display: flex;
    flex-direction: column;
    overflow: hidden;
  }
  .brand {
    padding: 14px 16px;
    border-bottom: 1px solid var(--border);
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
  }
  .brand-title { font-weight: 700; font-size: 14px; letter-spacing: -0.01em; }
  .brand-sub { font-size: 11px; color: var(--muted); }
  .nav-tabs {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 4px;
    padding: 8px 10px;
    border-bottom: 1px solid var(--border);
  }
  .tab-btn {
    border: 1px solid var(--border);
    background: var(--surface-2);
    color: var(--muted);
    font: inherit;
    font-size: 12px;
    font-weight: 600;
    padding: 6px 8px;
    border-radius: 7px;
    cursor: pointer;
  }
  .tab-btn.active {
    background: var(--primary-bg);
    color: var(--primary);
    border-color: var(--primary);
  }
  .room-list {
    flex: 1;
    overflow-y: auto;
    padding: 8px;
    display: flex;
    flex-direction: column;
    gap: 6px;
  }
  .room-item {
    border: 1px solid var(--border);
    background: var(--surface);
    border-radius: 8px;
    padding: 9px 10px;
    cursor: pointer;
    display: flex;
    flex-direction: column;
    gap: 4px;
    text-align: left;
    color: inherit;
    font: inherit;
  }
  .room-item:hover { background: var(--surface-2); }
  .room-item.active {
    border-color: var(--primary);
    background: var(--primary-bg);
  }
  .room-item-title {
    font-weight: 600;
    font-size: 12.5px;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .room-item-meta {
    display: flex;
    align-items: center;
    justify-content: space-between;
    font-size: 11px;
    color: var(--muted);
    gap: 6px;
  }

  /* Main */
  .main {
    padding: 18px 22px 90px;
    max-width: 1120px;
    width: 100%;
    margin: 0 auto;
    display: flex;
    flex-direction: column;
    gap: 14px;
  }

  .card {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    padding: 14px 16px;
  }
  .row-between {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    flex-wrap: wrap;
  }
  .row-wrap {
    display: flex;
    align-items: center;
    gap: 7px;
    flex-wrap: wrap;
  }

  .pill, .tag {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    border-radius: 999px;
    padding: 2px 8px;
    font-size: 11px;
    font-weight: 650;
    border: 1px solid var(--border);
    background: var(--surface-2);
    color: var(--muted);
    white-space: nowrap;
  }
  .tag { border-radius: 5px; padding: 1px 6px; font-size: 10.5px; color: var(--fg); }
  .t-live { background: var(--success-bg); border-color: var(--success); color: var(--success); }
  .t-primary { background: var(--primary-bg); border-color: var(--primary); color: var(--primary); }
  .t-danger { background: var(--danger-bg); border-color: var(--danger); color: var(--danger); }
  .t-warn { background: var(--warn-bg); border-color: var(--warn); color: var(--warn); }
  .t-success { background: var(--success-bg); border-color: var(--success); color: var(--success); }
  .t-info { background: var(--info-bg); border-color: var(--info); color: var(--info); }
  .t-purple { background: var(--purple-bg); border-color: var(--purple); color: var(--purple); }
  .dot { width: 7px; height: 7px; border-radius: 50%; background: currentColor; }

  .btn {
    border: 1px solid var(--border);
    background: var(--surface-2);
    color: var(--fg);
    font: inherit;
    font-size: 12px;
    font-weight: 600;
    padding: 5px 10px;
    border-radius: 7px;
    cursor: pointer;
    display: inline-flex;
    align-items: center;
    gap: 5px;
  }
  .btn:hover { border-color: var(--primary); }
  .btn:disabled { cursor: default; opacity: 0.85; }
  .btn.active {
    background: var(--primary-bg);
    color: var(--primary);
    border-color: var(--primary);
  }
  .btn-primary {
    background: var(--primary);
    color: #fff;
    border-color: var(--primary);
  }
  .btn-sm { padding: 3px 8px; font-size: 11px; }

  .scope-box {
    margin-top: 10px;
    padding: 9px 12px;
    border-radius: 7px;
    background: var(--surface-2);
    border: 1px solid var(--border);
    font-size: 12px;
    display: flex;
    flex-direction: column;
    gap: 4px;
  }

  /* Seats */
  .seats {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
    gap: 10px;
  }
  .seat-card {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    padding: 11px 13px;
    display: flex;
    flex-direction: column;
    gap: 4px;
  }

  /* Filter strip */
  .filters {
    display: flex;
    flex-direction: column;
    gap: 8px;
  }
  .f-btn {
    border: 1px solid var(--border);
    background: var(--surface);
    color: var(--muted);
    font: inherit;
    font-size: 11.5px;
    font-weight: 600;
    padding: 4px 10px;
    border-radius: 999px;
    cursor: pointer;
  }
  .f-btn.active {
    background: var(--fg);
    color: var(--bg);
    border-color: var(--fg);
  }

  /* Claim cards */
  .claims { display: flex; flex-direction: column; gap: 10px; }
  .claim-card {
    background: var(--surface);
    border: 1px solid var(--border);
    border-left: 3.5px solid var(--border);
    border-radius: var(--radius);
    padding: 13px 15px;
    display: flex;
    flex-direction: column;
    gap: 9px;
  }
  .claim-card.sev-P0 { border-left-color: var(--danger); }
  .claim-card.sev-P1 { border-left-color: var(--warn); }
  .claim-card.sev-P2 { border-left-color: var(--info); }
  .claim-card.dimmed { opacity: 0.62; }
  .claim-head { cursor: pointer; display: flex; justify-content: space-between; gap: 10px; align-items: flex-start; }
  .claim-title { font-size: 14px; font-weight: 650; margin-top: 4px; }
  .claim-body { border-top: 1px solid var(--border); padding-top: 10px; display: flex; flex-direction: column; gap: 9px; }

  .g-item {
    background: var(--surface-2);
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 6px 9px;
    font-size: 12px;
    display: flex;
    gap: 7px;
    flex-wrap: wrap;
    align-items: baseline;
  }
  .timeline {
    border-left: 2px solid var(--border);
    padding-left: 11px;
    display: flex;
    flex-direction: column;
    gap: 6px;
  }
  .act-row { font-size: 12.5px; display: flex; gap: 7px; flex-wrap: wrap; align-items: baseline; }

  /* Human Decision Picker */
  .picker-bar {
    display: flex;
    align-items: center;
    gap: 6px;
    flex-wrap: wrap;
    padding-top: 8px;
    border-top: 1px dashed var(--border);
  }
  .pick-btn {
    border: 1px solid var(--border);
    background: var(--surface-2);
    color: var(--muted);
    font: inherit;
    font-size: 11px;
    font-weight: 600;
    padding: 3px 8px;
    border-radius: 6px;
    cursor: pointer;
  }
  .pick-btn.on-adopt { background: var(--success-bg); color: var(--success); border-color: var(--success); }
  .pick-btn.on-modify { background: var(--primary-bg); color: var(--primary); border-color: var(--primary); }
  .pick-btn.on-defer { background: var(--warn-bg); color: var(--warn); border-color: var(--warn); }
  .pick-btn.on-reject { background: var(--danger-bg); color: var(--danger); border-color: var(--danger); }
  .pick-note {
    flex: 1;
    min-width: 180px;
    background: var(--bg);
    color: var(--fg);
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 4px 8px;
    font: inherit;
    font-size: 12px;
  }

  /* Sticky decision summary drawer */
  .sticky-bar {
    position: fixed;
    left: 290px;
    right: 22px;
    bottom: 14px;
    background: var(--surface);
    border: 1px solid var(--primary);
    border-radius: var(--radius);
    padding: 10px 14px;
    box-shadow: 0 8px 28px rgba(0, 0, 0, 0.35);
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    flex-wrap: wrap;
    z-index: 50;
  }
  @media (max-width: 900px) { .sticky-bar { left: 14px; right: 14px; } }

  /* Analytics grid */
  .grid-2 { display: grid; grid-template-columns: 1.2fr 1fr; gap: 12px; }
  @media (max-width: 760px) { .grid-2 { grid-template-columns: 1fr; } }
  .stat-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(120px, 1fr)); gap: 8px; }
  .stat-box { background: var(--surface-2); border: 1px solid var(--border); border-radius: 8px; padding: 9px 11px; }
  .stat-val { font-size: 19px; font-weight: 700; line-height: 1.1; }
  .stat-lbl { font-size: 11px; color: var(--muted); margin-top: 3px; }
  .bar-track { height: 8px; border-radius: 4px; background: var(--surface-2); position: relative; overflow: hidden; margin-top: 3px; }
  .bar-all { position: absolute; inset: 0 auto 0 0; background: var(--warn-bg); border-right: 2px solid var(--warn); }
  .bar-peer { position: absolute; inset: 0 auto 0 0; background: var(--primary); }

  table { width: 100%; border-collapse: collapse; font-size: 12.5px; }
  th, td { padding: 8px 10px; border-bottom: 1px solid var(--border); text-align: left; }
  th { font-size: 11.5px; color: var(--muted); font-weight: 650; }
  td.num, th.num { text-align: right; font-family: var(--mono); }

  .orig-sub {
    font-size: 11.5px;
    color: var(--muted);
    margin-top: 2px;
    font-weight: 400;
    opacity: 0.85;
  }
  .orig-inline {
    font-size: 11.5px;
    color: var(--muted);
    font-weight: 400;
    opacity: 0.85;
  }
  .lang-seg {
    display: inline-flex;
    border: 1px solid var(--border);
    border-radius: 7px;
    overflow: hidden;
    background: var(--surface-2);
  }
  .lang-btn {
    border: none;
    background: transparent;
    color: var(--muted);
    padding: 4px 8px;
    font-size: 11.5px;
    font-weight: 600;
    cursor: pointer;
  }
  .lang-btn.active {
    background: var(--primary-bg);
    color: var(--primary);
  }
  .toast {
    position: fixed;
    top: 16px;
    right: 18px;
    background: var(--fg);
    color: var(--bg);
    padding: 7px 13px;
    border-radius: 8px;
    font-size: 12px;
    font-weight: 600;
    z-index: 100;
  }
</style>
</head>
<body>
<div class="shell">
  <aside class="sidebar">
    <div class="brand">
      <div>
        <div class="brand-title">Deliberation Room</div>
        <div class="brand-sub">Commit-Reveal Blackboard</div>
      </div>
      <button class="btn btn-sm" id="themeBtn" title="切换深浅色">◐</button>
    </div>
    <div class="nav-tabs">
      <button class="tab-btn active" data-view="board">📋 黑板</button>
      <button class="tab-btn" data-view="stats">📊 模型统计</button>
    </div>
    <div class="room-list" id="roomList">
      <div class="muted" style="padding:12px;">加载房间列表中...</div>
    </div>
  </aside>

  <main class="main">
    <!-- Board View -->
    <div id="boardView" style="display:flex;flex-direction:column;gap:14px;">
      <div class="card" id="emptyState">
        <strong>尚无选中的审阅房间</strong>
        <div class="muted" style="margin-top:4px;">请从左侧选择一个房间，或在 T3 Code 中调用 <code class="mono">room_create</code> 创建新房间。</div>
      </div>

      <div id="roomContent" class="hidden" style="display:flex;flex-direction:column;gap:14px;">
        <div class="card" id="roomHeader"></div>
        <div class="seats" id="seatsStrip"></div>
        <div class="card hidden" id="blindPanel"></div>

        <div id="activeBoard" style="display:flex;flex-direction:column;gap:12px;">
          <div class="filters">
            <div class="row-wrap" id="trackFilterBar"></div>
            <div class="row-wrap" id="consensusFilterBar"></div>
          </div>
          <div class="claims" id="claimsList"></div>
          <div class="grid-2" id="bottomPanels"></div>
        </div>
      </div>
    </div>

    <!-- Stats View -->
    <div id="statsView" class="hidden" style="display:flex;flex-direction:column;gap:14px;">
      <div class="card">
        <div class="row-between">
          <div>
            <strong style="font-size:15px;">跨房间模型实证质量统计</strong>
            <div class="muted" style="font-size:12px;margin-top:2px;">
              严格口径：仅以<strong>经过至少 1 位同行实质核验</strong>的 Claim 为分母；仅通过 <code class="mono">REFINE</code> 降级不计入否决。
            </div>
          </div>
          <button class="btn btn-sm" id="refreshStatsBtn">↻ 刷新</button>
        </div>
        <div class="stat-grid" id="statsHeadline" style="margin-top:12px;"></div>
      </div>
      <div class="card" style="overflow-x:auto;">
        <table>
          <thead>
            <tr>
              <th>模型 / 参与者</th>
              <th class="num">参房</th>
              <th class="num">已复核</th>
              <th class="num">事实撤回</th>
              <th class="num">否决率</th>
              <th class="num">仅调级</th>
              <th class="num">盲审命中</th>
              <th class="num">Live实证</th>
              <th class="num">挑战命中</th>
              <th class="num">过度防御点名</th>
              <th class="num">放行漏报</th>
            </tr>
          </thead>
          <tbody id="statsBody"></tbody>
        </table>
      </div>
    </div>
  </main>
</div>

<div class="sticky-bar hidden" id="pickerSummaryBar">
  <div id="pickerSummaryText" style="font-size:12.5px;"></div>
  <div class="row-wrap">
    <button class="btn btn-sm" id="clearPicksBtn">清空勾选</button>
    <button class="btn btn-sm btn-primary" id="copyPicksBtn">📋 复制拍板指令回 T3</button>
  </div>
</div>

<div class="toast hidden" id="toast"></div>

<script>
const _godModeParam = new URLSearchParams(window.location.search).get("god_mode");
const STATE = {
  view: "board",
  rooms: [],
  currentRoomId: null,
  snapshot: null,
  godMode: _godModeParam == null ? true : ["1", "true", "yes"].includes(_godModeParam.trim().toLowerCase()),
  langMode: localStorage.getItem("delib_lang_mode") || "zh",
  trackFilter: "all",
  consensusFilter: "all",
  expanded: new Set(),
  sse: null,
};

function esc(v) {
  return String(v ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function pickText(orig, tr) {
  const o = String(orig ?? "");
  const t = typeof tr === "string" ? tr.trim() : "";
  if (STATE.langMode !== "orig" && t) return t;
  return o;
}

function renderText(orig, tr, inline = false) {
  const o = String(orig ?? "");
  const t = typeof tr === "string" ? tr.trim() : "";
  if (STATE.langMode === "orig" || !t || t === o) return esc(o);
  if (STATE.langMode === "zh") return esc(t);
  if (inline) return `${esc(t)} <span class="orig-inline">(${esc(o)})</span>`;
  return `${esc(t)}<div class="orig-sub">${esc(o)}</div>`;
}

function translationStatusPill(s) {
  if (!s.translation_lang || !s.translation_status) return "";
  const st = s.translation_status;
  const totalNeed = (st.translated_count || 0) + (st.pending_count || 0);
  if (totalNeed === 0) {
    return `<span class="pill">译 ${esc(s.translation_lang)} · 原文已为中文</span>`;
  }
  const models = (st.translator_models || []).join(", ");
  const who = models ? ` · ${models}` : "";
  if (st.pending_count > 0) {
    return `<span class="pill t-info">译 ${esc(s.translation_lang)} ${st.translated_count}/${totalNeed} 待译${esc(who)}</span>`;
  }
  return `<span class="pill t-success">译 ${esc(s.translation_lang)} ${st.translated_count}/${totalNeed}${esc(who)}</span>`;
}

function toast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.classList.remove("hidden");
  setTimeout(() => el.classList.add("hidden"), 2200);
}

function initTheme() {
  const saved = localStorage.getItem("delib_theme");
  const prefersLight = window.matchMedia && window.matchMedia("(prefers-color-scheme: light)").matches;
  document.documentElement.dataset.theme = saved || (prefersLight ? "light" : "dark");
}
document.getElementById("themeBtn").onclick = () => {
  const next = document.documentElement.dataset.theme === "light" ? "dark" : "light";
  document.documentElement.dataset.theme = next;
  localStorage.setItem("delib_theme", next);
};

function picksKey(roomId) { return `delib_picks_${roomId}`; }
function loadPicks(roomId) {
  try { return JSON.parse(localStorage.getItem(picksKey(roomId)) || "{}"); }
  catch { return {}; }
}
function savePicks(roomId, picks) {
  localStorage.setItem(picksKey(roomId), JSON.stringify(picks));
}

async function copyText(text, label) {
  try {
    await navigator.clipboard.writeText(text);
    toast(`已复制${label}`);
  } catch {
    const ta = document.createElement("textarea");
    ta.value = text;
    document.body.appendChild(ta);
    ta.select();
    document.execCommand("copy");
    ta.remove();
    toast(`已复制${label}`);
  }
}

function phaseLabel(p) {
  if (p === "blind") return "Blind 封缄";
  if (p === "cross_exam") return "Cross-Exam 质询";
  return "Finalized 定案";
}

function tierBadge(tier) {
  if (tier === "live_repro") return `<span class="tag t-success">LIVE REPRO</span>`;
  if (tier === "mock_test") return `<span class="tag t-info">MOCK TEST</span>`;
  return `<span class="tag">STATIC</span>`;
}

function consensusBadge(c) {
  if (c.status === "retracted" || c.status === "merged") return "";
  if (c.consensus_tier === "unanimous") return `<span class="tag t-success">全票 ${esc(c.consensus_ratio)}</span>`;
  if (c.consensus_tier === "majority") return `<span class="tag t-primary">多数 ${esc(c.consensus_ratio)}</span>`;
  return `<span class="tag">少数 ${esc(c.consensus_ratio)}</span>`;
}

function statusBadge(c) {
  if (c.status === "verified") return `<span class="tag t-success">verified</span>`;
  if (c.status === "contested") return `<span class="tag t-danger">contested</span>`;
  if (c.status === "tradeoff") return `<span class="tag t-purple">tradeoff</span>`;
  if (c.status === "retracted") return `<span class="tag">retracted</span>`;
  if (c.status === "merged") return `<span class="tag">merged→${esc(c.merged_into_claim_id)}</span>`;
  return `<span class="tag">open</span>`;
}

function signoffBadge(status) {
  if (!status) return "";
  const cls = status === "NO_GO" ? "t-danger" : (status === "CONDITIONAL_GO" ? "t-warn" : "t-success");
  return `<span class="pill ${cls}">${esc(status)}</span>`;
}

async function fetchRooms() {
  const res = await fetch("/api/rooms");
  STATE.rooms = await res.json();
  renderRoomList();
  const pathMatch = window.location.pathname.match(/^\/rooms\/([^/]+)$/);
  const target = pathMatch ? decodeURIComponent(pathMatch[1]) : (STATE.currentRoomId || (STATE.rooms[0] && STATE.rooms[0].room_id));
  if (target && target !== STATE.currentRoomId) {
    selectRoom(target, false);
  }
}

function renderRoomList() {
  const el = document.getElementById("roomList");
  if (!STATE.rooms.length) {
    el.innerHTML = `<div class="muted" style="padding:12px;">暂无讨论房间</div>`;
    return;
  }
  el.innerHTML = STATE.rooms.map(r => `
    <button class="room-item ${r.room_id === STATE.currentRoomId ? "active" : ""}" data-rid="${esc(r.room_id)}">
      <div class="room-item-title">${esc(r.title)}</div>
      <div class="room-item-meta">
        <span class="mono">${esc(r.room_id)} · ${esc(r.mode)}</span>
        <span>${r.signoff_status ? esc(r.signoff_status) : `${r.blind_committed}/${r.participants_total}`}</span>
      </div>
    </button>
  `).join("");
  el.querySelectorAll(".room-item").forEach(btn => {
    btn.onclick = () => selectRoom(btn.dataset.rid, true);
  });
}

function connectStream() {
  if (STATE.sse) { STATE.sse.close(); STATE.sse = null; }
  if (!STATE.currentRoomId) return;
  const url = `/api/rooms/${encodeURIComponent(STATE.currentRoomId)}/stream?god_mode=${STATE.godMode ? 1 : 0}`;
  const es = new EventSource(url);
  es.addEventListener("snapshot", e => {
    STATE.snapshot = JSON.parse(e.data);
    // Auto-expand P0 or contested claims on first load
    if (STATE.expanded.size === 0 && STATE.snapshot.claims) {
      STATE.snapshot.claims.forEach(c => {
        if ((c.severity === "P0" || c.status === "contested") && c.status !== "merged") {
          STATE.expanded.add(c.claim_id);
        }
      });
    }
    renderSnapshot();
    fetch("/api/rooms").then(r => r.json()).then(list => { STATE.rooms = list; renderRoomList(); }).catch(() => {});
  });
  es.onerror = () => {
    const badge = document.getElementById("sseBadge");
    if (badge) badge.textContent = "SSE 重连中...";
  };
  STATE.sse = es;
}

function selectRoom(roomId, pushUrl) {
  STATE.currentRoomId = roomId;
  STATE.expanded = new Set();
  if (pushUrl) history.replaceState(null, "", `/rooms/${encodeURIComponent(roomId)}`);
  renderRoomList();
  connectStream();
}

function renderSnapshot() {
  const s = STATE.snapshot;
  if (!s) return;
  document.getElementById("emptyState").classList.add("hidden");
  document.getElementById("roomContent").classList.remove("hidden");

  const gateHtml = s.verdict ? signoffBadge(s.verdict.signoff_status) : "";
  const liveCls = s.phase === "finalized" ? "" : "t-live";
  const rt = s.room_translation || null;
  const scopeBits = [];
  if (s.threat_model) {
    scopeBits.push(`<div><strong>威胁模型：</strong>${renderText(s.threat_model, rt && rt.threat_model)}</div>`);
  }
  if (s.non_goals && s.non_goals.length) {
    const ngTr = rt && Array.isArray(rt.non_goals) ? rt.non_goals : null;
    const ngHtml = s.non_goals.map((g, i) => renderText(g, ngTr && ngTr[i], true)).join(" · ");
    scopeBits.push(`<div><strong>Non-Goals：</strong>${ngHtml}</div>`);
  }
  const scopeHtml = scopeBits.length ? `<div class="scope-box">${scopeBits.join("")}<div class="muted">拉锯熔断阈值：单条 Claim 争议达 ${s.max_claim_rounds} 轮自动升级人工裁决</div></div>` : "";
  const trPillHtml = translationStatusPill(s);
  const langToggleHtml = s.translation_lang ? `
    <div class="lang-seg" title="旁路译文显示模式（不影响 Agent 原文讨论）">
      <button class="lang-btn ${STATE.langMode === "zh" ? "active" : ""}" data-lang="zh">中文</button>
      <button class="lang-btn ${STATE.langMode === "bilingual" ? "active" : ""}" data-lang="bilingual">双语</button>
      <button class="lang-btn ${STATE.langMode === "orig" ? "active" : ""}" data-lang="orig">原文</button>
    </div>
  ` : "";
  const hasZhAdr = Boolean(s.verdict && s.verdict.markdown_report_translated);
  const adrBtnsHtml = s.verdict ? (
    hasZhAdr
      ? `<button class="btn btn-sm btn-primary" id="copyZhAdrBtn">📋 复制中文 ADR</button><button class="btn btn-sm" id="copyAdrBtn">📋 原文 ADR</button>`
      : `<button class="btn btn-sm btn-primary" id="copyAdrBtn">📋 复制 Markdown ADR</button>`
  ) : "";

  const godLockedFinal = s.phase === "finalized";
  const godLabel = godLockedFinal
    ? "已定案揭晓"
    : (s.god_mode
      ? "已开启（真名）"
      : (!s.identities_revealed
        ? "已关闭（匿名 Seat-A/B/C）"
        : (!s.claims_visible ? "已关闭（盲审封缄）" : "已关闭")));

  document.getElementById("roomHeader").innerHTML = `
    <div class="row-between">
      <div class="row-wrap">
        <strong style="font-size:16px;">${renderText(s.title, rt && rt.title, true)}</strong>
        <span class="pill mono">${esc(s.room_id)}</span>
        <span class="pill t-primary">${esc(s.mode)}</span>
        <span class="pill ${liveCls}" id="sseBadge"><span class="dot"></span>${phaseLabel(s.phase)} · seq #${s.seq}</span>
        ${trPillHtml}
        ${gateHtml}
      </div>
      <div class="row-wrap">
        ${langToggleHtml}
        <button class="btn btn-sm ${STATE.godMode || godLockedFinal ? "active" : ""}" id="godBtn" ${godLockedFinal ? 'disabled title="房间已定案，真名已公开"' : 'title="仅影响当前人类只读看板，不影响 Agent 侧盲审封缄与匿名"'}>
          👁 上帝视角：${godLabel}
        </button>
        ${adrBtnsHtml}
      </div>
    </div>
    <div class="muted" style="margin-top:8px;font-size:12.5px;white-space:pre-wrap;">${renderText(s.topic, rt && rt.topic)}</div>
    ${scopeHtml}
  `;
  document.querySelectorAll(".lang-btn").forEach(btn => {
    btn.onclick = () => {
      STATE.langMode = btn.dataset.lang;
      localStorage.setItem("delib_lang_mode", STATE.langMode);
      renderSnapshot();
    };
  });
  document.getElementById("godBtn").onclick = () => {
    if (s.phase === "finalized") return;
    STATE.godMode = !STATE.godMode;
    connectStream();
  };
  const adrBtn = document.getElementById("copyAdrBtn");
  if (adrBtn && s.verdict) {
    adrBtn.onclick = () => copyText(s.verdict.markdown_report, "完整原文 Markdown ADR");
  }
  const zhAdrBtn = document.getElementById("copyZhAdrBtn");
  if (zhAdrBtn && s.verdict && s.verdict.markdown_report_translated) {
    zhAdrBtn.onclick = () => copyText(s.verdict.markdown_report_translated, "中文 Markdown ADR");
  }

  // Seats
  const seatColors = ["var(--primary)", "var(--info)", "var(--purple)", "var(--warn)", "var(--success)"];
  document.getElementById("seatsStrip").innerHTML = s.seats.map((seat, idx) => {
    const color = seatColors[idx % seatColors.length];
    const who = seat.model ? `${seat.seat} · ${seat.model}` : (seat.participant_id ? `${seat.seat} · ${seat.participant_id}` : seat.seat);
    const sub = seat.stance ? `${seat.stance}${seat.role ? " · " + seat.role : ""}` : (seat.role || "匿名席位");
    const scores = seat.blind_score != null
      ? (seat.cross_exam_score != null ? `${seat.blind_score.toFixed(1)} → ${seat.cross_exam_score.toFixed(1)}` : `盲审 ${seat.blind_score.toFixed(1)}`)
      : (seat.blind_committed ? "已提交" : "调研中...");
    return `
      <div class="seat-card">
        <div class="row-between">
          <span class="row-wrap" style="font-weight:650;"><span class="dot" style="background:${color}"></span>${esc(who)}</span>
          <span class="mono" style="font-size:12px;font-weight:650;">${esc(scores)}</span>
        </div>
        <div class="row-between muted" style="font-size:11.5px;">
          <span>${esc(sub)}</span>
          <span>${seat.certified_clean ? "✅ Clean" : `${seat.claim_count} claims · ${seat.action_count} acts`}</span>
        </div>
      </div>
    `;
  }).join("");

  // Blind locked / god-mode live-peek banner
  const blindEl = document.getElementById("blindPanel");
  const activeEl = document.getElementById("activeBoard");
  if (s.phase === "blind") {
    blindEl.classList.remove("hidden");
    const pct = s.progress.participants_total ? Math.round((s.progress.blind_committed / s.progress.participants_total) * 100) : 0;
    if (!s.claims_visible) {
      activeEl.classList.add("hidden");
      blindEl.innerHTML = `
        <div class="row-between">
          <strong>🔒 盲审封缄中（Commit-Reveal Active）</strong>
          <span class="mono">${s.progress.blind_committed} / ${s.progress.participants_total} 已提交 (${pct}%)</span>
        </div>
        <div class="bar-track" style="height:8px;margin:10px 0;"><div class="bar-peer" style="width:${pct}%"></div></div>
        <div class="muted" style="font-size:12.5px;">所有 Agent 调 <code class="mono">room_board</code> 均硬返回 <code class="mono">LOCKED</code>。人类可等待全员自动解锁，或点击右上角「上帝视角」只读旁观已提交进度。</div>
      `;
      renderPickerSummary();
      return;
    }
    blindEl.innerHTML = `
      <div class="row-between">
        <strong>👁 盲审封缄中 · 上帝视角实时旁观（Commit-Reveal Active）</strong>
        <span class="mono">${s.progress.blind_committed} / ${s.progress.participants_total} 已提交 (${pct}%)</span>
      </div>
      <div class="bar-track" style="height:8px;margin:10px 0;"><div class="bar-peer" style="width:${pct}%"></div></div>
      <div class="muted" style="font-size:12.5px;">所有 Agent 调 <code class="mono">room_board</code> 仍硬返回 <code class="mono">LOCKED</code>（严格防泄漏）。当前为人类只读上帝视角，已提交席位与 Claim 将实时显示在下方；可点击右上角切换回匿名封缄视角。</div>
    `;
  } else {
    blindEl.classList.add("hidden");
  }

  activeEl.classList.remove("hidden");
  renderFilters(s);
  renderClaims(s);
  renderBottomPanels(s);
  renderPickerSummary();
}

function renderFilters(s) {
  const active = s.claims.filter(c => c.status !== "merged");
  const tracks = [
    ["all", `全部 (${active.length})`],
    ["correctness", `Correctness (${active.filter(c => c.track === "correctness").length})`],
    ["architecture", `Architecture (${active.filter(c => c.track === "architecture").length})`],
    ["quick_win", `Quick Wins (${active.filter(c => c.track === "quick_win").length})`],
  ];
  document.getElementById("trackFilterBar").innerHTML = tracks.map(([k, lbl]) =>
    `<button class="f-btn ${STATE.trackFilter === k ? "active" : ""}" data-track="${k}">${lbl}</button>`
  ).join("");
  document.querySelectorAll("#trackFilterBar .f-btn").forEach(b => {
    b.onclick = () => { STATE.trackFilter = b.dataset.track; renderSnapshot(); };
  });

  const cons = [
    ["all", "全部共识度"],
    ["unanimous", `全票共识 (${active.filter(c => c.consensus_tier === "unanimous").length})`],
    ["majority_plus", `≥多数 (${active.filter(c => c.consensus_tier === "unanimous" || c.consensus_tier === "majority").length})`],
    ["minority", `独有少数派 (${active.filter(c => c.peer_review_count === 0 && c.status !== "retracted").length})`],
    ["contested", `争议/熔断 (${active.filter(c => c.status === "contested" || c.stalemate).length})`],
    ["live_repro", `仅 Live 实证 (${active.filter(c => c.highest_verification_tier === "live_repro").length})`],
  ];
  document.getElementById("consensusFilterBar").innerHTML = cons.map(([k, lbl]) =>
    `<button class="f-btn ${STATE.consensusFilter === k ? "active" : ""}" data-cons="${k}">${lbl}</button>`
  ).join("");
  document.querySelectorAll("#consensusFilterBar .f-btn").forEach(b => {
    b.onclick = () => { STATE.consensusFilter = b.dataset.cons; renderSnapshot(); };
  });
}

function renderClaims(s) {
  const picks = loadPicks(s.room_id);
  const filtered = s.claims.filter(c => {
    if (c.status === "merged" && STATE.trackFilter !== "all") return false;
    if (STATE.trackFilter !== "all" && c.track !== STATE.trackFilter) return false;
    if (STATE.consensusFilter === "unanimous" && c.consensus_tier !== "unanimous") return false;
    if (STATE.consensusFilter === "majority_plus" && !["unanimous", "majority"].includes(c.consensus_tier)) return false;
    if (STATE.consensusFilter === "minority" && !(c.peer_review_count === 0 && c.status !== "retracted" && c.status !== "merged")) return false;
    if (STATE.consensusFilter === "contested" && !(c.status === "contested" || c.stalemate)) return false;
    if (STATE.consensusFilter === "live_repro" && c.highest_verification_tier !== "live_repro") return false;
    return true;
  });

  const el = document.getElementById("claimsList");
  if (!filtered.length) {
    const emptyMsg = s.claims.length === 0 && s.phase === "blind"
      ? "盲审调研进行中，暂未收到席位提交的 Claim（提交后将实时推送至此）。"
      : "当前筛选条件下无匹配 Claim。";
    el.innerHTML = `<div class="card muted">${emptyMsg}</div>`;
    return;
  }

  el.innerHTML = filtered.map(c => {
    const isExp = STATE.expanded.has(c.claim_id);
    const sevCls = c.severity === "P0" ? "t-danger" : (c.severity === "P1" ? "t-warn" : "t-info");
    const trkCls = c.track === "quick_win" ? "t-info" : "";
    const sevText = c.severity === c.original_severity ? c.severity : `${c.original_severity}→${c.severity}`;
    const convHtml = c.independent_blind_convergers > 1
      ? `<span class="tag t-primary">⚡ ${c.independent_blind_convergers}x 盲审命中 (${esc(c.merged_from_claims.join(","))})</span>`
      : "";
    const staleHtml = c.stalemate ? `<span class="tag t-danger">🛑 STALEMATE 熔断</span>` : "";
    const tr = c.translation || null;
    const trGrounding = tr && Array.isArray(tr.grounding_details) ? tr.grounding_details : null;
    const trOptions = tr && Array.isArray(tr.options) ? tr.options : null;
    const pick = picks[c.claim_id] || {};
    const dimmed = c.status === "retracted" || c.status === "merged";

    const bodyHtml = isExp ? `
      <div class="claim-body">
        <div class="muted" style="white-space:pre-wrap;">${renderText(c.statement, tr && tr.statement)}</div>
        <div style="display:flex;flex-direction:column;gap:5px;">
          ${c.grounding.map((g, gi) => `
            <div class="g-item">
              <span class="mono" style="color:var(--primary);font-weight:700;font-size:10.5px;">${esc(g.type)}</span>
              ${tierBadge(g.tier || "static")}
              <code class="mono">${esc(g.ref)}</code>
              <span class="muted">— ${renderText(g.detail, trGrounding && trGrounding[gi], true)}</span>
            </div>
          `).join("")}
          ${(c.corroborated_grounding || []).flatMap(mg => mg.grounding.map(g => `
            <div class="g-item">
              <span class="tag t-primary">并入 ${esc(mg.from_claim_id)} · ${esc(mg.from_label)}</span>
              ${tierBadge(g.tier || "static")}
              <code class="mono">${esc(g.ref)}</code>
              <span class="muted">— ${esc(g.detail)}</span>
            </div>
          `)).join("")}
        </div>
        ${c.options && c.options.length ? `
          <div style="display:flex;flex-direction:column;gap:4px;">
            <strong style="font-size:12px;">方案对比：</strong>
            ${c.options.map((o, oi) => {
              const ot = trOptions && trOptions[oi];
              return `<div class="g-item"><strong>${o.recommended ? "★ " : ""}${renderText(o.option, ot && ot.option, true)}</strong><span class="muted">+ ${renderText(o.pros || "-", ot && ot.pros, true)} / - ${renderText(o.cons || "-", ot && ot.cons, true)}</span></div>`;
            }).join("")}
          </div>
        ` : ""}
        ${c.actions && c.actions.length ? `
          <div class="timeline">
            ${c.actions.map(a => {
              const rsn = a.challenge_reason ? `<span class="tag t-warn">${esc(a.challenge_reason)}</span>` : "";
              const ref = a.refuted_by_action_id != null ? `<span class="tag">refuted_by=#${a.refuted_by_action_id}</span>` : "";
              const aCls = a.action === "VERIFY" ? "t-success" : (a.action === "CHALLENGE" ? "t-danger" : (a.action === "MERGE_INTO" ? "t-primary" : "t-purple"));
              return `<div class="act-row"><span class="mono muted">#${a.id}</span><span class="tag ${aCls}">${esc(a.action)}</span>${rsn}${ref}<strong>${esc(a.actor_label)}</strong><span>${renderText(a.note, a.note_translated, true)}</span></div>`;
            }).join("")}
          </div>
        ` : ""}
        ${c.mitigation ? `<div style="font-size:12.5px;"><strong>缓解 / 行动：</strong><span class="muted">${renderText(c.mitigation, tr && tr.mitigation)}</span></div>` : ""}
      </div>
    ` : "";

    const pickerHtml = !dimmed ? `
      <div class="picker-bar" data-cid="${esc(c.claim_id)}">
        <span class="muted" style="font-size:11px;">人类拍板：</span>
        <button class="pick-btn ${pick.decision === "adopt" ? "on-adopt" : ""}" data-dec="adopt">✓ 采纳</button>
        <button class="pick-btn ${pick.decision === "modify" ? "on-modify" : ""}" data-dec="modify">✎ 改法采纳</button>
        <button class="pick-btn ${pick.decision === "defer" ? "on-defer" : ""}" data-dec="defer">⏸ 暂缓</button>
        <button class="pick-btn ${pick.decision === "reject" ? "on-reject" : ""}" data-dec="reject">✕ 否决</button>
        <input class="pick-note ${pick.decision ? "" : "hidden"}" placeholder="可选批注（如：默认仍需 @ 机器人）" value="${esc(pick.note || "")}" />
      </div>
    ` : "";

    return `
      <div class="claim-card sev-${esc(c.severity)} ${dimmed ? "dimmed" : ""}">
        <div class="claim-head" data-toggle="${esc(c.claim_id)}">
          <div style="min-width:0;">
            <div class="row-wrap">
              <span class="tag mono">${esc(c.claim_id)}</span>
              <span class="tag ${sevCls}">${esc(sevText)}</span>
              <span class="tag">${esc(c.kind)}</span>
              <span class="tag ${trkCls}">${esc(c.track)} · ${esc(c.effort)}</span>
              ${statusBadge(c)}
              ${tierBadge(c.highest_verification_tier)}
              ${consensusBadge(c)}
              ${convHtml}${staleHtml}
            </div>
            <div class="claim-title">${renderText(c.title, tr && tr.title)}</div>
          </div>
          <div style="text-align:right;font-size:11.5px;flex-shrink:0;" class="muted">
            <div>${esc(c.author_label)}</div>
            <div class="mono">conf ${Number(c.confidence).toFixed(2)} ${isExp ? "▾" : "▸"}</div>
          </div>
        </div>
        ${bodyHtml}
        ${pickerHtml}
      </div>
    `;
  }).join("");

  el.querySelectorAll("[data-toggle]").forEach(h => {
    h.onclick = () => {
      const id = h.dataset.toggle;
      if (STATE.expanded.has(id)) STATE.expanded.delete(id);
      else STATE.expanded.add(id);
      renderClaims(s);
    };
  });

  el.querySelectorAll(".picker-bar").forEach(bar => {
    const cid = bar.dataset.cid;
    bar.querySelectorAll(".pick-btn").forEach(btn => {
      btn.onclick = () => {
        const cur = loadPicks(s.room_id);
        const dec = btn.dataset.dec;
        if (cur[cid] && cur[cid].decision === dec) {
          delete cur[cid];
        } else {
          cur[cid] = { decision: dec, note: (cur[cid] && cur[cid].note) || "" };
        }
        savePicks(s.room_id, cur);
        renderClaims(s);
        renderPickerSummary();
      };
    });
    const input = bar.querySelector(".pick-note");
    if (input) {
      input.oninput = () => {
        const cur = loadPicks(s.room_id);
        if (cur[cid]) {
          cur[cid].note = input.value;
          savePicks(s.room_id, cur);
          renderPickerSummary();
        }
      };
    }
  });
}

function renderPickerSummary() {
  const bar = document.getElementById("pickerSummaryBar");
  if (!STATE.currentRoomId || STATE.view !== "board") { bar.classList.add("hidden"); return; }
  const picks = loadPicks(STATE.currentRoomId);
  const entries = Object.entries(picks);
  if (!entries.length) { bar.classList.add("hidden"); return; }
  bar.classList.remove("hidden");
  const counts = { adopt: 0, modify: 0, defer: 0, reject: 0 };
  entries.forEach(([, v]) => { if (counts[v.decision] != null) counts[v.decision]++; });
  document.getElementById("pickerSummaryText").innerHTML =
    `<strong>已点选 ${entries.length} 条拍板：</strong> 采纳 ${counts.adopt} · 改法采纳 ${counts.modify} · 暂缓 ${counts.defer} · 否决 ${counts.reject}`;
}

document.getElementById("clearPicksBtn").onclick = () => {
  if (!STATE.currentRoomId) return;
  savePicks(STATE.currentRoomId, {});
  renderSnapshot();
};

document.getElementById("copyPicksBtn").onclick = () => {
  if (!STATE.currentRoomId || !STATE.snapshot) return;
  const picks = loadPicks(STATE.currentRoomId);
  const byId = Object.fromEntries(STATE.snapshot.claims.map(c => [c.claim_id, c]));
  const lines = [`[Human Sign-off for ${STATE.currentRoomId} — ${STATE.snapshot.title}]`];
  const groups = { adopt: [], modify: [], defer: [], reject: [] };
  Object.entries(picks).forEach(([cid, p]) => {
    const claim = byId[cid];
    const title = claim ? pickText(claim.title, claim.translation && claim.translation.title) : "";
    const note = p.note && p.note.trim() ? ` — ${p.note.trim()}` : "";
    groups[p.decision].push(`${cid} (${title})${note}`);
  });
  if (groups.adopt.length) lines.push("- ADOPT:\n  - " + groups.adopt.join("\n  - "));
  if (groups.modify.length) lines.push("- ADOPT WITH MODIFICATION:\n  - " + groups.modify.join("\n  - "));
  if (groups.defer.length) lines.push("- DEFER:\n  - " + groups.defer.join("\n  - "));
  if (groups.reject.length) lines.push("- REJECT:\n  - " + groups.reject.join("\n  - "));
  copyText(lines.join("\n"), "人类点菜拍板指令");
};

function renderBottomPanels(s) {
  const el = document.getElementById("bottomPanels");
  if (s.verdict) {
    const borda = s.verdict.borda_priority_ranking || [];
    const maxPts = Math.max(1, ...borda.map(b => b.all_seat_borda));
    const t = s.verdict.telemetry || {};
    el.innerHTML = `
      <div class="card">
        <div class="row-between" style="margin-bottom:10px;">
          <strong>📊 Borda 优先级（实心=Peer-Only 禁自投 / 浅条=全席位）</strong>
        </div>
        ${borda.length ? borda.map(b => `
          <div style="margin-bottom:9px;font-size:12px;">
            <div class="row-between">
              <span><code class="mono">${esc(b.claim_id)}</code> ${esc(b.title)} ${b.self_only ? '<span class="tag t-warn">SELF-ONLY</span>' : ''}</span>
              <span class="mono">Peer <strong>${b.peer_only_borda}</strong> / All ${b.all_seat_borda}</span>
            </div>
            <div class="bar-track">
              <div class="bar-all" style="width:${(b.all_seat_borda / maxPts) * 100}%"></div>
              <div class="bar-peer" style="width:${(b.peer_only_borda / maxPts) * 100}%"></div>
            </div>
          </div>
        `).join("") : '<div class="muted">本房间未提交优先级排序投票。</div>'}
      </div>
      <div class="card">
        <strong style="display:block;margin-bottom:10px;">🧪 反从众与实证遥测</strong>
        <div class="stat-grid">
          <div class="stat-box"><div class="stat-val" style="color:var(--primary);">${t.independent_blind_merges ?? 0}</div><div class="stat-lbl">盲审撞车合并</div></div>
          <div class="stat-box"><div class="stat-val" style="color:var(--success);">${t.live_repro_verified_claims ?? 0}</div><div class="stat-lbl">Live 实证 Claim</div></div>
          <div class="stat-box"><div class="stat-val" style="color:var(--info);">${t.refined_severity_or_track_without_dropping ?? 0}</div><div class="stat-lbl">保留事实调级</div></div>
          <div class="stat-box"><div class="stat-val" style="color:var(--danger);">${t.stalemate_escalations ?? 0}</div><div class="stat-lbl">拉锯熔断升级</div></div>
          <div class="stat-box"><div class="stat-val" style="color:var(--warn);">${t.over_engineering_or_scope_challenges ?? 0}</div><div class="stat-lbl">过度防御反驳</div></div>
          <div class="stat-box"><div class="stat-val">${t.preserved_minority_count ?? 0}</div><div class="stat-lbl">少数派保留</div></div>
        </div>
      </div>
    `;
  } else {
    const feed = s.recent_feed || [];
    el.innerHTML = `
      <div class="card">
        <div class="row-between" style="margin-bottom:8px;">
          <strong>⚡ 实时质证流（SSE）</strong>
          <span class="mono muted">seq #${s.seq}</span>
        </div>
        ${feed.length ? feed.map(f => `
          <div style="padding:5px 0;border-bottom:1px solid var(--border);font-size:12px;">
            <code class="mono muted">#${f.seq}</code>
            <strong>${esc(f.actor_label)}</strong>
            <span class="tag">${esc(f.action)}</span>
            <code class="mono">${esc(f.claim_id)}</code>
            <span class="muted">${renderText(f.note, f.note_translated, true)}</span>
          </div>
        `).join("") : '<div class="muted">等待第一条质证动作...</div>'}
      </div>
      <div class="card">
        <strong style="display:block;margin-bottom:8px;">🛡 当前黑板状态</strong>
        <div class="stat-grid">
          <div class="stat-box"><div class="stat-val">${s.claims.filter(c => c.status !== "merged").length}</div><div class="stat-lbl">有效 Claim</div></div>
          <div class="stat-box"><div class="stat-val" style="color:var(--success);">${s.claims.filter(c => c.status === "verified").length}</div><div class="stat-lbl">已核实共识</div></div>
          <div class="stat-box"><div class="stat-val" style="color:var(--danger);">${s.claims.filter(c => c.status === "contested").length}</div><div class="stat-lbl">争议中</div></div>
          <div class="stat-box"><div class="stat-val" style="color:var(--info);">${s.claims.filter(c => c.highest_verification_tier === "live_repro").length}</div><div class="stat-lbl">Live 实证</div></div>
        </div>
      </div>
    `;
  }
}

async function loadStats() {
  const res = await fetch("/api/stats");
  const data = await res.json();
  document.getElementById("statsHeadline").innerHTML = `
    <div class="stat-box"><div class="stat-val">${data.rooms_scanned}</div><div class="stat-lbl">统计房间数</div></div>
    <div class="stat-box"><div class="stat-val">${data.total_reviewed_claims}</div><div class="stat-lbl">已交叉复核 Claim</div></div>
    <div class="stat-box"><div class="stat-val" style="color:var(--danger);">${data.total_retracted_claims}</div><div class="stat-lbl">事实被否决撤回</div></div>
    <div class="stat-box"><div class="stat-val" style="color:var(--primary);">${data.overall_rejection_rate_pct}%</div><div class="stat-lbl">综合事实否决率</div></div>
  `;
  const tbody = document.getElementById("statsBody");
  if (!data.models.length) {
    tbody.innerHTML = `<tr><td colspan="11" class="muted">暂无已复核历史数据。</td></tr>`;
    return;
  }
  tbody.innerHTML = data.models.map(m => `
    <tr>
      <td><strong>${esc(m.model)}</strong></td>
      <td class="num">${m.rooms_participated}</td>
      <td class="num">${m.reviewed_claims}</td>
      <td class="num">${m.retracted_claims}</td>
      <td class="num"><strong>${m.rejection_rate}%</strong></td>
      <td class="num">${m.refined_only_claims}</td>
      <td class="num">${m.blind_convergence_hits}</td>
      <td class="num">${m.live_repro_groundings}</td>
      <td class="num">${m.challenges_upheld}/${m.challenges_issued}</td>
      <td class="num">${m.over_engineering_flagged}</td>
      <td class="num">${m.clean_override_misses}/${m.clean_overrides}</td>
    </tr>
  `).join("");
}

document.querySelectorAll(".tab-btn").forEach(btn => {
  btn.onclick = () => {
    STATE.view = btn.dataset.view;
    document.querySelectorAll(".tab-btn").forEach(b => b.classList.toggle("active", b === btn));
    document.getElementById("boardView").classList.toggle("hidden", STATE.view !== "board");
    document.getElementById("statsView").classList.toggle("hidden", STATE.view !== "stats");
    renderPickerSummary();
    if (STATE.view === "stats") loadStats();
  };
});
document.getElementById("refreshStatsBtn").onclick = loadStats;

initTheme();
fetchRooms();
</script>
</body>
</html>
"""
