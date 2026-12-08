"""Read-only Sci-Fi Starbridge Command Deck Web UI for live multi-LLM deliberation."""

from __future__ import annotations

import json

from deliberation_mcp.board import _BLIND_OVERLAP_TAGS

UI_HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>黑板讨论室 · DELIBERATION STARBRIDGE</title>
<style>
  *, *::before, *::after { box-sizing: border-box; }
  html, body {
    margin: 0; padding: 0; min-height: 100%;
    background: #020710;
    color: #f0faff;
    font-family: "PingFang SC", "Hiragino Sans GB", "Noto Sans SC", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    -webkit-font-smoothing: antialiased;
  }

  .bridge {
    --bg: #020710;
    --line: #17526e;
    --line-hi: #2994be;
    --cy: #00e5ff;
    --ok: #26ffa0;
    --am: #ffb020;
    --mg: #ff2bd6;
    --vio: #a970ff;
    --fg: #f0faff;
    --fg2: #d2eaf8;
    --mut: #83aec8;
    --dim: #4c758f;
    --mono: ui-monospace, SFMono-Regular, "SF Mono", Menlo, Consolas, monospace;

    position: relative;
    min-height: 100vh;
    width: 100%;
    padding: 16px 20px 26px;
    color: var(--fg);
    background:
      radial-gradient(740px 620px at 49% 46%, rgba(0, 229, 255, 0.14) 0%, rgba(0, 140, 200, 0.06) 44%, transparent 74%),
      radial-gradient(560px 340px at 10% 8%, rgba(169, 112, 255, 0.09), transparent 70%),
      radial-gradient(560px 340px at 90% 86%, rgba(255, 43, 214, 0.08), transparent 70%),
      linear-gradient(rgba(0, 229, 255, 0.05) 1px, transparent 1px) 0 0 / 20px 20px,
      linear-gradient(90deg, rgba(0, 229, 255, 0.05) 1px, transparent 1px) 0 0 / 20px 20px,
      linear-gradient(rgba(30, 115, 152, 0.27) 1px, transparent 1px) 0 0 / 80px 80px,
      linear-gradient(90deg, rgba(30, 115, 152, 0.27) 1px, transparent 1px) 0 0 / 80px 80px,
      var(--bg);
    font-size: 13.5px;
    line-height: 1.55;
  }
  .shell { max-width: 1520px; margin: 0 auto; position: relative; }

  button, select { font: inherit; color: inherit; }
  button { cursor: pointer; }
  .mono { font-family: var(--mono); }

  /* Chamfered tactical HUD frames: luminous neon edges, 100% opaque crisp interior */
  .frame {
    --accent: var(--cy);
    position: relative;
    min-width: 0;
    background: linear-gradient(180deg, #091a2c 0%, #05101c 100%);
    border: 1px solid var(--line);
    padding: 13px 15px;
    clip-path: polygon(0 12px, 12px 0, 100% 0, 100% calc(100% - 12px), calc(100% - 12px) 100%, 0 100%);
    box-shadow:
      inset 0 1px 0 rgba(0, 229, 255, 0.18),
      inset 0 0 28px rgba(0, 229, 255, 0.03),
      0 10px 30px rgba(0, 0, 0, 0.5);
  }
  .frame::before {
    content: "";
    position: absolute; left: 12px; top: 0; width: 68px; height: 2px;
    background: var(--accent);
    box-shadow: 0 0 12px var(--accent), 0 0 4px #ffffff;
  }
  .frame::after {
    content: "";
    position: absolute; right: 12px; bottom: 0; width: 32px; height: 2px;
    background: var(--accent);
    opacity: .55;
  }

  .lbl {
    font-family: var(--mono);
    font-size: 10.5px;
    font-weight: 700;
    letter-spacing: 2.2px;
    color: var(--accent);
    text-transform: uppercase;
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
    margin-bottom: 10px;
  }
  .lbl span { color: var(--mut); font-weight: 600; letter-spacing: 1.1px; }

  /* TOP TACTICAL RAIL */
  .rail {
    display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap;
    margin-bottom: 14px; padding: 8px 13px;
    background: linear-gradient(90deg, #071625 0%, #05111d 60%, #071625 100%);
    border: 1px solid #18516d;
    clip-path: polygon(0 8px, 8px 0, 100% 0, 100% calc(100% - 8px), calc(100% - 8px) 100%, 0 100%);
  }
  .rail-left, .rail-right { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; min-width: 0; }
  .rail-left { flex: 1; }
  .brand {
    display: inline-flex; align-items: center; gap: 7px; flex-shrink: 0;
    font-family: var(--mono); font-size: 11.5px; font-weight: 800; letter-spacing: 1.6px; color: var(--cy);
  }
  .brand i {
    width: 9px; height: 9px; background: var(--cy);
    clip-path: polygon(50% 0, 100% 50%, 50% 100%, 0 50%);
    box-shadow: 0 0 10px var(--cy);
  }
  .brand small { color: var(--mut); font-weight: 600; letter-spacing: .5px; font-size: 11px; }
  .room-sel {
    flex: 1; min-width: 210px; max-width: 520px;
    padding: 5px 10px;
    background: #0a1f33; border: 1px solid #206385; color: var(--fg);
    font-size: 12.5px; outline: none;
  }
  .room-sel:focus { border-color: var(--cy); box-shadow: 0 0 0 1px rgba(0,229,255,0.35); }
  .room-sel option { background: #071523; color: #f0faff; }
  .tool-btn {
    font-family: var(--mono); font-size: 11px; font-weight: 700; letter-spacing: .5px;
    padding: 5px 11px; background: #0a1f32; border: 1px solid #2d6f8f; color: #b2e2f7;
    white-space: nowrap; transition: .15s;
    clip-path: polygon(6px 0, 100% 0, 100% calc(100% - 6px), calc(100% - 6px) 100%, 0 100%, 0 6px);
  }
  .tool-btn:hover { border-color: var(--cy); color: #ffffff; }
  .tool-btn.anon { border-color: var(--vio); color: #dec9ff; background: rgba(169, 112, 255, 0.16); }
  .tool-btn.ok { border-color: var(--ok); color: var(--ok); }
  .nav-tabs { display: inline-flex; gap: 4px; flex-shrink: 0; }
  .ntab {
    font-family: var(--mono); font-size: 11px; font-weight: 700; letter-spacing: .6px;
    padding: 5px 11px; background: #081a2b; border: 1px solid #1b5674; color: var(--mut);
    white-space: nowrap; transition: .15s;
    clip-path: polygon(6px 0, 100% 0, 100% calc(100% - 6px), calc(100% - 6px) 100%, 0 100%, 0 6px);
  }
  .ntab:hover { border-color: var(--cy); color: var(--fg); }
  .ntab.on { background: var(--cy); color: #021019; border-color: var(--cy); box-shadow: 0 0 13px rgba(0,229,255,0.45); }
  .hidden { display: none !important; }
  .live-pill {
    display: inline-flex; align-items: center; gap: 6px;
    font-family: var(--mono); font-size: 11px; letter-spacing: 1px; color: var(--mut);
    padding: 4px 9px; background: #061320; border: 1px solid #164760;
  }
  .live-pill i { width: 8px; height: 8px; border-radius: 50%; background: var(--dim); }
  .live-pill.ok { color: var(--ok); border-color: rgba(38,255,160,0.4); }
  .live-pill.ok i { background: var(--ok); box-shadow: 0 0 8px var(--ok); animation: blink 1.5s infinite; }
  .live-pill.warn { color: var(--am); border-color: rgba(255,176,32,0.45); }
  .live-pill.warn i { background: var(--am); animation: blink .9s infinite; }
  @keyframes blink { 0%, 100% { opacity: 1; } 50% { opacity: .3; } }

  /* COMMAND HEADER — Always compact & balanced; long briefing/decision expand cleanly full-width below */
  .top {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto auto;
    gap: 14px;
    margin-bottom: 12px;
    align-items: stretch;
  }
  .mission { display: flex; flex-direction: column; justify-content: center; }
  .mission h1 {
    margin: 1px 0 4px;
    font-size: 18px; font-weight: 700; color: #f6fbff; letter-spacing: .2px; line-height: 1.32;
  }
  .topic-clamp {
    margin: 0; font-size: 12.5px; color: var(--fg2); opacity: .86;
    display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden;
  }
  .brief-toggles { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-top: 7px; }
  .mini-btn {
    font-family: var(--mono); font-size: 10.5px; font-weight: 700; letter-spacing: .5px;
    padding: 2px 9px; background: #0a2034; border: 1px solid #236587; color: #9fdcf5;
    transition: .15s;
  }
  .mini-btn:hover { border-color: var(--cy); color: #ffffff; }
  .mini-btn.on { border-color: var(--cy); background: rgba(0, 229, 255, 0.16); color: #ffffff; }
  .mini-btn.ok { border-color: rgba(38, 255, 160, 0.55); color: var(--ok); background: rgba(38, 255, 160, 0.08); }

  .drawer { margin-bottom: 12px; }
  .drawer-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; margin-bottom: 8px; }
  .guidelines {
    margin-top: 10px; padding: 9px 12px;
    background: #081828; border: 1px solid #154059; border-left: 3px solid var(--cy);
    font-size: 12.5px; color: var(--fg2);
  }
  .outcome-strip {
    margin-bottom: 12px; padding: 10px 14px;
    background: linear-gradient(90deg, #072222 0%, #061822 100%);
    border: 1px solid rgba(38, 255, 160, 0.48); border-left: 3px solid var(--ok);
    clip-path: polygon(0 8px, 8px 0, 100% 0, 100% calc(100% - 8px), calc(100% - 8px) 100%, 0 100%);
  }
  .outcome-top { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; }
  .outcome-title { font-size: 13.5px; color: #eafff6; font-weight: 600; }
  .outcome-title b { color: var(--ok); font-family: var(--mono); letter-spacing: 1px; margin-right: 8px; }
  .outcome-preview {
    margin-top: 5px; font-size: 12.5px; color: #cdebe0;
    display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden;
  }
  .outcome-full { margin-top: 8px; padding-top: 8px; border-top: 1px dashed rgba(38, 255, 160, 0.25); }

  .status-box { display: flex; align-items: center; gap: 14px; padding-right: 20px; min-width: 264px; }
  .hex-lg-wrap {
    position: relative; width: 60px; height: 68px; flex-shrink: 0;
    display: grid; place-items: center;
    filter: drop-shadow(0 0 12px var(--hc, #ffb020));
  }
  .hex-lg {
    width: 54px; height: 62px;
    clip-path: polygon(50% 0, 100% 25%, 100% 75%, 50% 100%, 0 75%, 0 25%);
    display: grid; place-items: center;
    font-family: var(--mono); font-weight: 900; font-size: 22px; color: #031018;
    position: relative;
  }
  .hex-lg::after {
    content: ""; position: absolute; inset: 0;
    background: repeating-linear-gradient(transparent 0 3px, rgba(0, 0, 0, 0.16) 3px 5px);
  }
  .status-box b { display: block; font-family: var(--mono); font-size: 17px; letter-spacing: 1.8px; line-height: 1.15; }
  .status-box small { display: block; font-size: 12px; color: var(--mut); margin-top: 4px; }
  .step-dots { display: flex; gap: 5px; margin-top: 7px; }
  .step-dots i { width: 26px; height: 4px; background: #103247; display: block; }
  .step-dots i.done { background: var(--ok); box-shadow: 0 0 7px var(--ok); }
  .step-dots i.now { background: var(--am); box-shadow: 0 0 9px var(--am); }

  .clock-box { text-align: right; min-width: 164px; display: flex; flex-direction: column; justify-content: center; }
  .clock-box small { font-family: var(--mono); font-size: 10px; color: var(--mut); letter-spacing: 1.8px; }
  .clock-box b {
    font-family: var(--mono); font-size: 30px; font-weight: 800; color: var(--cy);
    line-height: 1.1; margin: 2px 0;
    filter: drop-shadow(0 0 10px rgba(0, 229, 255, 0.35));
  }
  .clock-sub { font-family: var(--mono); font-size: 11px; color: var(--mut); letter-spacing: .8px; }

  /* MAIN 3-WING STAGE */
  .stage {
    display: grid;
    grid-template-columns: 312px minmax(0, 1fr) 420px;
    gap: 16px;
    align-items: stretch;
  }

  /* OPERATIVES WING */
  .ops-frame { display: flex; flex-direction: column; }
  .op {
    display: grid;
    grid-template-columns: 60px minmax(0, 1fr);
    gap: 12px;
    padding: 12px 8px;
    margin: 0 -8px;
    border-bottom: 1px dashed #144862;
    cursor: pointer;
    transition: background .15s;
    border-left: 2px solid transparent;
  }
  .op:hover { background: rgba(0, 229, 255, 0.06); }
  .op.focused { background: rgba(0, 229, 255, 0.11); border-left-color: var(--c); }
  .op:first-child { padding-top: 6px; }
  .op:last-child { border-bottom: none; padding-bottom: 4px; }

  .portrait-wrap {
    position: relative; width: 60px; height: 68px;
    display: grid; place-items: center;
    filter: drop-shadow(0 0 9px var(--glow, transparent));
  }
  .portrait-ring {
    position: absolute; inset: 0;
    clip-path: polygon(50% 0, 100% 25%, 100% 75%, 50% 100%, 0 75%, 0 25%);
    background: var(--ring-c);
    opacity: .4;
  }
  .portrait-ring.pulse { animation: hexPulse 1.8s ease-in-out infinite; }
  @keyframes hexPulse { 0%, 100% { opacity: .32; } 50% { opacity: .95; } }
  .portrait {
    width: 52px; height: 60px;
    clip-path: polygon(50% 0, 100% 25%, 100% 75%, 50% 100%, 0 75%, 0 25%);
    display: grid; place-items: center;
    font-family: var(--mono); font-size: 22px; font-weight: 900; color: #031018;
    position: relative; overflow: hidden; z-index: 1;
  }
  .portrait::after {
    content: ""; position: absolute; inset: 0;
    background: repeating-linear-gradient(transparent 0 3px, rgba(0, 0, 0, 0.2) 3px 5px);
    animation: scan 4s linear infinite;
  }
  @keyframes scan { to { background-position: 0 40px; } }

  .op-head { display: flex; align-items: center; justify-content: space-between; gap: 6px; }
  .op-nm { font-family: var(--mono); font-size: 13px; font-weight: 700; letter-spacing: .5px; color: var(--fg); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .op-md { font-family: var(--mono); font-size: 11px; color: var(--mut); margin-top: 1px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

  .eq { display: inline-flex; align-items: flex-end; gap: 2px; height: 12px; flex-shrink: 0; }
  .eq span { width: 2.5px; background: var(--ec); border-radius: 1px; box-shadow: 0 0 5px var(--ec); }
  .eq.live span:nth-child(1) { height: 5px; animation: eq1 .9s ease-in-out infinite alternate; }
  .eq.live span:nth-child(2) { height: 11px; animation: eq2 .7s ease-in-out infinite alternate; }
  .eq.live span:nth-child(3) { height: 7px; animation: eq1 1.1s ease-in-out infinite alternate; }
  .eq.live span:nth-child(4) { height: 12px; animation: eq2 .8s ease-in-out infinite alternate; }
  .eq.idle span { height: 3px; opacity: .35; box-shadow: none; }
  @keyframes eq1 { from { height: 3px; } to { height: 11px; } }
  @keyframes eq2 { from { height: 12px; } to { height: 4px; } }

  .op-badge {
    display: inline-flex; align-items: center; gap: 5px;
    margin-top: 6px; padding: 2px 7px; max-width: 100%;
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
    font-family: var(--mono); font-size: 10.5px; font-weight: 700; letter-spacing: .3px;
    border: 1px solid currentColor; background: #04101c;
    clip-path: polygon(5px 0, 100% 0, 100% calc(100% - 5px), calc(100% - 5px) 100%, 0 100%, 0 5px);
  }
  .op-badge i { width: 6px; height: 6px; flex-shrink: 0; border-radius: 50%; background: currentColor; box-shadow: 0 0 6px currentColor; }
  .op-badge.active i { animation: blink 1.1s infinite; }
  .op-act { margin-top: 5px; font-size: 12px; color: var(--fg2); display: flex; justify-content: space-between; gap: 6px; }
  .op-act span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .op-act time { font-family: var(--mono); font-size: 11px; color: var(--dim); flex-shrink: 0; }
  .op-sum { margin-top: 5px; font-size: 11.5px; color: var(--mut); display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
  .seg { display: flex; gap: 2px; margin-top: 5px; align-items: center; }
  .seg em { font-style: normal; font-family: var(--mono); font-size: 10px; color: var(--mut); width: 48px; letter-spacing: .7px; }
  .seg i { flex: 1; height: 6px; background: #0c2b3e; }
  .seg i.on { background: var(--c); box-shadow: 0 0 7px var(--c); }
  .seg b { font-family: var(--mono); font-size: 11px; width: 22px; text-align: right; color: var(--fg); }
  .op-hint {
    margin-top: 10px; padding-top: 9px; border-top: 1px solid #123c52;
    font-family: var(--mono); font-size: 10px; color: var(--dim); display: flex; justify-content: space-between; gap: 6px;
  }

  /* FRAMELESS GIANT ORBITAL STAR-RADAR */
  .radar-stage {
    position: relative;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    min-width: 0;
  }
  .radar-shell {
    position: relative;
    width: 550px;
    height: 512px;
    max-width: 100%;
  }
  .radar-sweep {
    position: absolute;
    left: 50%; top: 50%;
    width: 75.5%; aspect-ratio: 1 / 1;
    transform: translate(-50%, -50%);
    border-radius: 50%;
    pointer-events: none;
    background: conic-gradient(
      from 28deg,
      rgba(0, 229, 255, 0) 0deg,
      rgba(0, 229, 255, 0) 275deg,
      rgba(0, 229, 255, 0.08) 308deg,
      rgba(0, 229, 255, 0.22) 338deg,
      rgba(0, 240, 255, 0.46) 356deg,
      rgba(160, 252, 255, 0.92) 359.3deg,
      rgba(255, 255, 255, 0.98) 360deg
    );
    box-shadow: 0 0 65px rgba(0, 229, 255, 0.16), inset 0 0 40px rgba(0, 229, 255, 0.08);
    animation: spinCenter 6s linear infinite;
  }
  .radar-sweep.paused { animation: none; opacity: .28; }
  @keyframes spinCenter { from { transform: translate(-50%, -50%) rotate(0deg); } to { transform: translate(-50%, -50%) rotate(360deg); } }
  @keyframes spin { to { transform: rotate(360deg); } }
  @keyframes spinRev { to { transform: rotate(-360deg); } }
  @keyframes flow { to { stroke-dashoffset: -36; } }

  .radar-svg { position: absolute; inset: 0; width: 100%; height: 100%; overflow: visible; }
  .outer-bezel { animation: spinRev 48s linear infinite; transform-box: fill-box; transform-origin: center; }
  .beam-flow { animation: flow 1.5s linear infinite; }
  .blip { cursor: pointer; transition: opacity .2s; }
  .blip.dimmed { opacity: .22; }
  .blip .bcore { transition: r .18s; }
  .blip:hover .bcore { r: 9.5; }
  .shock { animation: shock 1.9s ease-out infinite; transform-box: fill-box; transform-origin: center; }
  @keyframes shock { from { opacity: .95; transform: scale(.7); } to { opacity: 0; transform: scale(2.9); } }
  .reticle-ring { animation: spin 7s linear infinite; transform-box: fill-box; transform-origin: center; }

  .radar-hud-bar {
    display: flex; align-items: center; justify-content: center; gap: 14px; flex-wrap: wrap;
    margin-top: 2px;
    font-family: var(--mono); font-size: 11px; color: var(--mut); letter-spacing: .6px;
  }
  .radar-hud-bar span { display: inline-flex; align-items: center; gap: 5px; }
  .radar-hud-bar i { width: 8px; height: 8px; border-radius: 50%; display: inline-block; }

  .filter-bar { display: flex; gap: 6px; flex-wrap: wrap; justify-content: center; margin-top: 10px; }
  .fbtn {
    font-family: var(--mono); font-size: 10.5px; font-weight: 700; letter-spacing: .4px;
    padding: 3px 9px; background: #071625; border: 1px solid #16445d; color: var(--mut);
    transition: .15s;
  }
  .fbtn:hover { border-color: var(--cy); color: var(--fg); }
  .fbtn.on { background: rgba(0, 229, 255, 0.16); border-color: var(--cy); color: #ffffff; }

  .quick-bar { display: flex; gap: 6px; flex-wrap: wrap; justify-content: center; margin-top: 8px; max-width: 620px; }
  .qchip {
    font-family: var(--mono); font-size: 11px; font-weight: 700;
    padding: 4px 9px;
    background: #081a2a; border: 1px solid #184d6a; color: var(--mut);
    clip-path: polygon(6px 0, 100% 0, 100% calc(100% - 6px), calc(100% - 6px) 100%, 0 100%, 0 6px);
    transition: .15s;
  }
  .qchip:hover { border-color: var(--cy); color: var(--fg); }
  .qchip.on { background: #103652; border-color: var(--cy); color: #ffffff; box-shadow: 0 0 12px rgba(0, 229, 255, 0.36); }

  /* RIGHT TARGET LOCK WING */
  .tgt-frame { display: flex; flex-direction: column; }
  .tgt-scroll { max-height: 760px; overflow-y: auto; padding-right: 4px; }
  .tgt-scroll::-webkit-scrollbar { width: 5px; }
  .tgt-scroll::-webkit-scrollbar-thumb { background: #1b5674; border-radius: 3px; }
  .chips { display: flex; gap: 6px; flex-wrap: wrap; margin-bottom: 8px; }
  .chip {
    font-family: var(--mono); font-size: 10.5px; font-weight: 700; letter-spacing: .8px;
    padding: 2px 8px; border: 1px solid currentColor; background: #04101b;
  }
  .tgt-frame h2 {
    margin: 2px 0 10px;
    font-size: 16.5px; font-weight: 700; line-height: 1.44; color: #f7fcff;
  }
  .tgt-meter { margin-bottom: 10px; }
  .tgt-mrow { display: flex; justify-content: space-between; font-family: var(--mono); font-size: 11px; color: var(--mut); margin-bottom: 5px; }
  .tgt-mrow b { color: var(--fg); }
  .align-bar { display: flex; gap: 3px; height: 8px; }
  .align-bar i { flex: 1; background: #0c2b3d; }
  .align-bar i.ok { background: var(--ok); box-shadow: 0 0 6px rgba(38, 255, 160, 0.72); }
  .align-bar i.bad { background: var(--mg); box-shadow: 0 0 7px rgba(255, 43, 214, 0.85); }
  .align-bar i.q { background: var(--am); box-shadow: 0 0 6px rgba(255, 176, 32, 0.72); }

  .seat-matrix { display: grid; grid-template-columns: repeat(auto-fit, minmax(84px, 1fr)); gap: 6px; margin-bottom: 11px; }
  .s-cell {
    display: flex; align-items: center; justify-content: space-between; gap: 4px; white-space: nowrap;
    padding: 4px 6px; background: #071828; border: 1px solid #16445d; border-left: 3px solid var(--sc);
    font-family: var(--mono); font-size: 10.5px;
  }
  .s-cell b { color: var(--fg); font-weight: 700; }
  .s-cell span { color: var(--sc); font-weight: 700; font-size: 10.5px; }

  .md-body { font-size: 13.5px; line-height: 1.68; color: #e8f6ff; }
  .md-body p { margin: 0 0 7px; }
  .md-body p:last-child { margin-bottom: 0; }
  .md-body ul { margin: 4px 0 6px; padding-left: 18px; }
  .md-body code { font-family: var(--mono); font-size: 12px; padding: 1px 5px; background: #122d45; border-radius: 3px; color: #7ae8ff; }
  .md-body pre { margin: 6px 0; padding: 8px 10px; background: #05101b; border: 1px solid #163d55; overflow-x: auto; font-size: 12px; }
  .md-body pre code { background: transparent; padding: 0; }

  .tgt-body {
    margin: 0 0 10px; padding: 10px 12px;
    background: #081828; border: 1px solid #18425c; border-radius: 4px;
  }
  .refs-row { display: flex; gap: 6px; flex-wrap: wrap; margin-bottom: 11px; }
  .ref-chip {
    font-family: var(--mono); font-size: 11px; padding: 2px 8px;
    background: #0b2236; border: 1px solid #20597a; color: #8be0f7;
  }

  .trail-hdr { font-family: var(--mono); font-size: 10.5px; letter-spacing: 1.4px; color: var(--mut); margin-bottom: 7px; }
  .trail { display: flex; flex-direction: column; gap: 8px; }
  .rep-card {
    background: #091b2c;
    border: 1px solid #17425c;
    border-left: 3px solid var(--rc);
    padding: 9px 11px;
  }
  .rep-top { display: flex; align-items: center; gap: 7px; flex-wrap: wrap; font-size: 12px; color: var(--mut); margin-bottom: 5px; }
  .rep-tag { font-family: var(--mono); font-size: 10.5px; font-weight: 800; color: var(--rc); letter-spacing: .7px; }
  .rep-card .md-body { font-size: 13px; line-height: 1.62; color: #eaf6fe; }

  /* BOTTOM WING */
  .bottom {
    display: grid;
    grid-template-columns: minmax(0, 1fr) 442px;
    gap: 14px;
    margin-top: 14px;
  }
  .term { font-family: var(--mono); font-size: 12.5px; line-height: 1.76; min-width: 0; max-height: 210px; overflow-y: auto; }
  .term-ln {
    display: flex; gap: 8px; align-items: baseline; width: 100%;
    background: transparent; border: none; padding: 2px 6px; text-align: left;
    border-radius: 3px; overflow: hidden;
  }
  .term-ln:hover { background: rgba(0, 229, 255, 0.09); }
  .term-ln.active-ln { background: rgba(0, 229, 255, 0.12); }
  .term-seq { color: var(--dim); flex-shrink: 0; }
  .term-who { color: var(--cy); font-weight: 700; flex-shrink: 0; }
  .term-act { font-weight: 700; flex-shrink: 0; }
  .term-txt { color: #d6ecf8; font-family: "PingFang SC", sans-serif; font-size: 12.5px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; flex: 1; }
  .term-ago { color: var(--dim); font-size: 11px; flex-shrink: 0; margin-left: 6px; }
  .term-prompt { margin-top: 4px; padding-left: 6px; color: var(--mut); font-size: 12px; }
  .cursor { display: inline-block; width: 8px; height: 13px; background: var(--cy); box-shadow: 0 0 8px var(--cy); vertical-align: middle; margin-left: 4px; animation: blink 1s steps(2) infinite; }

  .kpis { display: grid; grid-template-columns: repeat(4, 1fr); gap: 10px; }
  .kpi { border-left: 3px solid var(--c); padding: 4px 0 4px 10px; background: #081829; }
  .kpi b { display: block; font-family: var(--mono); font-size: 27px; font-weight: 800; color: var(--c); line-height: 1.1; }
  .kpi span { display: block; font-family: var(--mono); font-size: 10px; color: var(--mut); letter-spacing: .9px; margin-top: 3px; }
  .sync-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; margin-top: 12px; }
  .sync-row { display: flex; justify-content: space-between; font-family: var(--mono); font-size: 10.5px; color: var(--mut); margin-bottom: 5px; letter-spacing: .5px; }
  .sync-row b { color: var(--fg); }
  .track { display: flex; gap: 3px; height: 8px; }
  .track i { flex: 1; background: #0c2b3d; }
  .track i.on { background: linear-gradient(180deg, #43f4ff, #26ffa0); box-shadow: 0 0 7px rgba(0, 229, 255, 0.65); }
  .track i.on-ok { background: var(--ok); box-shadow: 0 0 7px rgba(38, 255, 160, 0.65); }

  .standby {
    display: flex; flex-direction: column; align-items: center; justify-content: center;
    text-align: center; padding: 36px 16px; gap: 12px;
  }
  .standby h2 { margin: 0; font-family: var(--mono); font-size: 16px; letter-spacing: 2px; color: var(--cy); }
  .standby p { margin: 0; font-size: 13px; color: var(--mut); max-width: 440px; }

  /* FLEET LEADERBOARD (STATS VIEW) */
  .lb-top { display: grid; grid-template-columns: minmax(0, 1fr) 560px; gap: 14px; margin-bottom: 14px; }
  .lb-kpis { display: grid; grid-template-columns: repeat(5, 1fr); gap: 8px; }
  .lb-actions { display: flex; gap: 8px; flex-wrap: wrap; margin-top: 10px; }
  .podium { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 14px; margin-bottom: 14px; }
  .ace { display: flex; flex-direction: column; gap: 10px; }
  .ace-head { display: flex; align-items: center; gap: 12px; }
  .ace-rank { font-family: var(--mono); font-size: 11px; font-weight: 800; letter-spacing: 1.5px; color: var(--ac); }
  .ace-name { font-family: var(--mono); font-size: 15px; font-weight: 800; color: #f7fcff; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .ace-sub { font-family: var(--mono); font-size: 11px; color: var(--mut); margin-top: 2px; display: flex; gap: 6px; flex-wrap: wrap; align-items: center; }
  .ace-grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 7px; }
  .ace-stat { background: #081828; border: 1px solid #154059; padding: 6px 8px; }
  .ace-stat b { display: block; font-family: var(--mono); font-size: 14.5px; font-weight: 800; color: var(--fg); line-height: 1.2; }
  .ace-stat span { display: block; font-size: 10.5px; color: var(--mut); margin-top: 2px; }

  .tbl-wrap { overflow-x: auto; }
  .lb-tbl { width: 100%; border-collapse: collapse; font-size: 12.5px; min-width: 1220px; }
  .lb-tbl th {
    font-family: var(--mono); font-size: 10px; font-weight: 700; letter-spacing: .8px;
    color: var(--cy); text-transform: uppercase; text-align: right;
    padding: 9px 7px; border-bottom: 1px solid #1c5b78; white-space: nowrap;
  }
  .lb-tbl th:first-child, .lb-tbl th:nth-child(2) { text-align: left; }
  .lb-tbl td {
    padding: 9px 7px; border-bottom: 1px dashed #133f57; text-align: right;
    vertical-align: middle; font-variant-numeric: tabular-nums; white-space: nowrap;
  }
  .lb-tbl td:first-child, .lb-tbl td:nth-child(2) { text-align: left; }
  .lb-tbl tr.m-row:hover { background: rgba(0, 229, 255, 0.06); }
  .lb-tbl tr.m-row.exp { cursor: pointer; }
  .lb-tbl tr.e-row { background: #061423; font-size: 12.5px; color: var(--fg2); }
  .lb-tbl tr.e-row td { border-bottom-color: #103247; padding-top: 7px; padding-bottom: 7px; }
  .rk-num { font-family: var(--mono); font-weight: 800; font-size: 13px; color: var(--mut); }
  .m-cell { display: flex; align-items: center; gap: 8px; flex-wrap: nowrap; }
  .m-hex {
    width: 26px; height: 30px; flex-shrink: 0;
    clip-path: polygon(50% 0, 100% 25%, 100% 75%, 50% 100%, 0 75%, 0 25%);
    display: grid; place-items: center;
    font-family: var(--mono); font-size: 12px; font-weight: 900; color: #031018;
  }
  .exp-btn {
    width: 20px; height: 20px; padding: 0; display: inline-grid; place-items: center; flex-shrink: 0;
    font-family: var(--mono); font-size: 13px; font-weight: 800; line-height: 1;
    background: #0a2034; border: 1px solid #246c8f; color: var(--cy);
  }
  .exp-btn:hover { background: var(--cy); color: #021019; }
  .exp-sp { display: inline-block; width: 20px; flex-shrink: 0; }
  .eff-tag {
    font-family: var(--mono); font-size: 10px; font-weight: 700; letter-spacing: .6px;
    padding: 1px 6px; border: 1px solid #296b8c; background: #091d30; color: #9fd8f0;
    text-transform: uppercase; white-space: nowrap;
  }
  .eff-tag.max { color: #ff69e0; border-color: #ff2bd6; }
  .eff-tag.xhigh { color: #a992ff; border-color: #7c8cff; }
  .eff-tag.high { color: #36eeff; border-color: #00e5ff; }
  .eff-tag.medium { color: #ffc65c; border-color: #ffb020; }
  .low-tag {
    font-family: var(--mono); font-size: 10px; padding: 1px 6px;
    border: 1px solid rgba(255, 176, 32, 0.55); color: var(--am); background: rgba(255, 176, 32, 0.08);
    white-space: nowrap;
  }
  .crown { color: #ffd166; font-weight: 800; }
  .crown::before { content: "👑 "; font-size: 11px; }
  .ci-txt { display: block; font-family: var(--mono); font-size: 9.5px; color: var(--dim); margin-top: 2px; white-space: nowrap; }
  .mbar { display: inline-block; width: 32px; height: 5px; background: #0c2b3d; vertical-align: middle; margin-right: 5px; overflow: hidden; }
  .mbar i { display: block; height: 100%; background: var(--bc, var(--ok)); box-shadow: 0 0 6px var(--bc, var(--ok)); }
  .branch { font-family: var(--mono); color: var(--dim); margin: 0 8px 0 28px; }

  @media (max-width: 1180px) {
    .top, .lb-top { grid-template-columns: minmax(0, 1fr) 190px; }
    .lb-top { grid-template-columns: 1fr; }
    .podium { grid-template-columns: 1fr; }
    .mission { grid-column: 1 / -1; }
    .status-box { min-width: 0; padding-right: 14px; }
    .clock-box { min-width: 0; }
    .stage { grid-template-columns: 286px minmax(0, 1fr); }
    .radar-shell { width: 410px; height: 384px; }
    .tgt-frame { grid-column: 1 / -1; }
    .tgt-scroll { max-height: none; }
    .bottom { grid-template-columns: 1fr; }
  }
  @media (max-width: 680px) {
    .bridge { padding: 12px 10px 24px; }
    .top { grid-template-columns: 1fr; }
    .clock-box { flex-direction: row; align-items: center; justify-content: space-between; text-align: left; }
    .stage { grid-template-columns: 1fr; }
    .radar-shell { width: 320px; height: 300px; }
    .kpis, .lb-kpis { grid-template-columns: repeat(2, 1fr); }
    .ace-grid { grid-template-columns: repeat(2, 1fr); }
    .sync-grid { grid-template-columns: 1fr; }
  }
</style>
</head>
<body>
<div class="bridge"><div class="shell">
  <div class="rail">
    <div class="rail-left">
      <div class="brand"><i></i>DELIBERATION <small>黑板讨论室</small></div>
      <div class="nav-tabs">
        <button class="ntab on" data-view="board">◆ 指挥舱</button>
        <button class="ntab" data-view="stats">🏆 战绩排行</button>
      </div>
      <select id="roomSel" class="room-sel" aria-label="选择讨论室"></select>
    </div>
    <div class="rail-right">
      <button id="revealBtn" class="tool-btn">视角：模型可见</button>
      <button id="copyBtn" class="tool-btn">复制 Markdown</button>
      <div id="livePill" class="live-pill"><i></i><span id="liveTxt">CONNECTING</span></div>
    </div>
  </div>
  <div id="root"></div>
</div></div>

<script>
const $ = id => document.getElementById(id);
const BASE = location.pathname.replace(/(\/rooms\/[^/]*|\/stats)\/?$/, '').replace(/\/$/, '');
const SEAT_PALETTE = ['#7c8cff', '#ff4fa3', '#26ffa0', '#00e5ff', '#ffb020', '#c084fc', '#fb7185', '#38bdf8'];
const STC = { contested: '#ff2bd6', open: '#00e5ff', agreed: '#26ffa0', withdrawn: '#526f82', merged: '#526f82' };
const STL = { contested: '争议中', open: '开放中', agreed: '已达成', withdrawn: '已撤回', merged: '已合并' };
const BLIND_OVERLAP_TAGS = new Set(__BLIND_OVERLAP_TAGS__);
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
  needs_reply: ['ALERT', '#ff2bd6', true],
  discussing: ['ENGAGING', '#ffb020', true],
  researching: ['SCANNING', '#00e5ff', true],
  blind_submitted: ['LOCKED IN', '#26ffa0', false],
  done: ['STANDBY', '#26ffa0', false],
  closed: ['COMPLETE', '#26ffa0', false],
  waiting: ['WAITING', '#7ea8c2', false],
  excluded: ['SKIPPED', '#526f82', false],
};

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
  showIds: true,
  es: null,
};

const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const phaseName = p => ({ blind: '盲写收集', open: '公开交锋', closed: '已结案' }[p] || p);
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

function renderMd(raw) {
  const safe = esc(raw || '');
  const blocks = safe.split(/```[^\n`]*\n([\s\S]*?)```/g);
  const fmt = line => {
    const spans = [];
    // The input is already HTML-escaped, so literal <code:N> slots cannot collide with text.
    return line.replace(/`([^`]+)`/g, (_, code) => `<code:${spans.push(code) - 1}>`)
      .replace(/\*\*([^*]+)\*\*/g, '<b>$1</b>')
      .replace(/<code:(\d+)>/g, (_, i) => `<code>${spans[i]}</code>`);
  };
  return blocks.map((part, idx) => {
    if (idx % 2 === 1) return `<pre><code>${part.trim()}</code></pre>`;
    const lines = part.split('\n');
    let html = '', inUl = false;
    for (const line of lines) {
      const t = line.trim();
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

function fmtCi(ci) {
  return Array.isArray(ci) && ci.length === 2 ? `<span class="ci-txt">CI ${ci[0]}%–${ci[1]}%</span>` : '';
}

const blindRateText = m => m.blind_points > 0 && m.blind_hit_rate != null ? `${m.blind_hit_rate}%` : '—';

function crownSets(models) {
  const pool = models.filter(m => m.sufficient_sample);
  const src = pool.length ? pool : models;
  const best = (fn, pickMax = true, allowZero = false) => {
    const vals = [];
    for (const m of src) {
      const v = fn(m);
      if (v === null || v === undefined || Number.isNaN(v)) continue;
      vals.push([m.model, v]);
    }
    const nums = vals.map(x => x[1]);
    const hi = Math.max(...nums), lo = Math.min(...nums);
    if (vals.length < 2 || hi === lo) return new Set();
    const target = pickMax ? hi : lo;
    if (!allowZero && target <= 0) return new Set();
    if (!pickMax && hi <= 0) return new Set();
    return new Set(vals.filter(x => x[1] === target).map(x => x[0]));
  };
  return {
    agreement: best(m => m.agreement_rate, true, false),
    contested: best(m => m.reviewed_points > 0 ? m.contested_rate : null, false, true),
    falsified: best(m => m.reviewed_points > 0 ? m.withdrawal_rate : null, false, true),
    overreaction: best(m => m.total_points > 0 ? m.overreaction_rate : null, false, true),
    blind: best(m => m.blind_points > 0 ? m.blind_hit_rate : null),
    peerApproval: best(m => m.peer_approval_rate, true, false),
    challenge: best(m => m.replies_total > 0 ? m.challenge_rate : null, true, false),
    upheld: best(m => m.challenges_issued > 0 ? m.challenge_upheld_rate : null, true, false),
    refine: best(m => m.replies_total > 0 ? m.refine_rate : null, true, false),
  };
}

function tagColor(t) {
  const s = String(t || '').trim().toLowerCase();
  if (s.includes('over_') || s.includes('over-') || s.includes('过度')) return '#ff8a3d';
  if (s.includes('factual') || s.includes('retract') || s.includes('refut') || s.includes('证伪') || s.includes('撤回')) return '#ff2bd6';
  if (BLIND_OVERLAP_TAGS.has(s)) return '#a970ff';
  return '#00e5ff';
}

function renderStatsView() {
  const d = state.stats;
  if (!d) {
    $('root').innerHTML = `<div class="frame standby"><h2>LOADING FLEET TELEMETRY…</h2><p>正在汇总已结案房间的模型战绩…</p></div>`;
    return;
  }
  const models = Array.isArray(d.models) ? d.models : [];
  const minS = d.min_sample_threshold || 5;
  const crowns = crownSets(models);
  const cr = (k, m, html) => crowns[k] && crowns[k].has(m.model) ? `<span class="crown">${html}</span>` : html;
  const expandable = models.filter(m => (m.reasoning_efforts || []).length > 1).map(m => m.model);
  const allExp = expandable.length > 0 && expandable.every(name => state.statsExpanded.has(name));

  const podiumColors = ['#ffd166', '#00e5ff', '#a970ff'];
  const podiumHtml = models.length ? `<div class="podium">${models.slice(0, 3).map((m, i) => {
    const pc = podiumColors[i] || '#00e5ff';
    const mc = modelColor(m.model);
    const init = String(m.model || '?').replace(/^[^a-zA-Z0-9]+/, '').charAt(0).toUpperCase() || '?';
    const agr = m.agreement_rate != null ? `${m.agreement_rate}%` : '—';
    const con = m.contested_rate != null ? `${m.contested_rate}%` : '—';
    const fal = m.withdrawal_rate != null ? `${m.withdrawal_rate}%` : '—';
    const ovr = m.overreaction_rate != null ? `${m.overreaction_rate}%` : '—';
    const uph = m.challenge_upheld_rate != null ? `${m.challenge_upheld_rate}%` : '—';
    const filled = Math.round(((m.agreement_rate || 0) / 100) * 12);
    const effs = (m.reasoning_efforts || []).map(e => `<span class="eff-tag ${esc(e.reasoning_effort)}">${esc(e.reasoning_effort)}</span>`).join('');
    return `<div class="frame ace" style="--accent:${pc};--ac:${pc}">
      <div class="ace-head">
        <div class="portrait-wrap" style="--glow:${pc}55">
          <div class="portrait-ring" style="--ring-c:${pc}"></div>
          <div class="portrait" style="background:${mc}">${esc(init)}</div>
        </div>
        <div style="min-width:0;flex:1">
          <div class="ace-rank">RANK #0${i + 1} · ${i === 0 ? 'ACE COMMANDER' : (i === 1 ? 'VANGUARD' : 'TACTICIAN')}</div>
          <div class="ace-name" title="${esc(m.model)}">${esc(m.model)}</div>
          <div class="ace-sub"><span>${m.rooms_participated} 房间</span>${effs}${!m.sufficient_sample ? `<span class="low-tag">小样本 &lt;${minS}</span>` : ''}</div>
        </div>
      </div>
      <div>
        <div class="sync-row"><span>CONSENSUS ALIGNMENT</span><b>${agr}</b></div>
        <div class="track">${Array.from({ length: 12 }, (_, k) => `<i class="${k < filled ? 'on-ok' : ''}"></i>`).join('')}</div>
      </div>
      <div class="ace-grid">
        <div class="ace-stat"><b style="color:var(--ok)">${agr}</b><span>共识率</span></div>
        <div class="ace-stat"><b style="color:var(--mg)">${con}</b><span>被质疑率</span></div>
        <div class="ace-stat"><b style="color:#ff5478">${fal}</b><span>被证伪率</span></div>
        <div class="ace-stat"><b style="color:#ff8a3d">${ovr}</b><span>过度反应</span></div>
        <div class="ace-stat"><b style="color:var(--vio)">${blindRateText(m)}</b><span>盲审命中率</span></div>
        <div class="ace-stat"><b style="color:var(--cy)">${uph}</b><span>质疑命中率</span></div>
      </div>
    </div>`;
  }).join('')}</div>` : '';

  const rowsHtml = models.length ? models.map((m, idx) => {
    const efforts = m.reasoning_efforts || [];
    const canExp = efforts.length > 1;
    const isExp = canExp && state.statsExpanded.has(m.model);
    const mc = modelColor(m.model);
    const init = String(m.model || '?').replace(/^[^a-zA-Z0-9]+/, '').charAt(0).toUpperCase() || '?';
    const lead = canExp
      ? `<button type="button" class="exp-btn" data-exp="${esc(m.model)}" title="展开/收起思考强度">${isExp ? '−' : '+'}</button>`
      : (expandable.length ? '<span class="exp-sp"></span>' : '');
    const effPill = canExp
      ? `<span class="eff-tag">${efforts.length} 档强度</span>`
      : (efforts.length === 1 ? `<span class="eff-tag ${esc(efforts[0].reasoning_effort)}">${esc(efforts[0].reasoning_effort)}</span>` : '');
    const agrTxt = m.agreement_rate != null ? `${m.agreement_rate}%` : '—';
    const conTxt = m.contested_rate != null ? `${m.contested_rate}%` : '—';
    const falTxt = m.withdrawal_rate != null ? `${m.withdrawal_rate}%` : '—';
    const ovrTxt = m.overreaction_rate != null ? `${m.overreaction_rate}%` : '—';
    const bldPct = m.blind_hit_rate != null ? m.blind_hit_rate : 0;
    const paPct = m.peer_approval_rate != null ? m.peer_approval_rate : 0;
    const paTxt = m.peer_approval_rate != null ? `${m.peer_approval_rate}%` : '—';
    const chTxt = m.replies_total > 0 ? `${m.challenge_rate}%` : '—';
    const uphPct = m.challenge_upheld_rate != null ? m.challenge_upheld_rate : 0;
    const uphTxt = m.challenge_upheld_rate != null ? `${m.challenge_upheld_rate}%` : '—';
    const rfTxt = m.replies_total > 0 ? `${m.refine_rate}%` : '—';
    const tagTip = Object.entries(m.tags_received || {}).map(([k, v]) => `${k}×${v}`).join(', ');
    const parent = `<tr class="m-row ${canExp ? 'exp' : ''}" ${canExp ? `data-model="${esc(m.model)}"` : ''}>
      <td class="rk-num">#${String(idx + 1).padStart(2, '0')}</td>
      <td><div class="m-cell">${lead}<span class="m-hex" style="background:${mc}">${esc(init)}</span><b class="mono">${esc(m.model)}</b>${effPill}${!m.sufficient_sample ? `<span class="low-tag">小样本</span>` : ''}</div></td>
      <td class="mono"><b>${m.rooms_participated} 场</b><span class="ci-txt">${m.reviewed_points} / ${m.total_points} 点</span></td>
      <td class="mono"><span class="mbar" style="--bc:var(--ok)"><i style="width:${m.agreement_rate || 0}%"></i></span>${cr('agreement', m, `<b>${agrTxt}</b>`)}${fmtCi(m.agreement_rate_ci)}</td>
      <td class="mono"><span class="mbar" style="--bc:var(--mg)"><i style="width:${m.contested_rate || 0}%"></i></span>${cr('contested', m, `<b>${conTxt}</b>`)}${fmtCi(m.contested_rate_ci)}</td>
      <td class="mono"><span class="mbar" style="--bc:#ff5478"><i style="width:${m.withdrawal_rate || 0}%"></i></span>${cr('falsified', m, `<b>${falTxt}</b>`)}<span class="ci-txt">${m.withdrawn_points || 0} / ${m.reviewed_points} 点</span></td>
      <td class="mono" title="${esc(tagTip || '过度设计/过度防御占比')}"><span class="mbar" style="--bc:#ff8a3d"><i style="width:${m.overreaction_rate || 0}%"></i></span>${cr('overreaction', m, `<b>${ovrTxt}</b>`)}<span class="ci-txt">${m.overreaction_points || 0} / ${m.total_points} 点</span></td>
      <td class="mono"><span class="mbar" style="--bc:var(--vio)"><i style="width:${bldPct}%"></i></span>${cr('blind', m, `<b>${blindRateText(m)}</b>`)}<span class="ci-txt">${m.blind_matched_points || 0} / ${m.blind_points || 0} 盲审</span></td>
      <td class="mono"><span class="mbar" style="--bc:#2dd4bf"><i style="width:${paPct}%"></i></span>${cr('peerApproval', m, `<b>${paTxt}</b>`)}<span class="ci-txt">${m.peer_agrees_received} / ${m.peer_agrees_possible || 0} 票</span></td>
      <td class="mono"><span class="mbar" style="--bc:var(--am)"><i style="width:${m.challenge_rate || 0}%"></i></span>${cr('challenge', m, `<b>${chTxt}</b>`)}<span class="ci-txt">${m.challenge_replies_issued} / ${m.replies_total} 回复</span></td>
      <td class="mono"><span class="mbar" style="--bc:var(--cy)"><i style="width:${uphPct}%"></i></span>${cr('upheld', m, `<b>${uphTxt}</b>`)}<span class="ci-txt">${m.challenges_upheld} / ${m.challenges_issued} 质疑</span></td>
      <td class="mono"><span class="mbar" style="--bc:#38bdf8"><i style="width:${m.refine_rate || 0}%"></i></span>${cr('refine', m, `<b>${rfTxt}</b>`)}<span class="ci-txt">${m.refines_issued} / ${m.replies_total} 回复</span></td>
    </tr>`;
    if (!isExp) return parent;
    return parent + efforts.map((e, ei) => {
      const last = ei === efforts.length - 1;
      const eAgr = e.agreement_rate != null ? `${e.agreement_rate}%` : '—';
      const eCon = e.contested_rate != null ? `${e.contested_rate}%` : '—';
      const eFal = e.withdrawal_rate != null ? `${e.withdrawal_rate}%` : '—';
      const eOvr = e.overreaction_rate != null ? `${e.overreaction_rate}%` : '—';
      const ePa = e.peer_approval_rate != null ? `${e.peer_approval_rate}%` : '—';
      const eCh = e.replies_total > 0 ? `${e.challenge_rate}%` : '—';
      const eUph = e.challenge_upheld_rate != null ? `${e.challenge_upheld_rate}%` : '—';
      const eRf = e.replies_total > 0 ? `${e.refine_rate}%` : '—';
      return `<tr class="e-row">
        <td></td>
        <td><span class="branch">${last ? '└' : '├'}</span><span class="eff-tag ${esc(e.reasoning_effort)}">${esc(e.reasoning_effort)}</span>${!e.sufficient_sample ? ` <span class="low-tag">小样本</span>` : ''}</td>
        <td class="mono">${e.rooms_participated} 场<span class="ci-txt">${e.reviewed_points} / ${e.total_points} 点</span></td>
        <td class="mono">${eAgr}${fmtCi(e.agreement_rate_ci)}</td>
        <td class="mono">${eCon}${fmtCi(e.contested_rate_ci)}</td>
        <td class="mono">${eFal}<span class="ci-txt">${e.withdrawn_points || 0} / ${e.reviewed_points}</span></td>
        <td class="mono">${eOvr}<span class="ci-txt">${e.overreaction_points || 0} / ${e.total_points}</span></td>
        <td class="mono">${blindRateText(e)}<span class="ci-txt">${e.blind_matched_points || 0} / ${e.blind_points || 0}</span></td>
        <td class="mono">${ePa}<span class="ci-txt">${e.peer_agrees_received} / ${e.peer_agrees_possible || 0}</span></td>
        <td class="mono">${eCh}<span class="ci-txt">${e.challenge_replies_issued} / ${e.replies_total}</span></td>
        <td class="mono">${eUph}<span class="ci-txt">${e.challenges_upheld} / ${e.challenges_issued}</span></td>
        <td class="mono">${eRf}<span class="ci-txt">${e.refines_issued} / ${e.replies_total}</span></td>
      </tr>`;
    }).join('');
  }).join('') : `<tr><td colspan="12" style="text-align:center;padding:34px 12px;color:var(--mut)">暂无已结案房间的模型战绩。</td></tr>`;

  $('root').innerHTML = `
    <div class="lb-top">
      <div class="frame mission">
        <div class="lbl">FLEET LEADERBOARD <span>CROSS-ROOM EMPIRICAL TELEMETRY</span></div>
        <h1>模型统计与实战排行榜</h1>
        <p class="topic">排行榜只统计已结案房间。共识、质疑和补充等指标来自讨论记录。结案标签 <code>point_tags</code> 可标记过度反应（<code>over_engineering</code> / <code>over_defensive</code>）、事实错误（<code>factual_error</code>）和盲审重叠（<code>blind_overlap</code>）。盲审命中率按观点计算，每条命中的观点只计一次。👑 表示该项有可比较的模型且成绩领先。</p>
        <div class="lb-actions">
          ${expandable.length ? `<button id="toggleAllExpBtn" class="tool-btn">${allExp ? '− 全部收起' : '+ 全部展开强度'}</button>` : ''}
          <button id="refreshStatsBtn" class="tool-btn">↻ 刷新统计</button>
          <button id="backBoardBtn" class="tool-btn">◆ 返回指挥舱</button>
        </div>
      </div>
      <div class="frame">
        <div class="lbl">FLEET TOTALS <span>MIN SAMPLE ≥ ${minS}</span></div>
        <div class="lb-kpis">
          <div class="kpi" style="--c:#00e5ff"><b>${d.rooms_scanned}</b><span>ROOMS</span></div>
          <div class="kpi" style="--c:#26ffa0"><b>${d.overall_agreement_rate_pct}%</b><span>CONSENSUS</span></div>
          <div class="kpi" style="--c:#ff2bd6"><b>${d.overall_contested_rate_pct}%</b><span>CONTESTED</span></div>
          <div class="kpi" style="--c:#ff5478"><b>${d.overall_withdrawal_rate_pct ?? 0}%</b><span>FALSIFIED</span></div>
          <div class="kpi" style="--c:#ff8a3d"><b>${d.overall_overreaction_rate_pct ?? 0}%</b><span>OVERREACT</span></div>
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
              <th>共识率</th>
              <th>被质疑率</th>
              <th>被证伪率</th>
              <th>过度反应率</th>
              <th>盲审命中率</th>
              <th>同行赞同率</th>
              <th>质疑提出率</th>
              <th>质疑命中率</th>
              <th>建设性补充</th>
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
  document.querySelectorAll('tr.m-row.exp').forEach(row => row.onclick = () => {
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

function matchesFilter(p) {
  if (state.filter === 'inactive') return p.status === 'withdrawn' || p.status === 'merged';
  return state.filter === 'all' || p.status === state.filter;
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

  // Operatives HTML
  const maxP = Math.max(4, ...parts.map(p => p.post_count || 0));
  const maxR = Math.max(6, ...parts.map(p => p.reply_count || 0));
  const segs = (v, max) => Array.from({ length: 10 }, (_, i) => `<i class="${i < Math.min(10, Math.round((v / max) * 10)) ? 'on' : ''}"></i>`).join('');
  const engagedCnt = activeParts.filter(p => Boolean(p.first_read_at || p.last_active_at)).length;
  const doneCnt = activeParts.filter(p => s.phase === 'blind' ? p.blind_done : p.done).length;

  const opsHtml = parts.map(p => {
    const c = seatColor[p.seat] || '#00e5ff';
    const [prefix, scol, isActive] = OP_META[p.state] || ['SYNC', '#00e5ff', false];
    const title = maskAnon ? p.seat.toUpperCase() : (p.participant_id || p.seat).toUpperCase();
    const sub = maskAnon ? '匿名席位 · 结案后揭晓模型' : ([p.model, p.effort].filter(Boolean).join(' · ') || p.seat);
    const badgeTxt = `${prefix} · ${p.state_label}`;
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
          <span title="${esc(p.last_action || '等待调用 room_read')}">${esc(p.last_action || '等待调用 room_read')}</span>
          <time data-ago="${p.last_active_at || ''}">${fmtAgo(p.last_active_at)}</time>
        </div>
        <div class="seg"><em>POINTS</em>${segs(p.post_count || 0, maxP)}<b>${p.post_count || 0}</b></div>
        <div class="seg"><em>REPLIES</em>${segs(p.reply_count || 0, maxR)}<b>${p.reply_count || 0}</b></div>
        ${sum ? `<div class="op-sum" title="${esc(sum)}">${esc(sum)}</div>` : ''}
      </div>
    </div>`;
  }).join('');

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
      <rect x="167" y="-15" width="44" height="14" rx="2" fill="#040d18" opacity=".88"/><text x="189" y="-5" text-anchor="middle" fill="#3ee8a6">R3 共识</text>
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

    const repsHtml = (selPt.replies || []).length ? selPt.replies.map(r => {
      const [rl, rc] = RPL[r.stance] || ['REPLY · 回复', '#83aec8'];
      const ac = seatColor[r.author?.seat] || '#f0faff';
      return `<div class="rep-card" style="--rc:${rc}">
        <div class="rep-top">
          <span class="rep-tag">${esc(rl)}${r.merge_target_id ? ' → ' + esc(r.merge_target_id) : ''}</span>
          <b style="color:${ac}" title="${esc(actorText(r.author, maskAnon))}">${esc(actorShort(r.author, maskAnon))}</b>
          ${r.from_point_id ? `<span class="mono">[自 ${esc(r.from_point_id)}]</span>` : ''}
          <span class="mono" style="margin-left:auto" data-ago="${r.created_at}">${fmtAgo(r.created_at)}</span>
        </div>
        <div class="md-body">${renderMd(r.body)}</div>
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
        ${(selPt.tags || []).map(t => `<span class="chip" style="color:${tagColor(t)}">#${esc(t.toUpperCase())}</span>`).join('')}
      </div>
      <h2>${esc(selPt.title)}</h2>
      <div class="tgt-meter">
        <div class="tgt-mrow"><span>STANCE ALIGNMENT</span><b>赞同 ${st.agree.length} · 质疑 ${st.challenge.length}${st.question.length ? ' · 提问 ' + st.question.length : ''}</b></div>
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
    const actWord = isReply ? (f.stance || 'reply').toUpperCase() : 'POST';
    const actCol = isReply ? ((RPL[f.stance] && RPL[f.stance][1]) || '#00e5ff') : '#a970ff';
    const who = maskAnon ? f.seat : (f.seat || f.actor);
    return `<button class="term-ln ${pid === state.selId ? 'active-ln' : ''}" data-pid="${esc(pid)}">
      <span class="term-seq">[#${String(f.seq).padStart(4, '0')}]</span>
      <span class="term-who">${esc(String(who).toUpperCase())}</span>
      <span style="color:var(--dim)">&gt;&gt;</span>
      <span class="term-act" style="color:${actCol}">${esc(actWord)} ${esc(pid)}</span>
      <span class="term-txt">${esc(f.verb)} ${esc(f.title || f.preview)}</span>
      <span class="term-ago" data-ago="${f.created_at}">${fmtAgo(f.created_at)}</span>
    </button>`;
  }).join('') : '<div style="padding:8px 6px;color:var(--mut)">尚无发言动态，等待评审提交…</div>';

  // Telemetry KPIs
  const blindHits = points.filter(isBlindHit).length;
  const activePts = points.filter(p => p.status !== 'withdrawn' && p.status !== 'merged').length;
  const convPct = activePts ? Math.round((counts.agreed / activePts) * 100) : 0;
  const donePct = activeParts.length ? Math.round((doneCnt / activeParts.length) * 100) : 0;
  const progLabel = s.phase === 'blind' ? 'BLIND LOCKED IN' : 'REVIEWERS DONE';
  const fillP = Math.round((donePct / 100) * 12);
  const fillC = Math.round((convPct / 100) * 12);

  const hasLongBrief = Boolean((s.topic && (s.topic.length > 130 || s.topic.includes('\n'))) || s.guidelines);
  const hasLongOutcome = Boolean(s.summary && (s.summary.length > 170 || s.summary.includes('\n')));
  const firstTopicLine = String(s.topic || '').replace(/\s+/g, ' ').trim();
  const firstSummaryLine = String(s.summary || '').replace(/\s+/g, ' ').trim();

  const briefDrawerHtml = (hasLongBrief && state.briefOpen) ? `
    <div class="frame drawer">
      <div class="drawer-head">
        <div class="lbl" style="margin:0">MISSION BRIEFING // FULL CONTEXT <span>${esc(s.room_id)}</span></div>
        <button id="closeBriefBtn" class="mini-btn">收起议题 ▴</button>
      </div>
      <div class="md-body">${renderMd(s.topic)}</div>
      ${s.guidelines ? `<div class="guidelines"><div class="mono" style="font-size:10.5px;color:var(--cy);margin-bottom:4px;letter-spacing:1.2px">GUIDELINES</div><div class="md-body">${renderMd(s.guidelines)}</div></div>` : ''}
    </div>` : '';

  const outcomeHtml = (s.decision || s.summary) ? `
    <div class="outcome-strip">
      <div class="outcome-top">
        <div class="outcome-title">${s.decision ? `<b>DECISION</b>${esc(s.decision)}` : '<b>SUMMARY</b>'}</div>
        ${hasLongOutcome ? `<button id="toggleOutcomeBtn" class="mini-btn ok">${state.outcomeOpen ? '收起结案总结 ▴' : '展开完整结案总结 ▾'}</button>` : ''}
      </div>
      ${s.summary ? (state.outcomeOpen || !hasLongOutcome
        ? `<div class="outcome-full md-body">${renderMd(s.summary)}</div>`
        : `<div class="outcome-preview">${esc(firstSummaryLine)}</div>`) : ''}
    </div>` : '';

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
        <div class="clock-sub">PRESENCE #${s.presence_seq || 0}</div>
      </div>
    </div>
    ${briefDrawerHtml}
    ${outcomeHtml}

    <div class="stage">
      <div class="frame ops-frame">
        <div class="lbl">OPERATIVES <span>${engagedCnt} / ${activeParts.length} ENGAGED</span></div>
        <div>${opsHtml}</div>
        <div class="op-hint"><span>CLICK SEAT TO FOCUS SECTOR</span><span>${state.focusSeat ? 'FILTER: ' + esc(state.focusSeat.toUpperCase()) : 'ALL SECTORS'}</span></div>
      </div>

      <div class="radar-stage">
        <div class="radar-shell">
          <div class="radar-sweep ${s.phase === 'closed' ? 'paused' : ''}"></div>
          <svg class="radar-svg" viewBox="-302 -282 604 564">${radarSvg}</svg>
        </div>
        <div class="radar-hud-bar">
          <span><i style="background:var(--mg);box-shadow:0 0 6px var(--mg)"></i>争议焦点（内环）</span>
          <span><i style="background:var(--cy);box-shadow:0 0 6px var(--cy)"></i>开放探讨（中环）</span>
          <span><i style="background:var(--ok);box-shadow:0 0 6px var(--ok)"></i>达成共识（外环）</span>
          <span><i style="background:var(--vio);box-shadow:0 0 6px var(--vio)"></i>独立盲审×N</span>
        </div>
        <div class="filter-bar">
          ${[['all','全部',counts.all],['contested','争议',counts.contested],['open','开放',counts.open],['agreed','已达成',counts.agreed],['inactive','撤回/合并',counts.inactive]]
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
          <div class="kpi" style="--c:#26ffa0"><b>${counts.agreed}</b><span>ALIGNED</span></div>
          <div class="kpi" style="--c:#a970ff"><b>${blindHits}</b><span>BLIND HITS</span></div>
        </div>
        <div class="sync-grid">
          <div>
            <div class="sync-row"><span>${progLabel}</span><b>${doneCnt} / ${activeParts.length}</b></div>
            <div class="track">${Array.from({ length: 12 }, (_, i) => `<i class="${i < fillP ? 'on' : ''}"></i>`).join('')}</div>
          </div>
          <div>
            <div class="sync-row"><span>CONVERGENCE</span><b>${convPct}%</b></div>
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

  const tb = $('toggleBriefBtn'), cb = $('closeBriefBtn'), ob = $('toggleOutcomeBtn');
  if (tb) tb.onclick = () => { state.briefOpen = !state.briefOpen; render(); };
  if (cb) cb.onclick = () => { state.briefOpen = false; render(); };
  if (ob) ob.onclick = () => { state.outcomeOpen = !state.outcomeOpen; render(); };
  document.querySelectorAll('.blip, .qchip').forEach(el => el.onclick = () => { state.selId = el.dataset.id; render(); });
  document.querySelectorAll('.term-ln').forEach(el => el.onclick = () => { if (points.some(p => p.id === el.dataset.pid)) { state.selId = el.dataset.pid; render(); } });
  document.querySelectorAll('.fbtn').forEach(el => el.onclick = () => { state.filter = el.dataset.f; render(); });
  document.querySelectorAll('.op').forEach(el => el.onclick = () => {
    state.focusSeat = state.focusSeat === el.dataset.seat ? null : el.dataset.seat;
    render();
  });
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
  if (s.decision) lines.push(`决定: ${s.decision}`);
  if (s.summary) lines.push('', s.summary);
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

document.addEventListener('keydown', e => {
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
  if (state.view === 'board') {
    history.replaceState(null, '', `${BASE}/rooms/${roomId}`);
    render();
  }
  setLive('warn', 'LINKING');
  const es = new EventSource(`${BASE}/api/rooms/${roomId}/stream`);
  state.es = es;
  es.addEventListener('snapshot', e => {
    if (state.es !== es) return;
    state.snap = JSON.parse(e.data);
    setLive(state.snap.phase === 'closed' ? '' : 'ok', state.snap.phase === 'closed' ? 'SETTLED' : 'LIVE · SSE');
    if (state.view === 'board') render();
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
    const sel = $('roomSel');
    sel.innerHTML = state.rooms.length
      ? state.rooms.map(r => `<option value="${esc(r.room_id)}">[${phaseName(r.phase)}] ${esc(r.title)} (${r.point_count}观点/${r.reply_count}回复)</option>`).join('')
      : '<option value="">暂无讨论室（等待 room_open…）</option>';
    if (state.roomId && !state.rooms.some(r => r.room_id === state.roomId)) {
      sel.insertAdjacentHTML('afterbegin', `<option value="${esc(state.roomId)}">${esc(state.roomId)}</option>`);
    }
    if (state.roomId) sel.value = state.roomId;
    if (autoPick) {
      const m = location.pathname.match(/\/rooms\/([^/]+)\/?$/);
      const target = (m && m[1]) || (state.rooms[0] && state.rooms[0].room_id);
      if (target) {
        if (!state.rooms.some(r => r.room_id === target)) sel.insertAdjacentHTML('afterbegin', `<option value="${esc(target)}">${esc(target)}</option>`);
        sel.value = target;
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
$('roomSel').onchange = () => { if ($('roomSel').value) { if (state.view !== 'board') switchView('board'); connect($('roomSel').value); } };
$('roomSel').onfocus = () => refreshRooms(false);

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
</script>
</body>
</html>
""".replace("__BLIND_OVERLAP_TAGS__", json.dumps(sorted(_BLIND_OVERLAP_TAGS), ensure_ascii=False))
