"""Self-contained zero-dependency HTML/CSS/JS Live Blackboard Web UI ("审议竞技场")."""

from __future__ import annotations

UI_HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover" />
<title>审议竞技场 · Deliberation Room</title>
<style>
  :root {
    --bg: #0b0d13;
    --bg2: #10131c;
    --card: #161a26;
    --card2: #1d2231;
    --line: #2a3044;
    --line2: #353c54;
    --fg: #eef0f6;
    --mut: #8d95ab;
    --dim: #5d6479;
    --s0: #8b9bff; --s1: #ff7d9c; --s2: #3fe0b8; --s3: #ffb547; --s4: #c99bff; --s5: #5ec8ff;
    --p0: #ff5d6c; --p1: #ffb547; --p2: #58b4ff;
    --ok: #3ddc97; --warn: #ffb547; --bad: #ff5d6c; --info: #58b4ff; --gold: #ffd166;
    --ink: #0b0d13;
    --shadow: 0 16px 40px rgba(0, 0, 0, .42);
    --glow-a: rgba(139, 155, 255, .13);
    --glow-b: rgba(63, 224, 184, .08);
    --sans: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Hiragino Sans GB", "Noto Sans SC", "Microsoft YaHei", sans-serif;
    --mono: ui-monospace, SFMono-Regular, "JetBrains Mono", Menlo, Consolas, monospace;
    color-scheme: dark;
  }
  :root[data-theme="light"] {
    --bg: #f3f4f8;
    --bg2: #eceef4;
    --card: #ffffff;
    --card2: #f5f6fa;
    --line: #dfe3ec;
    --line2: #cdd3e0;
    --fg: #141822;
    --mut: #5c6579;
    --dim: #9aa1b2;
    --s0: #4f5fe0; --s1: #e0436c; --s2: #0fa37f; --s3: #c97c00; --s4: #8a4fe0; --s5: #1f8fd6;
    --p0: #e5384a; --p1: #d98a0b; --p2: #2b88d8;
    --ok: #14a06a; --warn: #c97c00; --bad: #e5384a; --info: #1f8fd6; --gold: #c18c00;
    --ink: #ffffff;
    --shadow: 0 16px 40px rgba(20, 24, 34, .14);
    --glow-a: rgba(79, 95, 224, .10);
    --glow-b: rgba(15, 163, 127, .07);
    color-scheme: light;
  }
  *, *::before, *::after { box-sizing: border-box; }
  html, body { margin: 0; padding: 0; }
  body {
    background:
      radial-gradient(1200px 520px at 15% -12%, var(--glow-a), transparent 60%),
      radial-gradient(900px 420px at 100% 0%, var(--glow-b), transparent 60%),
      var(--bg);
    background-attachment: fixed;
    color: var(--fg);
    font: 14px/1.55 var(--sans);
    -webkit-font-smoothing: antialiased;
  }
  button, input { font: inherit; color: inherit; }
  button { cursor: pointer; }
  button:focus-visible, input:focus-visible, [tabindex]:focus-visible { outline: 2px solid var(--s0); outline-offset: 2px; }
  code, .mono { font-family: var(--mono); }
  .mut { color: var(--mut); }
  .hidden { display: none !important; }
  .wrap { max-width: 1340px; margin: 0 auto; padding: 16px 24px 28px; }

  /* ---------- top bar ---------- */
  .top { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
  .logo { display: flex; align-items: center; gap: 10px; flex-shrink: 0; }
  .logo-mark { width: 34px; height: 34px; border-radius: 10px; display: grid; place-items: center; font-size: 17px; color: #0b0d13;
    background: linear-gradient(135deg, var(--s0), var(--s2)); box-shadow: 0 6px 18px rgba(139, 155, 255, .35); }
  .logo-text b { display: block; font-size: 16px; font-weight: 800; letter-spacing: .5px; line-height: 1.15; }
  .logo-text span { display: block; font-size: 10.5px; color: var(--mut); letter-spacing: 1.4px; text-transform: uppercase; }
  .room-pick { position: relative; flex: 1; min-width: 220px; }
  .room-btn { width: 100%; display: flex; align-items: center; gap: 10px; background: var(--card); border: 1px solid var(--line);
    border-radius: 12px; padding: 8px 12px; text-align: left; }
  .room-btn:hover { border-color: var(--line2); }
  .room-btn b { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; min-width: 0; flex: 1; }
  .room-menu { position: absolute; top: calc(100% + 6px); left: 0; right: 0; z-index: 30; background: var(--card); border: 1px solid var(--line);
    border-radius: 14px; box-shadow: var(--shadow); padding: 6px; max-height: 420px; overflow: auto; }
  .room-opt { width: 100%; display: flex; align-items: center; gap: 10px; padding: 9px 10px; border-radius: 10px; border: none; background: transparent; text-align: left; }
  .room-opt:hover, .room-opt.on { background: var(--card2); }
  .room-opt .ro-main { flex: 1; min-width: 0; }
  .room-opt .ro-main b { display: block; font-size: 13px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .room-opt .ro-main span { font-size: 11px; color: var(--mut); font-family: var(--mono); }
  .ro-icon { width: 30px; height: 30px; border-radius: 9px; display: grid; place-items: center; background: var(--bg2); flex-shrink: 0; }
  .seg { display: inline-flex; background: var(--card); border: 1px solid var(--line); border-radius: 999px; padding: 3px; gap: 2px; }
  .seg button { border: none; background: transparent; border-radius: 999px; padding: 4px 11px; font-size: 12.5px; color: var(--mut); }
  .seg button.on { background: var(--fg); color: var(--bg); font-weight: 700; }
  .chipbtn { border: 1px solid var(--line); background: var(--card); border-radius: 999px; padding: 6px 12px; font-size: 12.5px;
    display: inline-flex; gap: 6px; align-items: center; white-space: nowrap; }
  .chipbtn:hover { border-color: var(--line2); }
  .chipbtn.on { border-color: color-mix(in srgb, var(--gold) 65%, transparent); color: var(--gold); box-shadow: 0 0 0 3px color-mix(in srgb, var(--gold) 14%, transparent); }
  .chipbtn:disabled { cursor: default; opacity: .85; }
  .chipbtn.icon { width: 34px; justify-content: center; padding: 6px 0; }

  /* ---------- quest bar ---------- */
  .quest-row { display: flex; align-items: center; gap: 16px; margin: 18px 0 14px; }
  .quest { flex: 1; display: grid; grid-template-columns: repeat(3, 1fr); }
  .q { position: relative; display: flex; align-items: center; gap: 11px; padding: 6px 0; }
  .q .orb { width: 40px; height: 40px; border-radius: 50%; display: grid; place-items: center; font-size: 17px; background: var(--card);
    border: 2px solid var(--line); flex-shrink: 0; z-index: 1; transition: .3s; }
  .q.done .orb { border-color: var(--ok); background: color-mix(in srgb, var(--ok) 16%, var(--card)); }
  .q.now .orb { border-color: var(--gold); animation: orbPulse 2.4s infinite; }
  .q::after { content: ""; flex: 1; min-width: 16px; height: 2px; margin: 0 14px 0 2px; border-radius: 2px; background: var(--line); }
  .q.done::after { background: var(--ok); }
  .q:last-child::after { display: none; }
  .q .t { white-space: nowrap; }
  .q .t b { display: block; font-size: 13.5px; line-height: 1.3; }
  .q .t span { font-size: 11.5px; color: var(--mut); }
  @keyframes orbPulse {
    0%, 100% { box-shadow: 0 0 0 5px color-mix(in srgb, var(--gold) 12%, transparent), 0 0 20px color-mix(in srgb, var(--gold) 30%, transparent); }
    50% { box-shadow: 0 0 0 10px color-mix(in srgb, var(--gold) 4%, transparent), 0 0 30px color-mix(in srgb, var(--gold) 45%, transparent); }
  }
  .live { display: inline-flex; align-items: center; gap: 7px; font-size: 12px; font-family: var(--mono); color: var(--mut);
    border: 1px solid var(--line); background: var(--card); border-radius: 999px; padding: 5px 11px; white-space: nowrap; }
  .live .dot { width: 7px; height: 7px; border-radius: 50%; background: var(--dim); }
  .live.on .dot { background: var(--ok); box-shadow: 0 0 0 0 var(--ok); animation: ping 1.8s infinite; }
  .live.err .dot { background: var(--bad); }
  @keyframes ping { 0% { box-shadow: 0 0 0 0 color-mix(in srgb, var(--ok) 60%, transparent); } 100% { box-shadow: 0 0 0 9px transparent; } }

  /* ---------- panels / hero ---------- */
  .panel { background: linear-gradient(180deg, var(--card), color-mix(in srgb, var(--card) 70%, var(--bg2))); border: 1px solid var(--line);
    border-radius: 18px; padding: 16px 18px; position: relative; overflow: hidden; min-width: 0; }
  .panel h3 { margin: 0 0 8px; font-size: 12.5px; color: var(--mut); font-weight: 650; letter-spacing: .4px; display: flex; align-items: center; gap: 6px; }
  .hero { display: grid; grid-template-columns: minmax(290px, 360px) minmax(0, 1fr) minmax(270px, 340px); gap: 14px; }
  .status-card { display: flex; flex-direction: column; justify-content: center; gap: 12px; }
  .status-main { display: flex; align-items: center; gap: 16px; }
  .medal { --mc: var(--warn); width: 92px; height: 92px; border-radius: 50%; flex-shrink: 0; position: relative; padding: 4px;
    background: conic-gradient(from 210deg, var(--mc), color-mix(in srgb, var(--mc) 25%, transparent), var(--mc), color-mix(in srgb, var(--mc) 15%, transparent), var(--mc)); }
  .medal > div { width: 100%; height: 100%; border-radius: 50%; background: var(--card); display: grid; place-content: center; text-align: center;
    font-weight: 900; font-size: 12px; line-height: 1.15; color: var(--mc); }
  .medal > div em { display: block; font-style: normal; font-size: 27px; line-height: 1.1; }
  .medal::after { content: ""; position: absolute; inset: 0; border-radius: 50%; pointer-events: none;
    background: linear-gradient(115deg, transparent 35%, rgba(255, 255, 255, .38) 50%, transparent 65%); background-size: 260% 100%;
    animation: shine 3.6s infinite; mix-blend-mode: overlay; }
  @keyframes shine { 0% { background-position: 150% 0; } 60%, 100% { background-position: -60% 0; } }
  .status-main h2 { margin: 0 0 3px; font-size: 21px; letter-spacing: .8px; line-height: 1.2; }
  .status-main p { margin: 0; font-size: 12.5px; color: var(--mut); }
  .btn-row { display: flex; gap: 8px; flex-wrap: wrap; }
  .btn { border: 1px solid var(--line); background: var(--card2); border-radius: 10px; padding: 6px 12px; font-size: 12.5px; font-weight: 600; }
  .btn:hover { border-color: var(--line2); }
  .btn.primary { border-color: transparent; background: linear-gradient(135deg, var(--gold), #ff9f43); color: #1a1205; }
  .ring-svg { display: block; }

  .room-title { font-size: 16px; font-weight: 750; margin: 0; line-height: 1.4; }
  .meta-row { display: flex; gap: 6px; flex-wrap: wrap; align-items: center; margin: 6px 0 0; }
  .pill { font-size: 11px; border: 1px solid var(--line); border-radius: 999px; padding: 1px 8px; color: var(--mut); white-space: nowrap; background: var(--bg2); }
  .pill.ok { color: var(--ok); border-color: color-mix(in srgb, var(--ok) 40%, var(--line)); }
  .pill.info { color: var(--info); border-color: color-mix(in srgb, var(--info) 40%, var(--line)); }
  .topic { margin-top: 8px; font-size: 12.5px; color: var(--mut); white-space: pre-wrap; }
  .topic.clamp { display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
  .linkbtn { border: none; background: none; padding: 0; color: var(--s0); font-size: 12px; font-weight: 600; }
  .scope { margin-top: 10px; display: grid; gap: 6px; font-size: 12.5px; padding: 10px 12px; border-radius: 12px; background: var(--bg2); border: 1px dashed var(--line); }
  .kpis { display: grid; grid-template-columns: repeat(4, 1fr); gap: 10px; margin-top: 12px; }
  .kpi { background: var(--card2); border: 1px solid var(--line); border-radius: 14px; padding: 10px 12px; min-width: 0; }
  .kpi b { font-size: 25px; font-weight: 800; display: block; line-height: 1.1; font-variant-numeric: tabular-nums; }
  .kpi span { font-size: 11.5px; color: var(--mut); white-space: nowrap; }

  .podium { display: flex; align-items: flex-end; gap: 8px; margin-top: 8px; }
  .pod { flex: 1; min-width: 0; display: flex; flex-direction: column; align-items: center; gap: 5px; border: none; background: none; padding: 0; }
  .pod .md { font-size: 20px; line-height: 1; }
  .pod .lbl { font-size: 11px; text-align: center; color: var(--mut); display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical;
    overflow: hidden; line-height: 1.3; min-height: 2.6em; }
  .pod .bar { width: 100%; border-radius: 10px 10px 4px 4px; display: flex; flex-direction: column; align-items: center; padding-top: 6px;
    font-weight: 800; font-family: var(--mono); font-size: 12px; color: #1a1205; transition: transform .18s; }
  .pod .bar small { font-size: 10px; opacity: .7; font-weight: 700; }
  .pod:hover .bar { transform: translateY(-3px); }

  .statbar { display: flex; height: 12px; border-radius: 99px; overflow: hidden; background: var(--bg2); margin: 10px 0 10px; }
  .statbar i { display: block; height: 100%; transition: width .5s; }
  .legend { display: grid; grid-template-columns: 1fr 1fr; gap: 6px 12px; font-size: 12px; }
  .legend span { display: flex; align-items: center; gap: 6px; color: var(--mut); }
  .legend span b { color: var(--fg); margin-left: auto; font-variant-numeric: tabular-nums; }
  .legend i { width: 8px; height: 8px; border-radius: 3px; flex-shrink: 0; }
  .lastblow { margin-top: 12px; padding-top: 10px; border-top: 1px dashed var(--line); font-size: 12px; }

  /* ---------- section headers ---------- */
  .sect { display: flex; align-items: baseline; justify-content: space-between; gap: 12px; margin: 24px 0 10px; flex-wrap: wrap; }
  .sect h2 { margin: 0; font-size: 15px; letter-spacing: .4px; display: flex; align-items: center; gap: 8px; }
  .sect .hint { font-size: 12px; color: var(--mut); }

  /* ---------- fighters ---------- */
  .fighters { display: grid; grid-template-columns: repeat(auto-fit, minmax(270px, 1fr)); gap: 14px; }
  .fighter { --c: var(--s0); border: 1px solid var(--line); border-radius: 18px; padding: 14px 16px; position: relative; min-width: 0; display: flex; flex-direction: column;
    background: radial-gradient(280px 130px at 0% 0%, color-mix(in srgb, var(--c) 20%, transparent), transparent 70%), var(--card); }
  .fighter.waiting { border-style: dashed; }
  .f-head { display: flex; gap: 12px; align-items: center; padding-right: 86px; }
  .ava { width: 46px; height: 46px; border-radius: 14px; display: grid; place-items: center; font-weight: 900; font-size: 19px; color: #0b0d13;
    background: var(--c, var(--dim)); box-shadow: 0 6px 18px color-mix(in srgb, var(--c, var(--dim)) 40%, transparent); flex-shrink: 0; }
  .ava.sm { width: 24px; height: 24px; border-radius: 7px; font-size: 11.5px; box-shadow: none; }
  .ava.xs { width: 20px; height: 20px; border-radius: 6px; font-size: 10.5px; box-shadow: none; }
  .f-name { font-weight: 800; font-size: 15px; line-height: 1.25; display: flex; gap: 6px; align-items: center; flex-wrap: wrap; min-width: 0; }
  .f-model { font-size: 12px; color: var(--mut); font-family: var(--mono); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .stance { position: absolute; top: 13px; right: 14px; font-size: 11.5px; border: 1px solid var(--line); border-radius: 999px; padding: 2px 9px; background: var(--bg2); white-space: nowrap; }
  .f-role { font-size: 11.5px; color: var(--mut); margin-top: 8px; display: -webkit-box; -webkit-line-clamp: 1; -webkit-box-orient: vertical; overflow: hidden; }
  .rating { margin-top: 10px; display: flex; align-items: center; gap: 10px; }
  .rating .track { flex: 1; height: 8px; border-radius: 99px; background: var(--bg2); overflow: hidden; position: relative; }
  .rating .fill { position: absolute; inset: 0 auto 0 0; border-radius: 99px; background: linear-gradient(90deg, color-mix(in srgb, var(--c) 55%, transparent), var(--c)); transition: width .6s; }
  .rating .ghost { position: absolute; top: 0; bottom: 0; width: 2px; background: var(--fg); opacity: .45; }
  .rating b { font-family: var(--mono); font-size: 12.5px; white-space: nowrap; }
  .fstats { display: flex; gap: 14px; margin-top: 9px; font-size: 12px; color: var(--mut); flex-wrap: wrap; }
  .fstats b { color: var(--fg); font-size: 14px; margin-right: 3px; font-variant-numeric: tabular-nums; }
  .badges { display: flex; gap: 6px; flex-wrap: wrap; margin: 10px 0; }
  .badge { font-size: 11px; padding: 2px 8px; border-radius: 8px; background: var(--bg2); border: 1px solid var(--line); display: inline-flex; gap: 4px; align-items: center; white-space: nowrap; }
  .badge.gold { border-color: color-mix(in srgb, var(--gold) 50%, var(--line)); color: var(--gold); }
  .badge.ok { border-color: color-mix(in srgb, var(--ok) 45%, var(--line)); color: var(--ok); }
  .badge.bad { border-color: color-mix(in srgb, var(--bad) 45%, var(--line)); color: var(--bad); }
  .eff { font-size: 10.5px; font-family: var(--mono); padding: 0 6px; border-radius: 6px; border: 1px solid var(--line); color: var(--mut); font-weight: 600; }
  .eff.max { color: var(--s4); border-color: color-mix(in srgb, var(--s4) 45%, var(--line)); }
  .eff.xhigh { color: var(--s0); border-color: color-mix(in srgb, var(--s0) 45%, var(--line)); }
  .eff.high { color: var(--info); border-color: color-mix(in srgb, var(--info) 45%, var(--line)); }
  .eff.medium { color: var(--warn); border-color: color-mix(in srgb, var(--warn) 45%, var(--line)); }
  .summary { margin-top: auto; font-size: 12px; color: var(--mut); background: var(--bg2); border-radius: 10px; padding: 8px 10px; cursor: pointer; border: 1px solid transparent; }
  .summary:hover { border-color: var(--line); }
  .summary.clamp { display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
  .searching { display: inline-flex; gap: 3px; }
  .searching i { width: 5px; height: 5px; border-radius: 50%; background: var(--mut); animation: bounce 1.2s infinite; }
  .searching i:nth-child(2) { animation-delay: .15s; } .searching i:nth-child(3) { animation-delay: .3s; }
  @keyframes bounce { 0%, 80%, 100% { transform: translateY(0); opacity: .4; } 40% { transform: translateY(-4px); opacity: 1; } }

  /* ---------- vault (blind sealed) ---------- */
  .vault { text-align: center; padding: 34px 20px; }
  .envelopes { display: flex; justify-content: center; gap: 18px; flex-wrap: wrap; margin: 18px 0 16px; }
  .env { width: 116px; height: 80px; border-radius: 10px; position: relative; background: var(--card2); border: 1.5px dashed var(--line2);
    display: grid; place-items: center; color: var(--mut); font-size: 12px; transition: .4s; }
  .env.sealed { border-style: solid; border-color: color-mix(in srgb, var(--c) 55%, var(--line));
    background: linear-gradient(160deg, color-mix(in srgb, var(--c) 18%, var(--card2)), var(--card2)); animation: sealIn .6s both; }
  .env.sealed::before { content: ""; position: absolute; inset: 0; border-radius: 9px;
    background: linear-gradient(to bottom right, transparent 49%, color-mix(in srgb, var(--c) 35%, transparent) 50%, transparent 51%),
                linear-gradient(to bottom left, transparent 49%, color-mix(in srgb, var(--c) 35%, transparent) 50%, transparent 51%);
    background-size: 100% 60%; background-repeat: no-repeat; }
  .env .wax { width: 30px; height: 30px; border-radius: 50%; background: var(--c); color: #0b0d13; font-weight: 900; display: grid; place-items: center;
    position: relative; z-index: 1; box-shadow: 0 4px 12px color-mix(in srgb, var(--c) 50%, transparent); }
  .env .who { position: absolute; bottom: -22px; left: 0; right: 0; font-size: 11.5px; color: var(--mut); }
  @keyframes sealIn { from { transform: scale(.85) rotate(-4deg); opacity: .3; } }

  /* ---------- deck ---------- */
  .main { display: grid; grid-template-columns: minmax(0, 1fr) 320px; gap: 16px; align-items: start; }
  .filters { display: flex; gap: 6px; flex-wrap: wrap; align-items: center; }
  .f { border: 1px solid var(--line); background: var(--card); border-radius: 999px; padding: 5px 12px; font-size: 12.5px; white-space: nowrap; }
  .f:hover { border-color: var(--line2); }
  .f.on { background: var(--fg); color: var(--bg); border-color: var(--fg); font-weight: 650; }
  .f small { opacity: .6; margin-left: 4px; font-variant-numeric: tabular-nums; }
  .f.alert:not(.on) { border-color: color-mix(in srgb, var(--bad) 50%, var(--line)); color: var(--bad); }
  .filters .spacer { flex: 1; }
  .deck { display: grid; grid-template-columns: repeat(auto-fill, minmax(236px, 1fr)); gap: 12px; margin-top: 12px; }
  .card { --r: var(--p2); position: relative; border-radius: 16px; padding: 13px 14px 12px; background: var(--card); text-align: left;
    border: 1px solid color-mix(in srgb, var(--r) 30%, var(--line)); display: flex; flex-direction: column; gap: 8px; min-height: 142px; min-width: 0;
    transition: transform .18s, box-shadow .18s, border-color .18s; }
  .card:hover { transform: translateY(-3px); box-shadow: var(--shadow), 0 0 0 1px var(--r); }
  .card::before { content: ""; position: absolute; inset: 0 0 auto 0; height: 3px; border-radius: 16px 16px 0 0; background: var(--r); }
  .card.P0 { --r: var(--p0); box-shadow: 0 0 0 1px color-mix(in srgb, var(--p0) 35%, transparent), 0 0 24px color-mix(in srgb, var(--p0) 18%, transparent); }
  .card.P1 { --r: var(--p1); }
  .card.ghost { opacity: .5; filter: saturate(.4); }
  .card.dealt { animation: deal .5s both; }
  .card.picked { background: linear-gradient(180deg, var(--card), color-mix(in srgb, var(--pc) 8%, var(--card))); }
  @keyframes deal { from { opacity: 0; transform: translateY(14px) rotate(-1.5deg) scale(.96); } }
  .c-row { display: flex; align-items: center; gap: 7px; min-width: 0; }
  .gem { font-size: 11px; font-weight: 800; padding: 1px 7px; border-radius: 7px; background: color-mix(in srgb, var(--r) 18%, transparent); color: var(--r); font-family: var(--mono); white-space: nowrap; }
  .cid { font-family: var(--mono); font-size: 11.5px; color: var(--dim); }
  .stamp { margin-left: auto; font-size: 10.5px; font-weight: 900; letter-spacing: 1px; padding: 1px 7px; border: 1.5px solid currentColor;
    border-radius: 6px; transform: rotate(5deg); white-space: nowrap; }
  .stamp.thunk { animation: thunk .55s both; }
  @keyframes thunk { 0% { transform: rotate(5deg) scale(2.2); opacity: 0; } 60% { transform: rotate(5deg) scale(.92); opacity: 1; } 100% { transform: rotate(5deg) scale(1); } }
  .st-verified { color: var(--ok); } .st-tradeoff { color: var(--warn); } .st-open { color: var(--info); }
  .st-contested, .st-stalemate { color: var(--bad); }
  .st-contested { animation: shake 2s infinite; }
  .st-retracted, .st-merged { color: var(--dim); }
  @keyframes shake { 0%, 88%, 100% { transform: rotate(5deg); } 92% { transform: rotate(-2deg); } 96% { transform: rotate(9deg); } }
  .c-title { font-weight: 650; font-size: 13.5px; line-height: 1.42; display: -webkit-box; -webkit-line-clamp: 3; -webkit-box-orient: vertical; overflow: hidden; }
  .c-foot { margin-top: auto; display: flex; align-items: center; gap: 8px; font-size: 11.5px; color: var(--mut); }
  .c-foot .grow { flex: 1; }
  .pips { display: inline-flex; gap: 3px; align-items: center; }
  .pip { width: 8px; height: 8px; border-radius: 50%; background: var(--line2); }
  .pip.on { background: var(--ok); box-shadow: 0 0 6px color-mix(in srgb, var(--ok) 55%, transparent); }
  .dchip { font-size: 10.5px; font-weight: 800; padding: 1px 7px; border-radius: 6px; white-space: nowrap; }
  .d-adopt { background: var(--ok); color: var(--ink); } .d-modify { background: var(--s0); color: var(--ink); }
  .d-defer { background: var(--dim); color: #fff; } .d-reject { background: var(--bad); color: #fff; }
  .more { margin-top: 12px; border: 1px dashed var(--line); border-radius: 12px; padding: 10px; text-align: center; color: var(--mut); font-size: 12.5px; background: transparent; width: 100%; }
  .more:hover { border-color: var(--line2); color: var(--fg); }
  .empty { padding: 40px 20px; text-align: center; color: var(--mut); border: 1px dashed var(--line); border-radius: 16px; grid-column: 1 / -1; }
  .empty em { display: block; font-style: normal; font-size: 30px; margin-bottom: 6px; }

  /* ---------- combat log ---------- */
  .log { position: sticky; top: 14px; }
  .log .panel { padding: 14px 14px 8px; }
  .log-list { max-height: calc(100vh - 120px); overflow: auto; margin: 0 -4px; padding: 0 4px; }
  .ev { display: flex; gap: 10px; padding: 9px 0; border-bottom: 1px dashed var(--line); }
  .ev:last-child { border-bottom: none; }
  .ev.flash { animation: flash 1.6s ease-out; }
  @keyframes flash { 0% { background: color-mix(in srgb, var(--gold) 22%, transparent); } 100% { background: transparent; } }
  .ev-what { font-size: 12.5px; display: flex; align-items: center; gap: 5px; flex-wrap: wrap; }
  .ev-note { font-size: 11.5px; color: var(--mut); display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; margin-top: 1px; }
  .act { font-size: 10.5px; font-weight: 800; padding: 0 6px; border-radius: 5px; white-space: nowrap; line-height: 1.6; }
  .a-VERIFY { background: color-mix(in srgb, var(--ok) 18%, transparent); color: var(--ok); }
  .a-CHALLENGE { background: color-mix(in srgb, var(--bad) 18%, transparent); color: var(--bad); }
  .a-REFINE, .a-MARK_TRADEOFF { background: color-mix(in srgb, var(--warn) 18%, transparent); color: var(--warn); }
  .a-MERGE_INTO, .a-CONCEDE, .a-ADD { background: color-mix(in srgb, var(--s0) 18%, transparent); color: var(--s0); }
  .clink { font-family: var(--mono); font-size: 12px; border: none; background: none; padding: 0; color: var(--fg); text-decoration: underline dotted; text-underline-offset: 3px; }
  .clink:hover { color: var(--gold); }

  /* ---------- aftermath ---------- */
  .after { display: grid; grid-template-columns: minmax(0, 1.4fr) minmax(0, 1fr); gap: 14px; align-items: start; }
  .borda-row { display: grid; grid-template-columns: 26px minmax(0, 1fr) auto; gap: 10px; align-items: center; padding: 7px 0; border: none; background: none; text-align: left; width: 100%; }
  .borda-row:hover .b-title { color: var(--gold); }
  .b-rank { font-family: var(--mono); font-weight: 800; color: var(--dim); text-align: center; }
  .b-title { font-size: 12.5px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .b-track { height: 6px; border-radius: 99px; background: var(--bg2); position: relative; margin-top: 4px; overflow: hidden; }
  .b-all { position: absolute; inset: 0 auto 0 0; background: color-mix(in srgb, var(--gold) 28%, transparent); border-radius: 99px; }
  .b-peer { position: absolute; inset: 0 auto 0 0; background: var(--gold); border-radius: 99px; }
  .b-pts { font-family: var(--mono); font-size: 12px; text-align: right; white-space: nowrap; }
  .tiles { display: grid; grid-template-columns: repeat(3, 1fr); gap: 10px; }
  .tile { border-radius: 14px; padding: 12px; background: var(--card2); border: 1px solid var(--line); text-align: center; }
  .tile em { font-style: normal; font-size: 20px; display: block; }
  .tile b { font-size: 22px; font-weight: 800; display: block; line-height: 1.2; font-variant-numeric: tabular-nums; }
  .tile span { font-size: 11px; color: var(--mut); }
  .tile.zero { opacity: .55; }

  /* ---------- drawer ---------- */
  .scrim { position: fixed; inset: 0; background: rgba(5, 6, 10, .5); backdrop-filter: blur(3px); opacity: 0; pointer-events: none; transition: opacity .2s; z-index: 40; }
  .scrim.on { opacity: 1; pointer-events: auto; }
  .drawer { --r: var(--p2); position: fixed; top: 0; right: 0; bottom: 0; width: min(580px, 100%); background: var(--bg2); border-left: 1px solid var(--line);
    z-index: 41; transform: translateX(105%); transition: transform .3s cubic-bezier(.2, .8, .2, 1); display: flex; flex-direction: column; box-shadow: var(--shadow); }
  .drawer.on { transform: none; }
  .d-head { padding: calc(18px + env(safe-area-inset-top, 0px)) 20px 14px; border-bottom: 1px solid var(--line); position: relative; }
  .d-head::before { content: ""; position: absolute; left: 0; right: 0; top: 0; height: 4px; background: var(--r); }
  .d-head h2 { margin: 10px 0 0; font-size: 18px; line-height: 1.4; }
  .d-nav { display: flex; gap: 6px; position: absolute; top: calc(14px + env(safe-area-inset-top, 0px)); right: 14px; }
  .d-nav button { border: 1px solid var(--line); background: var(--card); border-radius: 10px; width: 32px; height: 32px; display: grid; place-items: center; }
  .d-nav button:disabled { opacity: .35; cursor: default; }
  .d-tags { display: flex; gap: 6px; align-items: center; flex-wrap: wrap; padding-right: 120px; }
  .d-tags .stamp { margin-left: 0; }
  .d-meta { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; margin-top: 10px; font-size: 12px; color: var(--mut); }
  .d-body { padding: 16px 20px 24px; overflow: auto; flex: 1; display: flex; flex-direction: column; gap: 20px; overscroll-behavior: contain; }
  .d-body h4 { margin: 0 0 8px; font-size: 12px; color: var(--mut); letter-spacing: .6px; font-weight: 700; }
  .d-body p { margin: 0; font-size: 13.5px; white-space: pre-wrap; }
  .orig-sub { margin-top: 4px; font-size: 12px; color: var(--dim); white-space: pre-wrap; }
  .orig-inline { color: var(--dim); font-size: .92em; }
  .evi { display: flex; gap: 8px; align-items: flex-start; font-size: 12.5px; padding: 8px 10px; border-radius: 10px; background: var(--card); border: 1px solid var(--line); margin-bottom: 6px; }
  .evi code { font-size: 11.5px; word-break: break-all; color: var(--fg); }
  .evi .ed { color: var(--mut); font-size: 12px; margin-top: 2px; }
  .tier { font-size: 10px; font-weight: 800; padding: 1px 6px; border-radius: 5px; flex-shrink: 0; white-space: nowrap; letter-spacing: .3px; }
  .t-live_repro { background: color-mix(in srgb, var(--ok) 20%, transparent); color: var(--ok); }
  .t-mock_test { background: color-mix(in srgb, var(--s0) 20%, transparent); color: var(--s0); }
  .t-static { background: var(--card2); color: var(--mut); }
  .opt { padding: 9px 11px; border-radius: 10px; background: var(--card); border: 1px solid var(--line); margin-bottom: 6px; font-size: 12.5px; }
  .opt.rec { border-color: color-mix(in srgb, var(--gold) 50%, var(--line)); }
  .opt .pc { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; margin-top: 4px; color: var(--mut); font-size: 12px; }
  .votes { display: flex; gap: 4px; align-items: center; margin-top: 6px; flex-wrap: wrap; font-size: 11.5px; color: var(--mut); }
  .bubble { display: flex; gap: 10px; margin-bottom: 10px; }
  .bubble .bd { flex: 1; min-width: 0; background: var(--card); border: 1px solid var(--line); border-radius: 4px 14px 14px 14px; padding: 8px 11px; font-size: 12.5px; }
  .bubble.CHALLENGE .bd { border-color: color-mix(in srgb, var(--bad) 40%, var(--line)); }
  .bubble.VERIFY .bd { border-color: color-mix(in srgb, var(--ok) 35%, var(--line)); }
  .bubble .hd { display: flex; gap: 6px; align-items: center; margin-bottom: 3px; font-size: 11.5px; color: var(--mut); flex-wrap: wrap; }
  .bubble .hd b { color: var(--fg); }
  .act-evi-list { margin-top: 7px; display: flex; flex-direction: column; gap: 5px; }
  .act-evi { display: flex; gap: 7px; align-items: flex-start; padding: 6px 8px; border-radius: 8px; background: var(--bg2); border: 1px dashed var(--line); font-size: 11.5px; }
  .act-evi code { font-size: 11px; word-break: break-all; color: var(--fg); }
  .act-evi .ed { color: var(--mut); margin-top: 2px; }
  .vote-notes { margin-top: 8px; display: flex; flex-direction: column; gap: 6px; }
  .vote-note { display: flex; gap: 8px; align-items: flex-start; padding: 7px 9px; border-radius: 9px; background: var(--card); border: 1px dashed var(--line); font-size: 12px; }
  .vote-note .vn-body { flex: 1; min-width: 0; }
  .adr-box { margin-top: 14px; }
  .adr-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; }
  .adr-pre { margin: 10px 0 0; padding: 14px; border-radius: 12px; background: var(--bg2); border: 1px solid var(--line); font: 12px/1.55 var(--mono); white-space: pre-wrap; word-break: break-word; max-height: 460px; overflow: auto; }
  .d-foot { padding: 14px 20px calc(14px + env(safe-area-inset-bottom, 0px)); border-top: 1px solid var(--line); background: var(--card); }
  .d-foot.inactive { color: var(--mut); font-size: 12.5px; text-align: center; }
  .d-foot .lbl { font-size: 12px; color: var(--mut); margin-bottom: 8px; display: flex; justify-content: space-between; gap: 8px; }
  .choices { display: grid; grid-template-columns: repeat(4, 1fr); gap: 8px; }
  .ch { border: 1.5px solid var(--line); background: var(--bg2); border-radius: 12px; padding: 9px 4px; font-weight: 700; font-size: 13px;
    display: flex; flex-direction: column; align-items: center; gap: 1px; transition: transform .15s, border-color .15s, background .15s; }
  .ch em { font-style: normal; font-size: 17px; line-height: 1.2; }
  .ch kbd { font-size: 9.5px; color: var(--dim); font-family: var(--mono); }
  .ch:hover { transform: translateY(-2px); border-color: var(--line2); }
  .ch.on.adopt { border-color: var(--ok); background: color-mix(in srgb, var(--ok) 15%, var(--bg2)); }
  .ch.on.modify { border-color: var(--s0); background: color-mix(in srgb, var(--s0) 15%, var(--bg2)); }
  .ch.on.defer { border-color: var(--dim); background: color-mix(in srgb, var(--dim) 20%, var(--bg2)); }
  .ch.on.reject { border-color: var(--bad); background: color-mix(in srgb, var(--bad) 15%, var(--bg2)); }
  .note-in { width: 100%; margin-top: 10px; border: 1px solid var(--line); background: var(--bg2); border-radius: 10px; padding: 8px 11px; font-size: 12.5px; }

  /* ---------- tray ---------- */
  .tray { position: sticky; bottom: calc(14px + env(safe-area-inset-bottom, 0px)); width: fit-content; max-width: 100%; margin: 26px auto 0; z-index: 20;
    display: flex; align-items: center; gap: 12px; flex-wrap: wrap; background: color-mix(in srgb, var(--card) 92%, transparent); backdrop-filter: blur(12px);
    border: 1px solid var(--line); border-radius: 18px; padding: 9px 12px; box-shadow: var(--shadow); }
  .tray.complete { border-color: color-mix(in srgb, var(--gold) 60%, var(--line)); box-shadow: var(--shadow), 0 0 0 4px color-mix(in srgb, var(--gold) 14%, transparent); }
  .tray .txt { font-size: 12.5px; line-height: 1.35; white-space: nowrap; }
  .tray .txt b { font-size: 13.5px; }
  .tray-summary-in { border: 1px solid var(--line); background: var(--bg2); border-radius: 10px; padding: 6px 10px; font-size: 12px; width: 200px; max-width: 100%; }
  .save-state { font-size: 11px; font-family: var(--mono); color: var(--mut); white-space: nowrap; }
  .save-state.saved { color: var(--ok); }
  .save-state.saving { color: var(--info); }
  .save-state.err { color: var(--bad); }
  .go { border: none; border-radius: 12px; padding: 9px 14px; font-weight: 800; background: linear-gradient(135deg, var(--gold), #ff9f43); color: #1a1205; white-space: nowrap; }
  .go:disabled { opacity: .4; cursor: not-allowed; }
  .ghostbtn { border: none; background: none; color: var(--mut); font-size: 12px; padding: 4px 6px; }
  .ghostbtn:hover { color: var(--fg); }

  /* ---------- leaderboard ---------- */
  .lb-head { display: flex; justify-content: space-between; gap: 14px; flex-wrap: wrap; align-items: flex-start; }
  .lb-head h2 { margin: 0; font-size: 18px; }
  .lb-head p { margin: 4px 0 0; font-size: 12.5px; color: var(--mut); max-width: 760px; }
  .tbl-wrap { overflow-x: auto; margin-top: 14px; }
  table { width: 100%; border-collapse: separate; border-spacing: 0; font-size: 13px; }
  th { text-align: left; font-size: 11.5px; color: var(--mut); font-weight: 650; padding: 10px 12px; border-bottom: 1px solid var(--line); white-space: nowrap; }
  td { padding: 11px 12px; border-bottom: 1px solid var(--line); white-space: nowrap; font-variant-numeric: tabular-nums; }
  th.num, td.num { text-align: right; }
  .model-row.expandable { cursor: pointer; }
  .model-row:hover td { background: color-mix(in srgb, var(--card2) 60%, transparent); }
  .model-cell { display: flex; align-items: center; gap: 10px; }
  .expand-btn { width: 20px; height: 20px; border-radius: 6px; border: 1px solid var(--line); background: var(--bg2); font-size: 12px; line-height: 1; padding: 0; flex-shrink: 0; }
  .expand-btn.expanded { background: var(--fg); color: var(--bg); }
  .expand-spacer { width: 20px; height: 20px; display: inline-block; flex-shrink: 0; }
  .effort-row td { background: var(--bg2); font-size: 12px; color: var(--mut); padding-top: 7px; padding-bottom: 7px; border-bottom: 1px dashed var(--line); }
  .effort-row.effort-last td { border-bottom: 1px solid var(--line); }
  .effort-cell { padding-left: 44px !important; }
  .effort-branch { font-family: var(--mono); color: var(--dim); margin-right: 6px; }
  .crown { color: var(--gold); font-weight: 800; }
  .crown::before { content: "👑 "; font-size: 11px; }
  .rate { display: inline-flex; align-items: center; gap: 8px; justify-content: flex-end; }
  .rate i { width: 54px; height: 6px; border-radius: 99px; background: var(--bg2); position: relative; overflow: hidden; display: inline-block; }
  .rate i::after { content: ""; position: absolute; inset: 0 auto 0 0; width: var(--w); background: var(--bad); border-radius: 99px; }
  .ci-sub { display: block; font-size: 10.5px; font-family: var(--mono); color: var(--dim); margin-top: 2px; }
  .low-sample { font-size: 10px; padding: 1px 6px; border-radius: 6px; border: 1px dashed color-mix(in srgb, var(--warn) 60%, var(--line)); color: var(--warn); background: color-mix(in srgb, var(--warn) 10%, transparent); white-space: nowrap; }

  /* ---------- misc ---------- */
  .toast { position: fixed; top: calc(18px + env(safe-area-inset-top, 0px)); left: 50%; transform: translate(-50%, -90px); background: var(--fg); color: var(--bg);
    padding: 9px 16px; border-radius: 12px; font-weight: 700; font-size: 13px; transition: transform .3s; z-index: 60; box-shadow: var(--shadow); max-width: calc(100% - 32px); }
  .toast.on { transform: translate(-50%, 0); }
  .xp { position: fixed; pointer-events: none; font-weight: 900; color: var(--gold); z-index: 70; animation: xp .9s forwards; font-size: 14px; text-shadow: 0 2px 8px rgba(0,0,0,.4); }
  @keyframes xp { to { transform: translateY(-46px); opacity: 0; } }
  .welcome { text-align: center; padding: 70px 20px; }
  .welcome em { font-style: normal; font-size: 46px; display: block; margin-bottom: 10px; }

  @media (max-width: 1180px) {
    .hero { grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); }
    .hero > :nth-child(2) { grid-column: 1 / -1; grid-row: 1; }
    .main { grid-template-columns: 1fr; }
    .log { position: static; }
    .log-list { max-height: 360px; }
    .after { grid-template-columns: 1fr; }
  }
  @media (max-width: 680px) {
    .wrap { padding: 12px 16px 24px; }
    .hero { grid-template-columns: 1fr; }
    .hero > :nth-child(2) { grid-row: auto; }
    .card { min-height: 0; }
    .deck { grid-template-columns: 1fr; gap: 10px; }
    .kpis { grid-template-columns: repeat(2, 1fr); }
    .quest-row { flex-direction: column; align-items: stretch; gap: 8px; }
    .quest { grid-template-columns: 1fr; gap: 4px; }
    .q::after { display: none; }
    .live { align-self: flex-start; }
    .choices { grid-template-columns: repeat(2, 1fr); }
    .tiles { grid-template-columns: repeat(2, 1fr); }
    .tray { width: auto; }
    .tray .txt span { display: none; }
    .logo-text span { display: none; }
    .room-pick { order: 5; flex-basis: 100%; }
  }
  @media (prefers-reduced-motion: reduce) {
    *, *::before, *::after { animation: none !important; transition: none !important; }
  }
</style>
</head>
<body>
<div class="wrap">
  <header class="top">
    <div class="logo">
      <div class="logo-mark">⚖</div>
      <div class="logo-text"><b>审议竞技场</b><span>Deliberation Room</span></div>
    </div>
    <div class="room-pick" id="roomPick">
      <button class="room-btn" id="roomBtn" aria-haspopup="listbox" aria-expanded="false">
        <span class="mut" style="font-size:12px;">房间</span>
        <b id="roomBtnTitle">加载中…</b>
        <span class="mut mono" style="font-size:11.5px;" id="roomBtnMeta"></span>
        <span class="mut">▾</span>
      </button>
      <div class="room-menu hidden" id="roomMenu" role="listbox"></div>
    </div>
    <div class="seg" id="viewSeg">
      <button class="tab-btn on" data-view="board">🏟 竞技场</button>
      <button class="tab-btn" data-view="stats">🏆 排行榜</button>
    </div>
    <div class="seg hidden" id="langSeg" title="旁路译文显示模式（不影响 Agent 原文讨论）">
      <button data-lang="zh">中文</button>
      <button data-lang="bilingual">双语</button>
      <button data-lang="orig">原文</button>
    </div>
    <button class="chipbtn hidden" id="godBtn"></button>
    <button class="chipbtn icon" id="themeBtn" title="切换深浅色" aria-label="切换深浅色">◐</button>
  </header>

  <!-- ===== Board / Arena ===== -->
  <section id="boardView">
    <div class="panel welcome" id="emptyState" style="margin-top:20px;">
      <em>🏟</em>
      <div style="font-size:16px;font-weight:700;">竞技场空无一人</div>
      <div class="mut" style="margin-top:6px;font-size:13px;">等待 Orchestrator 调用 <code>room_create</code> 开启第一场审议。</div>
    </div>

    <div id="roomContent" class="hidden">
      <div class="quest-row">
        <div class="quest" id="quest"></div>
        <span class="live" id="sseBadge"><span class="dot"></span><span id="sseText">连接中</span></span>
      </div>

      <div class="hero">
        <div class="panel status-card" id="statusCard"></div>
        <div class="panel" id="briefCard"></div>
        <div class="panel" id="sideCard"></div>
      </div>

      <div class="sect"><h2>🎮 参赛选手</h2><span class="hint" id="fightersHint"></span></div>
      <div class="fighters" id="fighters"></div>

      <div id="vault" class="hidden"></div>

      <div id="arena">
        <div class="sect"><h2>🃏 议题卡组</h2><span class="hint">点卡片看证据与交锋 · <span class="mono">← →</span> 翻牌 · <span class="mono">1-4</span> 出牌</span></div>
        <div class="main">
          <div style="min-width:0;">
            <div class="filters" id="filters"></div>
            <div class="deck" id="deck"></div>
            <button class="more hidden" id="moreBtn"></button>
          </div>
          <aside class="log">
            <div class="panel">
              <h3>⚔️ 战斗日志</h3>
              <div class="log-list" id="log"></div>
            </div>
          </aside>
        </div>

        <div id="aftermath" class="hidden">
          <div class="sect"><h2>📈 战后结算</h2><span class="hint">实心 = Peer-Only（禁自投）· 浅色 = 全席位</span></div>
          <div class="after">
            <div class="panel" id="bordaPanel"></div>
            <div class="panel" id="telemetryPanel"></div>
          </div>
          <div class="panel hidden" id="decisionVotesPanel" style="margin-top:14px;"></div>
          <div class="panel adr-box" id="adrPreviewPanel"></div>
        </div>
      </div>

      <div class="tray hidden" id="tray"></div>
    </div>
  </section>

  <!-- ===== Leaderboard ===== -->
  <section id="statsView" class="hidden" style="margin-top:20px;">
    <div class="panel">
      <div class="lb-head">
        <div>
          <h2>🏆 模型排行榜</h2>
          <p>严格口径：仅以<b>经过至少 1 位同行实质核验</b>的 Claim 为分母；仅通过 <code>REFINE</code> 降级不计入否决。同模型 ID 自动整合，点 <code>+</code> 展开不同思考强度。👑 = 该列最佳。</p>
        </div>
        <div class="btn-row">
          <button class="btn hidden" id="toggleAllStatsBtn">＋ 全部展开</button>
          <button class="btn" id="refreshStatsBtn">↻ 刷新</button>
        </div>
      </div>
      <div class="kpis" id="statsHeadline"></div>
      <div class="tbl-wrap">
        <table>
          <thead>
            <tr>
              <th>选手 / 模型</th>
              <th class="num">参房</th>
              <th class="num">已复核</th>
              <th class="num">事实撤回</th>
              <th class="num">否决率</th>
              <th class="num">仅调级</th>
              <th class="num">盲审命中</th>
              <th class="num">Live 实证</th>
              <th class="num">挑战命中</th>
              <th class="num">过度防御点名</th>
              <th class="num">放行漏报</th>
            </tr>
          </thead>
          <tbody id="statsBody"></tbody>
        </table>
      </div>
    </div>
  </section>
</div>

<div class="scrim" id="scrim"></div>
<aside class="drawer" id="drawer" aria-hidden="true"></aside>
<div class="toast" id="toast"></div>

<script>
const _godModeParam = new URLSearchParams(window.location.search).get("god_mode");

function lsGet(k, d) { try { const v = localStorage.getItem(k); return v == null ? d : v; } catch (e) { return d; } }
function lsSet(k, v) { try { localStorage.setItem(k, v); } catch (e) {} }

const STATE = {
  view: "board",
  rooms: [],
  currentRoomId: null,
  snapshot: null,
  godMode: _godModeParam == null ? true : ["1", "true", "yes"].includes(_godModeParam.trim().toLowerCase()),
  langMode: lsGet("delib_lang_mode", "zh"),
  filter: "all",
  track: "all",
  showArchive: false,
  bordaAll: false,
  adrPreviewOpen: false,
  topicOpen: false,
  summaryOpen: new Set(),
  openId: null,
  lastList: [],
  seenClaims: null,
  prevStatus: {},
  seenFeedSeq: null,
  completeToasted: false,
  signoffByRoom: {},
  signoffDirty: false,
  signoffSaveTimer: null,
  signoffStatus: "idle",
  signoffStatusText: "",
  migratedRooms: new Set(),
  pendingDrawerRender: false,
  pendingTrayRender: false,
  streamSettled: false,
  statsData: null,
  statsExpanded: new Set(),
  sse: null,
};

/* ---------------- constants ---------------- */
const STANCE = { neutral: "⚖ 中立裁判", red_team: "🗡 红队", skeptic: "🛡 质疑者", advocate: "📣 辩护人" };
const STATUS = { verified: "已核实", tradeoff: "权衡", contested: "争议中", retracted: "已撤回", merged: "已合并", open: "待质询" };
const ACT = { VERIFY: "核实", CHALLENGE: "挑战", REFINE: "调级", MARK_TRADEOFF: "权衡", MERGE_INTO: "合并", CONCEDE: "认错", ADD: "补充" };
const REASON = { factual_error: "事实错误", over_engineering: "过度设计", out_of_scope: "超出范围" };
const TRACK = { correctness: "🎯 正确性", architecture: "🏛 架构", quick_win: "⚡ 速赢" };
const SIGN = {
  GO: { icon: "✓", en: "GO", zh: "放行", c: "var(--ok)" },
  CONDITIONAL_GO: { icon: "!", en: "CONDITIONAL GO", zh: "有条件放行", c: "var(--warn)" },
  NO_GO: { icon: "✕", en: "NO GO", zh: "驳回", c: "var(--bad)" },
};
const DEC = { adopt: ["✓", "采纳"], modify: ["✎", "改法采纳"], defer: ["⏸", "暂缓"], reject: ["✕", "否决"] };
const DEC_KEYS = ["adopt", "modify", "defer", "reject"];
const SEV_RANK = { P0: 0, P1: 1, P2: 2, INFO: 3, P3: 3 };
const CONS_RANK = { unanimous: 0, majority: 1, minority: 2 };

/* ---------------- helpers ---------------- */
function esc(v) {
  return String(v ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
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
let toastTimer = null;
function toast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.classList.add("on");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove("on"), 2200);
}
function xp(ev, txt) {
  if (!ev || ev.clientX == null) return;
  const s = document.createElement("div");
  s.className = "xp";
  s.textContent = txt;
  s.style.left = (ev.clientX - 20) + "px";
  s.style.top = (ev.clientY - 24) + "px";
  document.body.appendChild(s);
  setTimeout(() => s.remove(), 900);
}
async function copyText(text, label) {
  try {
    await navigator.clipboard.writeText(text);
  } catch (e) {
    const ta = document.createElement("textarea");
    ta.value = text;
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand("copy"); } catch (e2) {}
    ta.remove();
  }
  toast(`📋 已复制${label}`);
}
function seatLetter(seat) { const m = /Seat-([A-Z]+)/.exec(seat || ""); return m ? m[1] : "?"; }
function seatOf(label) { const m = /(Seat-[A-Z]+)/.exec(label || ""); return m ? m[1] : null; }
function seatColor(seat) {
  const l = seatLetter(seat);
  if (l === "?") return "var(--dim)";
  return `var(--s${(l.charCodeAt(0) - 65) % 6})`;
}
function ava(seat, size) {
  return `<span class="ava ${size || ""}" style="--c:${seatColor(seat)}" title="${esc(seat || "")}">${esc(seatLetter(seat))}</span>`;
}
function effortBadge(effort) {
  const key = String(effort || "").trim().toLowerCase();
  if (!key || key === "default") return "";
  let cls = "";
  if (key === "max") cls = "max";
  else if (key === "xhigh") cls = "xhigh";
  else if (key === "high" || key === "thinking") cls = "high";
  else if (key === "medium") cls = "medium";
  return `<span class="eff ${cls}" title="思考强度">${esc(key)}</span>`;
}
function effortLabel(effort) {
  const key = String(effort || "").trim().toLowerCase();
  if (!key || key === "default") return "默认";
  return key;
}
function ring(pct, color, size, label) {
  const r = size / 2 - 5, C = 2 * Math.PI * r, p = Math.max(0, Math.min(1, pct));
  return `<svg class="ring-svg" width="${size}" height="${size}" viewBox="0 0 ${size} ${size}" aria-hidden="true">
    <circle cx="${size / 2}" cy="${size / 2}" r="${r}" fill="none" stroke="var(--line)" stroke-width="5"/>
    <circle cx="${size / 2}" cy="${size / 2}" r="${r}" fill="none" stroke="${color}" stroke-width="5" stroke-linecap="round"
      stroke-dasharray="${C}" stroke-dashoffset="${C * (1 - p)}" transform="rotate(-90 ${size / 2} ${size / 2})" style="transition:stroke-dashoffset .5s"/>
    ${label != null ? `<text x="50%" y="50%" dy=".35em" text-anchor="middle" font-size="${Math.round(size / 4)}" font-weight="800" fill="currentColor">${label}</text>` : ""}
  </svg>`;
}
function tierTag(tier) {
  if (tier === "live_repro") return `<span class="tier t-live_repro">🔬 LIVE</span>`;
  if (tier === "mock_test") return `<span class="tier t-mock_test">🧪 MOCK</span>`;
  return `<span class="tier t-static">📄 STATIC</span>`;
}
function tierIcon(tier) { return tier === "live_repro" ? "🔬" : (tier === "mock_test" ? "🧪" : "📄"); }
function sevColor(sev) { return sev === "P0" ? "var(--p0)" : (sev === "P1" ? "var(--p1)" : "var(--p2)"); }
function claimTitle(c) { return pickText(c.title, c.translation && c.translation.title); }
function isActive(c) { return c.status !== "merged" && c.status !== "retracted"; }
function statusKey(c) { return c.stalemate ? "stalemate" : c.status; }
function statusLabel(c) {
  if (c.stalemate) return "熔断";
  if (c.status === "merged" && c.merged_into_claim_id) return `并入 ${c.merged_into_claim_id}`;
  return STATUS[c.status] || c.status;
}

/* ---------------- picks (SQLite-backed human sign-off) ---------------- */
function picksKey(roomId) { return `delib_picks_${roomId}`; }
function loadLegacyPicks(roomId) {
  try {
    const raw = JSON.parse(lsGet(picksKey(roomId), "{}") || "{}");
    return raw && typeof raw === "object" ? raw : {};
  } catch (e) { return {}; }
}
function saveLegacyPicks(roomId, picks) { lsSet(picksKey(roomId), JSON.stringify(picks || {})); }
function isEditingInside(el) {
  const active = document.activeElement;
  if (!active || !el) return false;
  return el.contains(active) && (active.tagName === "INPUT" || active.tagName === "TEXTAREA");
}
function fmtClock(tsSec) {
  if (!tsSec) return "";
  const d = new Date(Number(tsSec) * 1000);
  const pad = n => String(n).padStart(2, "0");
  return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}
function prunePicksForSnapshot(s, rawPicks) {
  const out = {};
  if (!rawPicks || typeof rawPicks !== "object") return out;
  const activeIds = new Set((s && s.claims ? s.claims : []).filter(isActive).map(c => c.claim_id));
  Object.entries(rawPicks).forEach(([cid, val]) => {
    if (!activeIds.has(cid) || !val || !DEC[val.decision]) return;
    out[cid] = { decision: val.decision, note: String(val.note || "") };
  });
  return out;
}
function ensureRoomSignoffState(roomId) {
  if (!STATE.signoffByRoom[roomId]) {
    STATE.signoffByRoom[roomId] = { decisions: {}, summary: "", updated_at: null, signed_off: false, markdown_checklist: "" };
  }
  return STATE.signoffByRoom[roomId];
}
function loadPicks(roomId) {
  const st = ensureRoomSignoffState(roomId);
  if (STATE.snapshot && STATE.snapshot.room_id === roomId) {
    return prunePicksForSnapshot(STATE.snapshot, st.decisions);
  }
  return { ...(st.decisions || {}) };
}
function updateSaveStatusBadge() {
  const el = document.getElementById("signoffSaveState");
  if (!el) return;
  el.className = "save-state" + (STATE.signoffStatus === "saved" ? " saved" : (STATE.signoffStatus === "saving" ? " saving" : (STATE.signoffStatus === "error" ? " err" : "")));
  el.textContent = STATE.signoffStatusText || "";
}
function hydrateSignoffFromSnapshot(s) {
  if (!s || !s.room_id) return;
  const roomId = s.room_id;
  if (STATE.signoffDirty) {
    const st = ensureRoomSignoffState(roomId);
    st.decisions = prunePicksForSnapshot(s, st.decisions);
    return;
  }
  const hs = s.human_signoff || null;
  if (hs && hs.signed_off) {
    const clean = prunePicksForSnapshot(s, hs.decisions || {});
    STATE.signoffByRoom[roomId] = {
      decisions: clean,
      summary: String(hs.summary || ""),
      updated_at: hs.updated_at || null,
      signed_off: true,
      markdown_checklist: String(hs.markdown_checklist || ""),
    };
    saveLegacyPicks(roomId, clean);
    STATE.signoffStatus = "saved";
    STATE.signoffStatusText = hs.updated_at ? `已保存到 SQLite ${fmtClock(hs.updated_at)}` : "已保存到 SQLite";
    return;
  }
  if (!STATE.migratedRooms.has(roomId) && s.claims_visible && s.phase !== "blind") {
    STATE.migratedRooms.add(roomId);
    const legacy = prunePicksForSnapshot(s, loadLegacyPicks(roomId));
    if (Object.keys(legacy).length > 0) {
      STATE.signoffByRoom[roomId] = {
        decisions: legacy,
        summary: "",
        updated_at: null,
        signed_off: true,
        markdown_checklist: "",
      };
      scheduleSignoffSave(roomId, false);
      return;
    }
  }
  STATE.signoffByRoom[roomId] = { decisions: {}, summary: "", updated_at: null, signed_off: false, markdown_checklist: "" };
  STATE.signoffStatus = "idle";
  STATE.signoffStatusText = "";
}
function scheduleSignoffSave(roomId, immediate = false) {
  if (!roomId) return;
  STATE.signoffDirty = true;
  STATE.signoffStatus = "saving";
  STATE.signoffStatusText = "保存中…";
  updateSaveStatusBadge();
  if (STATE.signoffSaveTimer) { clearTimeout(STATE.signoffSaveTimer); STATE.signoffSaveTimer = null; }
  if (immediate) {
    persistSignoffNow(roomId);
  } else {
    STATE.signoffSaveTimer = setTimeout(() => {
      STATE.signoffSaveTimer = null;
      persistSignoffNow(roomId);
    }, 420);
  }
}
async function persistSignoffNow(roomId) {
  const s = STATE.snapshot;
  const st = ensureRoomSignoffState(roomId);
  const pruned = s && s.room_id === roomId ? prunePicksForSnapshot(s, st.decisions) : { ...(st.decisions || {}) };
  st.decisions = pruned;
  saveLegacyPicks(roomId, pruned);
  STATE.signoffStatus = "saving";
  STATE.signoffStatusText = "保存中…";
  updateSaveStatusBadge();
  try {
    const res = await fetch(`/api/rooms/${encodeURIComponent(roomId)}/signoff`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ decisions: pruned, summary: String(st.summary || "") }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.message || data.error || `HTTP ${res.status}`);
    STATE.signoffByRoom[roomId] = {
      decisions: data.decisions || {},
      summary: String(data.summary || ""),
      updated_at: data.updated_at || null,
      signed_off: Boolean(data.signed_off),
      markdown_checklist: String(data.markdown_checklist || ""),
    };
    saveLegacyPicks(roomId, data.decisions || {});
    if (STATE.snapshot && STATE.snapshot.room_id === roomId) {
      STATE.snapshot.human_signoff = data;
      if (data.seq != null) STATE.snapshot.seq = data.seq;
    }
    STATE.signoffDirty = false;
    STATE.signoffStatus = data.signed_off ? "saved" : "idle";
    STATE.signoffStatusText = data.signed_off
      ? (data.updated_at ? `已保存到 SQLite ${fmtClock(data.updated_at)}` : "已保存到 SQLite")
      : "已清空";
    updateSaveStatusBadge();
    if (STATE.snapshot && STATE.snapshot.room_id === roomId) {
      renderControls(STATE.snapshot);
      if (!isEditingInside(document.getElementById("tray"))) renderTray(STATE.snapshot);
      renderDeck(STATE.snapshot);
    }
    fetch("/api/rooms").then(r => r.json()).then(list => { STATE.rooms = list; renderRoomMenu(); }).catch(() => {});
  } catch (e) {
    STATE.signoffStatus = "error";
    STATE.signoffStatusText = "保存失败";
    updateSaveStatusBadge();
    toast(`⚠️ SQLite 保存失败：${e && e.message ? e.message : "网络错误"}`);
  }
}

/* ---------------- theme ---------------- */
function initTheme() {
  const saved = lsGet("delib_theme", null);
  const prefersLight = window.matchMedia && window.matchMedia("(prefers-color-scheme: light)").matches;
  document.documentElement.dataset.theme = saved || (prefersLight ? "light" : "dark");
}
document.getElementById("themeBtn").onclick = () => {
  const next = document.documentElement.dataset.theme === "light" ? "dark" : "light";
  document.documentElement.dataset.theme = next;
  lsSet("delib_theme", next);
};

/* ---------------- rooms ---------------- */
function phaseIcon(r) {
  if (r.phase === "finalized") return r.signoff_status === "GO" ? "✅" : (r.signoff_status === "NO_GO" ? "⛔" : "⚠️");
  return r.phase === "blind" ? "🔒" : "⚔️";
}
function roomStatusText(r) {
  if (r.phase === "finalized") return r.signoff_status || "已定案";
  if (r.phase === "blind") return `封缄 ${r.blind_committed}/${r.participants_total}`;
  return `质询 ${r.cross_exam_done}/${r.participants_total}`;
}
async function fetchRooms() {
  try {
    const res = await fetch("/api/rooms");
    STATE.rooms = await res.json();
  } catch (e) { STATE.rooms = []; }
  renderRoomMenu();
  const pathMatch = window.location.pathname.match(/^\/rooms\/([^/]+)$/);
  const target = pathMatch ? decodeURIComponent(pathMatch[1]) : (STATE.currentRoomId || (STATE.rooms[0] && STATE.rooms[0].room_id));
  if (!target) {
    document.getElementById("emptyState").classList.remove("hidden");
    document.getElementById("roomBtnTitle").textContent = "暂无房间";
    return;
  }
  if (target !== STATE.currentRoomId) selectRoom(target, false);
}
function renderRoomMenu() {
  const menu = document.getElementById("roomMenu");
  const cur = STATE.rooms.find(r => r.room_id === STATE.currentRoomId);
  if (cur) {
    document.getElementById("roomBtnTitle").textContent = (STATE.snapshot && STATE.snapshot.room_id === cur.room_id)
      ? pickText(STATE.snapshot.title, STATE.snapshot.room_translation && STATE.snapshot.room_translation.title)
      : cur.title;
    document.getElementById("roomBtnMeta").textContent = `${phaseIcon(cur)} ${cur.room_id}`;
  }
  if (!STATE.rooms.length) {
    menu.innerHTML = `<div class="mut" style="padding:12px;">暂无讨论房间</div>`;
    return;
  }
  menu.innerHTML = STATE.rooms.map(r => `
    <button class="room-opt ${r.room_id === STATE.currentRoomId ? "on" : ""}" data-rid="${esc(r.room_id)}" role="option">
      <span class="ro-icon">${phaseIcon(r)}</span>
      <span class="ro-main"><b>${esc(r.title)}</b><span>${esc(r.room_id)} · ${esc(r.mode)} · ${r.claim_count} 议题${r.human_signed_off ? ` · ✍ ${r.human_signoff_count} 已裁决` : ""}</span></span>
      <span class="pill">${esc(roomStatusText(r))}</span>
    </button>`).join("");
  menu.querySelectorAll(".room-opt").forEach(b => {
    b.onclick = () => { toggleRoomMenu(false); selectRoom(b.dataset.rid, true); };
  });
}
function setView(view) {
  STATE.view = view;
  document.querySelectorAll(".tab-btn").forEach(b => b.classList.toggle("on", b.dataset.view === view));
  document.getElementById("boardView").classList.toggle("hidden", view !== "board");
  document.getElementById("statsView").classList.toggle("hidden", view !== "stats");
  if (view !== "board") closeDrawer();
  if (STATE.snapshot) renderTray(STATE.snapshot);
  if (view === "stats") loadStats();
}
function toggleRoomMenu(force) {
  const menu = document.getElementById("roomMenu");
  const open = force != null ? force : menu.classList.contains("hidden");
  menu.classList.toggle("hidden", !open);
  document.getElementById("roomBtn").setAttribute("aria-expanded", String(open));
}
document.getElementById("roomBtn").onclick = (e) => { e.stopPropagation(); toggleRoomMenu(); };
document.addEventListener("click", (e) => {
  if (!document.getElementById("roomPick").contains(e.target)) toggleRoomMenu(false);
});

function connectStream() {
  if (STATE.sse) { STATE.sse.close(); STATE.sse = null; }
  STATE.streamSettled = false;
  if (!STATE.currentRoomId) return;
  const url = `/api/rooms/${encodeURIComponent(STATE.currentRoomId)}/stream?god_mode=${STATE.godMode ? 1 : 0}`;
  const es = new EventSource(url);
  es.addEventListener("snapshot", e => {
    STATE.snapshot = JSON.parse(e.data);
    renderSnapshot();
    fetch("/api/rooms").then(r => r.json()).then(list => { STATE.rooms = list; renderRoomMenu(); }).catch(() => {});
  });
  es.addEventListener("settled", e => {
    STATE.streamSettled = true;
    es.close();
    if (STATE.sse === es) STATE.sse = null;
    if (STATE.snapshot) renderControls(STATE.snapshot);
  });
  es.addEventListener("error", e => {
    if (typeof e.data === "string" && e.data.trim()) {
      let info = {};
      try { info = JSON.parse(e.data); } catch (err) {}
      es.close();
      if (STATE.sse === es) STATE.sse = null;
      const b = document.getElementById("sseBadge");
      b.className = "live err";
      document.getElementById("sseText").textContent = info.error === "ROOM_NOT_FOUND" ? "房间不存在" : (info.error || "连接错误");
      document.getElementById("roomContent").classList.add("hidden");
      const empty = document.getElementById("emptyState");
      empty.classList.remove("hidden");
      empty.innerHTML = `<em>⚠️</em><div style="font-size:16px;font-weight:700;">无法加载房间 <code>${esc(STATE.currentRoomId)}</code></div><div class="mut" style="margin-top:6px;font-size:13px;">${info.error === "ROOM_NOT_FOUND" ? "该房间不存在或已被删除，请在左上角切换其他房间。" : esc(info.error || "流已关闭")}</div>`;
      return;
    }
    if (STATE.sse !== es) return;
    const b = document.getElementById("sseBadge");
    b.className = "live err";
    document.getElementById("sseText").textContent = "重连中…";
  });
  STATE.sse = es;
}
function selectRoom(roomId, pushUrl) {
  if (STATE.signoffSaveTimer) { clearTimeout(STATE.signoffSaveTimer); STATE.signoffSaveTimer = null; }
  if (STATE.view !== "board") setView("board");
  STATE.currentRoomId = roomId;
  STATE.snapshot = null;
  STATE.openId = null;
  STATE.filter = "all";
  STATE.track = "all";
  STATE.seenClaims = null;
  STATE.prevStatus = {};
  STATE.seenFeedSeq = null;
  STATE.showArchive = false;
  STATE.adrPreviewOpen = false;
  STATE.topicOpen = false;
  STATE.completeToasted = false;
  STATE.signoffDirty = false;
  STATE.signoffStatus = "idle";
  STATE.signoffStatusText = "";
  STATE.pendingDrawerRender = false;
  STATE.pendingTrayRender = false;
  STATE.summaryOpen = new Set();
  closeDrawer();
  if (pushUrl) history.replaceState(null, "", `/rooms/${encodeURIComponent(roomId)}`);
  renderRoomMenu();
  connectStream();
}

/* ---------------- main render ---------------- */
function seatMap(s) { return Object.fromEntries((s.seats || []).map(x => [x.seat, x])); }
function seatName(s, seat) {
  const x = seatMap(s)[seat];
  return x && x.participant_id ? x.participant_id : seat;
}

function renderSnapshot() {
  const s = STATE.snapshot;
  if (!s) return;
  document.getElementById("emptyState").classList.add("hidden");
  document.getElementById("roomContent").classList.remove("hidden");

  hydrateSignoffFromSnapshot(s);

  const firstLoad = STATE.seenClaims === null;
  if (firstLoad) STATE.seenClaims = new Set(s.claims.map(c => c.claim_id));

  renderControls(s);
  renderQuest(s);
  renderStatusCard(s);
  renderBriefCard(s);
  renderSideCard(s);
  renderFighters(s);

  const sealed = s.phase === "blind" && !s.claims_visible;
  document.getElementById("vault").classList.toggle("hidden", !sealed);
  document.getElementById("arena").classList.toggle("hidden", sealed);
  if (sealed) {
    renderVault(s);
  } else {
    renderDeck(s);
    renderLog(s);
    renderAftermath(s);
  }
  const trayEl = document.getElementById("tray");
  if (isEditingInside(trayEl)) {
    STATE.pendingTrayRender = true;
    updateSaveStatusBadge();
  } else {
    STATE.pendingTrayRender = false;
    renderTray(s);
  }
  renderRoomMenu();
  if (STATE.openId) {
    if (isEditingInside(drawer)) {
      STATE.pendingDrawerRender = true;
    } else {
      STATE.pendingDrawerRender = false;
      renderDrawer();
    }
  }

  s.claims.forEach(c => { STATE.seenClaims.add(c.claim_id); STATE.prevStatus[c.claim_id] = statusKey(c); });
  STATE.seenFeedSeq = Math.max(STATE.seenFeedSeq || 0, ...(s.recent_feed || []).map(f => f.seq), 0);
}

function renderControls(s) {
  const badge = document.getElementById("sseBadge");
  badge.className = s.phase === "finalized" ? "live" : "live on";
  document.getElementById("sseText").textContent = `${s.phase === "finalized" ? "已定案" : "LIVE"} · seq #${s.seq}`;

  const langSeg = document.getElementById("langSeg");
  langSeg.classList.toggle("hidden", !s.translation_lang);
  langSeg.querySelectorAll("button").forEach(b => b.classList.toggle("on", b.dataset.lang === STATE.langMode));

  const god = document.getElementById("godBtn");
  god.classList.remove("hidden");
  const finalized = s.phase === "finalized";
  god.disabled = finalized;
  god.classList.toggle("on", STATE.godMode || finalized);
  god.textContent = finalized ? "👁 真名已揭晓" : (STATE.godMode ? "👁 上帝视角" : "🙈 匿名视角");
  god.title = finalized ? "房间已定案，真名已公开" : "仅影响当前人类只读看板，不影响 Agent 侧盲审封缄与匿名";
}
document.querySelectorAll("#langSeg button").forEach(b => {
  b.onclick = () => { STATE.langMode = b.dataset.lang; lsSet("delib_lang_mode", STATE.langMode); renderSnapshot(); };
});
document.getElementById("godBtn").onclick = () => {
  if (STATE.snapshot && STATE.snapshot.phase === "finalized") return;
  STATE.godMode = !STATE.godMode;
  toast(STATE.godMode ? "👁 上帝视角：显示真名与封缄中的 Claim" : "🙈 匿名视角：与 Agent 所见一致");
  connectStream();
};

function renderQuest(s) {
  const p = s.progress || {};
  const idx = { blind: 0, cross_exam: 1, finalized: 2 }[s.phase] ?? 0;
  const sg = s.verdict ? SIGN[s.verdict.signoff_status] : null;
  const steps = [
    ["🔒", "盲审封缄", `${p.blind_committed}/${p.participants_total} 已独立提交`],
    ["⚔️", "交叉质询", idx >= 1 ? `${p.cross_exam_done}/${p.participants_total} 完成质询` : "等待解锁"],
    ["⚖", "定案揭晓", sg ? `${sg.en} · 真名公开` : "等待裁定"],
  ];
  document.getElementById("quest").innerHTML = steps.map((st, i) => {
    const done = i < idx || (s.phase === "finalized" && i === 2);
    const now = i === idx;
    return `<div class="q ${done ? "done" : ""} ${now ? "now" : ""}"><div class="orb">${st[0]}</div><div class="t"><b>${st[1]}</b><span>${esc(st[2])}</span></div></div>`;
  }).join("");
}

function renderStatusCard(s) {
  const el = document.getElementById("statusCard");
  const p = s.progress || {};
  const active = s.claims.filter(isActive);
  if (s.verdict) {
    const sg = SIGN[s.verdict.signoff_status] || SIGN.CONDITIONAL_GO;
    const t = s.verdict.telemetry || {};
    const p0 = active.filter(c => c.severity === "P0").length;
    const hasZh = Boolean(s.verdict.markdown_report_translated);
    el.innerHTML = `
      <div class="status-main">
        <div class="medal" style="--mc:${sg.c}"><div><em>${sg.icon}</em>${sg.zh}</div></div>
        <div style="min-width:0;">
          <h2 style="color:${sg.c}">${sg.en}</h2>
          <p>${p0 ? `${p0} 个 P0 需优先处理` : "无 P0 阻断"} · ${t.independent_blind_merges ?? 0} 次盲审撞车 · ${t.grounded_retractions ?? 0} 次有据撤回</p>
        </div>
      </div>
      <div class="btn-row">
        ${hasZh ? `<button class="btn primary" id="copyZhAdrBtn">📋 复制中文 ADR</button><button class="btn" id="copyAdrBtn">原文 ADR</button>`
                : `<button class="btn primary" id="copyAdrBtn">📋 复制 Markdown ADR</button>`}
      </div>`;
    document.getElementById("copyAdrBtn").onclick = () => copyText(s.verdict.markdown_report, "完整原文 Markdown ADR");
    const zh = document.getElementById("copyZhAdrBtn");
    if (zh) zh.onclick = () => copyText(s.verdict.markdown_report_translated, "中文 Markdown ADR");
    return;
  }
  if (s.phase === "blind") {
    const pct = p.participants_total ? p.blind_committed / p.participants_total : 0;
    el.innerHTML = `
      <div class="status-main">
        <div style="position:relative;color:var(--fg);">${ring(pct, "var(--s0)", 92, `${p.blind_committed}/${p.participants_total}`)}</div>
        <div style="min-width:0;">
          <h2>🔒 盲审封缄中</h2>
          <p>各选手独立调研、互不可见。Agent 调 <code>room_board</code> 硬返回 <code>LOCKED</code>，全员提交后自动解锁。</p>
        </div>
      </div>
      ${s.claims_visible ? `<div class="badge gold" style="white-space:normal;">👁 上帝视角旁观中：下方实时显示已提交的封缄内容，Agent 侧仍然 LOCKED</div>` : ""}`;
    return;
  }
  const pct = p.participants_total ? p.cross_exam_done / p.participants_total : 0;
  el.innerHTML = `
    <div class="status-main">
      <div style="position:relative;color:var(--fg);">${ring(pct, "var(--gold)", 92, `${p.cross_exam_done}/${p.participants_total}`)}</div>
      <div style="min-width:0;">
        <h2>⚔️ 交叉质询中</h2>
        <p>匿名席位逐条核实、挑战、调级。单条争议达 ${s.max_claim_rounds} 轮自动熔断升级人工裁决。</p>
      </div>
    </div>`;
}

function renderBriefCard(s) {
  const el = document.getElementById("briefCard");
  const rt = s.room_translation || null;
  const active = s.claims.filter(isActive);
  const st = s.translation_status;
  let trPill = "";
  if (s.translation_lang && st) {
    const need = (st.translated_count || 0) + (st.pending_count || 0);
    if (need === 0) trPill = `<span class="pill">译 ${esc(s.translation_lang)} · 原文即中文</span>`;
    else if (st.pending_count > 0) trPill = `<span class="pill info">译 ${st.translated_count}/${need} · 翻译中</span>`;
    else trPill = `<span class="pill ok">译 ${st.translated_count}/${need} ✓</span>`;
  }
  const scope = [];
  if (s.threat_model) scope.push(`<div><b>🛡 威胁模型：</b>${renderText(s.threat_model, rt && rt.threat_model)}</div>`);
  if (s.non_goals && s.non_goals.length) {
    const ngTr = rt && Array.isArray(rt.non_goals) ? rt.non_goals : null;
    scope.push(`<div><b>🚫 Non-Goals：</b>${s.non_goals.map((g, i) => renderText(g, ngTr && ngTr[i], true)).join(" · ")}</div>`);
  }
  scope.push(`<div class="mut">⏱ 拉锯熔断阈值：单条 Claim 争议达 ${s.max_claim_rounds} 轮自动升级人工裁决</div>`);
  const kpis = s.claims_visible ? [
    [active.length, "有效议题", ""],
    [active.filter(c => c.consensus_tier === "unanimous").length, "🎯 全票共识", "var(--ok)"],
    [active.filter(c => c.highest_verification_tier === "live_repro").length, "🔬 Live 实锤", "var(--s2)"],
    [active.filter(c => c.severity === "P0").length, "🔥 P0", "var(--p0)"],
  ] : [
    [s.progress.blind_committed, "已封缄", "var(--s0)"],
    [s.progress.participants_total - s.progress.blind_committed, "调研中", ""],
    ["🔒", "Claim 不可见", ""],
    [`#${s.seq}`, "事件序号", ""],
  ];
  el.innerHTML = `
    <p class="room-title">${renderText(s.title, rt && rt.title, true)}</p>
    <div class="meta-row"><span class="pill mono">${esc(s.room_id)}</span><span class="pill">${esc(s.mode)}</span>${trPill}</div>
    <div class="topic ${STATE.topicOpen ? "" : "clamp"}">${renderText(s.topic, rt && rt.topic)}</div>
    ${STATE.topicOpen ? `<div class="scope">${scope.join("")}</div>` : ""}
    <button class="linkbtn" id="topicToggle" style="margin-top:6px;">${STATE.topicOpen ? "收起 ▴" : "展开议题与边界 ▾"}</button>
    <div class="kpis">${kpis.map(k => `<div class="kpi"><b style="color:${k[2] || "inherit"}">${k[0]}</b><span>${k[1]}</span></div>`).join("")}</div>`;
  document.getElementById("topicToggle").onclick = () => { STATE.topicOpen = !STATE.topicOpen; renderBriefCard(s); };
}

function renderSideCard(s) {
  const el = document.getElementById("sideCard");
  const byId = Object.fromEntries(s.claims.map(c => [c.claim_id, c]));
  if (s.verdict && (s.verdict.borda_priority_ranking || []).length) {
    const top = s.verdict.borda_priority_ranking.slice(0, 3);
    const order = [1, 0, 2].filter(i => top[i]);
    const medal = ["🥇", "🥈", "🥉"], hs = [74, 54, 40], cols = ["var(--gold)", "#c9cfdb", "#d9935a"];
    el.innerHTML = `<h3>🏅 优先级领奖台 · Peer Borda</h3>
      <div class="podium">${order.map(i => {
        const b = top[i], c = byId[b.claim_id];
        return `<button class="pod" data-open="${esc(b.claim_id)}" title="${esc(c ? claimTitle(c) : b.title)}">
          <span class="md">${medal[i]}</span>
          <span class="lbl">${esc(c ? claimTitle(c) : b.title)}</span>
          <span class="bar" style="height:${hs[i]}px;background:${cols[i]}">${esc(b.claim_id)}<small>${b.peer_only_borda} pts</small></span>
        </button>`;
      }).join("")}</div>`;
    return;
  }
  if (!s.claims_visible) {
    el.innerHTML = `<h3>🛡 防泄漏封印</h3>
      <div style="font-size:12.5px;" class="mut">人类当前处于<b style="color:var(--fg)">匿名视角</b>，与 Agent 所见一致。<br/>开启右上角「上帝视角」可只读旁观已提交的封缄内容，不影响 Agent 侧的盲审隔离。</div>`;
    return;
  }
  const active = s.claims.filter(isActive);
  const groups = [
    ["已核实", active.filter(c => c.status === "verified").length, "var(--ok)"],
    ["权衡", active.filter(c => c.status === "tradeoff").length, "var(--warn)"],
    ["争议 / 熔断", active.filter(c => c.status === "contested" || c.stalemate).length, "var(--bad)"],
    ["待质询", active.filter(c => !["verified", "tradeoff", "contested"].includes(c.status) && !c.stalemate).length, "var(--info)"],
  ];
  const total = Math.max(1, active.length);
  const last = (s.recent_feed || [])[0];
  el.innerHTML = `<h3>📊 战况</h3>
    <div class="statbar">${groups.map(g => `<i style="width:${g[1] / total * 100}%;background:${g[2]}"></i>`).join("")}</div>
    <div class="legend">${groups.map(g => `<span><i style="background:${g[2]}"></i>${g[0]}<b>${g[1]}</b></span>`).join("")}</div>
    ${last ? `<div class="lastblow"><span class="mut">最近一击 · </span>${ava(seatOf(last.actor_label), "xs")} <b>${esc(seatName(s, seatOf(last.actor_label)))}</b>
      <span class="act a-${esc(last.action)}">${ACT[last.action] || esc(last.action)}</span>
      ${last.claim_id ? `<button class="clink" data-open="${esc(last.claim_id)}">${esc(last.claim_id)}</button>` : ""}</div>` : ""}`;
}

function renderFighters(s) {
  const el = document.getElementById("fighters");
  document.getElementById("fightersHint").textContent = s.phase === "blind" ? "封缄提交前互不可见" : "评分：盲审 → 质询后";
  const actsAll = s.claims_visible ? s.claims.flatMap(c => c.actions || []) : [];
  el.innerHTML = (s.seats || []).map(seat => {
    const color = seatColor(seat.seat);
    const named = Boolean(seat.participant_id);
    const name = named ? seat.participant_id : `匿名选手 ${seatLetter(seat.seat)}`;
    const model = seat.model || (named ? "" : "身份封缄中");
    const mine = s.claims.filter(c => c.author_seat === seat.seat && c.status !== "merged");
    const acts = actsAll.filter(a => seatOf(a.actor_label) === seat.seat);
    const badges = [];
    if (seat.certified_clean) badges.push(`<span class="badge ok">🧼 无缺陷认证</span>`);
    if (s.claims_visible) {
      if (mine.some(c => c.severity === "P0" && isActive(c))) badges.push(`<span class="badge gold">🔥 P0 发现者</span>`);
      const live = mine.filter(c => c.highest_verification_tier === "live_repro").length;
      if (live) badges.push(`<span class="badge gold">🔬 实锤 ×${live}</span>`);
      const uni = mine.filter(c => c.consensus_tier === "unanimous" && isActive(c)).length;
      if (uni) badges.push(`<span class="badge">🎯 全票命中 ×${uni}</span>`);
      const conv = mine.filter(c => (c.independent_blind_convergers || 0) > 1).length;
      if (conv) badges.push(`<span class="badge">⚡ 盲审撞车 ×${conv}</span>`);
      const ch = acts.filter(a => a.action === "CHALLENGE").length;
      if (ch) badges.push(`<span class="badge">🗡 挑战 ×${ch}</span>`);
      const ret = mine.filter(c => c.status === "retracted").length;
      if (ret) badges.push(`<span class="badge bad">💔 被击落 ×${ret}</span>`);
    }
    const b = seat.blind_score, x = seat.cross_exam_score;
    const cur = x != null ? x : b;
    const pct = cur != null ? Math.max(0, Math.min(10, cur)) * 10 : 0;
    let state;
    if (!seat.blind_committed) state = `<span class="badge">🔍 调研中 <span class="searching"><i></i><i></i><i></i></span></span>`;
    else if (s.phase === "blind") state = `<span class="badge ok">✉ 已封缄</span>`;
    else if (seat.cross_exam_done) state = `<span class="badge ok">✓ 质询完成</span>`;
    else if (s.phase === "cross_exam") state = `<span class="badge">⚔️ 质询中</span>`;
    else state = "";
    const sumOpen = STATE.summaryOpen.has(seat.seat);
    return `<div class="fighter ${seat.blind_committed ? "" : "waiting"}" style="--c:${color}">
      ${seat.stance ? `<span class="stance">${STANCE[seat.stance] || esc(seat.stance)}</span>` : ""}
      <div class="f-head">${ava(seat.seat)}<div style="min-width:0;">
        <div class="f-name">${esc(name)} ${effortBadge(seat.reasoning_effort)}</div>
        <div class="f-model">${esc(seat.seat)}${model ? " · " + esc(model) : ""}</div>
      </div></div>
      ${seat.role ? `<div class="f-role" title="${esc(seat.role)}">${esc(seat.role)}</div>` : ""}
      <div class="rating"><div class="track"><div class="fill" style="width:${pct}%"></div>${b != null && x != null && b !== x ? `<div class="ghost" style="left:${Math.max(0, Math.min(10, b)) * 10}%" title="盲审评分 ${b}"></div>` : ""}</div>
        <b>${b != null ? Number(b).toFixed(1) : "—"} → ${x != null ? Number(x).toFixed(1) : "—"}</b></div>
      <div class="fstats"><span><b>${seat.claim_count}</b>议题</span><span><b>${seat.action_count}</b>出手</span>${s.claims_visible ? `<span><b>${acts.filter(a => a.action === "VERIFY").length}</b>核实</span>` : ""}</div>
      <div class="badges">${state}${badges.join("")}</div>
      ${seat.blind_summary ? `<div class="summary ${sumOpen ? "" : "clamp"}" data-sum="${esc(seat.seat)}" title="点击${sumOpen ? "收起" : "展开"}">💬 ${esc(seat.blind_summary)}</div>` : ""}
    </div>`;
  }).join("");
  el.querySelectorAll("[data-sum]").forEach(d => {
    d.onclick = () => {
      const k = d.dataset.sum;
      if (STATE.summaryOpen.has(k)) STATE.summaryOpen.delete(k); else STATE.summaryOpen.add(k);
      renderFighters(s);
    };
  });
}

function renderVault(s) {
  const el = document.getElementById("vault");
  el.innerHTML = `<div class="panel vault" style="margin-top:20px;">
    <div style="font-size:16px;font-weight:800;">🔒 封缄金库</div>
    <div class="mut" style="font-size:12.5px;margin-top:4px;">所有 Claim 在全员提交前严格封存 · Commit-Reveal Active</div>
    <div class="envelopes">${(s.seats || []).map(x => `
      <div class="env ${x.blind_committed ? "sealed" : ""}" style="--c:${seatColor(x.seat)}">
        ${x.blind_committed ? `<span class="wax">${esc(seatLetter(x.seat))}</span>` : `<span class="searching"><i></i><i></i><i></i></span>`}
        <span class="who">${esc(x.seat)} · ${x.blind_committed ? "已封缄" : "调研中"}</span>
      </div>`).join("")}</div>
    <div class="mut" style="font-size:12px;margin-top:30px;">想提前旁观？点右上角「上帝视角」——仅人类只读，Agent 侧依然 LOCKED。</div>
  </div>`;
}

/* ---------------- deck ---------------- */
function filterDefs(s) {
  const picks = loadPicks(s.room_id);
  return [
    ["all", "全部", () => true],
    ["hot", "🔥 必看", c => c.severity === "P0" || c.status === "contested" || c.stalemate || c.consensus_tier === "minority"],
    ["contested", "⚔️ 争议 / 熔断", c => c.status === "contested" || c.stalemate, true],
    ["unanimous", "🎯 全票", c => c.consensus_tier === "unanimous"],
    ["majority", "🤝 多数", c => c.consensus_tier === "majority"],
    ["minority", "🦄 少数派", c => c.consensus_tier === "minority"],
    ["tradeoff", "⚖ 权衡", c => c.status === "tradeoff"],
    ["live", "🔬 实锤", c => c.highest_verification_tier === "live_repro"],
    ["todo", "⏳ 待我裁决", c => !picks[c.claim_id]],
  ];
}
function currentList(s) {
  const defs = filterDefs(s);
  const def = defs.find(f => f[0] === STATE.filter) || defs[0];
  const active = s.claims.filter(isActive).filter(c => STATE.track === "all" || c.track === STATE.track);
  return active.filter(def[2]).sort((a, b) =>
    (SEV_RANK[a.severity] ?? 9) - (SEV_RANK[b.severity] ?? 9)
    || Number(Boolean(b.stalemate || b.status === "contested")) - Number(Boolean(a.stalemate || a.status === "contested"))
    || (CONS_RANK[a.consensus_tier] ?? 9) - (CONS_RANK[b.consensus_tier] ?? 9)
    || String(a.claim_id).localeCompare(String(b.claim_id), undefined, { numeric: true }));
}
function cardHtml(c, picks, i) {
  const [n, d] = String(c.consensus_ratio || "0/0").split("/").map(x => parseInt(x, 10) || 0);
  const pk = isActive(c) ? picks[c.claim_id] : null;
  const isNew = !STATE.seenClaims.has(c.claim_id);
  const prev = STATE.prevStatus[c.claim_id];
  const changed = prev && prev !== statusKey(c);
  const sevText = c.original_severity && c.original_severity !== c.severity ? `${c.original_severity}→${c.severity}` : c.severity;
  const pcol = pk ? { adopt: "var(--ok)", modify: "var(--s0)", defer: "var(--dim)", reject: "var(--bad)" }[pk.decision] : "";
  return `<button class="card ${esc(c.severity)} ${isActive(c) ? "" : "ghost"} ${isNew ? "dealt" : ""} ${pk ? "picked" : ""}" data-open="${esc(c.claim_id)}"
      style="${isNew ? `animation-delay:${Math.min(i, 12) * 40}ms;` : ""}${pk ? `--pc:${pcol};` : ""}">
    <div class="c-row">
      <span class="gem">${esc(sevText)}</span><span class="cid">${esc(c.claim_id)}</span>
      ${(c.independent_blind_convergers || 0) > 1 ? `<span class="badge" style="padding:0 6px;" title="${c.independent_blind_convergers} 位选手盲审独立发现">⚡×${c.independent_blind_convergers}</span>` : ""}
      <span class="stamp st-${statusKey(c)} ${changed ? "thunk" : ""}">${esc(statusLabel(c))}</span>
    </div>
    <div class="c-title">${esc(claimTitle(c))}</div>
    <div class="c-foot">
      <span class="pips" title="共识 ${esc(c.consensus_ratio)}">${Array.from({ length: Math.min(d, 8) }, (_, k) => `<span class="pip ${k < n ? "on" : ""}"></span>`).join("")}<span style="margin-left:5px;">${esc(c.consensus_ratio)}</span></span>
      <span class="grow"></span>
      ${pk ? `<span class="dchip d-${pk.decision}">${DEC[pk.decision][0]} ${DEC[pk.decision][1]}</span>` : ""}
      <span title="${esc(c.highest_verification_tier)}">${tierIcon(c.highest_verification_tier)}</span>
      ${ava(c.author_seat, "xs")}
    </div>
  </button>`;
}
function renderDeck(s) {
  const picks = loadPicks(s.room_id);
  const active = s.claims.filter(isActive);
  const scoped = active.filter(c => STATE.track === "all" || c.track === STATE.track);
  const defs = filterDefs(s).filter(f => !f[3] || scoped.some(f[2]) || STATE.filter === f[0]);
  const trackCounts = Object.keys(TRACK).map(k => [k, active.filter(c => c.track === k).length]).filter(x => x[1]);
  document.getElementById("filters").innerHTML =
    defs.map(f => `<button class="f ${f[0] === STATE.filter ? "on" : ""} ${f[3] ? "alert" : ""}" data-f="${f[0]}">${f[1]}<small>${scoped.filter(f[2]).length}</small></button>`).join("")
    + `<span class="spacer"></span>`
    + (trackCounts.length > 1 ? `<div class="seg">${[["all", "全部赛道"], ...trackCounts.map(([k]) => [k, TRACK[k]])].map(([k, l]) =>
        `<button data-track="${k}" class="${STATE.track === k ? "on" : ""}">${l}</button>`).join("")}</div>` : "");
  document.querySelectorAll("#filters [data-f]").forEach(b => { b.onclick = () => { STATE.filter = b.dataset.f; renderDeck(s); }; });
  document.querySelectorAll("#filters [data-track]").forEach(b => { b.onclick = () => { STATE.track = b.dataset.track; renderDeck(s); }; });

  const list = currentList(s);
  const archived = s.claims.filter(c => !isActive(c));
  STATE.lastList = list.map(c => c.claim_id);
  const shown = STATE.showArchive ? list.concat(archived) : list;
  const deck = document.getElementById("deck");
  if (!shown.length) {
    const msg = s.claims.length === 0
      ? (s.phase === "blind" ? ["🔍", "选手们还在调研，第一张卡提交后会实时发到这里"] : ["🫙", "这场审议还没有议题卡"])
      : (STATE.filter === "todo" ? ["🏆", "全部裁决完毕！去底部复制拍板指令吧"] : ["🎉", "该筛选下空空如也"]);
    deck.innerHTML = `<div class="empty"><em>${msg[0]}</em>${msg[1]}</div>`;
  } else {
    deck.innerHTML = shown.map((c, i) => cardHtml(c, picks, i)).join("");
  }
  const more = document.getElementById("moreBtn");
  more.classList.toggle("hidden", !archived.length);
  more.textContent = STATE.showArchive ? "收起归档 ▴" : `🗃 ${archived.length} 张已合并 / 撤回的卡已归档 — 展开 ▾`;
}
document.getElementById("moreBtn").onclick = () => { STATE.showArchive = !STATE.showArchive; if (STATE.snapshot) renderDeck(STATE.snapshot); };

function renderLog(s) {
  const feed = s.recent_feed || [];
  const el = document.getElementById("log");
  if (!feed.length) {
    el.innerHTML = `<div class="mut" style="padding:14px 0;font-size:12.5px;">${s.phase === "finalized" ? "本场无质证动作" : "等待第一回合交锋…"}</div>`;
    return;
  }
  const seen = STATE.seenFeedSeq;
  el.innerHTML = feed.map(f => {
    const seat = seatOf(f.actor_label);
    const fresh = seen != null && f.seq > seen;
    return `<div class="ev ${fresh ? "flash" : ""}">${ava(seat, "sm")}<div style="min-width:0;flex:1;">
      <div class="ev-what"><b>${esc(seatName(s, seat))}</b><span class="act a-${esc(f.action)}">${ACT[f.action] || esc(f.action)}</span>
        ${f.claim_id ? `<button class="clink" data-open="${esc(f.claim_id)}">${esc(f.claim_id)}</button>` : ""}
        ${f.challenge_reason ? `<span class="mut" style="font-size:11px;">${esc(REASON[f.challenge_reason] || f.challenge_reason)}</span>` : ""}
        <span class="mut mono" style="margin-left:auto;font-size:10.5px;">#${f.seq}</span></div>
      <div class="ev-note">${esc(pickText(f.note, f.note_translated))}</div>
    </div></div>`;
  }).join("");
}

function renderAftermath(s) {
  const box = document.getElementById("aftermath");
  if (!s.verdict) { box.classList.add("hidden"); return; }
  box.classList.remove("hidden");
  const byId = Object.fromEntries(s.claims.map(c => [c.claim_id, c]));
  const borda = s.verdict.borda_priority_ranking || [];
  const maxPts = Math.max(1, ...borda.map(b => b.all_seat_borda || 0));
  const bShown = STATE.bordaAll ? borda : borda.slice(0, 5);
  document.getElementById("bordaPanel").innerHTML = `<h3>🏁 Borda 优先级排名</h3>${borda.length ? bShown.map((b, i) => {
    const c = byId[b.claim_id];
    return `<button class="borda-row" data-open="${esc(b.claim_id)}">
      <span class="b-rank">${i < 3 ? ["🥇", "🥈", "🥉"][i] : i + 1}</span>
      <span style="min-width:0;"><span class="b-title"><span class="mono mut">${esc(b.claim_id)}</span> ${esc(c ? claimTitle(c) : b.title)} ${b.self_only ? '<span class="badge bad" style="padding:0 6px;">仅自投</span>' : ""}</span>
        <span class="b-track" style="display:block;"><span class="b-all" style="width:${(b.all_seat_borda / maxPts) * 100}%"></span><span class="b-peer" style="width:${(b.peer_only_borda / maxPts) * 100}%"></span></span></span>
      <span class="b-pts"><b>${b.peer_only_borda}</b> <span class="mut">/ ${b.all_seat_borda}</span></span>
    </button>`;
  }).join("") + (borda.length > 5 ? `<button class="more" id="bordaMore" style="margin-top:8px;">${STATE.bordaAll ? "收起 ▴" : `查看全部 ${borda.length} 名 ▾`}</button>` : "")
    : `<div class="mut" style="font-size:12.5px;">本房间未提交优先级排序投票。</div>`}`;
  const bm = document.getElementById("bordaMore");
  if (bm) bm.onclick = () => { STATE.bordaAll = !STATE.bordaAll; renderAftermath(s); };
  const t = s.verdict.telemetry || {};
  const tiles = [
    ["⚡", t.independent_blind_merges, "盲审撞车合并", "var(--s0)"],
    ["🔬", t.live_repro_verified_claims, "Live 实证议题", "var(--ok)"],
    ["🎚", t.refined_severity_or_track_without_dropping, "保留事实调级", "var(--info)"],
    ["🛑", t.stalemate_escalations, "拉锯熔断升级", "var(--bad)"],
    ["🧯", t.over_engineering_or_scope_challenges, "过度防御反驳", "var(--warn)"],
    ["🦄", t.preserved_minority_count, "少数派保留", "var(--s4)"],
  ];
  document.getElementById("telemetryPanel").innerHTML = `<h3>🧪 反从众成就</h3><div class="tiles">${tiles.map(x =>
    `<div class="tile ${x[1] ? "" : "zero"}"><em>${x[0]}</em><b style="color:${x[1] ? x[3] : "inherit"}">${x[1] ?? 0}</b><span>${x[2]}</span></div>`).join("")}</div>`;

  const dvPanel = document.getElementById("decisionVotesPanel");
  const dVotes = s.verdict.decision_votes || {};
  const dNotes = s.verdict.decision_vote_notes || {};
  const dvKeys = Object.keys(dVotes);
  if (dvKeys.length) {
    dvPanel.classList.remove("hidden");
    dvPanel.innerHTML = `<h3>🗳 决策投票汇总</h3>${dvKeys.map(cid => {
      const c = byId[cid];
      const tallies = Object.entries(dVotes[cid] || {}).sort((a, b) => b[1].length - a[1].length);
      const notes = Array.isArray(dNotes[cid]) ? dNotes[cid] : [];
      return `<div class="opt" style="margin-bottom:8px;">
        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
          <button class="clink" data-open="${esc(cid)}">${esc(cid)}</button>
          <b>${esc(c ? claimTitle(c) : cid)}</b>
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:6px;">
          ${tallies.map(([opt, voters], idx) => `<span class="badge ${idx === 0 ? "gold" : ""}">${esc(opt)} · ${voters.length} 票 (${voters.map(v => esc(seatOf(v) || v)).join(", ")})</span>`).join("")}
        </div>
        ${notes.length ? `<div class="vote-notes">${notes.map(n => `<div class="vote-note">${ava(seatOf(n.actor), "xs")}<div class="vn-body"><b>${esc(seatName(s, seatOf(n.actor)))}</b> <span class="pill">${esc(n.option)}</span><div class="mut" style="margin-top:2px;">${esc(n.note)}</div></div></div>`).join("")}</div>` : ""}
      </div>`;
    }).join("")}`;
  } else {
    dvPanel.classList.add("hidden");
    dvPanel.innerHTML = "";
  }

  const adrPanel = document.getElementById("adrPreviewPanel");
  const mdOrig = String(s.verdict.markdown_report || "");
  const mdZh = String(s.verdict.markdown_report_translated || "");
  let mdShown = mdOrig;
  let mdModeLabel = "原文";
  if (STATE.langMode === "zh" && mdZh) {
    mdShown = mdZh;
    mdModeLabel = "中文";
  } else if (STATE.langMode === "bilingual" && mdZh) {
    mdShown = `${mdZh}\n\n---\n\n${mdOrig}`;
    mdModeLabel = "双语";
  }
  adrPanel.innerHTML = `<div class="adr-head">
      <h3 style="margin:0;">📄 Markdown ADR 预览 <span class="pill">${mdModeLabel}</span></h3>
      <button class="btn" id="adrPreviewToggle">${STATE.adrPreviewOpen ? "收起 ADR ▴" : "展开 ADR 预览 ▾"}</button>
    </div>
    ${STATE.adrPreviewOpen ? `<pre class="adr-pre">${esc(mdShown)}</pre>` : ""}`;
  document.getElementById("adrPreviewToggle").onclick = () => { STATE.adrPreviewOpen = !STATE.adrPreviewOpen; renderAftermath(s); };
}

/* ---------------- tray ---------------- */
function renderTray(s) {
  const tray = document.getElementById("tray");
  const active = s.claims_visible ? s.claims.filter(isActive) : [];
  if (STATE.view !== "board" || !active.length || s.phase === "blind") { tray.classList.add("hidden"); return; }
  tray.classList.remove("hidden");
  const st = ensureRoomSignoffState(s.room_id);
  const picks = loadPicks(s.room_id);
  const done = active.filter(c => picks[c.claim_id]).length;
  const total = active.length;
  const cnt = k => active.filter(c => picks[c.claim_id] && picks[c.claim_id].decision === k).length;
  const complete = done === total;
  const hasAny = done > 0 || Boolean((st.summary || "").trim());
  tray.classList.toggle("complete", complete);
  const saveCls = STATE.signoffStatus === "saved" ? " saved" : (STATE.signoffStatus === "saving" ? " saving" : (STATE.signoffStatus === "error" ? " err" : ""));
  tray.innerHTML = `<span style="color:var(--fg)">${ring(total ? done / total : 0, "var(--gold)", 42, `${Math.round((total ? done / total : 0) * 100)}%`)}</span>
    <div class="txt"><b>${complete ? "🏆 全部裁决完成" : `人类裁决 ${done}/${total}`}</b><br/><span class="mut">✓ ${cnt("adopt")} · ✎ ${cnt("modify")} · ⏸ ${cnt("defer")} · ✕ ${cnt("reject")}</span></div>
    <input class="tray-summary-in" id="signoffSummaryIn" placeholder="房间总评/拍板备注（写入 SQLite）" value="${esc(st.summary || "")}" />
    <span class="save-state${saveCls}" id="signoffSaveState">${esc(STATE.signoffStatusText || "")}</span>
    <button class="btn" id="saveSignoffBtn" title="立即保存到 SQLite">💾 保存</button>
    ${hasAny ? `<button class="ghostbtn" id="clearPicksBtn" title="清空本房间所有裁决">清空</button>` : ""}
    <button class="go" id="copyPicksBtn" ${hasAny ? "" : "disabled"}>📋 复制拍板指令回 T3</button>`;
  const sumIn = document.getElementById("signoffSummaryIn");
  sumIn.oninput = () => {
    const curSt = ensureRoomSignoffState(s.room_id);
    curSt.summary = sumIn.value;
    scheduleSignoffSave(s.room_id, false);
  };
  sumIn.onblur = () => {
    if (STATE.pendingTrayRender && STATE.snapshot) {
      STATE.pendingTrayRender = false;
      renderTray(STATE.snapshot);
    }
  };
  document.getElementById("saveSignoffBtn").onclick = () => scheduleSignoffSave(s.room_id, true);
  const clr = document.getElementById("clearPicksBtn");
  if (clr) clr.onclick = () => {
    if (clr.dataset.armed) {
      STATE.migratedRooms.add(s.room_id);
      saveLegacyPicks(s.room_id, {});
      STATE.signoffByRoom[s.room_id] = { decisions: {}, summary: "", updated_at: null, signed_off: false, markdown_checklist: "" };
      STATE.completeToasted = false;
      scheduleSignoffSave(s.room_id, true);
      renderSnapshot();
      toast("已清空本房间裁决");
      return;
    }
    clr.dataset.armed = "1"; clr.textContent = "再点一次确认"; clr.style.color = "var(--bad)";
    setTimeout(() => { if (clr.isConnected) { delete clr.dataset.armed; clr.textContent = "清空"; clr.style.color = ""; } }, 2500);
  };
  document.getElementById("copyPicksBtn").onclick = () => copyPicks(s);
}
function copyPicks(s) {
  const st = ensureRoomSignoffState(s.room_id);
  const picks = loadPicks(s.room_id);
  const byId = Object.fromEntries(s.claims.filter(isActive).map(c => [c.claim_id, c]));
  const lines = [`[Human Sign-off for ${s.room_id} — ${s.title}]`];
  if (st.summary && st.summary.trim()) lines.push(`Summary: ${st.summary.trim()}`);
  const groups = { adopt: [], modify: [], defer: [], reject: [] };
  Object.entries(picks).forEach(([cid, p]) => {
    const claim = byId[cid];
    if (!claim || !groups[p.decision]) return;
    const title = claimTitle(claim);
    const note = p.note && p.note.trim() ? ` — ${p.note.trim()}` : "";
    groups[p.decision].push(`[ ] ${cid} [${claim.severity}] (${title})${note}`);
  });
  if (groups.adopt.length) lines.push("- ADOPT:\n  - " + groups.adopt.join("\n  - "));
  if (groups.modify.length) lines.push("- ADOPT WITH MODIFICATION:\n  - " + groups.modify.join("\n  - "));
  if (groups.defer.length) lines.push("- DEFER:\n  - " + groups.defer.join("\n  - "));
  if (groups.reject.length) lines.push("- REJECT:\n  - " + groups.reject.join("\n  - "));
  copyText(lines.join("\n"), "人类拍板指令");
}

/* ---------------- drawer ---------------- */
const drawer = document.getElementById("drawer");
const scrim = document.getElementById("scrim");
function openClaim(id) {
  if (!STATE.snapshot || !STATE.snapshot.claims.some(c => c.claim_id === id)) return;
  STATE.openId = id;
  renderDrawer(true);
  drawer.classList.add("on");
  drawer.setAttribute("aria-hidden", "false");
  scrim.classList.add("on");
}
function closeDrawer() {
  STATE.openId = null;
  drawer.classList.remove("on");
  drawer.setAttribute("aria-hidden", "true");
  scrim.classList.remove("on");
}
function stepClaim(dir) {
  const list = STATE.lastList;
  const i = list.indexOf(STATE.openId);
  if (i < 0) return;
  const j = i + dir;
  if (j >= 0 && j < list.length) openClaim(list[j]);
}
function renderDrawer(resetScroll) {
  const s = STATE.snapshot;
  const c = s && s.claims.find(x => x.claim_id === STATE.openId);
  if (!c) { closeDrawer(); return; }
  const prevBody = drawer.querySelector(".d-body");
  const keepScroll = !resetScroll && prevBody ? prevBody.scrollTop : 0;
  const tr = c.translation || null;
  const trG = tr && Array.isArray(tr.grounding_details) ? tr.grounding_details : null;
  const trO = tr && Array.isArray(tr.options) ? tr.options : null;
  const picks = loadPicks(s.room_id);
  const pk = isActive(c) ? picks[c.claim_id] : null;
  const idx = STATE.lastList.indexOf(c.claim_id);
  const votes = s.verdict && s.verdict.decision_votes ? s.verdict.decision_votes[c.claim_id] : null;
  const voteNotes = s.verdict && s.verdict.decision_vote_notes && Array.isArray(s.verdict.decision_vote_notes[c.claim_id])
    ? s.verdict.decision_vote_notes[c.claim_id] : [];
  drawer.style.setProperty("--r", sevColor(c.severity));
  const sevText = c.original_severity && c.original_severity !== c.severity ? `${c.original_severity}→${c.severity}` : c.severity;

  const grounding = (c.grounding || []).map((g, gi) => `
    <div class="evi">${tierTag(g.tier || "static")}<div style="min-width:0;">
      <code>${esc(g.ref)}</code>
      <div class="ed"><span class="mono" style="font-size:10.5px;color:var(--s0);">${esc(g.type)}</span> ${renderText(g.detail, trG && trG[gi], true)}</div>
    </div></div>`).join("");
  const corroborated = (c.corroborated_grounding || []).flatMap(mg => (mg.grounding || []).map(g => `
    <div class="evi">${tierTag(g.tier || "static")}<div style="min-width:0;">
      <span class="badge" style="padding:0 6px;margin-bottom:3px;">⚡ 并入自 ${esc(mg.from_claim_id)} · ${esc(mg.from_label || "")}</span><br/>
      <code>${esc(g.ref)}</code><div class="ed"><span class="mono" style="font-size:10.5px;color:var(--s0);">${esc(g.type || "")}</span> ${esc(g.detail)}</div>
    </div></div>`)).join("");
  const options = (c.options || []).map((o, oi) => {
    const ot = trO && trO[oi];
    const optName = String(o.option || "").trim();
    let voteHtml = "";
    if (votes) {
      const key = Object.keys(votes).find(k => k.trim().toLowerCase() === optName.toLowerCase());
      const voters = key ? votes[key] : [];
      if (voters && voters.length) voteHtml = `<div class="votes">🗳 ${voters.map(v => ava(seatOf(v), "xs")).join("")} <span>${voters.length} 票</span></div>`;
    }
    return `<div class="opt ${o.recommended ? "rec" : ""}"><b>${o.recommended ? "★ " : ""}${renderText(o.option, ot && ot.option, true)}</b>
      <div class="pc"><span>👍 ${renderText(o.pros || "—", ot && ot.pros, true)}</span><span>👎 ${renderText(o.cons || "—", ot && ot.cons, true)}</span></div>${voteHtml}</div>`;
  }).join("");
  let extraVotes = "";
  if (votes && !(c.options || []).length) {
    extraVotes = Object.entries(votes).map(([opt, voters]) =>
      `<div class="opt"><b>${esc(opt)}</b><div class="votes">🗳 ${voters.map(v => ava(seatOf(v), "xs")).join("")} <span>${voters.length} 票</span></div></div>`).join("");
  }
  const voteNotesHtml = voteNotes.length ? `<div class="vote-notes">${voteNotes.map(n =>
    `<div class="vote-note">${ava(seatOf(n.actor), "xs")}<div class="vn-body"><b>${esc(seatName(s, seatOf(n.actor)))}</b> <span class="pill">${esc(n.option)}</span><div class="mut" style="margin-top:2px;">${esc(n.note)}</div></div></div>`).join("")}</div>` : "";
  const actions = (c.actions || []).map(a => {
    const seat = seatOf(a.actor_label);
    const actGrounding = (a.grounding || []).length ? `<div class="act-evi-list">${(a.grounding || []).map(g => `
      <div class="act-evi">${tierTag(g.tier || "static")}<div style="min-width:0;">
        <code>${esc(g.ref)}</code>
        <div class="ed"><span class="mono" style="font-size:10px;color:var(--s0);">${esc(g.type || "")}</span> ${esc(g.detail)}</div>
      </div></div>`).join("")}</div>` : "";
    return `<div class="bubble ${esc(a.action)}">${ava(seat, "sm")}<div class="bd">
      <div class="hd"><b>${esc(seatName(s, seat))}</b><span class="act a-${esc(a.action)}">${ACT[a.action] || esc(a.action)}</span>
        ${a.challenge_reason ? `<span class="badge bad" style="padding:0 6px;">${esc(REASON[a.challenge_reason] || a.challenge_reason)}</span>` : ""}
        ${a.proposed_severity ? `<span class="badge" style="padding:0 6px;">→ ${esc(a.proposed_severity)}</span>` : ""}
        ${a.proposed_track ? `<span class="badge" style="padding:0 6px;">${esc(TRACK[a.proposed_track] || a.proposed_track)}</span>` : ""}
        ${a.refuted_by_action_id != null ? `<span class="badge" style="padding:0 6px;">据 #${a.refuted_by_action_id}</span>` : ""}
        <span class="mono" style="margin-left:auto;font-size:10.5px;">#${a.id}</span></div>
      <div>${renderText(a.note, a.note_translated, true)}</div>
      ${actGrounding}
    </div></div>`;
  }).join("");

  drawer.innerHTML = `
    <div class="d-head">
      <div class="d-nav">
        <button id="dPrev" ${idx > 0 ? "" : "disabled"} title="上一张 (←)" aria-label="上一张">‹</button>
        <button id="dNext" ${idx >= 0 && idx < STATE.lastList.length - 1 ? "" : "disabled"} title="下一张 (→)" aria-label="下一张">›</button>
        <button id="dClose" title="关闭 (Esc)" aria-label="关闭">✕</button>
      </div>
      <div class="d-tags">
        <span class="gem" style="--r:${sevColor(c.severity)}">${esc(sevText)}</span>
        <span class="cid">${esc(c.claim_id)} · ${esc(c.kind)} · ${TRACK[c.track] || esc(c.track)} · ${esc(c.effort)}</span>
        <span class="stamp st-${statusKey(c)}">${esc(statusLabel(c))}</span>
      </div>
      <h2>${renderText(c.title, tr && tr.title)}</h2>
      <div class="d-meta">${ava(c.author_seat, "xs")} <span><b style="color:var(--fg)">${esc(seatName(s, c.author_seat))}</b> 提出</span>
        <span>· 共识 ${esc(c.consensus_ratio)}</span><span>· 置信 ${Math.round(Number(c.confidence || 0) * 100)}%</span>
        <span>· ${c.peer_review_count || 0} 位同行复核</span>${tierTag(c.highest_verification_tier)}
        ${idx >= 0 ? `<span class="mono" style="margin-left:auto;">${idx + 1} / ${STATE.lastList.length}</span>` : ""}</div>
    </div>
    <div class="d-body">
      ${c.stalemate ? `<div class="evi" style="border-color:var(--bad);"><span class="tier" style="background:var(--bad);color:#fff;">🛑 熔断</span><div>该议题拉锯达到 ${s.max_claim_rounds} 轮，已升级为人工裁决，请你拍板。</div></div>` : ""}
      <div><h4>📜 陈述</h4><p>${renderText(c.statement, tr && tr.statement)}</p></div>
      ${(c.merged_from_claims || []).length > 1 ? `<div><h4>⚡ 盲审撞车</h4><div class="mut" style="font-size:12.5px;">${c.independent_blind_convergers} 位选手独立发现，合并自 ${c.merged_from_claims.map(x => `<span class="mono">${esc(x)}</span>`).join("、")}</div></div>` : ""}
      ${grounding || corroborated ? `<div><h4>🧾 证据（${(c.grounding || []).length + (c.corroborated_grounding || []).reduce((n, m) => n + (m.grounding || []).length, 0)}）</h4>${grounding}${corroborated}</div>` : ""}
      ${options || extraVotes || voteNotesHtml ? `<div><h4>🧭 方案对比${votes ? " · 决策投票" : ""}</h4>${options}${extraVotes}${voteNotesHtml}</div>` : ""}
      ${actions ? `<div><h4>⚔️ 交锋（${c.actions.length} 回合）</h4>${actions}</div>` : `<div><h4>⚔️ 交锋</h4><div class="mut" style="font-size:12.5px;">尚无同行出手</div></div>`}
      ${c.mitigation ? `<div><h4>🛠 建议行动</h4><p>${renderText(c.mitigation, tr && tr.mitigation)}</p></div>` : ""}
    </div>
    ${isActive(c) && s.phase !== "blind" ? `<div class="d-foot">
      <div class="lbl"><span>你的裁决 — 自动持久化到 SQLite</span><span class="mono">1-4 快捷键</span></div>
      <div class="choices">${DEC_KEYS.map((k, i) => `<button class="ch ${k} ${pk && pk.decision === k ? "on" : ""}" data-dec="${k}"><em>${DEC[k][0]}</em>${DEC[k][1]}<kbd>${i + 1}</kbd></button>`).join("")}</div>
      ${pk ? `<input class="note-in" id="noteIn" placeholder="可选批注（如：默认仍需 @ 机器人）" value="${esc(pk.note || "")}" />` : ""}
    </div>` : (!isActive(c) ? `<div class="d-foot inactive">🗃 该议题已${c.status === "merged" ? "合并" : "撤回"}，不参与人类裁决与拍板导出</div>` : "")}`;

  const body = drawer.querySelector(".d-body");
  if (body) body.scrollTop = keepScroll;
  document.getElementById("dClose").onclick = closeDrawer;
  document.getElementById("dPrev").onclick = () => stepClaim(-1);
  document.getElementById("dNext").onclick = () => stepClaim(1);
  drawer.querySelectorAll("[data-dec]").forEach(b => { b.onclick = (e) => pickDecision(b.dataset.dec, e); });
  const note = document.getElementById("noteIn");
  if (note) {
    note.oninput = () => {
      const st = ensureRoomSignoffState(s.room_id);
      if (st.decisions[c.claim_id]) {
        st.decisions[c.claim_id].note = note.value;
        scheduleSignoffSave(s.room_id, false);
      }
    };
    note.onblur = () => {
      if (STATE.pendingDrawerRender && STATE.openId) {
        STATE.pendingDrawerRender = false;
        renderDrawer();
      }
    };
  }
}
function pickDecision(dec, ev) {
  const s = STATE.snapshot;
  if (!s || !STATE.openId) return;
  const cid = STATE.openId;
  const c = s.claims.find(x => x.claim_id === cid);
  if (!c || !isActive(c) || s.phase === "blind") return;
  const st = ensureRoomSignoffState(s.room_id);
  const cur = prunePicksForSnapshot(s, st.decisions);
  if (cur[cid] && cur[cid].decision === dec) {
    delete cur[cid];
  } else {
    cur[cid] = { decision: dec, note: (cur[cid] && cur[cid].note) || "" };
    if (ev && ev.clientX) xp(ev, `${DEC[dec][0]} ${DEC[dec][1]}`);
  }
  st.decisions = cur;
  scheduleSignoffSave(s.room_id, false);
  const active = s.claims.filter(isActive);
  const allDone = active.every(x => cur[x.claim_id]);
  if (allDone && !STATE.completeToasted) { STATE.completeToasted = true; toast("🏆 全部议题裁决完成！已自动保存到 SQLite"); }
  if (!allDone) STATE.completeToasted = false;
  renderDeck(s);
  if (!isEditingInside(document.getElementById("tray"))) renderTray(s);
  renderDrawer();
}
scrim.onclick = closeDrawer;
document.addEventListener("keydown", (e) => {
  const typing = e.target && (e.target.tagName === "INPUT" || e.target.tagName === "TEXTAREA");
  if (e.key === "Escape") { if (typing) e.target.blur(); closeDrawer(); toggleRoomMenu(false); return; }
  if (!STATE.openId || typing || e.metaKey || e.ctrlKey || e.altKey) return;
  if (e.key === "ArrowLeft") { e.preventDefault(); stepClaim(-1); }
  else if (e.key === "ArrowRight") { e.preventDefault(); stepClaim(1); }
  else if (["1", "2", "3", "4"].includes(e.key)) { e.preventDefault(); pickDecision(DEC_KEYS[Number(e.key) - 1]); }
});
document.body.addEventListener("click", (e) => {
  const t = e.target.closest("[data-open]");
  if (t && !drawer.contains(t)) openClaim(t.dataset.open);
});

/* ---------------- leaderboard ---------------- */
function crownSets(models) {
  const eligible = models.filter(m => (m.reviewed_claims || 0) > 0);
  const out = {};
  if (eligible.length < 2) return out;
  const spec = { reviewed_claims: "max", rejection_rate: "min", blind_convergence_hits: "max", live_repro_groundings: "max", challenges_upheld: "max" };
  Object.entries(spec).forEach(([k, dir]) => {
    const pool = k === "rejection_rate"
      ? eligible.filter(m => m.rejection_rate != null && m.sufficient_sample !== false)
      : eligible;
    if (pool.length < 2) return;
    const vals = pool.map(m => Number(m[k] || 0));
    const best = dir === "max" ? Math.max(...vals) : Math.min(...vals);
    if (dir === "max" && best <= 0) return;
    if (vals.every(v => v === best)) return;
    out[k] = new Set(pool.filter(m => Number(m[k] || 0) === best).map(m => m.model));
  });
  return out;
}
function modelColor(name) {
  let h = 0;
  for (const ch of String(name)) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  return `var(--s${h % 6})`;
}
function fmtCi(ci) {
  if (!Array.isArray(ci) || ci.length !== 2) return "";
  return `<span class="ci-sub" title="Wilson 95% 置信区间">95% CI [${ci[0]}%, ${ci[1]}%]</span>`;
}
function lowSampleTag(sufficient, threshold) {
  if (sufficient !== false) return "";
  return `<span class="low-sample" title="已复核样本数低于阈值 ${threshold}，比率仅供参考">样本不足</span>`;
}
function renderStats() {
  const data = STATE.statsData;
  if (!data) return;
  const minSample = data.min_sample_threshold || 5;
  document.getElementById("statsHeadline").innerHTML = [
    [data.rooms_scanned, "统计房间", ""],
    [data.total_reviewed_claims, "已交叉复核议题", ""],
    [data.total_retracted_claims, "事实被否决撤回", "var(--bad)"],
    [`${data.overall_rejection_rate_pct}%`, "综合事实否决率", "var(--s0)"],
  ].map(k => `<div class="kpi"><b style="color:${k[2] || "inherit"}">${k[0]}</b><span>${k[1]}</span></div>`).join("");
  const tbody = document.getElementById("statsBody");
  const toggleAllBtn = document.getElementById("toggleAllStatsBtn");
  const models = Array.isArray(data.models) ? data.models : [];
  if (!models.length) {
    toggleAllBtn.classList.add("hidden");
    tbody.innerHTML = `<tr><td colspan="11" class="mut" style="text-align:center;padding:30px;">暂无已复核历史数据 — 完成第一场审议后这里会出现选手战绩。</td></tr>`;
    return;
  }
  const crowns = crownSets(models);
  const cr = (k, m, v) => crowns[k] && crowns[k].has(m.model) ? `<span class="crown">${v}</span>` : v;
  const expandableModels = models.filter(m => Array.isArray(m.reasoning_efforts) && m.reasoning_efforts.length > 1).map(m => m.model);
  const hasAnyExpandable = expandableModels.length > 0;
  const allExpanded = hasAnyExpandable && expandableModels.every(name => STATE.statsExpanded.has(name));
  toggleAllBtn.classList.toggle("hidden", !hasAnyExpandable);
  toggleAllBtn.textContent = allExpanded ? "− 全部收起" : "＋ 全部展开";
  const maxRate = Math.max(10, ...models.map(m => Number(m.rejection_rate || 0)));

  tbody.innerHTML = models.map(m => {
    const efforts = Array.isArray(m.reasoning_efforts) ? m.reasoning_efforts : [];
    const canExpand = efforts.length > 1;
    const isExp = canExpand && STATE.statsExpanded.has(m.model);
    const effortNames = efforts.map(e => effortLabel(e.reasoning_effort)).join("、");
    const lead = canExpand
      ? `<button type="button" class="expand-btn ${isExp ? "expanded" : ""}" aria-expanded="${isExp}" title="${isExp ? "收起" : "展开"}不同思考强度">${isExp ? "−" : "+"}</button>`
      : (hasAnyExpandable ? `<span class="expand-spacer"></span>` : "");
    const suffix = canExpand
      ? `<span class="pill" title="包含思考强度：${esc(effortNames)}">${efforts.length} 档</span>`
      : (efforts.length === 1 ? effortBadge(efforts[0].reasoning_effort) : "");
    const initial = String(m.model || "?").replace(/^[^a-zA-Z0-9]+/, "").charAt(0).toUpperCase() || "?";
    const rejText = m.rejection_rate != null ? `${m.rejection_rate}%` : "—";
    const chalText = `${m.challenges_upheld}/${m.challenges_issued}` + (m.challenge_upheld_rate != null ? ` (${m.challenge_upheld_rate}%)` : "");
    const parent = `
      <tr class="model-row ${canExpand ? "expandable" : ""}" ${canExpand ? `data-model="${esc(m.model)}"` : ""}>
        <td><div class="model-cell">${lead}<span class="ava sm" style="--c:${modelColor(m.model)}">${esc(initial)}</span><b>${esc(m.model)}</b>${suffix}${lowSampleTag(m.sufficient_sample, minSample)}</div></td>
        <td class="num">${m.rooms_participated}</td>
        <td class="num">${cr("reviewed_claims", m, m.reviewed_claims)}</td>
        <td class="num">${m.retracted_claims}</td>
        <td class="num"><span class="rate"><i style="--w:${Math.min(100, (Number(m.rejection_rate || 0) / maxRate) * 100)}%"></i>${cr("rejection_rate", m, `<b>${rejText}</b>`)}</span>${fmtCi(m.rejection_rate_ci)}</td>
        <td class="num">${m.refined_only_claims}</td>
        <td class="num">${cr("blind_convergence_hits", m, m.blind_convergence_hits)}</td>
        <td class="num">${cr("live_repro_groundings", m, m.live_repro_groundings)}</td>
        <td class="num">${cr("challenges_upheld", m, chalText)}${fmtCi(m.challenge_upheld_rate_ci)}</td>
        <td class="num">${m.over_engineering_flagged}</td>
        <td class="num">${m.clean_override_misses}/${m.clean_overrides}</td>
      </tr>`;
    if (!isExp) return parent;
    const children = efforts.map((e, i) => {
      const last = i === efforts.length - 1;
      const raw = Array.isArray(e.raw_models) && e.raw_models.length ? e.raw_models.join(", ") : "";
      const eRej = e.rejection_rate != null ? `${e.rejection_rate}%` : "—";
      const eChal = `${e.challenges_upheld}/${e.challenges_issued}` + (e.challenge_upheld_rate != null ? ` (${e.challenge_upheld_rate}%)` : "");
      return `
        <tr class="effort-row ${last ? "effort-last" : ""}">
          <td class="effort-cell"${raw ? ` title="原始标识：${esc(raw)}"` : ""}><span class="effort-branch">${last ? "└" : "├"}</span>${effortBadge(e.reasoning_effort) || `<span class="eff">默认</span>`} ${lowSampleTag(e.sufficient_sample, minSample)}</td>
          <td class="num">${e.rooms_participated}</td>
          <td class="num">${e.reviewed_claims}</td>
          <td class="num">${e.retracted_claims}</td>
          <td class="num">${eRej}${fmtCi(e.rejection_rate_ci)}</td>
          <td class="num">${e.refined_only_claims}</td>
          <td class="num">${e.blind_convergence_hits}</td>
          <td class="num">${e.live_repro_groundings}</td>
          <td class="num">${eChal}${fmtCi(e.challenge_upheld_rate_ci)}</td>
          <td class="num">${e.over_engineering_flagged}</td>
          <td class="num">${e.clean_override_misses}/${e.clean_overrides}</td>
        </tr>`;
    }).join("");
    return parent + children;
  }).join("");

  tbody.querySelectorAll(".model-row.expandable").forEach(row => {
    row.onclick = () => {
      if (window.getSelection && window.getSelection().toString()) return;
      const name = row.dataset.model;
      if (!name) return;
      if (STATE.statsExpanded.has(name)) STATE.statsExpanded.delete(name); else STATE.statsExpanded.add(name);
      renderStats();
    };
  });
}
async function loadStats() {
  try {
    const res = await fetch("/api/stats");
    STATE.statsData = await res.json();
    renderStats();
  } catch (e) { toast("排行榜加载失败"); }
}
document.getElementById("toggleAllStatsBtn").onclick = () => {
  const models = (STATE.statsData && STATE.statsData.models) || [];
  const expandable = models.filter(m => Array.isArray(m.reasoning_efforts) && m.reasoning_efforts.length > 1).map(m => m.model);
  const allExpanded = expandable.length > 0 && expandable.every(name => STATE.statsExpanded.has(name));
  if (allExpanded) STATE.statsExpanded.clear(); else expandable.forEach(name => STATE.statsExpanded.add(name));
  renderStats();
};
document.getElementById("refreshStatsBtn").onclick = loadStats;

document.querySelectorAll(".tab-btn").forEach(btn => {
  btn.onclick = () => setView(btn.dataset.view);
});

initTheme();
fetchRooms();
</script>
</body>
</html>
"""
