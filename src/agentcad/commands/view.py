import base64
import json
import sys
import webbrowser
from pathlib import Path

import click
from agentcad.project import get_project, project_options, derived_dir

from agentcad.comparison_phases import ComparisonPhaseRecorder


# Unified viewer template. Handles all display modes in a single HTML file:
#   - single-a        → one model, orbit/zoom (current `agentcad view FILE` behavior)
#   - single-b        → second/comparison model alone
#   - side-by-side    → two viewports, synchronized camera
#   - overlay         → both models tinted (blue A, orange B), opacity sliders
#   - agent-view      → shows agent-visible images and structured handoff state
#   - spec            → docked measurement/spec review panel with 3D highlights
#
# A mode is enabled only if the data it needs was embedded. The mode toggle
# bar hides unavailable buttons automatically.
#
# Placeholder replacements (in _render_unified):
#   __MODEL_A_URL__          base64 data URI (always present)
#   __MODEL_B_URL__          base64 data URI, or "" if absent
#   __LABEL_A__              human-readable label for A
#   __LABEL_B__              human-readable label for B, or ""
#   __PREVIEW_PNG_URL__      base64 data URI for preview.png, or ""
#   __DIFF_SIDE_PNG_URL__    base64 data URI for diff_side.png, or ""
#   __DIFF_OVERLAY_PNG_URL__ base64 data URI for diff_overlay.png, or ""
#   __DIFF_VOLUME_PNG_URL__  base64 data URI for diff_volume.png, or ""
#   __DEFAULT_MODE__         starting mode string
#   __PARTS_MODEL__          model ("a" or "b") represented by PARTS
#   __PART_CHANGES_JSON__    previous/current named-part change summary, or null
#   __GROUPS_JSON__          part groups payload
#   __REVIEW_JSON__          measure/check-spec review payload, or null
#   __PART_REVIEW_JSON__     part visibility/focus state, or null
#   __VIEWER_CONTEXT_JSON__  source version/label metadata for review comments
_HTML_UNIFIED = r"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<meta name="referrer" content="no-referrer">
<link rel="icon" type="image/svg+xml" href="__FAVICON_URL__">
<title>agentcad viewer</title>
<style>
  body { margin: 0; overflow: hidden; background: #efefef; font-family: monospace; }
  canvas { display: block; }
  #canvas { position: fixed; top: 0; left: 0; }
  body.spec-open #canvas { right: 396px; }
  #viewer-topbar {
    position: fixed; top: 0; left: 0; width: var(--viewer-width, 100vw);
    box-sizing: border-box; padding: 10px 12px 0;
    display: flex; flex-wrap: wrap; align-items: flex-start;
    gap: 8px 12px;
    z-index: 30; pointer-events: none;
  }
  body.split-open #viewer-topbar { justify-content: flex-end; }
  #viewer-topbar > * { pointer-events: auto; }
  #modes {
    position: static;
    margin-left: auto;
    flex: 0 1 auto; max-width: 100%;
    background: rgba(255,255,255,0.92);
    border-radius: 6px; overflow: hidden;
    box-shadow: 0 2px 8px rgba(0,0,0,0.12);
    display: flex; flex-wrap: wrap; user-select: none;
  }
  #modes button {
    background: transparent; border: none; padding: 8px 12px;
    font-family: monospace; font-size: 12px; color: #333;
    cursor: pointer; border-right: 1px solid rgba(0,0,0,0.08);
    white-space: nowrap;
  }
  #modes button:last-child { border-right: none; }
  #modes button:hover { background: rgba(0,0,0,0.05); }
  #modes button.active { background: #333; color: #fff; }
  #modes button.spec.active { background: #1b75bb; color: #fff; }
  #modes button.disabled { opacity: 0.32; cursor: not-allowed; }
  #modes button.disabled:hover { background: rgba(0,0,0,0.03); }
  #mode-tooltip {
    position: fixed; z-index: 60; display: none; pointer-events: none;
    max-width: min(320px, calc(100vw - 24px));
    padding: 8px 10px; border-radius: 6px;
    background: #1f2933; color: #f8fafc;
    font: 11px/1.45 system-ui, -apple-system, sans-serif;
    box-shadow: 0 6px 18px rgba(0,0,0,0.22);
  }
  .label {
    color: #333;
    padding: 4px 10px; background: rgba(255,255,255,0.88);
    border-radius: 4px; font-size: 12px; user-select: none;
    box-shadow: 0 1px 4px rgba(0,0,0,0.08);
    box-sizing: border-box;
    overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  }
  #label-left {
    flex: 0 1 auto; min-width: 0; max-width: 100%;
    align-items: center; gap: 6px;
  }
  #label-left .label-text {
    min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  }
  #label-left .label-copy-btn {
    flex: 0 0 auto; border: 1px solid rgba(0,0,0,0.15); border-radius: 4px;
    background: #fff; color: #334155; font: 10px monospace; padding: 2px 6px;
    cursor: pointer; white-space: nowrap;
  }
  #label-left .label-copy-btn:hover { background: #eef2f6; }
  #label-right {
    position: fixed;
    left: calc(var(--viewer-width, 100vw) / 2 + 12px);
    top: calc(var(--topbar-height, 44px) + 10px);
    max-width: calc(var(--viewer-width, 100vw) / 2 - 24px);
    z-index: 22;
  }
  body.split-open #label-left {
    position: fixed;
    left: 16px;
    top: calc(var(--topbar-height, 44px) + 10px);
    max-width: calc(var(--viewer-width, 100vw) / 2 - 24px);
    flex: none;
    z-index: 22;
  }
  #divider {
    position: fixed; top: 0; bottom: 0; left: calc(var(--viewer-width, 100vw) / 2);
    width: 1px; background: rgba(0,0,0,0.2);
    pointer-events: none; display: none;
  }
  #overlay-controls {
    position: absolute; top: var(--controls-top, calc(var(--topbar-height, 48px) + 12px)); left: 12px;
    max-width: calc(var(--viewer-width, 100vw) - 24px); box-sizing: border-box;
    background: rgba(255,255,255,0.92); padding: 10px 14px;
    border-radius: 6px; font-size: 12px; color: #333;
    box-shadow: 0 2px 8px rgba(0,0,0,0.1); user-select: none;
    display: none; z-index: 20;
  }
  #overlay-controls .row { margin: 4px 0; display: flex; align-items: center; gap: 8px; }
  #overlay-controls .swatch { width: 12px; height: 12px; border-radius: 2px; display: inline-block; }
  #overlay-controls input[type=range] { width: 120px; }
  #agent-view {
    position: fixed; top: 0; left: 0; right: 0; bottom: 0;
    background: #f5f5f5; overflow: auto;
    padding: calc(var(--topbar-height, 48px) + 16px) 24px 24px; display: none;
    box-sizing: border-box;
  }
  #agent-view .panel { margin: 0 auto 24px; max-width: 1200px; background: #fff; border-radius: 8px; padding: 16px; box-shadow: 0 1px 4px rgba(0,0,0,0.08); }
  #agent-view .panel h3 { margin: 0 0 8px; font-size: 14px; color: #555; font-weight: normal; }
  #agent-view .panel img { max-width: 100%; display: block; }
  #agent-view .agent-note { margin: 0 0 14px; color: #222; font-size: 13px; line-height: 1.5; max-width: 840px; }
  #agent-view .agent-state-grid { display: grid; grid-template-columns: minmax(140px, 220px) minmax(0, 1fr); gap: 8px 14px; font-size: 13px; }
  #agent-view .agent-state-key { color: #667085; }
  #agent-view .agent-state-value { color: #222; min-width: 0; }
  #agent-view .agent-chip {
    display: inline-flex; align-items: center; gap: 6px; margin: 0 6px 6px 0;
    padding: 3px 7px; border: 1px solid rgba(0,0,0,0.12); border-radius: 999px;
    background: #f8fafc; color: #222; font-size: 12px;
  }
  #agent-view .agent-swatch { width: 10px; height: 10px; border: 1px solid rgba(0,0,0,0.18); border-radius: 2px; display: inline-block; box-sizing: border-box; }
  #agent-view .empty-state { color: #667085; font-size: 13px; line-height: 1.5; }
  #agent-view .empty-state strong { display: block; margin-bottom: 4px; color: #222; font-weight: 600; }
  #parts-view {
    position: fixed; top: 0; left: 0; right: 0; bottom: 0;
    background: #f5f5f5; overflow: auto;
    padding: calc(var(--topbar-height, 48px) + 16px) 24px 24px; display: none;
    box-sizing: border-box;
  }
  #parts-view .panel { margin: 0 auto; max-width: 720px; background: #fff; border-radius: 8px; padding: 20px 24px; box-shadow: 0 1px 4px rgba(0,0,0,0.08); }
  #parts-view h3 { margin: 0 0 12px; font-size: 14px; color: #555; font-weight: normal; }
  #parts-view h4 { margin: 16px 0 8px; font-size: 11px; color: #667085; font-weight: 700; text-transform: uppercase; letter-spacing: .04em; }
  #parts-view ol { margin: 0; padding-left: 24px; font-family: monospace; font-size: 13px; color: #222; }
  #parts-view ol li { margin: 6px 0; }
  #parts-view .swatch { width: 11px; height: 11px; border: 1px solid rgba(0,0,0,0.18); border-radius: 2px; display: inline-block; margin-right: 8px; vertical-align: -1px; box-sizing: border-box; }
  #parts-view .group-list { display: grid; gap: 6px; margin-bottom: 10px; }
  #parts-view .group-row {
    display: grid; grid-template-columns: 16px minmax(0, 1fr) auto;
    align-items: center; gap: 8px; padding: 8px 10px;
    border: 1px solid rgba(0,0,0,0.08); border-radius: 6px;
    background: #f8fafc; font-family: monospace; font-size: 13px;
  }
  #parts-view .group-name { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: #222; }
  #parts-view .meta { color: #667085; font-size: 11px; white-space: nowrap; }
  #parts-view .part-group-tag {
    display: inline-block; margin-left: 8px; padding: 1px 5px;
    border: 1px solid rgba(0,0,0,0.12); border-radius: 999px;
    color: #3f4856; background: #f8fafc; font-size: 11px;
  }
  #parts-view .changes { margin-bottom: 18px; padding: 14px; border: 1px solid #d9dee7; border-radius: 7px; background: #f8fafc; }
  #parts-view .changes h4 { margin-top: 0; }
  #parts-view .change-summary { margin: 0 0 10px; color: #222; font-size: 13px; font-weight: 700; }
  #parts-view .parts-compare { display: grid; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); gap: 20px; margin-top: 8px; }
  #parts-view .parts-col h4 { margin-top: 0; }
  #parts-view .parts-col.previous ol { color: #52606d; }
  #parts-view .change-empty { margin: 0; color: #667085; font-size: 12px; }
  #parts-view .change-list { display: grid; gap: 7px; margin: 0; padding: 0; list-style: none; }
  #parts-view .change-row { display: grid; grid-template-columns: 76px minmax(0, 1fr); gap: 8px; font-size: 12px; line-height: 1.4; }
  #parts-view .change-kind { color: #667085; text-transform: uppercase; font-size: 10px; font-weight: 700; letter-spacing: .04em; }
  #parts-view .change-items { color: #222; }
  #part-controls {
    position: absolute; top: var(--controls-top, calc(var(--topbar-height, 48px) + 12px)); left: 12px; z-index: 20;
    width: 340px; max-width: calc(var(--viewer-width, 100vw) - 24px); box-sizing: border-box;
    max-height: calc(100vh - var(--controls-top, calc(var(--topbar-height, 48px) + 12px)) - var(--bottom-reserved, 80px)); overflow: auto;
    background: rgba(255,255,255,0.94); border: 1px solid rgba(0,0,0,0.10);
    border-radius: 6px; box-shadow: 0 2px 10px rgba(0,0,0,0.12);
    color: #1f2933; display: none; user-select: none;
  }
  #part-controls .head {
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
    padding: 10px 12px; border-bottom: 1px solid rgba(0,0,0,0.08);
  }
  #part-controls h3 { margin: 0; font-size: 13px; font-weight: 700; }
  #part-controls .actions { display: flex; gap: 6px; align-items: center; }
  #part-controls .actions button { white-space: nowrap; }
  #part-controls .handoff {
    display: none; margin: 10px 10px 0; padding: 8px 10px;
    border: 1px solid rgba(27,117,187,0.20); border-radius: 6px;
    background: rgba(232,241,251,0.78);
  }
  #part-controls .handoff-title {
    margin: 0; color: #1d4f7a; font-size: 11px; font-weight: 700;
  }
  #part-controls .handoff-note {
    margin: 4px 0 0; color: #2f3b4a; font-size: 11px; line-height: 1.35;
  }
  #part-controls button {
    border: 1px solid rgba(0,0,0,0.14); background: #fff; color: #27313f;
    border-radius: 5px; padding: 5px 7px; font-family: monospace; font-size: 11px;
    cursor: pointer;
  }
  #part-controls button:hover { background: #f2f5f8; }
  #part-controls button.active { background: #27313f; color: #fff; border-color: #27313f; }
  #part-controls .rows { display: grid; gap: 6px; padding: 10px; }
  #part-controls .section-title { padding: 8px 10px 0; color: #667085; font-size: 10px; text-transform: uppercase; letter-spacing: .04em; }
  #part-controls .part-row {
    display: grid; grid-template-columns: 16px minmax(0, 1fr) auto;
    align-items: center; gap: 8px; padding: 7px; border: 1px solid rgba(0,0,0,0.08);
    border-radius: 6px; background: rgba(255,255,255,0.85);
  }
  #part-controls .part-row.selected { border-color: #1b75bb; box-shadow: 0 0 0 3px rgba(27,117,187,0.12); }
  #part-controls .part-row.hidden { opacity: 0.48; }
  #part-controls .group-row { background: rgba(248,250,252,0.95); border-style: solid; }
  #part-controls .swatch { width: 12px; height: 12px; border: 1px solid rgba(0,0,0,0.18); border-radius: 2px; box-sizing: border-box; }
  #part-controls .name { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 12px; }
  #part-controls .sub { color: #667085; font-size: 10px; margin-top: 2px; }
  #part-controls .row-actions { display: flex; gap: 4px; }
  #part-controls .foot { padding: 0 12px 10px; color: #667085; font-size: 10px; line-height: 1.35; }
  #spec-panel {
    position: fixed; top: 0; right: 0; bottom: 0; width: min(396px, 46vw);
    background: #fff; border-left: 1px solid #d9dee7;
    display: none; grid-template-rows: auto minmax(0, 1fr);
    box-sizing: border-box; z-index: 25; color: #1d2430;
  }
  @media (max-width: 960px) {
    #spec-panel { width: min(360px, 38vw); }
    #comments-panel { width: min(320px, 36vw); }
  }
  body.spec-open #spec-panel { display: grid; }
  #spec-panel .head { padding: 14px 16px; border-bottom: 1px solid #d9dee7; background: #fbfcfd; }
  #spec-panel .verdict { display: flex; align-items: center; gap: 10px; margin-bottom: 12px; }
  #close-spec-btn {
    margin-left: auto; flex: 0 0 auto;
    border: 1px solid #cfd5de; border-radius: 6px;
    background: #fff; color: #27313f;
    padding: 5px 10px; font: 11px monospace; cursor: pointer;
    white-space: nowrap;
  }
  #close-spec-btn:hover { background: #eef2f6; }
  #spec-panel .pill {
    display: inline-grid; place-items: center; padding: 4px 12px;
    border-radius: 999px; font-size: 12px; font-weight: 800;
    text-transform: uppercase; letter-spacing: .04em;
  }
  #spec-panel .pill.pass { background: #e8f5ef; color: #1f8a5b; }
  #spec-panel .pill.fail { background: #fae9e8; color: #c2413f; }
  #spec-panel .pill.info { background: #e8f1fb; color: #1b75bb; }
  #spec-panel h1 { margin: 0; font-size: 14px; line-height: 1.2; }
  #spec-panel h1 small { display: block; margin-top: 2px; color: #667085; font-size: 11px; font-weight: normal; }
  #spec-panel .stats { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; }
  #spec-panel .stat { padding: 8px; border: 1px solid #d9dee7; border-radius: 6px; background: #fff; }
  #spec-panel .stat span { display: block; color: #667085; font-size: 10px; text-transform: uppercase; letter-spacing: .03em; }
  #spec-panel .stat strong { display: block; margin-top: 3px; font-size: 13px; white-space: nowrap; }
  #spec-panel .scroll { min-height: 0; overflow: auto; padding: 14px 16px 18px; }
  #spec-panel section { margin-bottom: 20px; }
  #spec-panel h2 { margin: 0 0 8px; color: #3b4554; font-size: 12px; text-transform: uppercase; }
  #spec-panel .rows { display: grid; gap: 8px; }
  #spec-panel .review-row {
    width: 100%; display: grid; grid-template-columns: minmax(0, 1fr) auto;
    gap: 10px; align-items: center; text-align: left;
    border: 1px solid #d9dee7; border-radius: 7px; background: #fff;
    padding: 10px; cursor: pointer; font: inherit; color: inherit;
  }
  #spec-panel .review-row:hover, #spec-panel .review-row.active {
    border-color: #1b75bb; box-shadow: 0 0 0 3px rgba(27,117,187,0.12);
  }
  #spec-panel .review-row.pass { border-left: 3px solid #1f8a5b; }
  #spec-panel .review-row.fail { border-left: 3px solid #c2413f; }
  #spec-panel .title { min-width: 0; display: flex; align-items: center; gap: 8px; font-size: 13px; font-weight: 700; }
  #spec-panel .title span { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  #spec-panel .dot { width: 9px; height: 9px; border-radius: 50%; flex: 0 0 auto; background: #1b75bb; }
  #spec-panel .dot.pass { background: #1f8a5b; }
  #spec-panel .dot.fail { background: #c2413f; }
  #spec-panel .sub { grid-column: 1 / -1; color: #667085; font-size: 12px; line-height: 1.4; }
  #spec-panel .badge {
    min-width: 56px; height: 24px; display: inline-grid; place-items: center;
    padding: 0 8px; border-radius: 999px; background: #f7f8fa;
    color: #3f4856; font-size: 11px; font-weight: 800; text-transform: uppercase;
  }
  #spec-panel .badge.pass { background: #e8f5ef; color: #1f8a5b; }
  #spec-panel .badge.fail { background: #fae9e8; color: #c2413f; }
  #spec-panel .metric-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; }
  #spec-panel .metric { padding: 10px 8px; border: 1px solid #d9dee7; border-radius: 6px; background: #fff; }
  #spec-panel .metric span { display: block; font-size: 10px; color: #667085; text-transform: uppercase; }
  #spec-panel .metric strong { display: block; margin-top: 4px; font-size: 14px; }
  #spec-panel .cmd {
    width: 100%; min-height: 32px; border: 1px solid #d9dee7; border-radius: 6px;
    background: #f8fafc; padding: 7px 9px; color: #313b4b; text-align: left;
    font-family: monospace; font-size: 11px; cursor: pointer;
  }
  #info {
    position: absolute; bottom: 12px; left: 16px; color: #666;
    font-size: 11px; user-select: none;
  }
  #viewer-tools {
    position: absolute; bottom: 38px; left: 16px; z-index: 35;
    display: flex; gap: 6px;
  }
  #viewer-tools button {
    height: 34px; padding: 0 12px; border: 1px solid rgba(0,0,0,.14);
    border-radius: 6px; background: rgba(255,255,255,.94); color: #27313f;
    font: 12px monospace; cursor: pointer; box-shadow: 0 2px 8px rgba(0,0,0,.12);
  }
  #viewer-tools button:hover { background: #e8eef5; }
  #viewer-tools button[aria-pressed="true"] { background: #333; color: #fff; }
  #canvas.pan-mode { cursor: grab; }
  #canvas.pan-mode:active { cursor: grabbing; }
  #pause-btn {
    position: absolute; bottom: 16px; right: calc(100vw - var(--viewer-width, 100vw) + 16px);
    width: 32px; height: 32px; border: none; border-radius: 50%;
    background: rgba(0,0,0,0.4); color: #fff;
    font-size: 14px; line-height: 32px; text-align: center;
    cursor: pointer; user-select: none;
  }
  #pause-btn:hover { background: rgba(0,0,0,0.6); }
  #export-gif-btn {
    position: absolute; bottom: 16px; right: calc(100vw - var(--viewer-width, 100vw) + 56px);
    height: 32px; padding: 0 12px; border: none; border-radius: 16px;
    background: rgba(0,0,0,0.4); color: #fff;
    font-family: monospace; font-size: 12px;
    cursor: pointer; user-select: none;
  }
  #export-gif-btn:hover { background: rgba(0,0,0,0.6); }
  #export-gif-btn:disabled { opacity: 0.4; cursor: not-allowed; }
  #export-progress {
    position: absolute; bottom: 56px; right: calc(100vw - var(--viewer-width, 100vw) + 16px);
    background: rgba(0,0,0,0.7); color: #fff;
    font-family: monospace; font-size: 11px;
    padding: 6px 10px; border-radius: 4px; user-select: none;
  }
  #viewer-tools #comment-toggle-btn.active { background: #1b75bb; border-color: #1b75bb; color: #fff; }
  #viewer-tools #section-btn[aria-pressed="true"] { background: #d97706; border-color: #b45309; color: #fff; }
  #comment-toggle-btn[disabled] { opacity: .5; cursor: not-allowed; }
  #section-controls {
    display: none; flex-direction: column; gap: 8px;
    width: 292px; max-width: calc(var(--viewer-width, 100vw) - 32px); box-sizing: border-box;
    padding: 10px 12px; border: 1px solid rgba(180,83,9,0.28); border-radius: 7px;
    background: rgba(255,255,255,0.96); color: #1f2933;
    box-shadow: 0 3px 12px rgba(0,0,0,0.14); font: 11px monospace; user-select: none;
  }
  #section-controls.open { display: flex; }
  #section-controls .sec-head {
    display: flex; align-items: center; gap: 6px;
  }
  #section-controls .sec-head strong { font-size: 11px; color: #9a3412; text-transform: uppercase; letter-spacing: .03em; }
  #section-controls #section-kept-label { color: #667085; font-size: 10px; margin-left: auto; white-space: nowrap; }
  #section-controls .sec-row { display: flex; align-items: center; gap: 8px; }
  #section-controls .sec-axes { display: inline-flex; border: 1px solid rgba(0,0,0,0.14); border-radius: 5px; overflow: hidden; }
  #section-controls .sec-axes button {
    border: none; border-right: 1px solid rgba(0,0,0,0.10); border-radius: 0;
    background: #fff; color: #27313f; padding: 4px 10px; font: 11px monospace; cursor: pointer;
  }
  #section-controls .sec-axes button:last-child { border-right: none; }
  #section-controls .sec-axes button.active { background: #27313f; color: #fff; font-weight: 700; }
  #section-controls button {
    border: 1px solid rgba(0,0,0,0.16); border-radius: 5px; background: #fff; color: #27313f;
    padding: 4px 8px; font: 11px monospace; cursor: pointer; white-space: nowrap;
  }
  #section-controls button:hover { background: #f2f5f8; }
  #section-controls #section-flip-btn[aria-pressed="true"] { background: #27313f; border-color: #27313f; color: #fff; }
  #section-controls input[type=range] { flex: 1 1 auto; min-width: 0; accent-color: #d97706; }
  #section-controls #section-offset-value { min-width: 64px; text-align: right; font-weight: 700; color: #1f2933; }
  #viewer-banners {
    position: absolute; bottom: 80px; left: 16px; z-index: 36;
    display: flex; flex-direction: column; gap: 6px; align-items: flex-start;
    max-width: min(540px, calc(var(--viewer-width, 100vw) - 32px));
    pointer-events: none;
  }
  #viewer-banners > * { pointer-events: auto; }
  #agent-handoff-banner {
    display: none; align-items: flex-start; gap: 10px;
    padding: 8px 12px; border: 1px solid #1b75bb; border-radius: 6px;
    background: rgba(240,247,255,0.96); color: #16324f;
    box-shadow: 0 2px 10px rgba(0,0,0,0.12); font: 11px monospace;
  }
  #agent-handoff-banner.visible { display: flex; }
  #agent-handoff-banner .body { display: flex; flex-direction: column; gap: 3px; min-width: 0; }
  #agent-handoff-banner .ids { display: flex; flex-wrap: wrap; gap: 4px; margin-top: 2px; }
  #agent-handoff-banner .id-pill {
    padding: 1px 5px; border-radius: 4px; background: rgba(27,117,187,0.12); color: #155c93;
  }
  #agent-handoff-banner button {
    border: 1px solid rgba(27,117,187,0.3); border-radius: 4px; background: #fff;
    color: #16324f; cursor: pointer; font: 11px monospace; padding: 2px 6px;
  }
  #offline-snapshot-banner {
    display: none; align-items: center; flex-wrap: wrap; gap: 8px;
    padding: 8px 12px; border: 1px solid #d4a72c; border-radius: 6px;
    background: rgba(255,250,235,0.96); color: #5c4308;
    box-shadow: 0 2px 10px rgba(0,0,0,0.12); font: 11px monospace;
  }
  #offline-snapshot-banner.visible { display: flex; }
  #offline-snapshot-banner a {
    padding: 4px 8px; border-radius: 4px; background: #1b75bb; color: #fff;
    text-decoration: none; font-weight: 700; white-space: nowrap;
  }
  #offline-snapshot-banner a:hover { background: #155c93; }
  #offline-snapshot-banner code {
    padding: 1px 4px; border-radius: 3px; background: rgba(0,0,0,0.06);
  }
  body.placing-comment #canvas {
    cursor: crosshair;
    outline: 4px solid rgba(27,117,187,.8);
    outline-offset: -4px;
  }
  #comment-placement-hud {
    position: fixed; top: var(--hud-top, calc(var(--topbar-height, 48px) + 10px));
    left: calc(var(--viewer-width, 100vw) / 2); z-index: 44;
    display: none; transform: translateX(-50%); align-items: center; flex-wrap: wrap;
    justify-content: center; gap: 8px 10px;
    max-width: calc(var(--viewer-width, 100vw) - 24px); padding: 9px 14px; border-radius: 8px;
    background: #172b3d; color: #fff; box-shadow: 0 5px 18px rgba(0,0,0,.28);
    font: 12px monospace; pointer-events: auto; box-sizing: border-box;
  }
  body.placing-comment #comment-placement-hud { display: flex; }
  #comment-placement-hud strong { color: #78c8ff; text-transform: uppercase; }
  #comment-placement-hud kbd {
    padding: 2px 5px; border: 1px solid rgba(255,255,255,.4); border-radius: 4px;
    background: rgba(255,255,255,.1); color: #fff; font: 10px monospace;
  }
  #overlay-pin-target {
    display: none; align-items: center; gap: 5px;
    padding: 2px 6px; border-radius: 6px; background: rgba(255,255,255,0.08);
  }
  #overlay-pin-target .target-label { color: #cbd5e1; font-size: 11px; }
  #overlay-pin-target button {
    border: 1px solid rgba(255,255,255,0.28); border-radius: 4px;
    background: rgba(255,255,255,0.08); color: #fff;
    padding: 3px 8px; font: 11px monospace; cursor: pointer;
  }
  #overlay-pin-target button.active { background: #1b75bb; border-color: #78c8ff; font-weight: 700; }
  #overlay-pin-target button:disabled { opacity: 0.35; cursor: not-allowed; }
  #comment-target-preview[data-target-role="a"] {
    background: rgba(0,114,178,.28);
    box-shadow: 0 0 0 3px #0072b2, 0 3px 12px rgba(0,0,0,.35);
  }
  #comment-target-preview[data-target-role="b"] {
    background: rgba(230,159,0,.28);
    box-shadow: 0 0 0 3px #e69f00, 0 3px 12px rgba(0,0,0,.35);
  }
  #comment-target-preview {
    position: fixed; z-index: 43; display: none; width: 28px; height: 28px;
    transform: translate(-50%, -50%); box-sizing: border-box; border: 3px solid #fff;
    border-radius: 50%; background: rgba(27,117,187,.3);
    box-shadow: 0 0 0 3px #1b75bb, 0 3px 12px rgba(0,0,0,.35);
    pointer-events: none;
  }
  #comment-target-preview::before {
    content: ''; position: absolute; left: 50%; top: 50%; width: 6px; height: 6px;
    transform: translate(-50%, -50%); border-radius: 50%; background: #fff;
  }
  #comment-target-preview.locked {
    width: 34px; height: 34px; background: #1b75bb;
    box-shadow: 0 0 0 4px rgba(27,117,187,.28), 0 3px 12px rgba(0,0,0,.35);
  }
  #comment-target-preview.locked::after {
    content: 'Comment here'; position: absolute; top: 39px; left: 50%;
    transform: translateX(-50%); width: max-content; padding: 4px 7px; border-radius: 4px;
    background: #172b3d; color: #fff; font: 10px monospace;
  }
  #comment-pins { position: fixed; inset: 0; z-index: 34; pointer-events: none; }
  .comment-pin {
    position: absolute; transform: translate(-50%, -50%); pointer-events: auto;
    min-width: 26px; height: 26px; padding: 0 6px; border: 2px solid #fff;
    border-radius: 14px; background: #1b75bb; color: #fff; font: 700 11px monospace;
    box-shadow: 0 2px 7px rgba(0,0,0,.32); cursor: pointer;
  }
  .comment-pin.addressed { background: #d97706; }
  .comment-pin.resolved { background: #667085; }
  .comment-pin.draft { background: #b54708; border-style: dashed; }
  body.placing-comment .comment-pin { pointer-events: none; opacity: .35; }
  #comments-panel {
    position: fixed; top: 0; right: 0; bottom: 0; z-index: 45; width: min(360px, 44vw);
    display: none; grid-template-rows: auto auto minmax(0,1fr) auto;
    box-sizing: border-box; background: #fff; border-left: 1px solid #d9dee7;
    box-shadow: -4px 0 18px rgba(0,0,0,.10); color: #1d2430;
  }
  #comments-panel.open { display: grid; }
  #comments-panel .head { display: flex; justify-content: space-between; align-items: center; padding: 14px; border-bottom: 1px solid #e3e6eb; }
  #comments-panel h2 { margin: 0; font-size: 14px; }
  #comments-panel button {
    border: 1px solid #d5dae2; border-radius: 5px; background: #fff; color: #27313f;
    padding: 6px 8px; font: 11px monospace; cursor: pointer;
  }
  #comments-panel button:hover { background: #f2f5f8; }
  #comments-panel button.primary { background: #1b75bb; border-color: #1b75bb; color: #fff; }
  #comments-panel button.active { background: #27313f; border-color: #27313f; color: #fff; }
  #comment-tools { display: grid; gap: 8px; padding: 12px; border-bottom: 1px solid #e3e6eb; }
  #comments-panel #new-comment-btn {
    width: 100%; padding: 10px 12px; font-size: 12px; font-weight: 700;
  }
  #comment-status { min-height: 15px; color: #667085; font-size: 10px; line-height: 1.4; }
  body.placing-comment #comment-status {
    margin: 0 -4px; padding: 7px 8px; border-radius: 5px;
    background: #eaf5fc; color: #125987; font-weight: 700;
  }
  #comments-list { min-height: 0; overflow: auto; padding: 10px; display: grid; align-content: start; gap: 8px; }
  .comment-row { border: 1px solid #d9dee7; border-left: 3px solid #1b75bb; border-radius: 6px; padding: 9px; cursor: pointer; }
  .comment-row.draft { border-color: #f0c36d; border-left-color: #b54708; background: #fff8e7; }
  .comment-row.addressed { border-left-color: #d97706; }
  .comment-row.resolved { border-left-color: #667085; opacity: .7; }
  .comment-row.selected { box-shadow: 0 0 0 3px rgba(27,117,187,.12); }
  .comment-row .meta { display: flex; justify-content: space-between; gap: 8px; color: #667085; font-size: 10px; text-transform: uppercase; }
  .comment-row p { margin: 7px 0; font-size: 12px; line-height: 1.4; white-space: pre-wrap; }
  .comment-row .target { color: #667085; font-size: 10px; }
  .comment-row .author { margin-top: 7px; color: #344054; font-size: 10px; font-weight: 700; text-transform: uppercase; }
  .comment-row .actions { display: flex; gap: 5px; margin-top: 8px; }
  .comment-row .draft-note { margin-top: 6px; color: #8a3b0a; font-size: 10px; font-weight: 700; }
  .comment-thread { display: grid; gap: 7px; margin-top: 9px; padding-top: 8px; border-top: 1px solid #e3e6eb; }
  .comment-reply { padding-left: 9px; border-left: 2px solid #b8c2cf; }
  .comment-reply.agent { border-left-color: #1b75bb; }
  .comment-reply .byline { color: #667085; font-size: 9px; font-weight: 700; text-transform: uppercase; }
  .comment-reply p { margin: 3px 0 0; font-size: 11px; }
  .thread-composer { display: grid; gap: 6px; margin-top: 9px; }
  .thread-composer textarea {
    width: 100%; min-height: 52px; resize: vertical; box-sizing: border-box;
    border: 1px solid #b8c2cf; border-radius: 6px; padding: 7px; font: 11px monospace;
  }
  .thread-composer .actions { justify-content: flex-end; margin-top: 0; }
  #comments-panel button.danger { color: #b42318; }
  #comment-composer { display: none; padding: 12px; border-top: 1px solid #d9dee7; background: #fbfcfd; }
  #comment-composer.open { display: block; }
  #comment-anchor-summary { margin-bottom: 7px; color: #667085; font-size: 10px; }
  #comment-part-field { display: none; margin: 0 0 9px; }
  #comment-part-field.visible { display: grid; gap: 4px; }
  #comment-part-field span { color: #344054; font-size: 10px; font-weight: 700; }
  #comment-part-select {
    width: 100%; box-sizing: border-box; border: 1px solid #b8c2cf; border-radius: 6px;
    background: #fff; color: #1d2430; padding: 7px 8px; font: 11px monospace;
  }
  #comment-part-hint { color: #667085; font-size: 9px; line-height: 1.35; }
  #comment-scope-field { display: none; margin: 0 0 9px; padding: 0; border: 0; }
  #comment-scope-field.visible { display: grid; gap: 5px; }
  #comment-scope-field legend { padding: 0; color: #344054; font-size: 10px; font-weight: 700; }
  #comment-scope-options { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 5px; }
  #comments-panel #comment-scope-options button { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  #comment-scope-options button.active { background: #1b75bb; border-color: #1b75bb; color: #fff; }
  #comment-scope-hint { color: #667085; font-size: 9px; line-height: 1.35; }
  .comment-scope-badge {
    display: inline-flex; align-items: center; margin-left: 6px; padding: 1px 5px;
    border-radius: 999px; background: #eaf5fc; color: #125987; font: 700 9px monospace;
  }
  #parts-view .part-comment-badge {
    margin-left: 9px; padding: 3px 7px; border: 0; border-radius: 999px;
    background: #1b75bb; color: #fff; font: 700 10px monospace; cursor: pointer;
  }
  #part-controls .part-comment-badge { margin-left: 5px; color: #1b75bb; font-size: 9px; font-weight: 700; }
  #comment-text { width: 100%; min-height: 72px; resize: vertical; box-sizing: border-box; border: 1px solid #cfd5de; border-radius: 6px; padding: 8px; font: 12px monospace; }
  #comment-composer .actions { display: flex; justify-content: flex-end; gap: 6px; margin-top: 7px; }
  #submit-review-btn { margin: 10px 12px 12px; }
  #comments-empty { color: #667085; padding: 18px 8px; font-size: 12px; line-height: 1.5; }
</style>
</head>
<body>
<canvas id="canvas"></canvas>
<div id="divider"></div>
<header id="viewer-topbar">
  <div class="label" id="label-left" style="display:none;">
    <span class="label-text" id="label-left-text"></span>
    <button type="button" class="label-copy-btn" id="label-left-copy" title="Copy full label" aria-label="Copy full label" style="display:none;">Copy</button>
  </div>
  <div id="modes" role="toolbar" aria-label="Viewer modes">
    <button data-mode="single-a" id="btn-single-a">Previous</button>
    <button data-mode="single-b" id="btn-single-b">Current</button>
    <button data-mode="side-by-side" id="btn-side">Side-by-side</button>
    <button data-mode="overlay" id="btn-overlay">Overlay</button>
    <button data-mode="agent-view" id="btn-agent">Agent view</button>
    <button data-mode="parts" id="btn-parts">Parts</button>
    <button data-mode="spec" id="btn-spec" class="spec" aria-controls="spec-panel" aria-expanded="false" aria-pressed="false">Spec check</button>
  </div>
</header>
<div class="label" id="label-right" style="display:none;"></div>
<div id="overlay-controls">
  <div class="row">
    <span class="swatch" style="background:#0072b2;"></span>
    <label><input type="checkbox" id="visible-a" checked> Previous · <span id="ov-label-a"></span></label>
  </div>
  <div class="row"><span style="width:12px;"></span>opacity <input type="range" id="opacity-a" min="0" max="100" value="45"></div>
  <div class="row">
    <span class="swatch" style="background:#e69f00;"></span>
    <label><input type="checkbox" id="visible-b" checked> Current · <span id="ov-label-b"></span></label>
  </div>
  <div class="row"><span style="width:12px;"></span>opacity <input type="range" id="opacity-b" min="0" max="100" value="75"></div>
</div>
<div id="agent-view">
  <div class="panel" id="panel-agent-handoff" style="display:none;">
    <h3 id="agent-handoff-heading">Agent handoff</h3>
    <p class="agent-note" id="agent-handoff-note"></p>
    <div class="agent-state-grid" id="agent-handoff-details"></div>
  </div>
  <div class="panel" id="panel-agent-images-empty" style="display:none;">
    <div class="empty-state">
      <strong>No preview images</strong>
      The agent did not ask for a preview on this run.
    </div>
  </div>
  <div class="panel" id="panel-preview" style="display:none;">
    <h3>preview.png — balanced top, bottom, upper-iso, and lower-iso views the agent reads by default</h3>
    <img id="img-preview">
  </div>
  <div class="panel" id="panel-diff-side" style="display:none;">
    <h3>diff_side.png — four matched views of the previous and current revisions</h3>
    <img id="img-diff-side">
  </div>
  <div class="panel" id="panel-diff-overlay" style="display:none;">
    <h3>diff_overlay.png — visual silhouette overlap, not physical correctness (coincident gray, reference-only blue, candidate-only orange)</h3>
    <img id="img-diff-overlay">
  </div>
  <div class="panel" id="panel-diff-volume" style="display:none;">
    <h3>diff_volume.png — source-frame 3D volume (exact or labeled approximate; shared gray, reference-only blue, candidate-only orange)</h3>
    <img id="img-diff-volume">
  </div>
</div>
<div id="parts-view">
  <div class="panel">
    <h3 id="parts-heading">Parts</h3>
    <div class="changes" id="parts-changes" style="display:none;">
      <h4 id="parts-changes-heading">What changed</h4>
      <p class="change-summary" id="parts-change-summary"></p>
      <ul class="change-list" id="parts-change-list"></ul>
      <p class="change-empty" id="parts-change-empty" style="display:none;"></p>
    </div>
    <div id="parts-groups-section" style="display:none;">
      <h4>Groups</h4>
      <div class="group-list" id="parts-groups"></div>
    </div>
    <div id="parts-compare" class="parts-compare">
      <div class="parts-col current">
        <h4 id="parts-list-heading" style="display:none;">Parts</h4>
        <ol id="parts-list"></ol>
      </div>
      <div class="parts-col previous" id="parts-previous-col" style="display:none;">
        <h4 id="parts-previous-heading">Previous</h4>
        <ol id="parts-previous-list"></ol>
      </div>
    </div>
  </div>
</div>
<div id="part-controls">
  <div class="head">
    <h3 id="part-controls-heading">Part controls</h3>
    <div class="actions">
      <button id="ghost-rest-btn" title="Make non-selected parts transparent">Ghost rest</button>
      <button id="reset-parts-btn" title="Show every part and clear isolate state">Reset</button>
    </div>
  </div>
  <div class="handoff" id="part-handoff">
    <p class="handoff-title" id="part-handoff-title"></p>
    <p class="handoff-note" id="part-handoff-note"></p>
  </div>
  <div class="rows" id="part-control-rows"></div>
  <div class="foot">Focus or isolate by stable part id. This state can be generated by agents with agentcad parts view.</div>
</div>
<aside id="spec-panel">
  <div class="head">
    <div class="verdict">
      <span class="pill info" id="review-pill">review</span>
      <h1><span id="review-heading">Spec check</span><small id="review-subtitle">measurement review</small></h1>
      <button id="close-spec-btn" type="button" title="Close Spec check (Esc)" aria-label="Close Spec check">Close ×</button>
    </div>
    <div class="stats">
      <div class="stat"><span>Features</span><strong id="review-features">—</strong></div>
      <div class="stat"><span>Count error</span><strong id="review-error">—</strong></div>
      <div class="stat"><span>Validity</span><strong id="review-validity">—</strong></div>
    </div>
  </div>
  <div class="scroll">
    <section id="review-spec-section">
      <h2>Spec checklist</h2>
      <div class="rows" id="review-spec-rows"></div>
    </section>
    <section id="review-measure-section">
      <h2>Cylindrical features</h2>
      <div class="rows" id="review-measure-rows"></div>
    </section>
    <section>
      <h2>Dimensions</h2>
      <div class="metric-grid" id="review-dimensions"></div>
    </section>
  </div>
</aside>
<div id="viewer-tools" role="toolbar" aria-label="Viewer controls">
  <button id="pan-btn" aria-pressed="false" title="Toggle drag to pan (or hold Shift while dragging)">Pan</button>
  <button id="fit-view-btn" title="Center and fit the visible model">Fit view</button>
  <button id="section-btn" aria-pressed="false" aria-expanded="false" aria-controls="section-controls" title="Toggle interactive Section/Cutaway plane (X/Y/Z)">Section</button>
  <button id="comment-toggle-btn" aria-expanded="false" aria-controls="comments-panel" title="Open comments, then choose + New comment (or press C)">Comments</button>
</div>
<div id="viewer-banners">
  <div id="agent-handoff-banner" role="status" aria-live="polite">
    <div class="body">
      <strong id="agent-handoff-banner-label"></strong>
      <span id="agent-handoff-banner-note"></span>
      <div class="ids" id="agent-handoff-banner-ids"></div>
    </div>
    <button id="agent-handoff-dismiss-btn" type="button" title="Dismiss handoff note" aria-label="Dismiss handoff note">×</button>
  </div>
  <div id="offline-snapshot-banner" role="status" aria-live="polite">
    <strong>Offline snapshot</strong>
    <span id="offline-snapshot-text">Read-only file preview. Open the live viewer to leave persistent comments.</span>
    <a id="offline-live-link" target="_blank" rel="noopener" style="display:none;">Open live viewer ↗</a>
  </div>
  <div id="section-controls" role="region" aria-label="Section cutaway controls">
    <div class="sec-head">
      <strong>Section</strong>
      <span id="section-kept-label"></span>
      <button id="section-reset-btn" type="button" title="Reset section plane to center">Reset</button>
      <button id="section-close-btn" type="button" title="Turn off section cutaway" aria-label="Turn off section cutaway">Off</button>
    </div>
    <div class="sec-row">
      <div class="sec-axes" role="group" aria-label="Section axis">
        <button type="button" data-section-axis="x" class="active" aria-pressed="true">X</button>
        <button type="button" data-section-axis="y" aria-pressed="false">Y</button>
        <button type="button" data-section-axis="z" aria-pressed="false">Z</button>
      </div>
      <button id="section-flip-btn" type="button" aria-pressed="false" title="Flip kept half-space">Flip side</button>
    </div>
    <div class="sec-row">
      <input type="range" id="section-offset" min="-50" max="50" step="0.1" value="0" aria-label="Section plane offset in mm">
      <span id="section-offset-value">0.0 mm</span>
    </div>
  </div>
</div>
<div id="info">drag to orbit · Shift + drag to pan · scroll to zoom</div>
<button id="pause-btn" title="Pause / play rotation">&#9646;&#9646;</button>
<button id="export-gif-btn" title="Export current view as animated GIF">Export GIF</button>
<div id="export-progress" style="display:none;">Encoding GIF… <span id="export-progress-pct">0%</span></div>
<div id="comment-placement-hud">
  <strong>Place comment</strong>
  <span id="comment-placement-hint">Click the surface you mean</span>
  <div id="overlay-pin-target" role="group" aria-label="Overlay pin target">
    <span class="target-label">Pin target:</span>
    <button type="button" data-overlay-target="a" id="overlay-target-a">Previous</button>
    <button type="button" data-overlay-target="b" id="overlay-target-b">Current</button>
  </div>
  <kbd>Esc</kbd><span>cancel</span>
</div>
<div id="comment-target-preview"></div>
<div id="comment-pins"></div>
<div id="mode-tooltip" role="tooltip"></div>
<aside id="comments-panel">
  <div class="head"><h2>Review comments</h2><button id="close-comments-btn" title="Close">Close</button></div>
  <div id="comment-tools">
    <button class="primary" id="new-comment-btn">+ New comment</button>
    <div id="comment-status"></div>
  </div>
  <div id="comments-list"><div id="comments-empty">No comments yet. Choose <strong>New comment</strong>, then click the model where you want to leave feedback.</div></div>
  <div>
    <div id="comment-composer">
      <div id="comment-anchor-summary"></div>
      <label id="comment-part-field">
        <span>Refers to part</span>
        <select id="comment-part-select"></select>
        <small id="comment-part-hint">Suggested from where you clicked. You can choose any named part.</small>
      </label>
      <fieldset id="comment-scope-field">
        <legend>Applies to</legend>
        <div id="comment-scope-options">
          <button type="button" data-comment-scope="a">Previous</button>
          <button type="button" data-comment-scope="b">Current</button>
          <button type="button" data-comment-scope="both">Both</button>
        </div>
        <small id="comment-scope-hint"></small>
      </fieldset>
      <textarea id="comment-text" placeholder="What should change?"></textarea>
      <div class="actions">
        <button id="cancel-comment-btn">Cancel</button>
        <button id="save-comment-btn">Save draft</button>
        <button class="primary" id="send-comment-btn">Send comment</button>
      </div>
    </div>
    <button class="primary" id="submit-review-btn" style="display:none;">Send all drafts</button>
  </div>
</aside>

<script src="https://cdn.jsdelivr.net/npm/gif.js@0.2.0/dist/gif.js"></script>
<script type="importmap">
{
  "imports": {
    "three": "https://cdn.jsdelivr.net/npm/three@0.160.0/build/three.module.js",
    "three/addons/": "https://cdn.jsdelivr.net/npm/three@0.160.0/examples/jsm/"
  }
}
</script>
<script type="module">
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { RoomEnvironment } from 'three/addons/environments/RoomEnvironment.js';

const MODEL_A_URL = "__MODEL_A_URL__";
const MODEL_B_URL = "__MODEL_B_URL__";
const LABEL_A = "__LABEL_A__";
const LABEL_B = "__LABEL_B__";
const PREVIEW_PNG_URL = "__PREVIEW_PNG_URL__";
const DIFF_SIDE_PNG_URL = "__DIFF_SIDE_PNG_URL__";
const DIFF_OVERLAY_PNG_URL = "__DIFF_OVERLAY_PNG_URL__";
const DIFF_VOLUME_PNG_URL = "__DIFF_VOLUME_PNG_URL__";
const DEFAULT_MODE = "__DEFAULT_MODE__";
const PARTS_MODEL = "__PARTS_MODEL__";
const PARTS = __PARTS_JSON__;
const PART_CHANGES = __PART_CHANGES_JSON__;
const GROUPS = __GROUPS_JSON__;
const REVIEW = __REVIEW_JSON__;
const PART_REVIEW = __PART_REVIEW_JSON__;
const VIEWER_CONTEXT = __VIEWER_CONTEXT_JSON__;
const VIEWER_CONFIG = __VIEWER_CONFIG_JSON__;
let activeViewerConfig = VIEWER_CONFIG;
const PREVIOUS_PARTS = __COMMENT_PARTS_JSON__;
const COMMENT_PARTS = [...new Map([...PREVIOUS_PARTS, ...PARTS].map(p => [p.id, p])).values()];

const hasB = MODEL_B_URL.length > 0;
const liveProject = parent !== window && new URLSearchParams(location.search).get('live') === '1';
const hasAgentImgs = PREVIEW_PNG_URL.length > 0 || DIFF_SIDE_PNG_URL.length > 0 || DIFF_OVERLAY_PNG_URL.length > 0 || DIFF_VOLUME_PNG_URL.length > 0;
const hasAgentState = Boolean(PART_REVIEW);
const hasAgentView = hasAgentImgs || hasAgentState;
const hasParts = Array.isArray(PARTS) && PARTS.length > 0;
const hasPartChanges = Boolean(PART_CHANGES);
const hasPartsView = hasParts || hasPartChanges;
const hasGroups = Array.isArray(GROUPS) && GROUPS.length > 0;
const hasReview = REVIEW && (REVIEW.measure || REVIEW.check_spec || REVIEW.change_receipt);
const singleModelRole = REVIEW && REVIEW.change_receipt ? 'Retained' : 'Current';
const partObjects = new Map();
const partObjectsByRole = { a: new Map(), b: new Map() };
const commentPartObjectsByModel = new WeakMap();
const partRows = new Map();
const groupRows = new Map();
let currentMode = null;
let lastNonSpecMode = null;
let overlayPinTarget = 'b';
let viewerReady = false;
let partState = {
  selected: (PART_REVIEW && (PART_REVIEW.selected || PART_REVIEW.focus)) || null,
  focus: (PART_REVIEW && PART_REVIEW.focus) || null,
  hidden: new Set((PART_REVIEW && PART_REVIEW.hidden) || []),
  isolated: new Set((PART_REVIEW && PART_REVIEW.isolated) || []),
  ghostRest: Boolean(PART_REVIEW && PART_REVIEW.ghost_rest),
};
const sectionState = {
  enabled: false,
  axis: 'x',
  offset_mm: 0,
  flip: false,
  offsetInitialized: false,
};
window.agentcadViewer = {
  debugState: viewerDebugState,
  captureState: captureLiveState,
  restoreState: restoreLiveState,
  applyConfig: applyViewerConfig,
  lastState: null,
};

// The project shell swaps complete snapshots only after the next model has
// loaded. Standalone file viewers keep working without a parent or server.
function currentModelIdentityKey() {
  const src = sourceForRole(currentModelRole());
  if (src.revision_id) return `rev:${src.revision_id}`;
  if (src.version !== null && src.version !== undefined) return `ver:${src.version}`;
  if (src.source) return `src:${src.source}`;
  return null;
}
function captureLiveState() {
  return {
    commentsOpen: document.getElementById('comments-panel').classList.contains('open'),
    selectedCommentId,
    modelKey: currentModelIdentityKey(),
    mode: currentMode, hasB,
    position: camera.position.toArray(), target: controls.target.toArray(),
    autoRotate: controls.autoRotate,
    panEnabled: controls.mouseButtons.LEFT === THREE.MOUSE.PAN,
    hidden: [...partState.hidden], isolated: [...partState.isolated],
    selected: partState.selected, ghostRest: partState.ghostRest,
    overlay: ['opacity-a', 'opacity-b', 'visible-a', 'visible-b'].map(id => {
      const el = document.getElementById(id);
      return {id, value:el.value, checked:el.checked};
    }),
    section: {
      enabled: sectionState.enabled,
      axis: sectionState.axis,
      offset_mm: sectionState.offset_mm,
      flip: sectionState.flip,
    },
  };
}
function restoreLiveState(state, { handoff = false } = {}) {
  if (!state) return false;
  if (handoff) {
    // Explicit view_id handoffs (diff --visual [--overlay], view <a> <b>,
    // view --validation/--spec/--measure, parts view, view other.step) carry
    // their own requested mode, auto-fit/focused camera, and PART_REVIEW state.
    // Preserve only the comment drawer when staying on the same model.
    const curKey = currentModelIdentityKey();
    const sameModel = Boolean(state.modelKey && curKey && state.modelKey === curKey);
    if (sameModel && state.commentsOpen && !['parts', 'agent-view', 'spec'].includes(currentMode)) {
      selectedCommentId = state.selectedCommentId || null;
      setCommentPanel(true, { preserveCamera: true });
    }
    renderReviewComments();
    publishViewerDebugState();
    return false;
  }
  let mode = state.mode;
  // First-run A represents current. In a subsequent A/B snapshot current is B.
  if (!state.hasB && hasB && mode === 'single-a') mode = 'single-b';
  if (state.hasB && !hasB && mode === 'single-b') mode = 'single-a';
  const button = [...document.querySelectorAll('#modes button')].find(b => b.dataset.mode === mode);
  const fallback = !button || isModeButtonDisabled(button);
  setMode(fallback ? (hasB ? 'single-b' : 'single-a') : mode);
  setAutoRotate(false);
  setPanMode(Boolean(state.panEnabled));
  const vector = v => Array.isArray(v) && v.length === 3 && v.every(Number.isFinite);
  if (vector(state.position) && vector(state.target)) {
    controls.enableDamping = false;
    controls.update();
    camera.position.fromArray(state.position);
    controls.target.fromArray(state.target);
    camera.lookAt(controls.target);
    controls.update();
    controls.enableDamping = true;
  }
  if (!PART_REVIEW) {
    const ids = new Set(PARTS.map(p => p.id));
    partState.hidden = new Set((state.hidden || []).filter(id => ids.has(id)));
    partState.isolated = new Set((state.isolated || []).filter(id => ids.has(id)));
    partState.selected = ids.has(state.selected) ? state.selected : null;
    partState.ghostRest = Boolean(state.ghostRest);
  }
  applyPartState();
  if (PART_REVIEW && partState.focus) focusPart(partState.focus);
  for (const item of state.overlay || []) {
    if (!['opacity-a', 'opacity-b', 'visible-a', 'visible-b'].includes(item.id)) continue;
    const el = document.getElementById(item.id);
    el.value = item.value; el.checked = item.checked;
    el.dispatchEvent(new Event(item.id.startsWith('opacity') ? 'input' : 'change'));
  }
  setAutoRotate(Boolean(state.autoRotate));
  if (state.section && typeof state.section === 'object') {
    setSectionState(state.section);
  }
  selectedCommentId = state.selectedCommentId || null;
  if (state.commentsOpen && !['parts', 'agent-view'].includes(currentMode)) setCommentPanel(true, { preserveCamera: true });
  renderReviewComments();
  publishViewerDebugState();
  return fallback;
}
function tellProject(type, extra = {}) {
  if (parent !== window && location.protocol !== 'file:') {
    parent.postMessage({type, ...extra}, location.origin);
  }
}
window.addEventListener('message', event => {
  if (event.source !== parent || parent === window || event.origin !== location.origin || !viewerReady) return;
  if (event.data?.type === 'agentcad:capture') {
    const commentBusy = reviewBusy();
    tellProject('agentcad:state', {state:captureLiveState(), busy:exportBtn.disabled || commentBusy,
      busyReason: commentBusy ? 'Finish or save your comment to show the latest build' : 'Waiting for GIF export'});
  } else if (event.data?.type === 'agentcad:restore') {
    const fallback = restoreLiveState(event.data.state, { handoff: Boolean(event.data.handoff) });
    renderFrame();
    tellProject('agentcad:restored', {fallback});
  } else if (event.data?.type === 'agentcad:configure') {
    const commentBusy = reviewBusy();
    if (exportBtn.disabled || commentBusy) {
      tellProject('agentcad:configured', {
        applied: false,
        busy: true,
        busyReason: commentBusy ? 'Finish or save your comment to apply viewer update' : 'Waiting for GIF export',
      });
      return;
    }
    const isReset = Boolean(event.data.reset) || event.data.config === null;
    const warnings = applyViewerConfig(event.data.config, { reset: isReset });
    renderFrame();
    tellProject('agentcad:configured', {
      applied: true,
      reset: isReset,
      nonce: isReset ? null : (event.data.config?.config_nonce || null),
      warnings,
    });
  }
});

// Disable buttons that lack data
function isModeButtonDisabled(button) {
  return Boolean(
    !button
    || button.disabled
    || button.getAttribute('aria-disabled') === 'true'
    || button.classList.contains('disabled')
  );
}

function setupModeTooltips() {
  const tip = document.getElementById('mode-tooltip');
  if (!tip) return;
  let activeBtn = null;
  const hide = () => {
    activeBtn = null;
    tip.style.display = 'none';
  };
  const show = (btn) => {
    const reason = btn.dataset.disabledReason;
    if (!reason || !isModeButtonDisabled(btn)) {
      hide();
      return;
    }
    activeBtn = btn;
    tip.textContent = reason;
    tip.style.display = 'block';
    const rect = btn.getBoundingClientRect();
    const tipRect = tip.getBoundingClientRect();
    const left = Math.max(12, Math.min(rect.right - tipRect.width, window.innerWidth - tipRect.width - 12));
    const top = Math.min(rect.bottom + 8, window.innerHeight - tipRect.height - 12);
    tip.style.left = `${Math.round(left)}px`;
    tip.style.top = `${Math.round(top)}px`;
  };
  document.querySelectorAll('#modes button').forEach(btn => {
    btn.addEventListener('mouseenter', () => show(btn));
    btn.addEventListener('focus', () => show(btn));
    btn.addEventListener('mouseleave', () => { if (activeBtn === btn) hide(); });
    btn.addEventListener('blur', () => { if (activeBtn === btn) hide(); });
    btn.addEventListener('click', () => { if (isModeButtonDisabled(btn)) show(btn); });
  });
  window.addEventListener('resize', hide);
  window.addEventListener('keydown', e => { if (e.key === 'Escape') hide(); });
}

function setupModeButtons() {
  const disable = (id, reason) => {
    const b = document.getElementById(id);
    b.classList.add('disabled');
    b.setAttribute('aria-disabled', 'true');
    b.dataset.disabledReason = reason;
    b.title = reason;
  };
  if (!hasB) {
    disable('btn-single-b', 'Open a second model to compare Previous and Current.');
    document.getElementById('btn-single-b').style.display = 'none';
    disable('btn-side', 'Side-by-side compares two revisions in synced split viewports. Open two models to enable.');
    disable('btn-overlay', 'Overlay superimposes Previous (blue) and Current (orange) in one viewport. Open two models to enable.');
  }
  document.getElementById('btn-single-a').textContent = hasB ? 'Previous' : singleModelRole;
  document.getElementById('btn-single-a').title = hasB ? LABEL_A : `${singleModelRole} · ${LABEL_A}`;
  document.getElementById('btn-single-b').textContent = 'Current';
  if (hasB) {
    document.getElementById('btn-single-b').title = `Current · ${LABEL_B}`;
  }
  if (!hasAgentView) {
    disable('btn-agent', 'Agent view shows the rendered multi-view images and handoff notes visible to the agent. Available when previews or diff renders are embedded.');
  }
  if (!hasPartsView) {
    disable('btn-parts', 'Parts lists named assembly parts and changes between revisions. Available when parts are named with show_object().');
  }
  if (!hasReview) {
    disable('btn-spec', 'Spec check shows dimensional measurements and pass/fail checks against a design spec. Run with --measure or --spec to enable.');
  }
  setupModeTooltips();

  // Agent-view panels: show only those with data
  setupAgentHandoffPanel();
  if (!hasAgentImgs && hasAgentView) {
    document.getElementById('panel-agent-images-empty').style.display = '';
  }
  if (PREVIEW_PNG_URL) { document.getElementById('panel-preview').style.display = ''; document.getElementById('img-preview').src = PREVIEW_PNG_URL; }
  if (DIFF_SIDE_PNG_URL) { document.getElementById('panel-diff-side').style.display = ''; document.getElementById('img-diff-side').src = DIFF_SIDE_PNG_URL; }
  if (DIFF_OVERLAY_PNG_URL) { document.getElementById('panel-diff-overlay').style.display = ''; document.getElementById('img-diff-overlay').src = DIFF_OVERLAY_PNG_URL; }
  if (DIFF_VOLUME_PNG_URL) { document.getElementById('panel-diff-volume').style.display = ''; document.getElementById('img-diff-volume').src = DIFF_VOLUME_PNG_URL; }

  if (hasPartsView) {
    setupStaticPartsPanel();
  }
  if (hasParts) {
    setupPartControls();
  }
  if (hasReview) {
    setupReviewPanel();
  }

  // Populate overlay control labels
  document.getElementById('ov-label-a').textContent = LABEL_A;
  document.getElementById('ov-label-b').textContent = LABEL_B;

  document.querySelectorAll('#modes button').forEach(b => {
    b.addEventListener('click', () => {
      if (isModeButtonDisabled(b)) return;
      if (b.dataset.mode === 'spec' && currentMode === 'spec') {
        closeSpecPanel();
        return;
      }
      setMode(b.dataset.mode);
    });
  });
  document.getElementById('close-spec-btn')?.addEventListener('click', closeSpecPanel);
  document.getElementById('label-left-copy')?.addEventListener('click', async event => {
    event.stopPropagation();
    const labelL = document.getElementById('label-left');
    const text = labelL?.dataset.copyValue || labelL?.dataset.fullLabel || '';
    if (!text) return;
    const btn = event.currentTarget;
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(text);
      } else {
        const area = document.createElement('textarea');
        area.value = text;
        area.style.position = 'fixed';
        area.style.opacity = '0';
        document.body.appendChild(area);
        area.select();
        document.execCommand('copy');
        area.remove();
      }
      btn.textContent = 'Copied';
      window.setTimeout(() => { btn.textContent = 'Copy'; }, 1400);
    } catch (_) {
      btn.textContent = 'Copy';
    }
  });
  document.querySelectorAll('[data-overlay-target]').forEach(btn => {
    btn.addEventListener('click', event => {
      event.stopPropagation();
      const role = btn.dataset.overlayTarget;
      if (!overlayRoleVisible(role)) return;
      overlayPinTarget = role;
      commentHoverPoint = null;
      syncOverlayPinTargetUI();
      updateCommentTargetPreview();
    });
  });
  window.addEventListener('keydown', event => {
    if (event.key !== 'Escape') return;
    if (commentPlacement || pendingCommentAnchor) {
      cancelCommentPlacement();
      return;
    }
    if (currentMode === 'spec' && !['INPUT', 'TEXTAREA', 'SELECT'].includes(document.activeElement?.tagName)) {
      closeSpecPanel();
    }
  });
}
setupModeButtons();

function partLabel(part) {
  return part.name || part.id;
}

function groupLabel(group) {
  return group.name || group.id;
}

function groupPartIds(groupId) {
  const group = GROUPS.find(g => g.id === groupId);
  return group ? (group.part_ids || []) : [];
}

function partById(partId) {
  return PARTS.find(p => p.id === partId) || null;
}

function groupById(groupId) {
  return GROUPS.find(g => g.id === groupId) || null;
}

function makeAgentChip(label, color) {
  const chip = document.createElement('span');
  chip.className = 'agent-chip';
  if (color) {
    const swatch = document.createElement('span');
    swatch.className = 'agent-swatch';
    swatch.style.background = color;
    chip.appendChild(swatch);
  }
  chip.appendChild(document.createTextNode(label));
  return chip;
}

function appendAgentHandoffRow(details, key, value) {
  const keyEl = document.createElement('div');
  keyEl.className = 'agent-state-key';
  keyEl.textContent = key;
  const valueEl = document.createElement('div');
  valueEl.className = 'agent-state-value';
  if (Array.isArray(value)) {
    if (value.length) {
      for (const item of value) valueEl.appendChild(item);
    } else {
      valueEl.textContent = 'None';
    }
  } else {
    valueEl.textContent = value || 'None';
  }
  details.appendChild(keyEl);
  details.appendChild(valueEl);
}

function formatPartChips(ids) {
  return (ids || []).map(id => {
    const part = partById(id);
    const group = part && part.group ? groupById(part.group) : null;
    const label = part ? `${partLabel(part)} (${part.id})` : id;
    return makeAgentChip(label, group && group.color);
  });
}

function formatGroupChips(ids) {
  return (ids || []).map(id => {
    const group = groupById(id);
    const count = group ? group.part_ids.length : 0;
    const label = group ? `${groupLabel(group)} (${count} ${count === 1 ? 'part' : 'parts'})` : id;
    return makeAgentChip(label, group && group.color);
  });
}

function setupAgentHandoffPanel() {
  const panel = document.getElementById('panel-agent-handoff');
  if (!PART_REVIEW) {
    panel.style.display = 'none';
    return;
  }

  document.getElementById('agent-handoff-heading').textContent = PART_REVIEW.review_label || 'Agent handoff';
  document.getElementById('agent-handoff-note').textContent = (
    PART_REVIEW.note || 'Part visibility is temporary; submitted review comments are saved.'
  );

  const details = document.getElementById('agent-handoff-details');
  details.innerHTML = '';
  appendAgentHandoffRow(details, 'Focus group', formatGroupChips(PART_REVIEW.focus_group ? [PART_REVIEW.focus_group] : []));
  appendAgentHandoffRow(details, 'Focus part', formatPartChips(PART_REVIEW.focus ? [PART_REVIEW.focus] : []));
  appendAgentHandoffRow(details, 'Selected part', formatPartChips(PART_REVIEW.selected ? [PART_REVIEW.selected] : []));
  appendAgentHandoffRow(details, 'Hidden groups', formatGroupChips(PART_REVIEW.hidden_groups || []));
  appendAgentHandoffRow(details, 'Hidden parts', formatPartChips(PART_REVIEW.hidden || []));
  appendAgentHandoffRow(details, 'Isolated groups', formatGroupChips(PART_REVIEW.isolated_groups || []));
  appendAgentHandoffRow(details, 'Isolated parts', formatPartChips(PART_REVIEW.isolated || []));
  appendAgentHandoffRow(details, 'Ghost rest', PART_REVIEW.ghost_rest ? 'On' : 'Off');
  appendAgentHandoffRow(details, 'Lifecycle', PART_REVIEW.temporary ? 'Temporary, not saved' : (PART_REVIEW.persisted ? 'Persisted' : 'Not specified'));
  appendAgentHandoffRow(details, 'Inventory', hasGroups ? `${PARTS.length} parts, ${GROUPS.length} groups` : `${PARTS.length} parts`);

  panel.style.display = '';
}

function setupPartHandoff() {
  const handoff = document.getElementById('part-handoff');
  if (!PART_REVIEW || (!PART_REVIEW.review_label && !PART_REVIEW.note)) {
    handoff.style.display = 'none';
    return;
  }
  const title = document.getElementById('part-handoff-title');
  const note = document.getElementById('part-handoff-note');
  title.textContent = PART_REVIEW.review_label || 'Review note';
  note.textContent = PART_REVIEW.note || 'Part visibility is temporary; submitted review comments are saved.';
  handoff.style.display = 'block';
}

function setupStaticPartsPanel() {
  setupPartChangesPanel();
  const hasPreviousParts = Boolean(hasB && Array.isArray(PREVIOUS_PARTS) && PREVIOUS_PARTS.length > 0);
  document.getElementById('parts-heading').textContent = hasGroups
    ? `Parts ${PARTS.length} · Groups ${GROUPS.length}`
    : (hasParts ? `Parts (${PARTS.length})` : 'Parts');
  const listHeading = document.getElementById('parts-list-heading');
  if (hasPreviousParts) {
    listHeading.textContent = `Current · ${LABEL_B} (${PARTS.length})`;
    listHeading.style.display = 'block';
  } else {
    listHeading.textContent = 'Parts';
    listHeading.style.display = hasGroups ? 'block' : 'none';
  }

  const groupsSection = document.getElementById('parts-groups-section');
  const groupsList = document.getElementById('parts-groups');
  groupsList.innerHTML = '';
  groupsSection.style.display = hasGroups ? 'block' : 'none';
  if (hasGroups) {
    for (const g of GROUPS) groupsList.appendChild(makeStaticGroupRow(g));
  }

  const list = document.getElementById('parts-list');
  list.innerHTML = '';
  for (const p of PARTS) list.appendChild(makeStaticPartRow(p));

  const prevCol = document.getElementById('parts-previous-col');
  const prevList = document.getElementById('parts-previous-list');
  prevList.innerHTML = '';
  if (hasPreviousParts) {
    document.getElementById('parts-previous-heading').textContent = `Previous · ${LABEL_A} (${PREVIOUS_PARTS.length})`;
    for (const p of PREVIOUS_PARTS) prevList.appendChild(makeStaticPartRow(p));
    prevCol.style.display = 'block';
  } else {
    prevCol.style.display = 'none';
  }
}

function setupPartChangesPanel() {
  const panel = document.getElementById('parts-changes');
  if (!PART_CHANGES) {
    panel.style.display = 'none';
    return;
  }

  panel.style.display = 'block';
  const headingEl = document.getElementById('parts-changes-heading');
  if (headingEl) {
    headingEl.textContent = PART_CHANGES.against
      ? `What changed · Current vs. Previous (${PART_CHANGES.against})`
      : 'What changed';
  }
  document.getElementById('parts-change-summary').textContent = PART_CHANGES.summary;
  const list = document.getElementById('parts-change-list');
  const empty = document.getElementById('parts-change-empty');
  list.innerHTML = '';
  const rows = [
    ['Added', PART_CHANGES.added || []],
    ['Removed', PART_CHANGES.removed || []],
    ['Renamed', PART_CHANGES.renamed || []],
    ['Changed', PART_CHANGES.changed || []],
  ];
  let rendered = 0;
  for (const [kind, items] of rows) {
    if (!items.length) continue;
    const row = document.createElement('li');
    row.className = 'change-row';
    const key = document.createElement('span');
    key.className = 'change-kind';
    key.textContent = kind;
    const value = document.createElement('span');
    value.className = 'change-items';
    value.textContent = items.map(item => {
      if (kind === 'Renamed') return `${item.from || item.id} → ${item.to || item.id} (${item.id})`;
      if (kind === 'Changed') return `${item.name || item.id} (${item.fields.join(', ')})`;
      return item.name ? `${item.name} (${item.id})` : item.id;
    }).join(', ');
    row.appendChild(key);
    row.appendChild(value);
    list.appendChild(row);
    rendered += 1;
  }
  list.style.display = rendered ? 'grid' : 'none';
  empty.style.display = rendered ? 'none' : 'block';
  empty.textContent = 'No named part changes detected.';
}

function makeStaticGroupRow(group) {
  const row = document.createElement('div');
  row.className = 'group-row';
  row.dataset.groupId = group.id;

  const swatch = document.createElement('span');
  swatch.className = 'swatch';
  swatch.style.background = group.color || '#c0c0c0';
  swatch.title = group.color || 'group';
  row.appendChild(swatch);

  const name = document.createElement('span');
  name.className = 'group-name';
  name.textContent = groupLabel(group);
  row.appendChild(name);

  const count = document.createElement('span');
  count.className = 'meta';
  const partCount = (group.part_ids || []).length;
  count.textContent = `${group.id} · ${partCount} ${partCount === 1 ? 'part' : 'parts'}`;
  row.appendChild(count);
  return row;
}

function connectionSummary(part) {
  const connection = part.connection;
  if (!connection) return '';
  if (connection.status === 'disconnected')
    return `Warning: touches no other part; ${fmtNumber(connection.distance_mm)} mm from ${connection.nearest_part_id}`;
  if (connection.status === 'floating') return 'Intentionally floating';
  if (connection.status === 'unavailable') return 'Contact check unavailable';
  return '';
}

function makeStaticPartRow(part) {
  const li = document.createElement('li');
  li.dataset.partId = part.id;
  if (part.color) {
    const swatch = document.createElement('span');
    swatch.className = 'swatch';
    swatch.style.background = part.color;
    swatch.title = part.color;
    li.appendChild(swatch);
  }
  li.appendChild(document.createTextNode(partLabel(part)));
  const connection = connectionSummary(part);
  if (connection) {
    const note = document.createElement('small');
    note.textContent = ` · ${connection}`;
    if (part.connection.status === 'disconnected') note.style.color = '#c2413f';
    li.appendChild(note);
  }
  if (part.part_of) {
    const tag = document.createElement('span');
    tag.className = 'part-group-tag';
    tag.textContent = part.part_of;
    li.appendChild(tag);
  }
  return li;
}

function setupPartControls() {
  setupPartHandoff();
  const rows = document.getElementById('part-control-rows');
  rows.innerHTML = '';
  document.getElementById('part-controls-heading').textContent = hasGroups
    ? `Parts ${PARTS.length} · Groups ${GROUPS.length}`
    : `Part controls (${PARTS.length})`;
  if (hasGroups) {
    const heading = document.createElement('div');
    heading.className = 'section-title';
    heading.textContent = 'Groups';
    rows.appendChild(heading);
    for (const g of GROUPS) {
      rows.appendChild(makeControlRow({
        id: g.id,
        label: groupLabel(g),
        sub: `${g.id} · ${(g.part_ids || []).length} parts`,
        color: g.color,
        isGroup: true,
      }));
    }
    const partsHeading = document.createElement('div');
    partsHeading.className = 'section-title';
    partsHeading.textContent = 'Parts';
    rows.appendChild(partsHeading);
  }
  for (const p of PARTS) {
    rows.appendChild(makeControlRow({
      id: p.id,
      label: partLabel(p),
      sub: [p.part_of ? `${p.id} · ${p.part_of}` : p.id, connectionSummary(p)].filter(Boolean).join(' · '),
      color: p.color,
      isGroup: false,
    }));
  }
  document.getElementById('ghost-rest-btn').addEventListener('click', () => {
    partState.ghostRest = !partState.ghostRest;
    applyPartState();
  });
  document.getElementById('reset-parts-btn').addEventListener('click', () => {
    partState.hidden.clear();
    partState.isolated.clear();
    partState.ghostRest = false;
    applyPartState();
  });
  applyPartState();
}

function makeControlRow({ id, label, sub, color, isGroup }) {
    const row = document.createElement('div');
    row.className = isGroup ? 'part-row group-row' : 'part-row';
    row.dataset[isGroup ? 'groupId' : 'partId'] = id;
    const swatch = document.createElement('span');
    swatch.className = 'swatch';
    swatch.style.background = color || '#c0c0c0';
    row.appendChild(swatch);

    const name = document.createElement('button');
    name.type = 'button';
    name.className = 'name';
    name.title = `Focus ${id}`;
    name.textContent = label;
    name.addEventListener('click', () => {
      if (isGroup) selectGroup(id, { focus: true });
      else selectPart(id, { focus: true });
    });
    const textWrap = document.createElement('div');
    textWrap.appendChild(name);
    const subEl = document.createElement('div');
    subEl.className = 'sub';
    subEl.textContent = sub;
    textWrap.appendChild(subEl);
    row.appendChild(textWrap);

    const actions = document.createElement('div');
    actions.className = 'row-actions';
    const hide = document.createElement('button');
    hide.type = 'button';
    hide.dataset.action = 'hide';
    hide.textContent = 'Hide';
    hide.title = `Hide or show ${id}`;
    hide.addEventListener('click', () => {
      if (isGroup) toggleGroupHidden(id);
      else togglePartHidden(id);
    });
    const isolate = document.createElement('button');
    isolate.type = 'button';
    isolate.dataset.action = 'isolate';
    isolate.textContent = 'Iso';
    isolate.title = `Isolate ${id}`;
    isolate.addEventListener('click', () => {
      if (isGroup) toggleGroupIsolated(id);
      else togglePartIsolated(id);
    });
    actions.appendChild(hide);
    actions.appendChild(isolate);
    row.appendChild(actions);

    if (isGroup) groupRows.set(id, row);
    else partRows.set(id, row);
    return row;
}

function partMatchesNameExact(partId, name) {
  if (!name) return false;
  const value = String(name);
  return value === String(partId);
}

function partMatchesNameFuzzy(partId, name) {
  if (!name) return false;
  const value = String(name);
  return value.includes(String(partId));
}

function detectPartId(mesh, parts=PARTS) {
  const names = [];
  let node = mesh;
  while (node) {
    if (node.name) names.push(node.name);
    node = node.parent;
  }
  for (const p of parts) {
    if (names.some(name => partMatchesNameExact(p.id, name))) return p.id;
    if (p.name && names.some(name => partMatchesNameExact(p.name, name))) return p.id;
  }
  // Fallback for exporters that decorate node names. Longest IDs first avoids
  // assigning wheel_axle to wheel when both exist.
  const longestFirst = [...parts].sort((a, b) => String(b.id).length - String(a.id).length);
  for (const p of longestFirst) {
    if (names.some(name => partMatchesNameFuzzy(p.id, name))) return p.id;
    if (p.name && names.some(name => partMatchesNameFuzzy(p.name, name))) return p.id;
  }
  return null;
}

function cloneMaterialForPart(mesh) {
  if (Array.isArray(mesh.material)) {
    mesh.userData.originalMaterial = mesh.material.map(m => m.clone());
    mesh.userData.ghostMaterial = mesh.material.map(m => {
      const g = m.clone();
      g.transparent = true;
      g.opacity = 0.16;
      g.depthWrite = false;
      return g;
    });
  } else if (mesh.material) {
    mesh.userData.originalMaterial = mesh.material.clone();
    mesh.userData.ghostMaterial = mesh.material.clone();
    mesh.userData.ghostMaterial.transparent = true;
    mesh.userData.ghostMaterial.opacity = 0.16;
    mesh.userData.ghostMaterial.depthWrite = false;
  }
}

function registerPartMeshes(model) {
  model.traverse(c => {
    if (!c.isMesh) return;
    const partId = detectPartId(c);
    if (!partId) return;
    c.userData.partId = partId;
    cloneMaterialForPart(c);
    if (!partObjects.has(partId)) partObjects.set(partId, []);
    partObjects.get(partId).push(c);
  });
}

function indexCommentPartMeshes(model, role=null) {
  let index = commentPartObjectsByModel.get(model);
  if (!index) {
    index = new Map();
    model.traverse(c => {
      if (!c.isMesh) return;
      const partId = detectPartId(c, COMMENT_PARTS);
      if (!partId) return;
      c.userData.partId = partId;
      if (!index.has(partId)) index.set(partId, []);
      index.get(partId).push(c);
    });
    commentPartObjectsByModel.set(model, index);
  }
  if (role) partObjectsByRole[role] = index;
}

function partIsPrimary(partId) {
  if (partState.isolated.size > 0) return partState.isolated.has(partId);
  if (partState.selected) return partState.selected === partId;
  return false;
}

function allMembersInSet(ids, set) {
  return ids.length > 0 && ids.every(id => set.has(id));
}

function allPartMeshes() {
  return Array.from(partObjects.values()).flat();
}

function meshMaterials(mesh) {
  if (!mesh.material) return [];
  return Array.isArray(mesh.material) ? mesh.material : [mesh.material];
}

function meshIsGhosted(mesh) {
  const materials = meshMaterials(mesh);
  return materials.length > 0 && materials.every(m => m.transparent && m.opacity <= 0.2);
}

function viewerDebugState() {
  return {
    ready: viewerReady,
    validation_marker_count: viewerReady ? reviewMarkerGroup.children.length : 0,
    mode: currentMode,
    camera: viewerReady ? {
      position: camera.position.toArray(),
      target: controls.target.toArray(),
    } : null,
    review: PART_REVIEW,
    parts: PARTS.map(p => {
      const meshes = partObjects.get(p.id) || [];
      const visibleMeshes = meshes.filter(m => m.visible);
      return {
        id: p.id,
        part_of: p.part_of || null,
        mesh_count: meshes.length,
        visible_mesh_count: visibleMeshes.length,
        visible: visibleMeshes.length > 0,
        hidden: partState.hidden.has(p.id),
        isolated: partState.isolated.has(p.id),
        selected: partState.selected === p.id || partState.isolated.has(p.id),
        ghosted: visibleMeshes.length > 0 && visibleMeshes.every(meshIsGhosted),
      };
    }),
    groups: GROUPS.map(g => {
      const ids = groupPartIds(g.id);
      return {
        id: g.id,
        part_ids: ids,
        hidden: allMembersInSet(ids, partState.hidden),
        isolated: allMembersInSet(ids, partState.isolated),
        selected: ids.includes(partState.selected) || allMembersInSet(ids, partState.isolated),
      };
    }),
    ghost_rest: partState.ghostRest,
    section: {
      enabled: sectionState.enabled,
      axis: sectionState.axis,
      offset_mm: sectionState.offset_mm,
      flip: sectionState.flip,
      bounds: viewerReady ? activeCadBounds() : null,
    },
    viewer_config: activeViewerConfig,
    comments_open: document.getElementById('comments-panel').classList.contains('open'),
  };
}

function publishViewerDebugState() {
  if (!window.agentcadViewer) return;
  window.agentcadViewer.lastState = viewerDebugState();
  window.dispatchEvent(new CustomEvent('agentcad:viewer-state', {
    detail: window.agentcadViewer.lastState,
  }));
}

// ---- Human review comments ---------------------------------------------
// Persistent comments are available when this viewer is served by the live
// loopback HTTP project viewer (standard build artifacts, retained revisions,
// and canonical views). Offline file:// snapshots remain read-only with a
// handoff back to the canonical live viewer.
const reviewProject = location.pathname.match(
  /^\/projects\/([a-f0-9]{64})\/(?:artifacts\/\d+|revisions\/r_[a-f0-9]{32}\/[a-f0-9]{64}|views\/[a-zA-Z0-9_-]{1,80})\/viewer\.html$/
);
const reviewToken = reviewProject?.[1] || '';
const reviewBase = `/projects/${reviewToken}/review`;
const reviewEnabled = location.protocol === 'http:' && Boolean(reviewToken);
let reviewComments = [];
let commentPlacement = null;
let pendingCommentAnchor = null;
let selectedCommentId = null;
let commentHoverPoint = null;
let editingCommentId = null;
let reviewCommentsFingerprint = '';
let reviewWrites = 0;

function reviewBusy() {
  return reviewWrites > 0 || Boolean(commentPlacement || pendingCommentAnchor)
    || [...document.querySelectorAll('.comment-reply-text')].some(el => el.value.trim());
}

function setCommentStatus(message) {
  document.getElementById('comment-status').textContent = message || '';
}

async function reviewFetch(path, options={}) {
  const headers = { ...(options.headers || {}), 'X-AgentCAD-Review-Token': reviewToken };
  if (options.body) headers['Content-Type'] = 'application/json';
  const writing = options.method === 'POST';
  if (writing) reviewWrites++;
  try {
    let response;
    try {
      response = await fetch(reviewBase + path, { ...options, headers });
    } catch (_) {
      throw new Error('Cannot reach local review service. Restart it with `agentcad viewer open` and retry.');
    }
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.message || payload.error || `Review request failed (${response.status})`);
    return payload;
  } finally {
    if (writing) reviewWrites--;
  }
}

function currentModelRole() {
  if (currentMode === 'single-b') return 'b';
  if (currentMode === 'side-by-side' || currentMode === 'overlay') return PARTS_MODEL;
  return 'a';
}

function sourceForRole(role) {
  const models = VIEWER_CONTEXT.models || {};
  const entry = models[role] || {};
  return {
    version: entry.version ?? VIEWER_CONTEXT.version ?? null,
    revision_id: entry.revision_id ?? VIEWER_CONTEXT.revision_id ?? null,
    receipt_sha256: entry.receipt_sha256 ?? VIEWER_CONTEXT.receipt_sha256 ?? null,
    source: entry.source ?? VIEWER_CONTEXT.source ?? null,
    label: entry.label ?? VIEWER_CONTEXT.label ?? null,
  };
}

function sameModelIdentity(source, comment) {
  if (!source || !comment) return false;
  if (comment.source_revision) {
    return Boolean(source.revision_id) && String(source.revision_id) === String(comment.source_revision);
  }
  if (comment.source_version !== null && comment.source_version !== undefined) {
    return source.version !== null && source.version !== undefined
      && String(source.version) === String(comment.source_version);
  }
  if (comment.source_path) {
    return Boolean(source.source) && String(source.source) === String(comment.source_path);
  }
  return false;
}

function modelForRole(role) {
  return role === 'b' ? reviewModelB : reviewModelA;
}

function overlayRoleVisible(role) {
  if (!hasB) return false;
  const model = role === 'b' ? overlayModelB : overlayModelA;
  const checkbox = document.getElementById(role === 'b' ? 'visible-b' : 'visible-a');
  const slider = document.getElementById(role === 'b' ? 'opacity-b' : 'opacity-a');
  const opacity = slider ? Number(slider.value) : 70;
  return Boolean(model && checkbox && checkbox.checked && opacity > 0);
}

function resolveOverlayPinTarget() {
  const aVis = overlayRoleVisible('a');
  const bVis = overlayRoleVisible('b');
  if (!aVis && !bVis) return { role: null, aVis, bVis, reason: 'overlay_hidden' };
  if (aVis && !bVis) {
    overlayPinTarget = 'a';
    return { role: 'a', aVis, bVis };
  }
  if (bVis && !aVis) {
    overlayPinTarget = 'b';
    return { role: 'b', aVis, bVis };
  }
  if (overlayPinTarget !== 'a' && overlayPinTarget !== 'b') overlayPinTarget = 'b';
  return { role: overlayPinTarget, aVis, bVis };
}

function syncOverlayPinTargetUI() {
  const group = document.getElementById('overlay-pin-target');
  const hint = document.getElementById('comment-placement-hint');
  if (!group || !hint) return;
  if (currentMode !== 'overlay' || !hasB) {
    group.style.display = 'none';
    hint.textContent = 'Click the surface you mean';
    updateTopbarMetrics();
    return;
  }
  const resolved = resolveOverlayPinTarget();
  group.style.display = 'inline-flex';
  const btnA = document.getElementById('overlay-target-a');
  const btnB = document.getElementById('overlay-target-b');
  btnA.textContent = 'Previous';
  btnA.title = `Previous · ${LABEL_A}`;
  btnA.disabled = !resolved.aVis;
  btnA.classList.toggle('active', resolved.role === 'a');
  btnA.setAttribute('aria-pressed', String(resolved.role === 'a'));
  btnB.textContent = 'Current';
  btnB.title = `Current · ${LABEL_B}`;
  btnB.disabled = !resolved.bVis;
  btnB.classList.toggle('active', resolved.role === 'b');
  btnB.setAttribute('aria-pressed', String(resolved.role === 'b'));
  if (!resolved.role) {
    hint.textContent = 'Show Previous or Current in Overlay controls to place a pin';
    if (commentPlacement === 'surface') {
      commentHoverPoint = null;
      setCommentStatus('Show Previous or Current in Overlay controls to place a pin.');
      updateCommentTargetPreview();
    }
  } else {
    const label = resolved.role === 'b' ? `Current · ${LABEL_B}` : `Previous · ${LABEL_A}`;
    hint.textContent = `Click ${resolved.role === 'b' ? 'Current' : 'Previous'} surface`;
    if (commentPlacement === 'surface') {
      setCommentStatus(`Pin target: ${label}. Click directly on the model.`);
    }
  }
  updateTopbarMetrics();
}

function commentableModel(event=null) {
  if (currentMode === 'single-a' || currentMode === 'spec') return { model: reviewModelA, role: 'a' };
  if (currentMode === 'single-b') return { model: reviewModelB, role: 'b' };
  if (currentMode === 'overlay') {
    const resolved = resolveOverlayPinTarget();
    if (!resolved.role) return { model: null, role: null, reason: 'overlay_hidden' };
    return {
      model: resolved.role === 'b' ? overlayModelB : overlayModelA,
      role: resolved.role,
    };
  }
  if (currentMode === 'side-by-side' && event) {
    const rect = canvas.getBoundingClientRect();
    const halfWidth = rect.width / 2;
    const isRight = event.clientX >= rect.left + halfWidth;
    return {
      model: isRight ? reviewSplitModelB : reviewSplitModelA,
      role: isRight ? 'b' : 'a',
      viewport: {
        left: rect.left + (isRight ? halfWidth : 0),
        top: rect.top,
        width: halfWidth,
        height: rect.height,
      },
    };
  }
  return { model: null, role: null };
}

function placementModelForRole(role) {
  if (currentMode === 'side-by-side') return role === 'b' ? reviewSplitModelB : reviewSplitModelA;
  if (currentMode === 'overlay') return role === 'b' ? overlayModelB : overlayModelA;
  return modelForRole(role);
}

function yUpToCad(point) {
  return [point.x, -point.z, point.y];
}

function cadToYUp(point) {
  return new THREE.Vector3(Number(point[0]), Number(point[2]), -Number(point[1]));
}

function partRelativeAtWorldPoint(partId, point, model=null) {
  let meshes = partId ? (partObjects.get(partId) || []) : [];
  if (model) {
    meshes = [];
    model.traverse(object => {
      if (object.isMesh && detectPartId(object, COMMENT_PARTS) === partId) meshes.push(object);
    });
  }
  if (!meshes.length) return null;
  const box = new THREE.Box3();
  for (const mesh of meshes) box.expandByObject(mesh);
  const size = box.getSize(new THREE.Vector3());
  return [
    size.x > 1e-9 ? (point.x - box.min.x) / size.x : 0.5,
    size.y > 1e-9 ? (point.y - box.min.y) / size.y : 0.5,
    size.z > 1e-9 ? (point.z - box.min.z) / size.z : 0.5,
  ];
}

function objectIsVisible(object) {
  let current = object;
  while (current) {
    if (!current.visible) return false;
    current = current.parent;
  }
  return true;
}

function closestVisiblePartId(clientX, clientY, active) {
  if (!active?.model) return null;
  const rect = canvas.getBoundingClientRect();
  const viewport = active.viewport || { left: rect.left, top: rect.top, width: rect.width, height: rect.height };
  const boxes = new Map();
  active.model.traverse(mesh => {
    if (!mesh.isMesh || !objectIsVisible(mesh)) return;
    const partId = mesh.userData.partId || detectPartId(mesh, COMMENT_PARTS);
    if (!partId) return;
    if (!boxes.has(partId)) boxes.set(partId, new THREE.Box3());
    boxes.get(partId).expandByObject(mesh);
  });
  let closest = null;
  let closestDistance = Infinity;
  for (const [partId, box] of boxes) {
    if (box.isEmpty()) continue;
    const projected = box.getCenter(new THREE.Vector3()).project(camera);
    if (projected.z < -1 || projected.z > 1) continue;
    const x = viewport.left + (projected.x + 1) * viewport.width / 2;
    const y = viewport.top + (-projected.y + 1) * viewport.height / 2;
    const distance = Math.hypot(x - clientX, y - clientY);
    if (distance < closestDistance) {
      closest = partId;
      closestDistance = distance;
    }
  }
  return closest;
}

function cameraSnapshot() {
  return {
    mode: currentMode,
    position: camera.position.toArray(),
    target: controls.target.toArray(),
  };
}

function captureCommentScreenshot() {
  if (canvas.style.display === 'none') return null;
  renderFrame();
  const maxWidth = 360;
  const scale = Math.min(1, maxWidth / Math.max(1, canvas.width));
  const probe = document.createElement('canvas');
  probe.width = Math.max(1, Math.round(canvas.width * scale));
  probe.height = Math.max(1, Math.round(canvas.height * scale));
  probe.getContext('2d').drawImage(canvas, 0, 0, probe.width, probe.height);
  return probe.toDataURL('image/jpeg', 0.72);
}

function setCommentPanel(open, { preserveCamera=false }={}) {
  const oldWidth = canvas.clientWidth;
  document.getElementById('comments-panel').classList.toggle('open', open);
  document.getElementById('comment-toggle-btn').classList.toggle('active', open);
  document.getElementById('comment-toggle-btn').setAttribute('aria-expanded', String(open));
  resize();
  if (!preserveCamera && oldWidth !== canvas.clientWidth) {
    camera.position.sub(controls.target).multiplyScalar(oldWidth / canvas.clientWidth).add(controls.target);
    controls.update();
  }
  if (!open) cancelCommentPlacement();
}

function beginCommentPlacement() {
  if (!reviewEnabled) return;
  if (['agent-view', 'parts'].includes(currentMode)) setMode(hasB ? 'single-b' : 'single-a');
  setCommentPanel(true);
  pendingCommentAnchor = null;
  editingCommentId = null;
  commentHoverPoint = null;
  commentPlacement = 'surface';
  document.body.classList.add('placing-comment');
  setAutoRotate(false);
  if (currentMode === 'overlay') {
    syncOverlayPinTargetUI();
  } else {
    setCommentStatus('Click the exact place you mean. The nearest visible part will be selected.');
  }
  updateTopbarMetrics();
  updateCommentTargetPreview();
}

function cancelCommentPlacement() {
  commentPlacement = null;
  pendingCommentAnchor = null;
  editingCommentId = null;
  commentHoverPoint = null;
  document.body.classList.remove('placing-comment');
  document.getElementById('comment-composer').classList.remove('open');
  document.getElementById('comment-part-field').classList.remove('visible');
  document.getElementById('comment-scope-field').classList.remove('visible');
  document.getElementById('comment-text').value = '';
  updateTopbarMetrics();
  updateCommentTargetPreview();
  setCommentStatus('');
}

function commentScopeLabel(scope) {
  if (scope === 'previous') return 'Previous';
  if (scope === 'both') return 'Both';
  if (!hasB) return singleModelRole;
  return scope === 'b' ? 'Current' : 'Previous';
}

function commentScopeDescription(scope) {
  if (scope === 'previous') return 'Previous revision is not displayed in this viewer';
  if (scope === 'both') return `Both · ${LABEL_A} + ${LABEL_B}`;
  if (!hasB) return `${singleModelRole} · ${LABEL_A}`;
  return scope === 'b' ? `Current · ${LABEL_B}` : `Previous · ${LABEL_A}`;
}

function pendingAnchorLabel(anchor) {
  const part = COMMENT_PARTS.find(p => p.id === anchor.part_id);
  const partSuffix = part ? ` · ${partLabel(part)}` : '';
  return `Pinned comment${partSuffix} · ${commentScopeLabel(anchor.scope || anchor.role)}`;
}

function setPendingCommentPart(partId) {
  if (!pendingCommentAnchor) return;
  pendingCommentAnchor.part_id = partId || null;
  if (pendingCommentAnchor.kind === 'surface' && pendingCommentAnchor.display_point) {
    const model = placementModelForRole(pendingCommentAnchor.role);
    pendingCommentAnchor.part_relative = partId
      ? partRelativeAtWorldPoint(partId, new THREE.Vector3(...pendingCommentAnchor.display_point), model)
      : null;
  }
  document.getElementById('comment-anchor-summary').textContent = pendingAnchorLabel(pendingCommentAnchor);
}

function setPendingCommentScope(scope) {
  if (!pendingCommentAnchor) return;
  if (scope === 'both' && !hasB) return;
  pendingCommentAnchor.scope = scope;
  for (const button of document.querySelectorAll('[data-comment-scope]')) {
    button.classList.toggle('active', button.dataset.commentScope === scope);
  }
  document.getElementById('comment-anchor-summary').textContent = pendingAnchorLabel(pendingCommentAnchor);
}

function setupCommentScopeSelector(anchor) {
  const field = document.getElementById('comment-scope-field');
  if (!hasB) {
    field.classList.remove('visible');
    setPendingCommentScope(anchor.role || 'a');
    return;
  }
  field.classList.add('visible');
  setPendingCommentScope(anchor.scope || anchor.role || PARTS_MODEL);
  const labels = {
    a: `Previous · ${LABEL_A}`,
    b: `Current · ${LABEL_B}`,
    both: `Both · ${LABEL_A} + ${LABEL_B}`,
  };
  for (const button of document.querySelectorAll('[data-comment-scope]')) {
    button.textContent = commentScopeLabel(button.dataset.commentScope);
    button.title = labels[button.dataset.commentScope] || '';
  }
  document.getElementById('comment-scope-hint').textContent = `Previous = ${LABEL_A} · Current = ${LABEL_B}`;
}

function commentPartsForRole(role) {
  if (!COMMENT_PARTS.length) return [];
  const roleIndex = role ? partObjectsByRole[role] : null;
  if (!roleIndex) return COMMENT_PARTS;
  return COMMENT_PARTS.filter(part => (roleIndex.get(part.id) || []).length > 0);
}

function setupCommentPartSelector(anchor) {
  const field = document.getElementById('comment-part-field');
  const select = document.getElementById('comment-part-select');
  select.innerHTML = '';
  const availableParts = commentPartsForRole(anchor.role);
  if (!availableParts.length) {
    field.classList.remove('visible');
    setPendingCommentPart(null);
    return;
  }
  for (const part of availableParts) {
    const option = document.createElement('option');
    option.value = part.id;
    option.textContent = `${partLabel(part)} · ${part.id}`;
    select.appendChild(option);
  }
  const suggested = availableParts.some(part => part.id === anchor.part_id) ? anchor.part_id : availableParts[0].id;
  select.value = suggested;
  field.classList.add('visible');
  setPendingCommentPart(suggested);
}

function openCommentComposer(anchor) {
  pendingCommentAnchor = anchor;
  commentPlacement = null;
  commentHoverPoint = null;
  document.body.classList.remove('placing-comment');
  updateTopbarMetrics();
  document.getElementById('comment-anchor-summary').textContent = pendingAnchorLabel(anchor);
  setupCommentPartSelector(anchor);
  setupCommentScopeSelector(anchor);
  document.getElementById('comment-composer').classList.add('open');
  document.getElementById('save-comment-btn').textContent = editingCommentId ? 'Save changes' : 'Save draft';
  document.getElementById('comment-text').focus();
  updateCommentTargetPreview();
  setCommentStatus('');
}

function surfaceCommentHit(event) {
  const active = commentableModel(event);
  if (!active.model) {
    return { active, hit: null };
  }
  const rect = canvas.getBoundingClientRect();
  const viewport = active.viewport || { left: rect.left, top: rect.top, width: rect.width, height: rect.height };
  const pointer = new THREE.Vector2(
    ((event.clientX - viewport.left) / viewport.width) * 2 - 1,
    -((event.clientY - viewport.top) / viewport.height) * 2 + 1,
  );
  const raycaster = new THREE.Raycaster();
  raycaster.setFromCamera(pointer, camera);
  const activePlane = sectionState.enabled ? activeSectionPlaneForModel(active.model) : null;
  const rawHits = raycaster.intersectObject(active.model, true)
    .filter(entry => entry.object.isMesh && !entry.object.userData.isSectionHelper && objectIsVisible(entry.object));
  if (!activePlane) {
    return { active, hit: rawHits[0] || null };
  }
  const keptHits = rawHits.filter(entry => activePlane.distanceToPoint(entry.point) >= -1e-4);
  if (currentMode !== 'overlay') {
    const capPoint = new THREE.Vector3();
    if (raycaster.ray.intersectPlane(activePlane, capPoint)) {
      const tPlane = raycaster.ray.origin.distanceTo(capPoint);
      const firstKeptByMesh = new Map();
      for (const entry of keptHits) {
        if (!firstKeptByMesh.has(entry.object)) firstKeptByMesh.set(entry.object, entry);
      }
      let capMeshSource = null;
      for (const [mesh, entry] of firstKeptByMesh.entries()) {
        if (meshIsGhosted(mesh) || !entry.face) continue;
        const worldFaceNormal = entry.face.normal.clone().transformDirection(mesh.matrixWorld).normalize();
        if (worldFaceNormal.dot(raycaster.ray.direction) > 0) {
          capMeshSource = mesh;
          break;
        }
      }
      const firstFront = keptHits.find(entry => {
        if (!entry.face) return true;
        const worldFaceNormal = entry.face.normal.clone().transformDirection(entry.object.matrixWorld).normalize();
        return worldFaceNormal.dot(raycaster.ray.direction) <= 0;
      }) || null;
      if (capMeshSource && (!firstFront || tPlane <= firstFront.distance + 1e-4)) {
        return {
          active,
          hit: {
            point: capPoint,
            object: capMeshSource,
            distance: tPlane,
            face: null,
            worldNormal: activePlane.normal.clone().negate(),
          },
        };
      }
    }
  }
  return { active, hit: keptHits[0] || null };
}

function onSurfaceCommentMove(event) {
  if (commentPlacement !== 'surface') return;
  const { active, hit } = surfaceCommentHit(event);
  commentHoverPoint = hit ? { point: hit.point.clone(), role: active.role } : null;
  updateCommentTargetPreview();
}

function onSurfaceCommentLeave() {
  if (commentPlacement !== 'surface') return;
  commentHoverPoint = null;
  updateCommentTargetPreview();
}

function onSurfaceCommentClick(event) {
  if (commentPlacement !== 'surface') return;
  const { active, hit } = surfaceCommentHit(event);
  if (!active.model) {
    if (active.reason === 'overlay_hidden') {
      setCommentStatus('Show Previous or Current in Overlay controls to place a pin.');
    } else {
      setCommentStatus(
        `Switch to ${hasB ? 'Previous, Current, Side-by-side, or Overlay' : singleModelRole} mode to place a surface pin.`
      );
    }
    return;
  }
  if (!hit) {
    setCommentStatus('No surface found there. Click directly on the model.');
    return;
  }
  const local = active.model.worldToLocal(hit.point.clone());
  const worldNormal = hit.worldNormal
    ? hit.worldNormal.clone()
    : (hit.face
      ? hit.face.normal.clone().transformDirection(hit.object.matrixWorld)
      : new THREE.Vector3(0, 1, 0));
  const roleParts = commentPartsForRole(active.role);
  const rawPartId = hit.object.userData.partId || detectPartId(hit.object, roleParts)
    || closestVisiblePartId(event.clientX, event.clientY, active);
  const partId = roleParts.some(part => part.id === rawPartId) ? rawPartId : null;
  openCommentComposer({
    kind: 'surface',
    point_mm: yUpToCad(local),
    normal: yUpToCad(worldNormal),
    part_relative: partRelativeAtWorldPoint(partId, hit.point, active.model),
    display_point: hit.point.toArray(),
    role: active.role,
    part_id: partId,
  });
}

function pendingCommentPayload() {
  const text = document.getElementById('comment-text').value.trim();
  if (!text || !pendingCommentAnchor) {
    setCommentStatus('Write a comment before saving.');
    return null;
  }
  const anchor = { ...pendingCommentAnchor };
  delete anchor.role;
  delete anchor.scope;
  delete anchor.part_id;
  delete anchor.display_point;
  const source = sourceForRole(pendingCommentAnchor.role);
  return {
    text,
    source_version: source.version ?? null,
    source_revision: source.revision_id ?? null,
    source_receipt_sha256: source.receipt_sha256 ?? null,
    source_path: source.source ?? null,
    source_label: source.label ?? null,
    target: {
      model: pendingCommentAnchor.scope || pendingCommentAnchor.role,
      scope: (pendingCommentAnchor.scope === 'both') ? 'both'
        : (hasB && (pendingCommentAnchor.scope || pendingCommentAnchor.role) === 'a' ? 'previous' : 'current'),
      source_model: pendingCommentAnchor.role,
      part_id: pendingCommentAnchor.part_id || null,
    },
    anchor,
    view: cameraSnapshot(),
    screenshot: captureCommentScreenshot(),
  };
}

async function savePendingComment({ send=false }={}) {
  if (reviewWrites) return;
  const payload = pendingCommentPayload();
  if (!payload) return;
  reviewWrites++;
  let persisted = null;
  try {
    const result = editingCommentId
      ? await reviewFetch(`/comments/${encodeURIComponent(editingCommentId)}/update`, {
          method: 'POST', body: JSON.stringify(payload),
        })
      : await reviewFetch('/comments', { method: 'POST', body: JSON.stringify({ ...payload, send }) });
    persisted = result.comment;
    if (send && editingCommentId) {
      await reviewFetch('/submit', {
        method: 'POST', body: JSON.stringify({ comment_ids: [persisted.id] }),
      });
    }
    cancelCommentPlacement();
    await loadReviewComments();
    setCommentStatus(send ? `Sent ${persisted.id} to the agent.` : `Saved ${persisted.id} as a draft. It has not been sent.`);
  } catch (error) {
    if (persisted && send) {
      cancelCommentPlacement();
      await loadReviewComments();
      setCommentStatus(`${persisted.id} was saved as a draft but could not be sent: ${error.message}`);
      return;
    }
    setCommentStatus(error.message);
  } finally {
    reviewWrites--;
  }
}

async function sendDraftComment(commentId) {
  if (reviewWrites) return;
  try {
    await reviewFetch('/submit', {
      method: 'POST', body: JSON.stringify({ comment_ids: [commentId] }),
    });
    await loadReviewComments();
    setCommentStatus(`Sent ${commentId} to the agent.`);
  } catch (error) {
    setCommentStatus(error.message);
  }
}

function editDraftComment(comment) {
  if (comment.status !== 'draft') return;
  editingCommentId = comment.id;
  const role = commentSourceRole(comment);
  const world = commentWorldPoint(comment, role);
  openCommentComposer({
    ...(comment.anchor || {}),
    role,
    scope: commentScope(comment),
    part_id: (comment.target || {}).part_id || null,
    display_point: world ? world.toArray() : null,
  });
  document.getElementById('comment-text').value = comment.text || '';
  document.getElementById('comment-text').focus();
}

async function deleteDraftComment(commentId) {
  if (reviewWrites) return;
  if (!window.confirm(`Delete unsent draft ${commentId}?`)) return;
  try {
    await reviewFetch(`/comments/${encodeURIComponent(commentId)}/delete`, {
      method: 'POST', body: '{}',
    });
    await loadReviewComments();
    setCommentStatus(`Deleted draft ${commentId}.`);
  } catch (error) {
    setCommentStatus(error.message);
  }
}

async function submitReviewDrafts() {
  if (reviewWrites) return;
  const ids = reviewComments.filter(comment => comment.status === 'draft').map(comment => comment.id);
  if (!ids.length) return;
  try {
    const result = await reviewFetch('/submit', {
      method: 'POST', body: JSON.stringify({ comment_ids: ids }),
    });
    setCommentStatus(`Sent ${result.comments.length} draft${result.comments.length === 1 ? '' : 's'} to the agent.`);
    await loadReviewComments();
  } catch (error) {
    setCommentStatus(error.message);
  }
}

async function humanReply(commentId, message) {
  if (reviewWrites) return;
  const text = String(message || '').trim();
  if (!text) {
    setCommentStatus('Write a reply before sending.');
    return;
  }
  try {
    await reviewFetch(`/comments/${encodeURIComponent(commentId)}/reply`, {
      method: 'POST', body: JSON.stringify({ message: text }),
    });
    await loadReviewComments();
    setCommentStatus(`Reply added to ${commentId}.`);
  } catch (error) {
    setCommentStatus(error.message);
  }
}

async function humanTransition(commentId, action, message='') {
  if (reviewWrites) return;
  try {
    await reviewFetch(`/comments/${encodeURIComponent(commentId)}/${action}`, {
      method: 'POST', body: JSON.stringify({ message: String(message || '').trim() }),
    });
    await loadReviewComments();
  } catch (error) {
    setCommentStatus(error.message);
  }
}

function sameViewerVersion(comment) {
  const roles = Object.keys(VIEWER_CONTEXT.models || {});
  if (roles.length) {
    return roles.some(role => sameModelIdentity(sourceForRole(role), comment));
  }
  return sameModelIdentity(sourceForRole('a'), comment);
}

function commentScope(comment) {
  const scope = (comment.target || {}).scope;
  if (scope === 'current') return hasB ? 'b' : 'a';
  if (scope === 'previous') return hasB ? 'a' : 'previous';
  if (scope === 'both') return 'both';
  const value = (comment.target || {}).model || PARTS_MODEL;
  return ['a', 'b', 'both'].includes(value) ? value : PARTS_MODEL;
}

function commentSourceRole(comment) {
  const target = comment.target || {};
  const scope = commentScope(comment);
  return target.source_model || (scope === 'both' ? PARTS_MODEL : scope);
}

function commentPinRoles(comment) {
  if (!hasB && commentScope(comment) === 'previous') return [];
  if (!hasB) return ['a'];
  const scope = commentScope(comment);
  if (scope === 'both') return ['a', 'b'];
  return [scope];
}

function commentRoleVisible(role, comment) {
  if (['agent-view', 'parts'].includes(currentMode)) return false;
  if (currentMode === 'single-a' || currentMode === 'spec') return role === 'a';
  if (currentMode === 'single-b') return role === 'b';
  if (currentMode === 'side-by-side') return true;
  if (currentMode === 'overlay') {
    return commentScope(comment) !== 'both' || role === commentSourceRole(comment);
  }
  return false;
}

function commentPartMeshes(partId, role, useCurrentParts=false) {
  if (useCurrentParts) return partObjects.get(partId) || [];
  const roleIndex = partObjectsByRole[role] || partObjectsByRole[PARTS_MODEL];
  return roleIndex.get(partId) || [];
}

function commentPartVisible(comment, role) {
  // Check the model actually drawn in this viewport. Split and overlay views
  // have their own copies, whose visibility can differ from the single view.
  if (currentMode === 'overlay' && !overlayRoleVisible(role)) return false;
  const model = currentMode === 'side-by-side'
    ? (role === 'b' ? reviewSplitModelB : reviewSplitModelA)
    : currentMode === 'overlay' ? (role === 'b' ? overlayModelB : overlayModelA)
    : modelForRole(role);
  if (!model || !objectIsVisible(model)) return false;
  const partId = comment.target?.part_id;
  if (!partId) return true;
  const meshes = commentPartObjectsByModel.get(model)?.get(partId) || [];
  return meshes.some(objectIsVisible);
}

function pointFromPartRelative(anchor, partId, role, useCurrentParts=false) {
  if (!partId || !Array.isArray(anchor.part_relative)) return null;
  const meshes = commentPartMeshes(partId, role, useCurrentParts);
  if (!meshes.length) return null;
  const box = new THREE.Box3();
  for (const mesh of meshes) box.expandByObject(mesh);
  const relative = anchor.part_relative;
  const candidate = new THREE.Vector3(
    THREE.MathUtils.lerp(box.min.x, box.max.x, relative[0]),
    THREE.MathUtils.lerp(box.min.y, box.max.y, relative[1]),
    THREE.MathUtils.lerp(box.min.z, box.max.z, relative[2]),
  );
  if (Array.isArray(anchor.normal)) {
    const normal = cadToYUp(anchor.normal).normalize();
    const distance = Math.max(box.getSize(new THREE.Vector3()).length() * 2, 1);
    const raycaster = new THREE.Raycaster(
      candidate.clone().add(normal.clone().multiplyScalar(distance)),
      normal.clone().negate(),
      0,
      distance * 3,
    );
    const hit = raycaster.intersectObjects(meshes, false)[0];
    if (hit) return hit.point;
  }
  return candidate;
}

function commentWorldPoint(comment, requestedRole=null) {
  const anchor = comment.anchor || {};
  const partId = (comment.target || {}).part_id;
  const sameVersion = sameViewerVersion(comment);
  const scope = commentScope(comment);
  const role = requestedRole || (scope === 'both' ? commentSourceRole(comment) : scope);
  if (role === 'previous') return null;
  if (partId && !commentPartMeshes(partId, role).length) return null;
  if (!sameVersion && !partId) return null;
  if (anchor.kind === 'part' && partId) {
    const meshes = commentPartMeshes(partId, role);
    if (!meshes.length) return null;
    const box = new THREE.Box3();
    for (const mesh of meshes) box.expandByObject(mesh);
    return box.getCenter(new THREE.Vector3());
  }
  if (anchor.kind !== 'surface' || !Array.isArray(anchor.point_mm)) return null;
  const sameModelVersion = sameModelIdentity(sourceForRole(role), comment);
  if (!sameModelVersion) {
    const mapped = pointFromPartRelative(anchor, partId, role);
    if (mapped) return mapped;
    return null;
  }
  const model = modelForRole(role);
  if (!model) return null;
  return model.localToWorld(cadToYUp(anchor.point_mm));
}

function restoreCommentView(comment) {
  selectedCommentId = comment.id;
  const view = comment.view || {};
  const scope = commentScope(comment);
  const carriedMode = hasB && scope === 'a' ? 'single-a'
    : (hasB && scope === 'b' ? 'single-b' : (PARTS_MODEL === 'b' && hasB ? 'single-b' : 'single-a'));
  const mode = comment.target?.scope
    ? (view.mode === 'overlay' && hasB
        ? 'overlay'
        : (scope === 'both' && hasB ? 'side-by-side' : carriedMode))
    : (sameViewerVersion(comment) ? view.mode : carriedMode);
  if (mode && !['agent-view', 'parts'].includes(mode)) setMode(mode);
  if (currentMode === 'overlay' && hasB) {
    const rolesToShow = scope === 'both' ? ['a', 'b'] : [scope];
    for (const role of rolesToShow) {
      if (role !== 'a' && role !== 'b') continue;
      const checkbox = document.getElementById(role === 'b' ? 'visible-b' : 'visible-a');
      const slider = document.getElementById(role === 'b' ? 'opacity-b' : 'opacity-a');
      if (checkbox && !checkbox.checked) {
        checkbox.checked = true;
        checkbox.dispatchEvent(new Event('change'));
      }
      if (slider && Number(slider.value) <= 0) {
        slider.value = '70';
        slider.dispatchEvent(new Event('input'));
      }
    }
    syncOverlayPinTargetUI();
  }
  if (Array.isArray(view.position) && Array.isArray(view.target)) {
    camera.position.fromArray(view.position);
    controls.target.fromArray(view.target);
    camera.lookAt(controls.target);
    controls.update();
  }
  const partId = (comment.target || {}).part_id;
  if (partId && partObjects.has(partId)) selectPart(partId, { focus: false });
  renderReviewComments();
}

function makeCommentThread(comment) {
  const thread = document.createElement('div');
  thread.className = 'comment-thread';
  for (const reply of (comment.replies || [])) {
    const item = document.createElement('div');
    item.className = `comment-reply ${reply.actor === 'agent' ? 'agent' : 'human'}`;
    const byline = document.createElement('div');
    byline.className = 'byline';
    const actor = reply.actor === 'agent' ? 'Agent' : 'Human';
    const action = reply.action ? ` · ${reply.action}` : '';
    const version = reply.version !== undefined ? ` · Revision ${reply.version}` : '';
    byline.textContent = `${actor}${action}${version}`;
    const text = document.createElement('p');
    text.textContent = reply.text;
    item.append(byline, text);
    thread.appendChild(item);
  }
  return thread;
}

function makeThreadComposer(comment) {
  const composer = document.createElement('div');
  composer.className = 'thread-composer';
  const textarea = document.createElement('textarea');
  textarea.className = 'comment-reply-text';
  textarea.placeholder = comment.status === 'resolved'
    ? 'Why are you reopening this comment?'
    : 'Reply to this thread…';
  const actions = document.createElement('div');
  actions.className = 'actions';
  const cancel = document.createElement('button');
  cancel.textContent = 'Cancel';
  cancel.addEventListener('click', event => {
    event.stopPropagation();
    selectedCommentId = null;
    renderReviewComments();
  });
  actions.appendChild(cancel);
  if (comment.status === 'resolved') {
    const reopen = document.createElement('button');
    reopen.className = 'primary';
    reopen.textContent = 'Reopen';
    reopen.addEventListener('click', event => {
      event.stopPropagation();
      humanTransition(comment.id, 'reopen', textarea.value);
    });
    actions.appendChild(reopen);
  } else {
    const reply = document.createElement('button');
    reply.className = 'primary';
    reply.textContent = 'Send reply';
    reply.addEventListener('click', event => {
      event.stopPropagation();
      humanReply(comment.id, textarea.value);
    });
    const resolve = document.createElement('button');
    resolve.textContent = 'Resolve';
    resolve.title = 'Resolve now, optionally adding the text above as a closing reply.';
    resolve.addEventListener('click', event => {
      event.stopPropagation();
      humanTransition(comment.id, 'resolve', textarea.value);
    });
    actions.append(reply, resolve);
  }
  composer.addEventListener('click', event => event.stopPropagation());
  composer.append(textarea, actions);
  return composer;
}

function openCommentThread(comment) {
  selectedCommentId = comment.id;
  renderReviewComments();
  document.querySelector(
    `.comment-row[data-comment-id="${comment.id}"] .comment-reply-text`
  )?.focus();
}

function makeCommentRow(comment) {
  const row = document.createElement('article');
  row.className = `comment-row ${comment.status}${selectedCommentId === comment.id ? ' selected' : ''}`;
  row.dataset.commentId = comment.id;
  row.addEventListener('click', () => restoreCommentView(comment));
  const meta = document.createElement('div');
  meta.className = 'meta';
  const id = document.createElement('span'); id.textContent = comment.id;
  const scope = document.createElement('span');
  scope.className = 'comment-scope-badge';
  scope.textContent = commentScopeLabel(commentScope(comment));
  scope.title = commentScopeDescription(commentScope(comment));
  id.appendChild(scope);
  const status = document.createElement('span');
  const latestReply = (comment.replies || []).at(-1);
  const latestActor = (comment.events || []).at(-1)?.actor || latestReply?.actor || comment.author || 'human';
  status.textContent = comment.status === 'draft'
    ? 'Draft · Not sent'
    : comment.status === 'resolved'
      ? 'Resolved'
      : latestActor === 'agent' || comment.status === 'addressed'
        ? 'Open · Human response needed'
        : 'Open · Agent response needed';
  meta.append(id, status);
  const author = document.createElement('div');
  author.className = 'author';
  author.textContent = comment.author === 'agent' ? 'Agent' : 'Human';
  author.title = `Created on ${comment.source_revision || (comment.source_version != null ? 'revision ' + comment.source_version : comment.source_path || 'model')} · ${comment.source_label || ''}`;
  const text = document.createElement('p'); text.textContent = comment.text;
  const target = document.createElement('div');
  target.className = 'target';
  const partId = (comment.target || {}).part_id;
  const part = COMMENT_PARTS.find(p => p.id === partId);
  target.textContent = part
    ? `Part · ${partLabel(part)} (${part.id})`
    : `${(comment.anchor || {}).kind || 'comment'} · ${comment.source_label || 'saved view'}`;
  row.append(meta, author, text, target);
  if (viewerReady && (comment.anchor || {}).kind !== 'view'
      && !commentPinRoles(comment).some(role => commentWorldPoint(comment, role))) {
    const unplaced = document.createElement('div');
    unplaced.className = 'comment-unplaced';
    unplaced.textContent = 'Unplaced · part or revision is not present in this view';
    row.appendChild(unplaced);
  }
  if (comment.status === 'draft') {
    const note = document.createElement('div');
    note.className = 'draft-note';
    note.textContent = 'Not visible to the agent yet';
    row.appendChild(note);
  }
  if ((comment.replies || []).length) row.appendChild(makeCommentThread(comment));
  const actions = document.createElement('div'); actions.className = 'actions';
  if (comment.status === 'draft') {
    const send = document.createElement('button'); send.className = 'primary'; send.textContent = 'Send';
    send.addEventListener('click', event => { event.stopPropagation(); sendDraftComment(comment.id); });
    const edit = document.createElement('button'); edit.textContent = 'Edit';
    edit.addEventListener('click', event => { event.stopPropagation(); editDraftComment(comment); });
    const remove = document.createElement('button'); remove.className = 'danger'; remove.textContent = 'Delete';
    remove.addEventListener('click', event => { event.stopPropagation(); deleteDraftComment(comment.id); });
    actions.append(send, edit, remove);
  } else if (selectedCommentId !== comment.id) {
    const reply = document.createElement('button');
    reply.textContent = comment.status === 'resolved' ? 'Reopen…' : 'Reply…';
    reply.addEventListener('click', event => { event.stopPropagation(); openCommentThread(comment); });
    actions.appendChild(reply);
    if (comment.status !== 'resolved') {
      const resolve = document.createElement('button'); resolve.textContent = 'Resolve';
      resolve.addEventListener('click', event => {
        event.stopPropagation(); humanTransition(comment.id, 'resolve');
      });
      actions.appendChild(resolve);
    }
  }
  if (actions.children.length) row.appendChild(actions);
  if (selectedCommentId === comment.id && comment.status !== 'draft') {
    row.appendChild(makeThreadComposer(comment));
  }
  return row;
}

function renderPartCommentBadges() {
  for (const badge of document.querySelectorAll('.part-comment-badge')) badge.remove();
  const byPart = new Map();
  for (const comment of reviewComments) {
    const partId = (comment.target || {}).part_id;
    if (!partId || comment.status === 'resolved') continue;
    if (!byPart.has(partId)) byPart.set(partId, []);
    byPart.get(partId).push(comment);
  }
  for (const [partId, comments] of byPart) {
    const label = comments.map(comment => `${comment.id} ${commentScopeLabel(commentScope(comment))}`).join(' · ');
    for (const row of document.querySelectorAll('#parts-list [data-part-id]')) {
      if (row.dataset.partId !== partId) continue;
      const badge = document.createElement('button');
      badge.type = 'button';
      badge.className = 'part-comment-badge';
      badge.textContent = label;
      badge.title = `${comments.length} comment${comments.length === 1 ? '' : 's'} on this part`;
      badge.addEventListener('click', () => {
        restoreCommentView(comments[0]);
        setCommentPanel(true);
      });
      row.appendChild(badge);
    }
    for (const row of document.querySelectorAll('#part-control-rows [data-part-id]')) {
      if (row.dataset.partId !== partId) continue;
      const badge = document.createElement('span');
      badge.className = 'part-comment-badge';
      badge.textContent = label;
      badge.title = `${comments.length} comment${comments.length === 1 ? '' : 's'} on this part`;
      row.querySelector('.name')?.appendChild(badge);
    }
  }
}

function renderReviewComments() {
  const list = document.getElementById('comments-list');
  list.innerHTML = '';
  if (!reviewComments.length) {
    const empty = document.createElement('div'); empty.id = 'comments-empty';
    empty.textContent = 'No comments yet. Choose New comment, then click the model where you want to leave feedback.';
    list.appendChild(empty);
  } else {
    for (const comment of reviewComments) list.appendChild(makeCommentRow(comment));
  }
  const drafts = reviewComments.filter(comment => comment.status === 'draft').length;
  const activeCount = reviewComments.filter(comment => comment.status !== 'resolved').length;
  document.getElementById('comment-toggle-btn').textContent = activeCount ? `Comments (${activeCount})` : 'Comments';
  const submit = document.getElementById('submit-review-btn');
  submit.style.display = drafts ? 'block' : 'none';
  submit.textContent = `Send all drafts${drafts ? ` (${drafts})` : ''}`;

  const pins = document.getElementById('comment-pins');
  pins.innerHTML = '';
  for (const comment of reviewComments) {
    if (comment.status === 'resolved') continue;
    for (const role of commentPinRoles(comment)) {
      const pin = document.createElement('button');
      pin.className = `comment-pin ${comment.status}`;
      pin.dataset.commentId = comment.id;
      pin.dataset.role = role;
      pin.textContent = `${comment.id} · ${commentScopeLabel(commentScope(comment))}`;
      pin.title = `${commentScopeDescription(commentScope(comment))}: ${comment.text}`;
      pin.addEventListener('click', () => { setCommentPanel(true); restoreCommentView(comment); });
      pins.appendChild(pin);
    }
  }
  renderPartCommentBadges();
  updateCommentPins();
}

function updateCommentPins() {
  updateCommentTargetPreview();
  const rect = canvas.getBoundingClientRect();
  for (const pin of document.querySelectorAll('.comment-pin')) {
    const comment = reviewComments.find(entry => entry.id === pin.dataset.commentId);
    if (!comment || canvas.style.display === 'none') { pin.style.display = 'none'; continue; }
    const role = pin.dataset.role || commentSourceRole(comment);
    if (!commentRoleVisible(role, comment) || !commentPartVisible(comment, role)) {
      pin.style.display = 'none';
      continue;
    }
    const anchor = comment.anchor || {};
    if (anchor.kind === 'view') {
      if (!sameViewerVersion(comment) || (comment.view || {}).mode !== currentMode) {
        pin.style.display = 'none';
        continue;
      }
      const screen = anchor.screen || [0.5, 0.5];
      pin.style.left = `${rect.left + rect.width * screen[0]}px`;
      pin.style.top = `${rect.top + rect.height * screen[1]}px`;
      pin.style.display = 'block';
      continue;
    }
    const world = commentWorldPoint(comment, role);
    if (!world) { pin.style.display = 'none'; continue; }
    const position = projectCommentPoint(world, role, rect);
    if (!position) { pin.style.display = 'none'; continue; }
    pin.style.left = `${position.x}px`;
    pin.style.top = `${position.y}px`;
    pin.style.display = 'block';
  }
}

function projectCommentPoint(world, role, rect=canvas.getBoundingClientRect()) {
  const projected = world.clone().project(camera);
  if (projected.z < -1 || projected.z > 1) return null;
  if (currentMode === 'side-by-side') {
    const halfWidth = rect.width / 2;
    const left = rect.left + (role === 'b' ? halfWidth : 0);
    return {
      x: left + (projected.x + 1) * halfWidth / 2,
      y: rect.top + (-projected.y + 1) * rect.height / 2,
    };
  }
  return {
    x: rect.left + (projected.x + 1) * rect.width / 2,
    y: rect.top + (-projected.y + 1) * rect.height / 2,
  };
}

function updateCommentTargetPreview() {
  const marker = document.getElementById('comment-target-preview');
  marker.classList.toggle('locked', Boolean(pendingCommentAnchor));
  if (canvas.style.display === 'none') {
    marker.style.display = 'none';
    return;
  }
  const rect = canvas.getBoundingClientRect();
  if (pendingCommentAnchor?.kind === 'view') {
    const screen = pendingCommentAnchor.screen || [0.5, 0.5];
    marker.style.left = `${rect.left + rect.width * screen[0]}px`;
    marker.style.top = `${rect.top + rect.height * screen[1]}px`;
    marker.style.display = 'block';
    return;
  }
  const rawPoint = pendingCommentAnchor?.display_point || (commentHoverPoint && commentHoverPoint.point.toArray());
  if (!rawPoint) {
    marker.style.display = 'none';
    return;
  }
  const role = pendingCommentAnchor?.role || commentHoverPoint?.role || PARTS_MODEL;
  marker.dataset.targetRole = currentMode === 'overlay' ? role : '';
  const position = projectCommentPoint(new THREE.Vector3(...rawPoint), role, rect);
  if (!position) {
    marker.style.display = 'none';
    return;
  }
  marker.style.left = `${position.x}px`;
  marker.style.top = `${position.y}px`;
  marker.style.display = 'block';
}

async function loadReviewComments({ onlyIfChanged=false }={}) {
  if (!reviewEnabled) return;
  try {
    const result = await reviewFetch('/comments');
    if (onlyIfChanged && reviewBusy()) return;
    const fingerprint = JSON.stringify(result.comments || []);
    if (onlyIfChanged && fingerprint === reviewCommentsFingerprint) return;
    reviewComments = result.comments || [];
    reviewCommentsFingerprint = fingerprint;
    renderReviewComments();
  } catch (error) {
    setCommentStatus(error.message);
  }
}

function setupOfflineSnapshotBanner() {
  const banner = document.getElementById('offline-snapshot-banner');
  if (!banner || location.protocol !== 'file:') return;
  const text = document.getElementById('offline-snapshot-text');
  const link = document.getElementById('offline-live-link');
  const liveUrl = typeof VIEWER_CONTEXT.live_url === 'string' && /^http:\/\/127\.0\.0\.1:\d+\/projects\/[a-f0-9]{64}\//.test(VIEWER_CONTEXT.live_url)
    ? VIEWER_CONTEXT.live_url
    : '';
  if (liveUrl) {
    link.href = liveUrl;
    link.style.display = 'inline-block';
    text.textContent = 'Read-only file preview. Open the live viewer to leave persistent comments (if stopped, run `agentcad viewer open`).';
  } else {
    link.style.display = 'none';
    text.textContent = 'Read-only file preview. Run `agentcad viewer open` (or `agentcad view`) in your project to open the live comments-capable viewer.';
  }
  banner.classList.add('visible');
}

function setupReviewComments() {
  const toggle = document.getElementById('comment-toggle-btn');
  setupOfflineSnapshotBanner();
  if (!reviewEnabled) {
    toggle.disabled = true;
    toggle.title = location.protocol === 'file:'
      ? 'Offline snapshot (read-only). Open the live viewer to add persistent comments.'
      : 'Comments are unavailable on this URL route. Reopen this model from the live project viewer.';
    return;
  }
  toggle.addEventListener('click', () => {
    if (['agent-view', 'parts'].includes(currentMode)) setMode(hasB ? 'single-b' : 'single-a');
    setCommentPanel(!document.getElementById('comments-panel').classList.contains('open'));
  });
  document.getElementById('close-comments-btn').addEventListener('click', () => setCommentPanel(false));
  document.getElementById('new-comment-btn').addEventListener('click', beginCommentPlacement);
  document.getElementById('cancel-comment-btn').addEventListener('click', cancelCommentPlacement);
  document.getElementById('save-comment-btn').addEventListener('click', () => savePendingComment());
  document.getElementById('send-comment-btn').addEventListener('click', () => savePendingComment({ send: true }));
  document.getElementById('comment-part-select').addEventListener('change', event => {
    setPendingCommentPart(event.target.value);
  });
  for (const button of document.querySelectorAll('[data-comment-scope]')) {
    button.addEventListener('click', () => setPendingCommentScope(button.dataset.commentScope));
  }
  document.getElementById('submit-review-btn').addEventListener('click', submitReviewDrafts);
  canvas.addEventListener('click', onSurfaceCommentClick);
  canvas.addEventListener('pointermove', onSurfaceCommentMove);
  canvas.addEventListener('pointerleave', onSurfaceCommentLeave);
  window.addEventListener('keydown', event => {
    if (event.key.toLowerCase() === 'c' && !['INPUT', 'TEXTAREA', 'SELECT'].includes(document.activeElement?.tagName)) {
      beginCommentPlacement();
    }
  });
  loadReviewComments();
  window.setInterval(() => {
    if (reviewBusy()) return;
    if (['INPUT', 'TEXTAREA', 'SELECT'].includes(document.activeElement?.tagName)) return;
    loadReviewComments({ onlyIfChanged: true });
  }, 3_000);
}

window.agentcadViewer.reviewDebugState = () => ({
  enabled: reviewEnabled,
  comments: reviewComments,
  placement: commentPlacement,
  pending_anchor: pendingCommentAnchor,
  overlay_pin_target: currentMode === 'overlay' ? resolveOverlayPinTarget().role : null,
});
window.agentcadViewer.selectedPartScreenPoint = () => {
  const meshes = partState.selected ? (partObjects.get(partState.selected) || []) : [];
  if (!meshes.length) return null;
  const box = new THREE.Box3();
  for (const mesh of meshes) box.expandByObject(mesh);
  const projected = box.getCenter(new THREE.Vector3()).project(camera);
  const rect = canvas.getBoundingClientRect();
  return {
    x: rect.left + (projected.x + 1) * rect.width / 2,
    y: rect.top + (-projected.y + 1) * rect.height / 2,
  };
};

function applyPartState() {
  if (!hasParts) return;
  for (const p of PARTS) {
    const row = partRows.get(p.id);
    if (row) {
      if (!p.color) {
        const swatch = row.querySelector('.swatch');
        if (swatch) {
          const partMesh = allPartMeshes().find(m => m.userData.partId === p.id);
          const origMat = partMesh && (Array.isArray(partMesh.userData.originalMaterial) ? partMesh.userData.originalMaterial[0] : partMesh.userData.originalMaterial);
          if (origMat && origMat.color && typeof origMat.color.getStyle === 'function') {
            swatch.style.background = origMat.color.getStyle();
          }
        }
      }
      row.classList.toggle('selected', partState.selected === p.id || partState.isolated.has(p.id));
      row.classList.toggle('hidden', partState.hidden.has(p.id));
      const hideBtn = row.querySelector('[data-action="hide"]');
      const isolateBtn = row.querySelector('[data-action="isolate"]');
      if (hideBtn) {
        hideBtn.classList.toggle('active', partState.hidden.has(p.id));
        hideBtn.textContent = partState.hidden.has(p.id) ? 'Show' : 'Hide';
      }
      if (isolateBtn) isolateBtn.classList.toggle('active', partState.isolated.has(p.id));
    }
  }
  const ghostBtn = document.getElementById('ghost-rest-btn');
  if (ghostBtn) ghostBtn.classList.toggle('active', partState.ghostRest);
  for (const g of GROUPS) {
    const row = groupRows.get(g.id);
    if (!row) continue;
    const ids = groupPartIds(g.id);
    const hidden = allMembersInSet(ids, partState.hidden);
    const isolated = allMembersInSet(ids, partState.isolated);
    row.classList.toggle('selected', isolated || ids.includes(partState.selected));
    row.classList.toggle('hidden', hidden);
    const hideBtn = row.querySelector('[data-action="hide"]');
    const isolateBtn = row.querySelector('[data-action="isolate"]');
    if (hideBtn) {
      hideBtn.classList.toggle('active', hidden);
      hideBtn.textContent = hidden ? 'Show' : 'Hide';
    }
    if (isolateBtn) isolateBtn.classList.toggle('active', isolated);
  }

  for (const mesh of allPartMeshes()) {
    const partId = mesh.userData.partId;
    const hidden = partState.hidden.has(partId);
    const outsideIsolation = (
      partState.isolated.size > 0
      && !partState.isolated.has(partId)
      && !partState.ghostRest
    );
    mesh.visible = !hidden && !outsideIsolation;
    if (!mesh.visible) continue;
    const shouldGhost = partState.ghostRest && !partIsPrimary(partId);
    mesh.material = shouldGhost ? mesh.userData.ghostMaterial : mesh.userData.originalMaterial;
  }
  if (viewerReady || sectionState.enabled) syncSectionToScenes();
  publishViewerDebugState();
}

function selectPart(partId, { focus=false }={}) {
  partState.selected = partId;
  applyPartState();
  if (focus) focusPart(partId);
}

function togglePartHidden(partId) {
  if (partState.hidden.has(partId)) partState.hidden.delete(partId);
  else partState.hidden.add(partId);
  selectPart(partId, { focus: false });
}

function togglePartIsolated(partId) {
  if (partState.isolated.has(partId)) partState.isolated.delete(partId);
  else {
    partState.isolated.clear();
    partState.isolated.add(partId);
    partState.hidden.delete(partId);
  }
  selectPart(partId, { focus: true });
}

function selectGroup(groupId, { focus=false }={}) {
  const ids = groupPartIds(groupId);
  partState.selected = ids[0] || null;
  applyPartState();
  if (focus) focusGroup(groupId);
}

function toggleGroupHidden(groupId) {
  const ids = groupPartIds(groupId);
  const allHidden = allMembersInSet(ids, partState.hidden);
  for (const id of ids) {
    if (allHidden) partState.hidden.delete(id);
    else partState.hidden.add(id);
  }
  selectGroup(groupId, { focus: false });
}

function toggleGroupIsolated(groupId) {
  const ids = groupPartIds(groupId);
  const allIsolated = allMembersInSet(ids, partState.isolated);
  partState.isolated.clear();
  if (!allIsolated) {
    for (const id of ids) {
      partState.isolated.add(id);
      partState.hidden.delete(id);
    }
  }
  selectGroup(groupId, { focus: true });
}

function focusPart(partId) {
  const meshes = partObjects.get(partId) || [];
  if (!meshes.length) return;
  const box = new THREE.Box3();
  for (const mesh of meshes) box.expandByObject(mesh);
  if (box.isEmpty()) return;
  const center = box.getCenter(new THREE.Vector3());
  const size = box.getSize(new THREE.Vector3());
  const maxDim = Math.max(size.x, size.y, size.z, 1);
  const direction = camera.position.clone().sub(controls.target);
  if (direction.lengthSq() < 1e-6) direction.set(1, 0.8, 1);
  direction.normalize();
  controls.target.copy(center);
  camera.position.copy(center).add(direction.multiplyScalar(maxDim * 3.2));
  camera.near = Math.max(maxDim * 0.001, 0.01);
  camera.far = Math.max(maxDim * 100, 1000);
  camera.updateProjectionMatrix();
  controls.update();
}

function focusGroup(groupId) {
  focusPartIds(groupPartIds(groupId));
}

function focusPartIds(partIds) {
  const meshes = partIds.flatMap(id => partObjects.get(id) || []);
  if (!meshes.length) return;
  const box = new THREE.Box3();
  for (const mesh of meshes) box.expandByObject(mesh);
  if (box.isEmpty()) return;
  const center = box.getCenter(new THREE.Vector3());
  const size = box.getSize(new THREE.Vector3());
  const maxDim = Math.max(size.x, size.y, size.z, 1);
  const direction = camera.position.clone().sub(controls.target);
  if (direction.lengthSq() < 1e-6) direction.set(1, 0.8, 1);
  direction.normalize();
  controls.target.copy(center);
  camera.position.copy(center).add(direction.multiplyScalar(maxDim * 3.2));
  camera.near = Math.max(maxDim * 0.001, 0.01);
  camera.far = Math.max(maxDim * 100, 1000);
  camera.updateProjectionMatrix();
  controls.update();
}

function fmtNumber(value) {
  if (value === null || value === undefined) return "—";
  const n = Number(value);
  if (!Number.isFinite(n)) return String(value);
  return Number.isInteger(n) ? String(n) : n.toFixed(1).replace(/\.0$/, "");
}

function findMeasuredBucket(feature) {
  const buckets = (REVIEW.measure && REVIEW.measure.cylindrical_features) || [];
  const measured = feature.measured || {};
  return buckets.find(b => {
    const diameterOk = Math.abs(Number(b.diameter_mm) - Number(measured.diameter_mm)) < 0.0001;
    const axisOk = !measured.axis || b.axis === measured.axis;
    return diameterOk && axisOk;
  }) || null;
}

function positionedSummary(target, measured, reason) {
  const expected = target || {};
  const observed = measured || {};
  const positions = expected.positions_mm || observed.positions_mm || [];
  const diameter = expected.diameter_mm !== undefined ? expected.diameter_mm : observed.diameter_mm;
  const axis = expected.axis || observed.axis || "?";
  const expectedCount = observed.expected_count !== undefined ? observed.expected_count : positions.length;
  const measuredCount = observed.measured_count !== undefined ? observed.measured_count : "unavailable";
  const tolerance = expected.position_tolerance_mm !== undefined
    ? expected.position_tolerance_mm
    : observed.position_tolerance_mm;
  const label = `expected ${expectedCount} Ø${fmtNumber(diameter)} mm ${axis}-axis cylinders at ${positions.length ? positions.map(p => `(${p.map(fmtNumber).join(', ')})`).join(', ') : 'no declared positions'}`;
  if (reason) return `${label} · unavailable: ${reason}`;
  const error = observed.max_position_error_mm;
  const missing = (observed.missing_positions_mm || []).length;
  const extra = (observed.extra_cylinders || []).length;
  return `${label} · matched ${measuredCount} · max position error ${fmtNumber(error)} mm ± ${fmtNumber(tolerance)} mm`
    + `${missing ? ` · ${missing} missing` : ""}${extra ? ` · ${extra} extra` : ""}`;
}

function probeSummary(target, measured, reason) {
  const expected = target || {};
  const observed = measured || {};
  const kind = expected.kind || observed.kind || "material";
  const box = expected.box_mm || observed.box_mm || [];
  const threshold = kind === "keepout"
    ? (expected.max_volume_mm3 !== undefined ? expected.max_volume_mm3 : observed.max_volume_mm3)
    : (expected.min_volume_mm3 !== undefined ? expected.min_volume_mm3 : observed.min_volume_mm3);
  const relation = kind === "keepout" ? "≤" : "≥";
  const label = `${kind} ${relation} ${fmtNumber(threshold)} mm³ in box [${box.map(fmtNumber).join(', ')}]`;
  if (reason) return `${label} · unavailable: ${reason}`;
  const volume = observed.volume_mm3;
  const margin = kind === "keepout" ? threshold - volume : volume - threshold;
  return `${label} · measured ${fmtNumber(volume)} mm³ · margin ${fmtNumber(margin)} mm³`;
}

function rowSummary(feature, bucket) {
  if (feature.type === "positioned_cylinders") {
    return positionedSummary(feature.target, feature.measured, feature.reason);
  }
  if (feature.type === "keepout" || feature.type === "material") {
    return probeSummary(feature.target, feature.measured, feature.reason);
  }
  const target = feature.target || {};
  const measured = feature.measured || {};
  const expected = `expected Ø${fmtNumber(target.diameter_mm)} ×${fmtNumber(target.count)}`;
  const actual = measured.diameter_mm === undefined
    ? "measured none"
    : `measured Ø${fmtNumber(measured.diameter_mm)} ×${fmtNumber(measured.count)}`;
  const err = feature.count_error === undefined ? "" : ` · count_error ${feature.count_error}`;
  const centers = bucket && bucket.representative_centers ? ` · ${bucket.representative_centers.length} centers` : "";
  const reason = feature.reason ? ` · ${feature.reason}` : "";
  return `${expected} · ${actual}${err}${centers}${reason}`;
}

function makeReviewRow({ label, status, badge, summary, bucket, missing }) {
  const row = document.createElement("button");
  row.type = "button";
  row.className = `review-row ${status}`;
  row.innerHTML = `
    <div class="title"><i class="dot ${status}"></i><span></span></div>
    <span class="badge ${status}"></span>
    <div class="sub"></div>
  `;
  row.querySelector(".title span").textContent = label;
  row.querySelector(".badge").textContent = badge;
  row.querySelector(".sub").textContent = summary;
  row._reviewStatus = status || "info";
  row._reviewBucket = bucket || null;
  row._reviewMissing = missing || null;
  row.addEventListener("click", () => selectReviewRow(row, { focus: true }));
  return row;
}

function setupReviewPanel() {
  if (REVIEW.change_receipt) {
    setupChangeReceiptPanel();
    return;
  }
  const measure = REVIEW.measure || {};
  const spec = REVIEW.check_spec || null;
  const dims = (spec && spec.metrics && spec.metrics.dimensions) || (measure.metrics && measure.metrics.dimensions) || {};
  const valid = (spec && spec.validity) ||
    (measure.metrics ? { is_valid: measure.metrics.is_valid } : {});
  const matched = spec ? (spec.matched_features || []) : [];
  const missing = spec ? (spec.missing_features || []) : [];

  const pill = document.getElementById("review-pill");
  pill.className = "pill " + (spec ? (spec.passed ? "pass" : "fail") : "info");
  pill.textContent = spec ? (spec.passed ? "pass" : "fail") : "measure";
  document.getElementById("review-subtitle").textContent = spec
    ? `${matched.length} matched · ${missing.length} missing`
    : "measurement inventory";
  document.getElementById("review-features").textContent = spec
    ? `${matched.length} / ${matched.length + missing.length}`
    : `${(measure.cylindrical_features || []).length}`;
  document.getElementById("review-error").textContent = spec ? fmtNumber(spec.total_abs_count_error) : "—";
  document.getElementById("review-validity").textContent = valid.is_valid === true ? "Valid" : valid.is_valid === false ? "Invalid" : "Undetermined";

  const dimGrid = document.getElementById("review-dimensions");
  for (const axis of ["x", "y", "z"]) {
    const metric = document.createElement("div");
    metric.className = "metric";
    metric.innerHTML = `<span>${axis}</span><strong>${fmtNumber(dims[axis])} mm</strong>`;
    dimGrid.appendChild(metric);
  }

  const specRows = document.getElementById("review-spec-rows");
  if (!spec) {
    document.getElementById("review-spec-section").style.display = "none";
  } else {
    for (const check of spec.structure_checks || []) {
      specRows.appendChild(makeReviewRow({
        label: check.expectation,
        status: check.passed === true ? 'pass' : check.passed === false ? 'fail' : 'info',
        badge: check.passed === true ? 'pass' : check.passed === false ? 'fail' : 'undetermined',
        summary: `expected ${check.expected}, got ${check.actual === null ? 'unknown' : check.actual}`,
      }));
    }
    for (const feature of matched) {
      const bucket = findMeasuredBucket(feature);
      specRows.appendChild(makeReviewRow({
        label: feature.name,
        status: feature.passed ? "pass" : "fail",
        badge: feature.passed ? "pass" : "fail",
        summary: rowSummary(feature, bucket),
        bucket,
      }));
    }
    for (const feature of missing) {
      specRows.appendChild(makeReviewRow({
        label: feature.name,
        status: "fail",
        badge: "missing",
        summary: rowSummary(feature, null),
        missing: feature,
      }));
    }
  }

  const measureRows = document.getElementById("review-measure-rows");
  if (REVIEW.validation) {
    const report = REVIEW.validation;
    document.getElementById('review-heading').textContent = 'Validation';
    document.getElementById('btn-spec').textContent = 'Validation';
    const closeBtn = document.getElementById('close-spec-btn');
    if (closeBtn) {
      closeBtn.setAttribute('aria-label', 'Close Validation');
      closeBtn.title = 'Close Validation (Esc)';
    }
    document.querySelector('#review-measure-section h2').textContent = 'Findings and next checks';
    pill.textContent = report.is_valid === true ? 'pass' : report.is_valid === false ? 'fail' : 'undetermined';
    pill.className = 'pill ' + (report.is_valid === true ? 'pass' : report.is_valid === false ? 'fail' : 'info');
    document.getElementById('review-subtitle').textContent = report.message;
    const row = makeReviewRow({label: report.first_failure ? 'What we found' : 'Validation',
      status: report.is_valid === false ? 'fail' : 'info', badge: pill.textContent,
      summary: report.message + ((REVIEW.validation_markers || []).length
        ? ' Red markers locate the reported failures. IDs refer to this file only.' : '')});
    row._validationMarkers = REVIEW.validation_markers || [];
    measureRows.appendChild(row);
    if (report.guidance) {
      measureRows.appendChild(makeReviewRow({label: "What we don't know", status: 'info',
        badge: 'unknown', summary: report.guidance.unknown}));
      for (const check of report.guidance.next_checks || []) {
        measureRows.appendChild(makeReviewRow({label: 'Check next', status: 'info',
          badge: 'inspect', summary: check}));
      }
    }
    if ((report.repairs || []).length) {
      const possible = document.createElement('details');
      possible.id = 'validation-possible-repairs';
      const heading = document.createElement('summary');
      heading.textContent = 'Possible repairs (unverified)';
      possible.appendChild(heading);
      const disclaimer = document.createElement('p');
      disclaimer.textContent = 'These are conditional options, not diagnosed causes or verified fixes. '
        + 'Confirm the conditions before editing; no repair has been applied. Revalidate after any change.';
      possible.appendChild(disclaimer);
      for (const repair of report.repairs) {
        const label = repair.kind.replaceAll('_', ' ');
        const entry = makeReviewRow({label: label.charAt(0).toUpperCase() + label.slice(1), status: 'info',
          badge: 'unverified',
          summary: [repair.evidence && ('Related finding (not proof of cause): ' + repair.evidence.message),
            'Possible explanation: ' + repair.why,
            'Only consider if: ' + (repair.precondition || 'Applicability must be established by inspection.'),
            repair.changes_intent ? 'Changes the design.' : 'Intended to preserve geometry only under these conditions; not verified.',
            'If confirmed: ' + repair.how].filter(Boolean).join(' ')});
        possible.appendChild(entry);
      }
      measureRows.appendChild(possible);
    }
  }
  for (const bucket of (REVIEW.validation ? [] : measure.cylindrical_features || [])) {
    measureRows.appendChild(makeReviewRow({
      label: `Ø${fmtNumber(bucket.diameter_mm)} cylinders`,
      status: "pass",
      badge: `${bucket.count}`,
      summary: `axis ${bucket.axis} · ${bucket.representative_centers.length} representative centers`,
      bucket,
    }));
  }
}

function setupChangeReceiptPanel() {
  const number = value => value === null || value === undefined ? 'unavailable' : String(value);
  const receipt = REVIEW.change_receipt;
  const state = receipt.validation_state;
  const tone = state === 'valid' ? 'pass' : state === 'invalid' ? 'fail' : 'info';
  document.getElementById('review-heading').textContent = 'Change checks';
  document.getElementById('btn-spec').textContent = 'Change checks';
  const closeBtn = document.getElementById('close-spec-btn');
  if (closeBtn) {
    closeBtn.setAttribute('aria-label', 'Close Change checks');
    closeBtn.title = 'Close Change checks (Esc)';
  }
  const pill = document.getElementById('review-pill');
  pill.textContent = state;
  pill.className = 'pill ' + tone;
  document.getElementById('review-subtitle').textContent =
    `Retained snapshot ${receipt.candidate.revision_id}. This view does not change acceptance. Reopen to refresh the receipt.`;
  document.getElementById('review-features').textContent = `${receipt.checks.filter(c => c.state === 'pass').length} / ${receipt.checks.length}`;
  document.getElementById('review-error').textContent = String(receipt.blockers.length);
  document.querySelector('#review-features').parentElement.querySelector('span').textContent = 'Checks passed';
  document.querySelector('#review-error').parentElement.querySelector('span').textContent = 'Blockers';
  document.querySelector('#review-validity').parentElement.querySelector('span').textContent = 'Check state';
  document.querySelector('#review-spec-section h2').textContent = 'Requirements';
  document.getElementById('review-dimensions').closest('section').style.display = 'none';
  document.getElementById('review-validity').textContent = state;
  document.getElementById('review-measure-section').style.display = 'none';
  const rows = document.getElementById('review-spec-rows');
  const required = new Set(REVIEW.check_policy.checks.filter(c => c.require_completion).map(c => c.check_id));
  for (const check of receipt.checks) {
    const observed = check.observed || {};
    const kind = (check.settings && check.settings.kind) || observed.kind;
    let summary = observed.reason || JSON.stringify(observed);
    if ((kind === 'keepout' || kind === 'material') && observed.box_mm !== undefined) {
      summary = probeSummary(observed, observed);
    } else if (observed.positions_mm !== undefined) {
      summary = positionedSummary(observed, observed);
    } else if (observed.expected_mm !== undefined) {
      summary = `Expected ${number(observed.expected_mm)} mm ± ${number(observed.tolerance_mm)} mm; measured ${number(observed.measured_mm)} mm.`;
    } else if (observed.expected_count !== undefined) {
      const diameters = [...new Set((observed.cylinders || []).map(c => c.diameter_mm))]
        .sort((a, b) => Math.abs(a - observed.expected_diameter_mm) - Math.abs(b - observed.expected_diameter_mm));
      summary = `Expected ${observed.expected_count} cylinders at diameter ${number(observed.expected_diameter_mm)} mm ± ${number(observed.tolerance_mm)} mm; matched ${observed.matched_count}. Measured axis diameters: ${diameters.slice(0, 6).map(number).join(', ') || 'none'} mm${diameters.length > 6 ? ' (more in receipt)' : ''}.`;
    } else if (observed.expected_displacement_mm !== undefined) {
      summary = `Expected unchanged axes; maximum center displacement ${number(observed.max_displacement_mm)} mm; diameter change ${number(observed.max_diameter_change_mm)} mm; tolerance ${number(observed.tolerance_mm)} mm.`;
    }
    rows.appendChild(makeReviewRow({label: `${check.check_id} (${required.has(check.check_id) ? 'required' : 'advisory'})`,
      status: check.state === 'pass' ? 'pass' : check.state === 'fail' ? 'fail' : 'info',
      badge: check.state, summary}));
  }
}

function clearReviewMarkers() {
  reviewMarkerGroup.traverse(child => {
    if (child.geometry) child.geometry.dispose();
    if (child.material) child.material.dispose();
  });
  reviewMarkerGroup.clear();
}

function cadAxisKey(axis) {
  const value = String(axis || "+z").toLowerCase();
  return value.endsWith("x") ? "x" : value.endsWith("y") ? "y" : "z";
}

function viewerAxisKey(axis) {
  const key = cadAxisKey(axis);
  if (key === "z") return "y";
  if (key === "y") return "z";
  return "x";
}

function orientMarker(marker, axis) {
  const key = viewerAxisKey(axis);
  marker.rotation.set(0, 0, 0);
  if (key === "x") marker.rotation.y = Math.PI / 2;
  if (key === "y") marker.rotation.x = -Math.PI / 2;
}

function cadPointToViewer(point) {
  const viewerPoint = new THREE.Vector3(Number(point.x), Number(point.z), -Number(point.y));
  if (reviewModelA) viewerPoint.add(reviewModelA.position);
  return viewerPoint;
}

function reviewMetrics() {
  return (REVIEW.check_spec && REVIEW.check_spec.metrics) || (REVIEW.measure && REVIEW.measure.metrics) || {};
}

function viewerBoundingBox() {
  const bbox = reviewMetrics().bounding_box || {};
  const x = bbox.x || null;
  const y = bbox.y || null;
  const z = bbox.z || null;
  const offset = reviewModelA ? reviewModelA.position : new THREE.Vector3();
  const shifted = (range, amount) => (
    Array.isArray(range) && range.length === 2
      ? [Number(range[0]) + amount, Number(range[1]) + amount]
      : null
  );
  return {
    x: shifted(x, offset.x),
    y: shifted(z, offset.y),
    z: Array.isArray(y) && y.length === 2
      ? [-Number(y[1]) + offset.z, -Number(y[0]) + offset.z]
      : null,
  };
}

function markerLift(diameter) {
  const markerDiameter = Number(diameter);
  return Number.isFinite(markerDiameter) ? Math.max(markerDiameter * 0.003, 0.02) : 0.02;
}

function markerOutwardForAxis(key) {
  const bbox = viewerBoundingBox();
  const range = bbox[key] || null;
  if (!Array.isArray(range) || range.length !== 2) return null;
  const min = Number(range[0]);
  const max = Number(range[1]);
  if (!Number.isFinite(min) || !Number.isFinite(max)) return null;
  const midpoint = (min + max) / 2;
  return camera.position[key] >= midpoint ? 1 : -1;
}

function surfacePositionFromModel(center, diameter, axis) {
  if (!reviewModelA) return null;
  const key = viewerAxisKey(axis);
  const bbox = viewerBoundingBox();
  const range = bbox[key] || null;
  if (!Array.isArray(range) || range.length !== 2) return null;
  const min = Number(range[0]);
  const max = Number(range[1]);
  if (!Number.isFinite(min) || !Number.isFinite(max)) return null;

  const outward = markerOutwardForAxis(key);
  if (outward === null) return null;

  const direction = new THREE.Vector3();
  direction[key] = -outward;
  const radialAxes = key === "x" ? ["y", "z"] : (key === "y" ? ["x", "z"] : ["x", "y"]);
  const radius = Math.max(Number(diameter) / 2, 0.5);
  const sampleRadius = radius * 1.05;
  const base = cadPointToViewer(center);
  const samples = [base.clone()];
  for (let i = 0; i < 8; i++) {
    const angle = (Math.PI * 2 * i) / 8;
    const sample = base.clone();
    sample[radialAxes[0]] += Math.cos(angle) * sampleRadius;
    sample[radialAxes[1]] += Math.sin(angle) * sampleRadius;
    samples.push(sample);
  }

  const hits = [];
  const rayLength = Math.abs(max - min) + 2;
  for (const sample of samples) {
    const origin = sample.clone();
    origin[key] = outward > 0 ? max + 1 : min - 1;
    const raycaster = new THREE.Raycaster(origin, direction, 0, rayLength);
    hits.push(...raycaster.intersectObject(reviewModelA, true));
  }
  if (!hits.length) return null;

  hits.sort((a, b) => outward * (b.point[key] - a.point[key]));

  const pos = hits[0].point.clone();
  pos[radialAxes[0]] = base[radialAxes[0]];
  pos[radialAxes[1]] = base[radialAxes[1]];
  pos[key] += outward * markerLift(diameter);
  return pos;
}

function fallbackMarkerSurfacePosition(center, diameter, axis) {
  const pos = cadPointToViewer(center);
  const key = viewerAxisKey(axis);
  const bbox = viewerBoundingBox();
  const range = bbox[key] || null;
  if (Array.isArray(range) && range.length === 2) {
    const min = Number(range[0]);
    const max = Number(range[1]);
    if (Number.isFinite(min) && Number.isFinite(max)) {
      const outward = markerOutwardForAxis(key);
      if (outward !== null) {
        const face = outward > 0 ? max : min;
        pos[key] = face + outward * markerLift(diameter);
      }
    }
  }
  return pos;
}

function markerSurfacePosition(center, diameter, axis) {
  return surfacePositionFromModel(center, diameter, axis)
    || fallbackMarkerSurfacePosition(center, diameter, axis);
}

function addRingMarker(center, diameter, axis, color, missing=false) {
  const radius = Math.max(Number(diameter) / 2, 0.5);
  const tube = Math.max(radius * 0.04, 0.11);
  const geom = new THREE.TorusGeometry(radius, tube, 12, 64);
  const mat = new THREE.MeshBasicMaterial({
    color,
    transparent: true,
    opacity: missing ? 0.58 : 0.92,
    depthTest: false,
  });
  const ring = new THREE.Mesh(geom, mat);
  ring.position.copy(markerSurfacePosition(center, diameter, axis));
  orientMarker(ring, axis);
  reviewMarkerGroup.add(ring);

  const haloGeom = new THREE.TorusGeometry(radius * 1.08, Math.max(tube * 1.6, 0.18), 12, 64);
  const haloMat = new THREE.MeshBasicMaterial({
    color,
    transparent: true,
    opacity: missing ? 0.16 : 0.22,
    depthTest: false,
  });
  const halo = new THREE.Mesh(haloGeom, haloMat);
  halo.position.copy(ring.position);
  halo.rotation.copy(ring.rotation);
  reviewMarkerGroup.add(halo);
}

function reviewCentersForRow(row) {
  const points = [];
  for (const marker of row._validationMarkers || []) {
    for (const center of marker.points) points.push({center, diameter: 1});
  }
  const bucket = row._reviewBucket;
  if (bucket && bucket.representative_centers) {
    for (const center of bucket.representative_centers) {
      points.push({ center, diameter: bucket.diameter_mm, axis: bucket.axis });
    }
  }
  const missing = row._reviewMissing;
  const target = missing && missing.target;
  const centers = target && (target.representative_centers || target.centers);
  if (centers) {
    for (const center of centers) {
      points.push({ center, diameter: target.diameter_mm, axis: target.axis });
    }
  }
  return points;
}

function focusReviewRow(row) {
  const points = reviewCentersForRow(row);
  if (!points.length) return;
  const viewerPoints = points.map(p => cadPointToViewer(p.center));
  const focusBox = new THREE.Box3().setFromPoints(viewerPoints);
  const center = focusBox.getCenter(new THREE.Vector3());
  const span = focusBox.getSize(new THREE.Vector3());
  const largestDiameter = Math.max(...points.map(p => Number(p.diameter) || 0), 1);
  const featureSize = Math.max(span.x, span.y, span.z, largestDiameter);
  const distance = Math.max(featureSize * 4.5, largestDiameter * 7, 12);
  const direction = camera.position.clone().sub(controls.target);
  if (direction.lengthSq() < 1e-6) direction.set(1, 0.7, 1);
  direction.normalize();
  controls.target.copy(center);
  camera.position.copy(center).add(direction.multiplyScalar(distance));
  camera.near = Math.max(distance * 0.001, 0.01);
  camera.far = Math.max(distance * 100, 1000);
  camera.updateProjectionMatrix();
  controls.update();
}

function selectReviewRow(row, options={}) {
  document.querySelectorAll("#spec-panel .review-row").forEach(r => r.classList.toggle("active", r === row));
  clearReviewMarkers();
  for (const marker of row._validationMarkers || []) {
    const points = marker.points.map(cadPointToViewer);
    if (points.length === 1) {
      const dims = reviewMetrics().dimensions || {};
      const radius = Math.max(...Object.values(dims).filter(v => typeof v === 'number'), 1) * 0.006;
      const dot = new THREE.Mesh(new THREE.SphereGeometry(radius, 12, 8),
        new THREE.MeshBasicMaterial({color: 0xff3020, depthTest: false, depthWrite: false}));
      dot.position.copy(points[0]); dot.renderOrder = 1000;
      reviewMarkerGroup.add(dot);
    } else if (points.length > 1) {
      const line = new THREE.Line(new THREE.BufferGeometry().setFromPoints(points),
        new THREE.LineBasicMaterial({color: 0xff3020, depthTest: false, depthWrite: false}));
      line.renderOrder = 1000;
      reviewMarkerGroup.add(line);
    }
  }
  const bucket = row._reviewBucket;
  if (bucket && bucket.representative_centers) {
    const color = row._reviewStatus === "fail" ? 0xc24a43 : 0x3f8b62;
    for (const center of bucket.representative_centers) {
      addRingMarker(center, bucket.diameter_mm, bucket.axis, color, false);
    }
  }
  const missing = row._reviewMissing;
  const target = missing && missing.target;
  const centers = target && (target.representative_centers || target.centers);
  if (centers) {
    for (const center of centers) {
      addRingMarker(center, target.diameter_mm, target.axis, 0xc2413f, true);
    }
  }
  if (options.focus) focusReviewRow(row);
}

function selectFirstReviewRow() {
  const row = document.querySelector("#spec-panel .review-row");
  if (row) selectReviewRow(row, { focus: false });
}

function refreshActiveReviewMarkers() {
  const row = document.querySelector("#spec-panel .review-row.active");
  if (row) selectReviewRow(row, { focus: false });
}

// ---- Renderer + camera (shared across 3D modes) ----
const canvas = document.getElementById('canvas');
// preserveDrawingBuffer keeps the canvas readable for GIF export between
// renders (without it, toDataURL / drawImage returns a blank frame).
const renderer = new THREE.WebGLRenderer({ antialias: true, canvas, preserveDrawingBuffer: true, stencil: true });
renderer.setPixelRatio(window.devicePixelRatio);
renderer.toneMapping = THREE.ACESFilmicToneMapping;
renderer.toneMappingExposure = 1.1;
renderer.localClippingEnabled = true;
function updateTopbarMetrics() {
  const topbar = document.getElementById('viewer-topbar');
  if (!topbar) return;
  const rect = topbar.getBoundingClientRect();
  const height = Math.max(Math.ceil(rect.bottom), topbar.offsetHeight || 0, 40);
  document.body.style.setProperty('--topbar-height', `${height}px`);
  let hudTop = height + 10;
  if (document.body.classList.contains('split-open')) {
    const labelL = document.getElementById('label-left');
    if (labelL && labelL.style.display !== 'none') {
      hudTop = Math.max(hudTop, Math.ceil(labelL.getBoundingClientRect().bottom) + 10);
    }
  }
  document.body.style.setProperty('--hud-top', `${hudTop}px`);

  let controlsTop = height + 12;
  if (document.body.classList.contains('placing-comment')) {
    const hud = document.getElementById('comment-placement-hud');
    const hudRect = hud ? hud.getBoundingClientRect() : null;
    if (hudRect && hudRect.width > 0 && hudRect.height > 0) {
      for (const id of ['part-controls', 'overlay-controls']) {
        const panel = document.getElementById(id);
        if (!panel || panel.style.display === 'none') continue;
        const panelRect = panel.getBoundingClientRect();
        if (panelRect.width > 0 && panelRect.right + 10 > hudRect.left) {
          controlsTop = Math.max(controlsTop, Math.ceil(hudRect.bottom) + 10);
        }
      }
    }
  }
  document.body.style.setProperty('--controls-top', `${controlsTop}px`);
  const banners = document.getElementById('viewer-banners');
  const bannersHeight = banners ? Math.ceil(banners.getBoundingClientRect().height) : 0;
  const bottomReserved = bannersHeight > 0 ? Math.max(80, 80 + bannersHeight + 10) : 80;
  document.body.style.setProperty('--bottom-reserved', `${bottomReserved}px`);
}
if (typeof ResizeObserver !== 'undefined') {
  const topbarEl = document.getElementById('viewer-topbar');
  if (topbarEl) new ResizeObserver(updateTopbarMetrics).observe(topbarEl);
  const hudEl = document.getElementById('comment-placement-hud');
  if (hudEl) new ResizeObserver(updateTopbarMetrics).observe(hudEl);
  const bannersEl = document.getElementById('viewer-banners');
  if (bannersEl) new ResizeObserver(updateTopbarMetrics).observe(bannersEl);
}
function resize() {
  // Must NOT pass updateStyle=false here — that leaves the canvas CSS at its
  // previous size and the canvas ends up 2x the viewport on high-DPR displays,
  // pushing the model off-screen.
  const specEl = document.getElementById('spec-panel');
  const specWidth = currentMode === "spec" && hasReview ? (specEl?.offsetWidth || 396) : 0;
  const panel = document.getElementById('comments-panel');
  const commentWidth = panel.classList.contains('open') ? panel.offsetWidth : 0;
  const width = Math.max(1, window.innerWidth - specWidth - commentWidth);
  panel.style.right = `${specWidth}px`;
  document.body.style.setProperty('--viewer-width', `${width}px`);
  renderer.setSize(width, window.innerHeight);
  updateTopbarMetrics();
}
window.addEventListener('resize', resize);

const camera = new THREE.PerspectiveCamera(45, window.innerWidth / window.innerHeight, 0.1, 10000);
camera.position.set(50, 50, 50);
const controls = new OrbitControls(camera, canvas);
controls.enableDamping = true;
controls.dampingFactor = 0.05;
controls.autoRotate = true;
controls.autoRotateSpeed = 0.5;

const pmrem = new THREE.PMREMGenerator(renderer);
const envTex = pmrem.fromScene(new RoomEnvironment()).texture;
pmrem.dispose();

// Materials
const cadMat = new THREE.MeshStandardMaterial({ color: 0xc0c0c0, metalness: 0.45, roughness: 0.35 });
// Overlay tint materials match AgentCAD's colorblind-safe Okabe-Ito diff
// palette (render.py / solid_compare.py): blue = Previous, orange = Current.
const tintA = new THREE.MeshStandardMaterial({ color: 0x0072b2, metalness: 0.15, roughness: 0.55, transparent: true, opacity: 0.45, depthWrite: false });
const tintB = new THREE.MeshStandardMaterial({ color: 0xe69f00, metalness: 0.15, roughness: 0.55, transparent: true, opacity: 0.75, depthWrite: false });

function buildScene() {
  const s = new THREE.Scene();
  s.background = new THREE.Color(0xefefef);
  s.environment = envTex;
  s.add(new THREE.HemisphereLight(0xffffff, 0xb0b0b0, 0.4));
  const k = new THREE.DirectionalLight(0xffffff, 1.0); k.position.set(50, 100, 50); s.add(k);
  const f = new THREE.DirectionalLight(0xffffff, 0.3); f.position.set(-30, 40, -50); s.add(f);
  const r = new THREE.DirectionalLight(0xffffff, 0.4); r.position.set(0, 60, -80); s.add(r);
  return s;
}

// Precreate scenes for modes that might be used
const sceneA_single = buildScene();  // model A with embedded GLB materials
const sceneB_single = buildScene();  // model B with embedded GLB materials (if B)
const sceneA_split = buildScene();   // model A for side-by-side
const sceneB_split = buildScene();   // model B for side-by-side
const sceneOverlay = buildScene();   // both models with tinted materials
const reviewMarkerGroup = new THREE.Group();
sceneA_single.add(reviewMarkerGroup);

// Track loaded model meshes for overlay mode so UI can toggle visibility
let overlayModelA = null;
let overlayModelB = null;
let reviewModelA = null;
let reviewModelB = null;
let reviewSplitModelA = null;
let reviewSplitModelB = null;

// Combined bounding box used to fit the camera globally
const combinedBox = new THREE.Box3();

const loader = new GLTFLoader();

function attach(scene, url, { material, onMesh, alignToCenter=false }) {
  return new Promise((resolve, reject) => {
    if (!url) { resolve(null); return; }
    loader.load(url, gltf => {
      const model = gltf.scene;
      const localBox = new THREE.Box3().setFromObject(model);
      if (!localBox.isEmpty()) {
        model.userData.cadBounds = {
          x: [localBox.min.x, localBox.max.x],
          y: [-localBox.max.z, -localBox.min.z],
          z: [localBox.min.y, localBox.max.y],
        };
      }
      if (material) {
        model.traverse(c => { if (c.isMesh) c.material = material; });
      }
      if (alignToCenter) {
        const sourceBox = new THREE.Box3().setFromObject(model);
        const sourceCenter = sourceBox.getCenter(new THREE.Vector3());
        model.position.sub(sourceCenter);
        model.updateMatrixWorld(true);
      }
      scene.add(model);

      const box = new THREE.Box3().setFromObject(model);
      combinedBox.union(box);

      // Per-scene grid + axes
      const size = box.getSize(new THREE.Vector3());
      const maxDim = Math.max(size.x, size.y, size.z);
      const grid = new THREE.GridHelper(maxDim * 5, 80, 0xc8c8c8, 0xd8d8d8);
      grid.material.opacity = 0.5; grid.material.transparent = true;
      grid.position.y = box.min.y;
      scene.add(grid);
      const axes = new THREE.AxesHelper(maxDim * 0.8);
      axes.position.set(box.min.x - maxDim * 0.3, box.min.y + 0.02, box.min.z - maxDim * 0.3);
      scene.add(axes);

      // All scene copies get an index once, so pin updates never need to
      // traverse the assembly or match mesh names on each animation frame.
      indexCommentPartMeshes(model);
      if (onMesh) onMesh(model);
      resolve(model);
    }, undefined, reject);
  });
}

const CAMERA_PRESETS = {
  iso: [1.2, 0.8, 1.2],
  lower_iso: [1.2, -0.8, 1.2],
  top: [0, 1, 0.001],
  bottom: [0, -1, 0.001],
  front: [0, 0, 1],
  back: [0, 0, -1],
  right: [1, 0, 0],
  left: [-1, 0, 0],
};

function renderAgentHandoffBanner(handoff) {
  const banner = document.getElementById('agent-handoff-banner');
  const labelEl = document.getElementById('agent-handoff-banner-label');
  const noteEl = document.getElementById('agent-handoff-banner-note');
  const idsEl = document.getElementById('agent-handoff-banner-ids');
  if (!banner) return;
  const label = handoff && handoff.label ? String(handoff.label) : '';
  const note = handoff && handoff.note ? String(handoff.note) : '';
  const ids = Array.isArray(handoff && handoff.selected_entity_ids) ? handoff.selected_entity_ids : [];
  const duplicatedByPartReview = Boolean(
    PART_REVIEW
    && !ids.length
    && label === (PART_REVIEW.review_label || '')
    && note === (PART_REVIEW.note || '')
  );
  if ((!label && !note && !ids.length) || duplicatedByPartReview) {
    banner.classList.remove('visible');
    return;
  }
  labelEl.textContent = label || 'Agent view';
  noteEl.textContent = note;
  noteEl.style.display = note ? '' : 'none';
  idsEl.textContent = '';
  for (const id of ids) {
    const pill = document.createElement('span');
    pill.className = 'id-pill';
    pill.textContent = String(id);
    idsEl.appendChild(pill);
  }
  idsEl.style.display = ids.length ? 'flex' : 'none';
  banner.classList.add('visible');
}

document.getElementById('agent-handoff-dismiss-btn')?.addEventListener('click', () => {
  document.getElementById('agent-handoff-banner')?.classList.remove('visible');
});

function boxForPartIds(partIds) {
  const meshes = partIds.flatMap(id => partObjects.get(id) || []);
  const box = new THREE.Box3();
  for (const mesh of meshes) box.expandByObject(mesh);
  return box;
}

function visibleModelBox() {
  const models = splitMode ? [reviewSplitModelA, reviewSplitModelB]
    : currentMode === 'overlay' ? [overlayModelA, overlayModelB]
    : [currentMode === 'single-b' ? reviewModelB : reviewModelA];
  const box = new THREE.Box3();
  for (const model of models) {
    model?.traverseVisible(mesh => {
      if (mesh.isMesh) box.expandByObject(mesh);
    });
  }
  return box.isEmpty() ? combinedBox : box;
}

function resetBaselinePartState() {
  partState.selected = (PART_REVIEW && (PART_REVIEW.selected || PART_REVIEW.focus)) || null;
  partState.focus = (PART_REVIEW && PART_REVIEW.focus) || null;
  partState.hidden = new Set((PART_REVIEW && PART_REVIEW.hidden) || []);
  partState.isolated = new Set((PART_REVIEW && PART_REVIEW.isolated) || []);
  partState.ghostRest = Boolean(PART_REVIEW && PART_REVIEW.ghost_rest);
}

function activeSceneModelForCamera() {
  if (currentMode === 'single-b') return reviewModelB || reviewModelA;
  if (currentMode === 'overlay') return overlayModelB || overlayModelA || reviewModelA;
  if (currentMode === 'side-by-side') return reviewSplitModelB || reviewSplitModelA || reviewModelA;
  return reviewModelA || reviewModelB;
}

function cadCameraPointToWorld(point) {
  const local = cadToYUp(point);
  const model = activeSceneModelForCamera();
  if (model) {
    model.updateWorldMatrix(true, false);
    return model.localToWorld(local);
  }
  return local;
}

function applyViewerConfig(config, { reset = false } = {}) {
  const warnings = [];
  const prevConfig = activeViewerConfig;

  if (reset || config === null) {
    activeViewerConfig = null;
    const defaultBtn = [...document.querySelectorAll('#modes button')].find(b => b.dataset.mode === DEFAULT_MODE);
    if (defaultBtn && !isModeButtonDisabled(defaultBtn)) setMode(DEFAULT_MODE);
    resetBaselinePartState();
    applyPartState();
    setSectionState({ enabled: false }, { replace: true });
    setCommentPanel(false, { preserveCamera: true });
    renderAgentHandoffBanner(null);
    fitCamera();
    if (PART_REVIEW && partState.focus) focusPart(partState.focus);
    renderReviewComments();
    publishViewerDebugState();
    return warnings;
  }

  if (!config || typeof config !== 'object') return warnings;
  activeViewerConfig = config;

  // Each configure call replaces the active ViewerConfig rather than merging:
  // restore baseline mode/parts/handoff/panel defaults for omitted fields.
  if (config.mode) {
    const btn = [...document.querySelectorAll('#modes button')].find(b => b.dataset.mode === config.mode);
    if (btn && !isModeButtonDisabled(btn)) {
      setMode(config.mode);
    } else {
      warnings.push(`Mode '${config.mode}' is unavailable in this viewer`);
    }
  } else if (prevConfig && prevConfig.mode && !(config.panels && config.panels.spec_open === true)) {
    const defaultBtn = [...document.querySelectorAll('#modes button')].find(b => b.dataset.mode === DEFAULT_MODE);
    if (defaultBtn && !isModeButtonDisabled(defaultBtn)) setMode(DEFAULT_MODE);
  }

  resetBaselinePartState();
  let focusIds = [];
  if (config.parts && typeof config.parts === 'object') {
    const p = config.parts;
    const knownParts = new Set(PARTS.map(item => item.id));
    if (Array.isArray(p.isolated) || Array.isArray(p.isolated_groups)) {
      const nextIsolated = new Set();
      for (const id of p.isolated || []) {
        if (knownParts.has(id)) nextIsolated.add(id);
      }
      for (const gid of p.isolated_groups || []) {
        for (const id of groupPartIds(gid)) nextIsolated.add(id);
      }
      partState.isolated = nextIsolated;
    }
    if (Array.isArray(p.hidden) || Array.isArray(p.hidden_groups)) {
      const nextHidden = new Set();
      for (const id of p.hidden || []) {
        if (knownParts.has(id)) nextHidden.add(id);
      }
      for (const gid of p.hidden_groups || []) {
        for (const id of groupPartIds(gid)) nextHidden.add(id);
      }
      partState.hidden = nextHidden;
    }
    if ('ghost_rest' in p && typeof p.ghost_rest === 'boolean') {
      partState.ghostRest = p.ghost_rest;
    }
    if ('selected' in p) {
      partState.selected = p.selected && knownParts.has(p.selected) ? p.selected : null;
    }
    if (p.focus && knownParts.has(p.focus)) {
      partState.focus = p.focus;
      partState.selected = p.focus;
      focusIds = [p.focus];
    } else if (p.focus_group) {
      const ids = groupPartIds(p.focus_group);
      if (ids.length) {
        partState.focus = ids[0];
        partState.selected = ids[0];
        focusIds = ids;
      }
    }
  }
  applyPartState();

  if (config.camera && typeof config.camera === 'object') {
    setAutoRotate(false);
    const cam = config.camera;
    if (cam.preset && CAMERA_PRESETS[cam.preset]) {
      const dir = new THREE.Vector3(...CAMERA_PRESETS[cam.preset]).normalize();
      const targetBox = focusIds.length ? boxForPartIds(focusIds) : visibleModelBox();
      fitCamera(targetBox.isEmpty() ? combinedBox : targetBox, false, dir);
    } else if (
      Array.isArray(cam.position) && cam.position.length === 3 && cam.position.every(Number.isFinite)
      && Array.isArray(cam.target) && cam.target.length === 3 && cam.target.every(Number.isFinite)
    ) {
      const worldPos = cadCameraPointToWorld(cam.position);
      const worldTarget = cadCameraPointToWorld(cam.target);
      const dist = Math.max(worldPos.distanceTo(worldTarget), 0.1);
      const sceneBox = visibleModelBox();
      const radius = sceneBox.isEmpty() ? dist : Math.max(sceneBox.getBoundingSphere(new THREE.Sphere()).radius, 0.01);
      controls.enableDamping = false;
      controls.update();
      camera.position.copy(worldPos);
      controls.target.copy(worldTarget);
      camera.near = Math.max(Math.min(radius, dist) * 0.001, 0.01);
      camera.far = Math.max(radius * 100, dist + radius * 4, 1000);
      camera.lookAt(controls.target);
      camera.updateProjectionMatrix();
      controls.update();
      controls.enableDamping = true;
    }
  } else if (focusIds.length) {
    focusPartIds(focusIds);
  } else if (prevConfig && (prevConfig.camera || prevConfig.parts?.focus || prevConfig.parts?.focus_group)) {
    fitCamera();
    if (PART_REVIEW && partState.focus) focusPart(partState.focus);
  }

  const prevPanels = prevConfig && prevConfig.panels ? prevConfig.panels : {};
  const nextPanels = config.panels && typeof config.panels === 'object' ? config.panels : {};
  if (config.section && typeof config.section === 'object') {
    setSectionState(config.section, { replace: true });
  } else if (sectionState.enabled) {
    setSectionState({ enabled: false }, { replace: true });
  }
  if (typeof nextPanels.spec_open === 'boolean') {
    if (nextPanels.spec_open) {
      if (hasReview) setMode('spec');
      else warnings.push('Spec/validation panel is unavailable in this viewer');
    } else if (currentMode === 'spec') {
      closeSpecPanel();
    }
  } else if (prevPanels.spec_open === true && !config.mode && currentMode === 'spec' && DEFAULT_MODE !== 'spec') {
    const defaultBtn = [...document.querySelectorAll('#modes button')].find(b => b.dataset.mode === DEFAULT_MODE);
    if (defaultBtn && !defaultBtn.disabled) setMode(DEFAULT_MODE);
  }
  if (typeof nextPanels.comments_open === 'boolean') {
    if (!nextPanels.comments_open) {
      setCommentPanel(false, { preserveCamera: true });
    } else if (reviewEnabled && !['parts', 'agent-view'].includes(currentMode)) {
      setCommentPanel(true, { preserveCamera: true });
    } else if (!reviewEnabled) {
      warnings.push('Comments require the live HTTP viewer');
    }
  } else if (prevPanels.comments_open === true) {
    setCommentPanel(false, { preserveCamera: true });
  }

  renderAgentHandoffBanner(config.handoff || null);

  renderReviewComments();
  publishViewerDebugState();
  return warnings;
}

function fitCamera(box=combinedBox, preserveDirection=false, directionOverride=null) {
  if (box.isEmpty()) return;
  // Clear any pending pan/rotation before positioning the camera, so damping
  // cannot pull the model off center again after Fit view.
  const damping = controls.enableDamping;
  const autoRotate = controls.autoRotate;
  controls.enableDamping = false;
  controls.autoRotate = false;
  controls.update();
  const direction = directionOverride ? directionOverride.clone().normalize()
    : preserveDirection ? camera.position.clone().sub(controls.target).normalize()
    : new THREE.Vector3(1.2, 0.8, 1.2).normalize();
  const center = box.getCenter(new THREE.Vector3());
  const radius = Math.max(box.getBoundingSphere(new THREE.Sphere()).radius, 0.01);
  // Parts and Agent views hide the canvas, making its client size zero even
  // when model loading is still in progress. The renderer retains its size.
  const viewport = renderer.getSize(new THREE.Vector2());
  const aspect = viewport.x / viewport.y / (splitMode ? 2 : 1);
  const halfFov = THREE.MathUtils.degToRad(camera.fov / 2);
  const limitingHalfFov = Math.min(halfFov, Math.atan(Math.tan(halfFov) * aspect));
  const distance = radius / Math.sin(limitingHalfFov) * 1.12;
  controls.target.copy(center);
  camera.position.copy(center).addScaledVector(direction, distance);
  camera.near = radius * 0.001;
  camera.far = Math.max(radius * 100, distance + radius * 2);
  camera.updateProjectionMatrix();
  controls.update();
  controls.enableDamping = damping;
  controls.autoRotate = autoRotate;
}

function fitVisibleModels() {
  const models = splitMode ? [reviewSplitModelA, reviewSplitModelB]
    : currentMode === 'overlay' ? [overlayModelA, overlayModelB]
    : [currentMode === 'single-b' ? reviewModelB : reviewModelA];
  const box = new THREE.Box3();
  for (const model of models) {
    model?.traverseVisible(mesh => {
      if (mesh.isMesh) box.expandByObject(mesh);
    });
  }
  pauseAutoRotate();
  fitCamera(box, true);
}

// Load all scenes in parallel, then fit camera
Promise.all([
  attach(sceneA_single, MODEL_A_URL, {
    // Use one frame of reference throughout a live session, including v1.
    // Otherwise the first A/B update centers geometry underneath an unchanged
    // camera and visibly moves the model. Standalone snapshots keep their pose.
    alignToCenter: hasB || liveProject,
    onMesh: m => {
      reviewModelA = m;
      indexCommentPartMeshes(m, 'a');
      if (PARTS_MODEL === 'a') {
        registerPartMeshes(m);
        applyPartState();
      }
    },
  }),
  hasB ? attach(sceneB_single, MODEL_B_URL, {
    alignToCenter: true,
    onMesh: m => {
      reviewModelB = m;
      indexCommentPartMeshes(m, 'b');
      if (PARTS_MODEL === 'b') { registerPartMeshes(m); applyPartState(); }
    },
  }) : null,
  hasB ? attach(sceneA_split, MODEL_A_URL, {
    alignToCenter: true,
    onMesh: m => reviewSplitModelA = m,
  }) : null,
  hasB ? attach(sceneB_split, MODEL_B_URL, {
    alignToCenter: true,
    onMesh: m => reviewSplitModelB = m,
  }) : null,
  hasB ? attach(sceneOverlay, MODEL_A_URL, {
    material: tintA,
    alignToCenter: true,
    onMesh: m => overlayModelA = m,
  }) : null,
  hasB ? attach(sceneOverlay, MODEL_B_URL, {
    material: tintB,
    alignToCenter: true,
    onMesh: m => overlayModelB = m,
  }) : null,
].filter(Boolean)).then(() => {
  fitCamera();
  applyPartState();
  refreshActiveReviewMarkers();
  if (partState.focus) focusPart(partState.focus);
  if (VIEWER_CONFIG) applyViewerConfig(VIEWER_CONFIG);
  else updateSectionControlsUI();
  viewerReady = true;
  syncSectionToScenes();
  renderReviewComments();
  publishViewerDebugState();
  tellProject('agentcad:ready');
}).catch(() => {
  tellProject('agentcad:load-error');
});

// ---- Mode switching ----
let currentScene = sceneA_single;
let splitMode = false;
resize();

function setPrimaryLabel(text, { copyValue = '' } = {}) {
  const labelL = document.getElementById('label-left');
  const textEl = document.getElementById('label-left-text');
  const copyBtn = document.getElementById('label-left-copy');
  if (!labelL || !textEl) return;
  textEl.textContent = text;
  labelL.dataset.fullLabel = text;
  labelL.dataset.copyValue = copyValue || text;
  labelL.title = text;
  if (copyBtn) {
    const showCopy = Boolean(copyValue) || text.length > 28;
    copyBtn.style.display = showCopy ? 'inline-block' : 'none';
    copyBtn.textContent = 'Copy';
  }
  labelL.style.display = 'inline-flex';
}

function closeSpecPanel() {
  if (currentMode !== 'spec') return;
  const fallbackMode = lastNonSpecMode && lastNonSpecMode !== 'spec'
    ? lastNonSpecMode
    : 'single-a';
  setMode(fallbackMode);
}

function setMode(mode) {
  // Validate
  if (!hasB && (mode === 'single-b' || mode === 'side-by-side' || mode === 'overlay')) return;
  if (!hasAgentView && mode === 'agent-view') return;
  if (!hasPartsView && mode === 'parts') return;
  if (!hasReview && mode === 'spec') return;

  if (['single-a', 'single-b', 'side-by-side', 'overlay'].includes(mode)) {
    lastNonSpecMode = mode;
  }
  currentMode = mode;
  const spatialCommentsAvailable = !['agent-view', 'parts'].includes(mode);
  const commentToggle = document.getElementById('comment-toggle-btn');
  document.getElementById('pan-btn').style.display = spatialCommentsAvailable ? '' : 'none';
  document.getElementById('fit-view-btn').style.display = spatialCommentsAvailable ? '' : 'none';
  document.getElementById('section-btn').style.display = spatialCommentsAvailable ? '' : 'none';
  if (!spatialCommentsAvailable) {
    document.getElementById('section-controls').classList.remove('open');
    document.getElementById('comments-panel').classList.remove('open');
    commentToggle.classList.remove('active');
    commentToggle.setAttribute('aria-expanded', 'false');
    cancelCommentPlacement();
    for (const pin of document.querySelectorAll('.comment-pin')) pin.style.display = 'none';
  }
  document.body.classList.toggle('spec-open', mode === 'spec');
  document.body.classList.toggle('split-open', mode === 'side-by-side');
  document.querySelectorAll('#modes button').forEach(b => {
    b.classList.toggle('active', b.dataset.mode === mode);
  });
  const btnSpec = document.getElementById('btn-spec');
  if (btnSpec) {
    btnSpec.setAttribute('aria-expanded', String(mode === 'spec'));
    btnSpec.setAttribute('aria-pressed', String(mode === 'spec'));
  }

  const agentPanel = document.getElementById('agent-view');
  const partsPanel = document.getElementById('parts-view');
  const partControls = document.getElementById('part-controls');
  const specPanel = document.getElementById('spec-panel');
  const canvasEl = document.getElementById('canvas');
  const divider = document.getElementById('divider');
  const labelL = document.getElementById('label-left');
  const labelR = document.getElementById('label-right');
  const overlayPanel = document.getElementById('overlay-controls');
  const infoEl = document.getElementById('info');
  const pauseBtnEl = document.getElementById('pause-btn');
  const exportBtnEl = document.getElementById('export-gif-btn');

  // NB: these elements have `display: none` in CSS, so resetting to '' falls
  // through to the stylesheet rule and leaves them hidden. We must set an
  // explicit display value (block/flex) to show them.
  agentPanel.style.display = 'none';
  partsPanel.style.display = 'none';
  partControls.style.display = 'none';
  specPanel.style.display = 'none';
  canvasEl.style.display = 'block';
  divider.style.display = 'none';
  labelL.style.display = 'none';
  labelR.style.display = 'none';
  overlayPanel.style.display = 'none';
  infoEl.style.display = '';
  pauseBtnEl.style.display = '';
  exportBtnEl.style.display = '';

  splitMode = false;
  resize();

  if (mode === 'agent-view') {
    clearReviewMarkers();
    agentPanel.style.display = 'block';
    canvasEl.style.display = 'none';
    infoEl.style.display = 'none';
    pauseBtnEl.style.display = 'none';
    exportBtnEl.style.display = 'none';
    updateTopbarMetrics();
    return;
  }

  if (mode === 'parts') {
    clearReviewMarkers();
    partsPanel.style.display = 'block';
    canvasEl.style.display = 'none';
    infoEl.style.display = 'none';
    pauseBtnEl.style.display = 'none';
    exportBtnEl.style.display = 'none';
    updateTopbarMetrics();
    return;
  }

  const copyIdA = (REVIEW && REVIEW.change_receipt && REVIEW.change_receipt.candidate && REVIEW.change_receipt.candidate.revision_id)
    || (VIEWER_CONTEXT && VIEWER_CONTEXT.revision_id) || '';

  if (mode === 'single-a') {
    clearReviewMarkers();
    currentScene = sceneA_single;
    setPrimaryLabel(`${hasB ? 'Previous' : singleModelRole} · ${LABEL_A}`, { copyValue: copyIdA });
    if (hasParts && PARTS_MODEL === 'a') partControls.style.display = 'block';
  } else if (mode === 'single-b') {
    clearReviewMarkers();
    currentScene = sceneB_single;
    setPrimaryLabel(`Current · ${LABEL_B}`);
    if (hasParts && PARTS_MODEL === 'b') partControls.style.display = 'block';
  } else if (mode === 'side-by-side') {
    clearReviewMarkers();
    splitMode = true;
    divider.style.display = 'block';
    setPrimaryLabel('Previous · ' + LABEL_A);
    labelR.textContent = 'Current · ' + LABEL_B;
    labelR.title = 'Current · ' + LABEL_B;
    labelR.dataset.fullLabel = 'Current · ' + LABEL_B;
    labelR.style.display = 'block';
  } else if (mode === 'overlay') {
    clearReviewMarkers();
    currentScene = sceneOverlay;
    overlayPanel.style.display = 'block';
  } else if (mode === 'spec') {
    currentScene = sceneA_single;
    if (hasParts && PARTS_MODEL === 'a') partControls.style.display = 'block';
    specPanel.style.display = 'grid';
    setPrimaryLabel(`${hasB ? 'Previous' : singleModelRole} · ${LABEL_A}`, { copyValue: copyIdA });
    if (document.querySelector('#spec-panel .review-row.active')) {
      refreshActiveReviewMarkers();
    } else {
      selectFirstReviewRow();
    }
  }
  updateTopbarMetrics();
  syncOverlayPinTargetUI();
  updateSectionControlsUI();
  if (viewerReady) {
    syncSectionToScenes();
    renderReviewComments();
    publishViewerDebugState();
  }
}

// ---- Interactive stencil-capped Section/Cutaway ----
const SECTION_COPLANAR_EPS = 1e-3;
const SECTION_CAP_LOCAL_NORMAL = new THREE.Vector3(0, 0, 1);
const sectionCapMaterial = new THREE.MeshStandardMaterial({
  color: 0xd97706,
  metalness: 0.08,
  roughness: 0.65,
  side: THREE.FrontSide,
  polygonOffset: true,
  polygonOffsetFactor: -1,
  polygonOffsetUnits: -1,
  stencilWrite: true,
  stencilRef: 0,
  stencilFunc: THREE.NotEqualStencilFunc,
  stencilFail: THREE.ReplaceStencilOp,
  stencilZFail: THREE.ReplaceStencilOp,
  stencilZPass: THREE.ReplaceStencilOp,
});

function createSectionSceneEntry(scene, getModels, { stencilCap = true } = {}) {
  const plane = new THREE.Plane(new THREE.Vector3(-1, 0, 0), 0);
  const entry = {
    scene,
    getModels,
    stencilCap,
    plane,
    extraPlanes: new WeakMap(),
    stencilGroup: null,
    capMesh: null,
    stencilPairs: [],
    built: false,
  };
  if (stencilCap) {
    entry.stencilGroup = new THREE.Group();
    entry.stencilGroup.visible = false;
    entry.stencilGroup.userData.isSectionHelper = true;
    scene.add(entry.stencilGroup);
    entry.capMesh = new THREE.Mesh(new THREE.PlaneGeometry(1, 1), sectionCapMaterial);
    entry.capMesh.renderOrder = 2;
    entry.capMesh.visible = false;
    entry.capMesh.frustumCulled = false;
    entry.capMesh.userData.isSectionHelper = true;
    scene.add(entry.capMesh);
  }
  return entry;
}

const sectionScenes = [
  createSectionSceneEntry(sceneA_single, () => reviewModelA ? [reviewModelA] : [], { stencilCap: true }),
  createSectionSceneEntry(sceneB_single, () => reviewModelB ? [reviewModelB] : [], { stencilCap: true }),
  createSectionSceneEntry(sceneA_split, () => reviewSplitModelA ? [reviewSplitModelA] : [], { stencilCap: true }),
  createSectionSceneEntry(sceneB_split, () => reviewSplitModelB ? [reviewSplitModelB] : [], { stencilCap: true }),
  createSectionSceneEntry(sceneOverlay, () => [overlayModelA, overlayModelB].filter(Boolean), { stencilCap: false }),
];

function unionCadBounds(a, b) {
  if (!a) return b;
  if (!b) return a;
  return {
    x: [Math.min(a.x[0], b.x[0]), Math.max(a.x[1], b.x[1])],
    y: [Math.min(a.y[0], b.y[0]), Math.max(a.y[1], b.y[1])],
    z: [Math.min(a.z[0], b.z[0]), Math.max(a.z[1], b.z[1])],
  };
}

function activeCadBounds() {
  let bounds = null;
  if (hasB && (currentMode === 'overlay' || currentMode === 'side-by-side')) {
    bounds = unionCadBounds(
      reviewModelA?.userData?.cadBounds || reviewSplitModelA?.userData?.cadBounds || overlayModelA?.userData?.cadBounds,
      reviewModelB?.userData?.cadBounds || reviewSplitModelB?.userData?.cadBounds || overlayModelB?.userData?.cadBounds,
    );
  } else {
    const model = activeSceneModelForCamera();
    bounds = model?.userData?.cadBounds
      || reviewModelB?.userData?.cadBounds
      || reviewModelA?.userData?.cadBounds;
  }
  if (bounds) {
    return {
      x: [Number(bounds.x[0].toFixed(4)), Number(bounds.x[1].toFixed(4))],
      y: [Number(bounds.y[0].toFixed(4)), Number(bounds.y[1].toFixed(4))],
      z: [Number(bounds.z[0].toFixed(4)), Number(bounds.z[1].toFixed(4))],
    };
  }
  if (!combinedBox.isEmpty()) {
    return {
      x: [Number(combinedBox.min.x.toFixed(4)), Number(combinedBox.max.x.toFixed(4))],
      y: [Number((-combinedBox.max.z).toFixed(4)), Number((-combinedBox.min.z).toFixed(4))],
      z: [Number(combinedBox.min.y.toFixed(4)), Number(combinedBox.max.y.toFixed(4))],
    };
  }
  return { x: [-50, 50], y: [-50, 50], z: [-50, 50] };
}

function sectionWorldPlaneForModel(model, axis, offsetMm, flip, targetPlane = new THREE.Plane()) {
  const cadPoint = axis === 'x' ? [offsetMm, 0, 0] : (axis === 'y' ? [0, offsetMm, 0] : [0, 0, offsetMm]);
  const sign = flip ? 1 : -1;
  const cadNormal = axis === 'x' ? [sign, 0, 0] : (axis === 'y' ? [0, sign, 0] : [0, 0, sign]);
  const worldNormal = cadToYUp(cadNormal).normalize();
  const localPt = cadToYUp(cadPoint);
  let worldPoint = localPt;
  if (model) {
    model.updateWorldMatrix(true, false);
    worldPoint = model.localToWorld(localPt);
  }
  // Nudge the clipping plane by 1 µm into the clipped half-space so planar
  // CAD faces resting exactly on integer section coordinates (e.g. z = 0) do
  // not straddle the clipping plane and z-fight with the stencil cap.
  worldPoint = worldPoint.clone().addScaledVector(worldNormal, -SECTION_COPLANAR_EPS);
  targetPlane.setFromNormalAndCoplanarPoint(worldNormal, worldPoint);
  return { plane: targetPlane, worldPoint, worldNormal };
}

function activeSectionPlaneForModel(model) {
  if (!sectionState.enabled || !model) return null;
  return sectionWorldPlaneForModel(model, sectionState.axis, sectionState.offset_mm, sectionState.flip).plane;
}

function ensureSectionStencilHelpers(entry) {
  if (!entry.stencilCap || entry.built) return;
  const models = entry.getModels();
  if (!models.length) return;
  const backMat = new THREE.MeshBasicMaterial({
    depthWrite: false,
    depthTest: false,
    colorWrite: false,
    stencilWrite: true,
    stencilFunc: THREE.AlwaysStencilFunc,
    side: THREE.BackSide,
    stencilFail: THREE.IncrementWrapStencilOp,
    stencilZFail: THREE.IncrementWrapStencilOp,
    stencilZPass: THREE.IncrementWrapStencilOp,
    clippingPlanes: [entry.plane],
  });
  const frontMat = new THREE.MeshBasicMaterial({
    depthWrite: false,
    depthTest: false,
    colorWrite: false,
    stencilWrite: true,
    stencilFunc: THREE.AlwaysStencilFunc,
    side: THREE.FrontSide,
    stencilFail: THREE.DecrementWrapStencilOp,
    stencilZFail: THREE.DecrementWrapStencilOp,
    stencilZPass: THREE.DecrementWrapStencilOp,
    clippingPlanes: [entry.plane],
  });
  for (const model of models) {
    model.updateWorldMatrix(true, true);
    model.traverse(child => {
      if (!child.isMesh || !child.geometry || child.userData.isSectionHelper) return;
      const backMesh = new THREE.Mesh(child.geometry, backMat);
      backMesh.matrixAutoUpdate = false;
      backMesh.matrix.copy(child.matrixWorld);
      backMesh.renderOrder = 1;
      backMesh.frustumCulled = false;
      backMesh.userData.isSectionHelper = true;
      const frontMesh = new THREE.Mesh(child.geometry, frontMat);
      frontMesh.matrixAutoUpdate = false;
      frontMesh.matrix.copy(child.matrixWorld);
      frontMesh.renderOrder = 1;
      frontMesh.frustumCulled = false;
      frontMesh.userData.isSectionHelper = true;
      entry.stencilGroup.add(backMesh, frontMesh);
      entry.stencilPairs.push({ sourceMesh: child, backMesh, frontMesh });
    });
  }
  entry.built = true;
}

function applyClippingToModel(model, plane, enabled) {
  if (!model) return;
  model.traverse(child => {
    if (!child.isMesh || child.userData.isSectionHelper) return;
    const mats = [
      ...meshMaterials(child),
      ...(child.userData.originalMaterial ? (Array.isArray(child.userData.originalMaterial) ? child.userData.originalMaterial : [child.userData.originalMaterial]) : []),
      ...(child.userData.ghostMaterial ? (Array.isArray(child.userData.ghostMaterial) ? child.userData.ghostMaterial : [child.userData.ghostMaterial]) : []),
    ];
    const seen = new Set();
    for (const mat of mats) {
      if (!mat || seen.has(mat)) continue;
      seen.add(mat);
      mat.clippingPlanes = enabled ? [plane] : [];
      mat.clipShadows = true;
    }
  });
}

function syncSectionToScenes() {
  const size = combinedBox.isEmpty() ? new THREE.Vector3(100, 100, 100) : combinedBox.getSize(new THREE.Vector3());
  const capSize = Math.max(size.x, size.y, size.z, 20) * 4;
  for (const entry of sectionScenes) {
    const models = entry.getModels();
    if (!models.length) continue;
    if (sectionState.enabled) {
      ensureSectionStencilHelpers(entry);
    }
    if (entry.stencilCap) {
      const { worldPoint, worldNormal } = sectionWorldPlaneForModel(
        models[0],
        sectionState.axis,
        sectionState.offset_mm,
        sectionState.flip,
        entry.plane,
      );
      applyClippingToModel(models[0], entry.plane, sectionState.enabled);
      if (entry.stencilGroup) {
        entry.stencilGroup.visible = sectionState.enabled;
        for (const pair of entry.stencilPairs) {
          const vis = sectionState.enabled && objectIsVisible(pair.sourceMesh) && !meshIsGhosted(pair.sourceMesh);
          pair.backMesh.visible = vis;
          pair.frontMesh.visible = vis;
        }
      }
      if (entry.capMesh) {
        entry.capMesh.visible = sectionState.enabled;
        if (sectionState.enabled) {
          entry.capMesh.scale.set(capSize, capSize, 1);
          entry.capMesh.position.copy(worldPoint);
          entry.capMesh.quaternion.setFromUnitVectors(
            SECTION_CAP_LOCAL_NORMAL,
            worldNormal.clone().negate(),
          );
        }
      }
    } else {
      for (const model of models) {
        let modelPlane = entry.extraPlanes.get(model);
        if (!modelPlane) {
          modelPlane = new THREE.Plane();
          entry.extraPlanes.set(model, modelPlane);
        }
        sectionWorldPlaneForModel(model, sectionState.axis, sectionState.offset_mm, sectionState.flip, modelPlane);
        applyClippingToModel(model, modelPlane, sectionState.enabled);
      }
    }
  }
}

function updateSectionControlsUI() {
  const btn = document.getElementById('section-btn');
  const panel = document.getElementById('section-controls');
  const slider = document.getElementById('section-offset');
  const valueEl = document.getElementById('section-offset-value');
  const keptEl = document.getElementById('section-kept-label');
  const flipBtn = document.getElementById('section-flip-btn');
  if (!btn || !panel || !slider) return;

  const bounds = activeCadBounds();
  const [lo, hi] = bounds[sectionState.axis] || [-50, 50];
  const span = Math.max(hi - lo, 0.1);
  const pad = Math.min(span * 0.02, 1.0);
  const minVal = Number((lo - pad).toFixed(2));
  const maxVal = Number((hi + pad).toFixed(2));
  const stepVal = span < 10 ? 0.05 : (span < 100 ? 0.1 : 0.5);
  slider.min = String(minVal);
  slider.max = String(maxVal);
  slider.step = String(stepVal);

  const hasModel = Boolean(reviewModelA || reviewModelB);
  if (hasModel && !sectionState.offsetInitialized) {
    sectionState.offset_mm = Number(((lo + hi) / 2).toFixed(2));
    sectionState.offsetInitialized = true;
  }
  slider.value = String(sectionState.offset_mm);
  valueEl.textContent = `${Number(sectionState.offset_mm).toFixed(1)} mm`;
  const op = sectionState.flip ? '≥' : '≤';
  keptEl.textContent = `${sectionState.axis.toUpperCase()} ${op} ${Number(sectionState.offset_mm).toFixed(1)} mm`;

  const spatialAvailable = !['agent-view', 'parts'].includes(currentMode);
  const open = sectionState.enabled && spatialAvailable;
  btn.setAttribute('aria-pressed', String(sectionState.enabled));
  btn.setAttribute('aria-expanded', String(open));
  panel.classList.toggle('open', open);
  flipBtn.setAttribute('aria-pressed', String(sectionState.flip));
  for (const axBtn of panel.querySelectorAll('[data-section-axis]')) {
    const active = axBtn.dataset.sectionAxis === sectionState.axis;
    axBtn.classList.toggle('active', active);
    axBtn.setAttribute('aria-pressed', String(active));
  }
  updateTopbarMetrics();
}

function setSectionState(next = {}, { replace = false } = {}) {
  if (!next || typeof next !== 'object') return;
  const prevAxis = sectionState.axis;
  if (replace) {
    const nextEnabled = typeof next.enabled === 'boolean'
      ? next.enabled
      : Boolean(next.axis !== undefined || next.offset_mm !== undefined || next.flip !== undefined);
    if (!nextEnabled) {
      sectionState.enabled = false;
      sectionState.axis = 'x';
      sectionState.flip = false;
      sectionState.offsetInitialized = false;
    } else {
      sectionState.enabled = true;
      sectionState.axis = (typeof next.axis === 'string' && ['x', 'y', 'z'].includes(next.axis.toLowerCase()))
        ? next.axis.toLowerCase()
        : 'x';
      sectionState.flip = typeof next.flip === 'boolean' ? next.flip : false;
      if (typeof next.offset_mm === 'number' && Number.isFinite(next.offset_mm)) {
        sectionState.offset_mm = next.offset_mm;
        sectionState.offsetInitialized = true;
      } else {
        sectionState.offsetInitialized = false;
      }
    }
  } else {
    if (typeof next.axis === 'string' && ['x', 'y', 'z'].includes(next.axis.toLowerCase())) {
      sectionState.axis = next.axis.toLowerCase();
    }
    if (typeof next.flip === 'boolean') {
      sectionState.flip = next.flip;
    }
    if (typeof next.offset_mm === 'number' && Number.isFinite(next.offset_mm)) {
      sectionState.offset_mm = next.offset_mm;
      sectionState.offsetInitialized = true;
    } else if (next.axis && next.axis.toLowerCase() !== prevAxis && next.offset_mm === undefined) {
      const [lo, hi] = activeCadBounds()[sectionState.axis] || [-50, 50];
      sectionState.offset_mm = Number(((lo + hi) / 2).toFixed(2));
      sectionState.offsetInitialized = true;
    }
    if (typeof next.enabled === 'boolean') {
      sectionState.enabled = next.enabled;
      if (!next.enabled && next.offset_mm === undefined) {
        sectionState.offsetInitialized = false;
      }
    }
  }
  const hasModel = Boolean(reviewModelA || reviewModelB);
  if (sectionState.enabled && hasModel && !sectionState.offsetInitialized) {
    const [lo, hi] = activeCadBounds()[sectionState.axis] || [-50, 50];
    sectionState.offset_mm = Number(((lo + hi) / 2).toFixed(2));
    sectionState.offsetInitialized = true;
  }
  updateSectionControlsUI();
  syncSectionToScenes();
  publishViewerDebugState();
}

document.getElementById('section-btn')?.addEventListener('click', () => {
  if (sectionState.enabled) {
    setSectionState({ enabled: false });
  } else {
    setAutoRotate(false);
    setSectionState({ enabled: true });
  }
});
document.getElementById('section-close-btn')?.addEventListener('click', () => {
  setSectionState({ enabled: false });
});
document.getElementById('section-reset-btn')?.addEventListener('click', () => {
  const [lo, hi] = activeCadBounds()[sectionState.axis] || [-50, 50];
  setSectionState({
    enabled: true,
    offset_mm: Number(((lo + hi) / 2).toFixed(2)),
    flip: false,
  });
});
document.getElementById('section-flip-btn')?.addEventListener('click', () => {
  setSectionState({ enabled: true, flip: !sectionState.flip });
});
document.getElementById('section-offset')?.addEventListener('input', e => {
  const val = Number(e.target.value);
  if (Number.isFinite(val)) {
    setSectionState({ enabled: true, offset_mm: val });
  }
});
for (const axBtn of document.querySelectorAll('#section-controls [data-section-axis]')) {
  axBtn.addEventListener('click', () => {
    setSectionState({ enabled: true, axis: axBtn.dataset.sectionAxis });
  });
}

// Overlay mode UI wiring
document.getElementById('opacity-a').addEventListener('input', e => {
  tintA.opacity = e.target.value / 100;
  if (currentMode === 'overlay') {
    syncOverlayPinTargetUI();
    updateCommentPins();
  }
});
document.getElementById('opacity-b').addEventListener('input', e => {
  tintB.opacity = e.target.value / 100;
  if (currentMode === 'overlay') {
    syncOverlayPinTargetUI();
    updateCommentPins();
  }
});
document.getElementById('visible-a').addEventListener('change', e => {
  if (overlayModelA) overlayModelA.visible = e.target.checked;
  if (currentMode === 'overlay') {
    syncOverlayPinTargetUI();
    updateCommentPins();
  }
});
document.getElementById('visible-b').addEventListener('change', e => {
  if (overlayModelB) overlayModelB.visible = e.target.checked;
  if (currentMode === 'overlay') {
    syncOverlayPinTargetUI();
    updateCommentPins();
  }
});

// Pause/play
const pauseBtn = document.getElementById('pause-btn');
function setAutoRotate(enabled) {
  controls.autoRotate = enabled;
  if (!enabled && controls.enableDamping) {
    // Flush OrbitControls' residual spherical delta. Otherwise damping keeps
    // moving the shared camera for a few frames after pause, which makes an
    // immediate A/B toggle look like it changed orientation.
    controls.enableDamping = false;
    controls.update();
    controls.enableDamping = true;
  }
  pauseBtn.innerHTML = controls.autoRotate ? '&#9646;&#9646;' : '&#9654;';
}
function pauseAutoRotate() {
  setAutoRotate(false);
}
pauseBtn.addEventListener('click', () => {
  setAutoRotate(!controls.autoRotate);
});
controls.addEventListener('start', pauseAutoRotate);

function setPanMode(enabled) {
  controls.mouseButtons.LEFT = enabled ? THREE.MOUSE.PAN : THREE.MOUSE.ROTATE;
  controls.touches.ONE = enabled ? THREE.TOUCH.PAN : THREE.TOUCH.ROTATE;
  canvas.classList.toggle('pan-mode', enabled);
  document.getElementById('pan-btn').setAttribute('aria-pressed', String(enabled));
  document.getElementById('info').textContent = enabled
    ? 'drag to pan · Shift + drag to orbit · scroll to zoom'
    : 'drag to orbit · Shift + drag to pan · scroll to zoom';
}
document.getElementById('pan-btn').addEventListener('click', () => {
  setPanMode(controls.mouseButtons.LEFT !== THREE.MOUSE.PAN);
});
document.getElementById('fit-view-btn').addEventListener('click', fitVisibleModels);

// Render one frame to the canvas. Shared between the rAF loop and the GIF
// export, so split-viewport rendering stays consistent.
function renderFrame() {
  renderer.setScissorTest(splitMode);
  const w = renderer.domElement.clientWidth;
  const h = renderer.domElement.clientHeight;
  if (splitMode) {
    const halfW = Math.floor(w / 2);
    camera.aspect = halfW / h;
    camera.updateProjectionMatrix();
    renderer.setViewport(0, 0, halfW, h);
    renderer.setScissor(0, 0, halfW, h);
    renderer.render(sceneA_split, camera);
    renderer.setViewport(halfW, 0, w - halfW, h);
    renderer.setScissor(halfW, 0, w - halfW, h);
    renderer.render(sceneB_split, camera);
  } else {
    camera.aspect = w / h;
    camera.updateProjectionMatrix();
    renderer.setViewport(0, 0, w, h);
    renderer.render(currentScene, camera);
  }
}

// Animate — handles both split viewport and single viewport
function animate() {
  requestAnimationFrame(animate);
  controls.update();

  if (currentMode === 'agent-view' || currentMode === 'parts') { return; }  // nothing to render

  renderFrame();
  updateCommentPins();
}

// Export current 3D view as a GIF. Captures whatever mode is active —
// single-A, single-B, side-by-side, or overlay — by running a controlled
// 360° azimuth sweep and watermarking each frame.
const exportBtn = document.getElementById('export-gif-btn');
const progressDiv = document.getElementById('export-progress');
const progressPct = document.getElementById('export-progress-pct');

// Cache the worker source as a same-origin blob URL — required because
// file:// pages have origin "null" and can't construct a Worker pointing
// at a cross-origin script directly. fetch() succeeds (jsdelivr sends
// CORS headers); the blob URL we create from the source is same-origin.
let cachedWorkerUrl = null;
async function getGifWorkerUrl() {
  if (cachedWorkerUrl) return cachedWorkerUrl;
  const src = await fetch('https://cdn.jsdelivr.net/npm/gif.js@0.2.0/dist/gif.worker.js').then(r => r.text());
  cachedWorkerUrl = URL.createObjectURL(new Blob([src], { type: 'application/javascript' }));
  return cachedWorkerUrl;
}

async function exportGif() {
  exportBtn.disabled = true;
  progressDiv.style.display = 'block';
  progressPct.textContent = 'preparing…';

  const workerUrl = await getGifWorkerUrl();

  const wasRotating = controls.autoRotate;
  setAutoRotate(false);

  const startPosition = camera.position.clone();
  const startTarget = controls.target.clone();
  const offset = camera.position.clone().sub(controls.target);
  const radius = offset.length();
  const startAzimuth = Math.atan2(offset.x, offset.z);
  const elevation = Math.asin(offset.y / radius);

  // Downsample to a bounded edge so file size stays sane. The live canvas
  // can be 2000+px on high-DPI displays — a raw capture produces 10+MB GIFs.
  const maxEdge = 720;
  const srcW = renderer.domElement.width;
  const srcH = renderer.domElement.height;
  const scale = Math.min(1, maxEdge / Math.max(srcW, srcH));
  const w = Math.max(1, Math.round(srcW * scale));
  const h = Math.max(1, Math.round(srcH * scale));
  const wmCanvas = document.createElement('canvas');
  wmCanvas.width = w;
  wmCanvas.height = h;
  const wmCtx = wmCanvas.getContext('2d', { willReadFrequently: true });

  const gif = new GIF({
    workers: 2,
    quality: 10,
    width: w,
    height: h,
    workerScript: workerUrl,
  });

  const totalFrames = 60;
  for (let i = 0; i < totalFrames; i++) {
    const az = startAzimuth + (i / totalFrames) * Math.PI * 2;
    camera.position.set(
      startTarget.x + radius * Math.cos(elevation) * Math.sin(az),
      startTarget.y + radius * Math.sin(elevation),
      startTarget.z + radius * Math.cos(elevation) * Math.cos(az),
    );
    camera.lookAt(startTarget);
    renderFrame();

    wmCtx.drawImage(renderer.domElement, 0, 0, w, h);
    wmCtx.fillStyle = 'rgba(30, 30, 30, 0.7)';
    wmCtx.font = '14px monospace';
    wmCtx.textAlign = 'right';
    wmCtx.textBaseline = 'bottom';
    wmCtx.fillText('agentcad.dev', w - 10, h - 10);

    gif.addFrame(wmCanvas, { copy: true, delay: 50 });
    progressPct.textContent = `capturing ${Math.round(((i + 1) / totalFrames) * 100)}%`;
    await new Promise(r => setTimeout(r, 0));
  }

  gif.on('progress', p => {
    progressPct.textContent = `encoding ${Math.round(p * 100)}%`;
  });
  gif.on('finished', blob => {
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = 'agentcad-export.gif';
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);

    camera.position.copy(startPosition);
    controls.target.copy(startTarget);
    camera.lookAt(startTarget);
    setAutoRotate(wasRotating);
    exportBtn.disabled = false;
    progressDiv.style.display = 'none';
  });
  gif.render();
}

exportBtn.addEventListener('click', exportGif);

animate();

// Start in the default mode
setMode(DEFAULT_MODE);
setupReviewComments();
</script>
</body>
</html>
"""


def _error(message):
    click.echo(json.dumps({
        "command": "view",
        "status": "error",
        "message": message,
    }))
    sys.exit(1)


def _open_browser(url):
    """Single seam for opening the viewer in a browser. Tests stub this
    (or the autouse fixture stubs `webbrowser.open` directly)."""
    return webbrowser.open(url)


def _match_parts_to_solids(shape, recorded_parts):
    """Best-effort 1-to-1 match of recorded meta.json parts to STEP solids by bbox+volume.

    Used only when a recorded version's named output.glb does not exist yet
    (for example after `run --no-view`) so regenerated GLBs still carry stable
    part node names and colors for Part controls. Returns None unless every part
    matches a unique solid unambiguously.
    """
    if not recorded_parts:
        return None
    try:
        from OCP.Bnd import Bnd_Box
        from OCP.BRepBndLib import BRepBndLib
        from OCP.BRepGProp import BRepGProp
        from OCP.GProp import GProp_GProps
        from OCP.TopAbs import TopAbs_SOLID
        from OCP.TopExp import TopExp_Explorer
        from OCP.TopoDS import TopoDS
    except Exception:
        return None

    solids = []
    exp = TopExp_Explorer(shape, TopAbs_SOLID)
    while exp.More():
        solid = TopoDS.Solid_s(exp.Current())
        box = Bnd_Box()
        try:
            BRepBndLib.AddOptimal_s(solid, box, True, False)
        except Exception:
            BRepBndLib.Add_s(solid, box)
        if box.IsVoid():
            return None
        xmin, ymin, zmin, xmax, ymax, zmax = box.Get()
        props = GProp_GProps()
        BRepGProp.VolumeProperties_s(solid, props)
        solids.append({
            "shape": solid,
            "bbox": (xmin, xmax, ymin, ymax, zmin, zmax),
            "volume": float(props.Mass()),
        })
        exp.Next()

    if len(solids) != len(recorded_parts):
        return None

    used = set()
    matched = []
    for part in recorded_parts:
        metrics = part.get("metrics") or {}
        bb = metrics.get("bounding_box") or {}
        vol = metrics.get("volume")
        if not all(k in bb and len(bb[k]) == 2 for k in ("x", "y", "z")) or vol is None:
            return None
        target_bb = (bb["x"][0], bb["x"][1], bb["y"][0], bb["y"][1], bb["z"][0], bb["z"][1])
        candidates = []
        for idx, item in enumerate(solids):
            if idx in used:
                continue
            if (
                all(abs(a - b) <= 0.05 for a, b in zip(item["bbox"], target_bb))
                and abs(item["volume"] - float(vol)) <= max(0.5, abs(float(vol)) * 1e-3)
            ):
                candidates.append(idx)
        if len(candidates) != 1:
            return None
        chosen = candidates[0]
        used.add(chosen)
        matched.append({
            "id": part.get("id"),
            "name": part.get("name"),
            "color": part.get("color"),
            "topo_shape": solids[chosen]["shape"],
        })
    return matched


def _resolve_to_glb(file_str):
    """Resolve a file path to a GLB, auto-converting STEP if needed."""
    glb_path, _shape, err = _resolve_to_glb_and_shape(file_str, need_shape=False)
    return glb_path, err


def _resolve_to_glb_and_shape(file_str, *, need_shape=True):
    """Resolve a file path to (glb_path, topods_shape_or_none, error).

    TopoDS_Shape is returned for STEP/BREP inputs when `need_shape=True` (or when
    exporting a fresh GLB). Recorded project versions with an existing, up-to-date
    named `output.glb` reuse that GLB directly so per-part node names and colors
    for Part controls are never overwritten.
    """
    file_path = Path(file_str).resolve()
    if not file_path.exists():
        return None, None, f"File '{file_str}' not found"

    suffix = file_path.suffix.lower()
    if suffix not in (".glb", ".step", ".stp", ".brep"):
        return None, None, f"Unsupported format '{suffix}'. Use .glb, .step, or .brep"

    if suffix in (".step", ".stp", ".brep"):
        from agentcad.canonical_viewer import resolve_recorded_version_assets
        from agentcad.export import export_glb
        from agentcad.step_io import load_cad_shape

        recorded = None
        try:
            recorded = resolve_recorded_version_assets(get_project(), file_path)
        except Exception:
            recorded = None

        is_recorded_output = bool(
            recorded is not None
            and file_path == (recorded["version_dir"] / "output.step").resolve()
        )
        recorded_glb = recorded.get("glb") if is_recorded_output else None
        if (
            recorded_glb is not None
            and recorded_glb.is_file()
            and recorded_glb.stat().st_size > 0
            and recorded_glb.stat().st_mtime >= file_path.stat().st_mtime - 1e-3
        ):
            shape = None
            if need_shape:
                try:
                    shape = load_cad_shape(file_path)
                except ValueError as exc:
                    return None, None, str(exc)
            return recorded_glb, shape, None

        try:
            shape = load_cad_shape(file_path)
        except ValueError as exc:
            # load_cad_shape raises with an agent-actionable message; surface
            # it as a clean error string so the command's JSON envelope picks
            # it up instead of a Python traceback escaping to stderr.
            return None, None, str(exc)
        glb_path = derived_dir("view", file_path) / (file_path.stem + ".glb")
        if get_project().configured:
            glb_path = get_project().artifact_path(glb_path)
        matched_parts = (
            _match_parts_to_solids(shape, recorded.get("parts"))
            if is_recorded_output and recorded and recorded.get("parts")
            else None
        )
        export_glb(shape, str(glb_path), parts=matched_parts)
        return glb_path, shape, None

    return file_path, None, None


def _embed_data_uri(path):
    """Read a binary file and return it as a base64 data URI. Empty if path is None."""
    if path is None:
        return ""
    data = Path(path).read_bytes()
    b64 = base64.b64encode(data).decode("ascii")
    mime = "image/png" if str(path).endswith(".png") else "application/octet-stream"
    return f"data:{mime};base64,{b64}"


def _diff_name_parts(glb_a, glb_b):
    """Pick readable identifiers, disambiguating collisions."""
    if glb_a.stem != glb_b.stem:
        return glb_a.stem, glb_b.stem
    return f"{glb_a.parent.name}_{glb_a.stem}", f"{glb_b.parent.name}_{glb_b.stem}"


def _diff_display_labels(path_a, path_b):
    """Keep distinct basenames short and disambiguate repeated output names."""
    path_a = Path(path_a)
    path_b = Path(path_b)
    if path_a.name != path_b.name:
        return path_a.name, path_b.name
    return (
        f"{path_a.parent.name}/{path_a.name}",
        f"{path_b.parent.name}/{path_b.name}",
    )


def _render_unified(
    out_html_path,
    glb_a,
    glb_b=None,
    label_a=None,
    label_b=None,
    default_mode="single-a",
    preview_png=None,
    diff_side_png=None,
    diff_overlay_png=None,
    diff_volume_png=None,
    parts=None,
    parts_model="a",
    part_changes=None,
    groups=None,
    review=None,
    part_review=None,
    viewer_context=None,
    viewer_config=None,
    previous_parts=None,
):
    """Write a unified viewer HTML embedding the given artifacts.

    Any optional arg left None is simply absent in the output; the viewer's
    mode toggle will grey out the buttons that depend on missing data.
    """
    parts_payload = [
        {k: p[k] for k in ("id", "id_source", "name", "color", "part_of", "connection") if k in p}
        for p in (parts or [])
    ]
    groups_payload = [
        {k: g[k] for k in ("id", "name", "color", "part_ids") if k in g}
        for g in (groups or [])
    ]
    from agentcad.project_viewer_page import FAVICON_DATA_URI

    replacements = {
        "__FAVICON_URL__": FAVICON_DATA_URI,
        "__MODEL_A_URL__": _embed_data_uri(glb_a),
        "__MODEL_B_URL__": _embed_data_uri(glb_b),
        "__LABEL_A__": label_a or (glb_a.name if glb_a else ""),
        "__LABEL_B__": label_b or (glb_b.name if glb_b else ""),
        "__PREVIEW_PNG_URL__": _embed_data_uri(preview_png),
        "__DIFF_SIDE_PNG_URL__": _embed_data_uri(diff_side_png),
        "__DIFF_OVERLAY_PNG_URL__": _embed_data_uri(diff_overlay_png),
        "__DIFF_VOLUME_PNG_URL__": _embed_data_uri(diff_volume_png),
        "__DEFAULT_MODE__": default_mode,
        "__PARTS_MODEL__": parts_model,
        "__PARTS_JSON__": json.dumps(parts_payload),
        "__PART_CHANGES_JSON__": json.dumps(part_changes) if part_changes else "null",
        "__GROUPS_JSON__": json.dumps(groups_payload),
        "__REVIEW_JSON__": json.dumps(review).replace("</", "<\\/") if review else "null",
        "__PART_REVIEW_JSON__": json.dumps(part_review) if part_review else "null",
        "__VIEWER_CONTEXT_JSON__": json.dumps(viewer_context or {}),
        "__VIEWER_CONFIG_JSON__": json.dumps(viewer_config).replace("</", "<\\/") if viewer_config else "null",
        "__COMMENT_PARTS_JSON__": json.dumps([
            {k: p[k] for k in ("id", "name") if k in p} for p in (previous_parts or [])
        ]),
    }
    html = _HTML_UNIFIED
    for k, v in replacements.items():
        html = html.replace(k, v)
    Path(out_html_path).write_text(html, encoding="utf-8")


def _render_single(
    glb_path,
    *,
    review=None,
    label=None,
    parts=None,
    groups=None,
    preview_png=None,
    diff_side_png=None,
    diff_overlay_png=None,
    diff_volume_png=None,
    viewer_context=None,
    viewer_config=None,
):
    """Write single-model viewer HTML. Returns (html_path, url)."""
    html_path = derived_dir("view", glb_path) / f"{glb_path.stem}_viewer.html"
    resolved_label = label or (
        review["change_receipt"]["candidate"]["revision_id"]
        if review and review.get("change_receipt") else glb_path.name
    )
    _render_unified(
        html_path,
        glb_a=glb_path,
        label_a=resolved_label,
        default_mode="spec" if review else "single-a",
        preview_png=preview_png,
        diff_side_png=diff_side_png,
        diff_overlay_png=diff_overlay_png,
        diff_volume_png=diff_volume_png,
        parts=parts,
        groups=groups,
        review=review,
        viewer_context=viewer_context,
        viewer_config=viewer_config,
    )
    return html_path, html_path.as_uri()


def _render_diff(
    glb_a,
    glb_b,
    overlay=False,
    out_dir=None,
    review=None,
    diff_side_png=None,
    diff_overlay_png=None,
    diff_volume_png=None,
    parts=None,
    groups=None,
    previous_parts=None,
    part_changes=None,
    viewer_context=None,
    viewer_config=None,
    label_a=None,
    label_b=None,
):
    """Write diff viewer HTML (with side-by-side or overlay as default).

    Returns (html_path, url, mode).
    """
    mode = "spec" if review else ("overlay" if overlay else "side-by-side")
    name_a, name_b = _diff_name_parts(glb_a, glb_b)
    default_a, default_b = _diff_display_labels(glb_a, glb_b)
    resolved_label_a = label_a or default_a
    resolved_label_b = label_b or default_b
    if (
        part_changes is None
        and previous_parts is not None
        and parts is not None
        and (previous_parts or parts)
    ):
        from agentcad.commands.run import _part_change_summary

        part_changes = _part_change_summary(previous_parts, parts, resolved_label_a)
    target_dir = out_dir if out_dir is not None else glb_a.parent
    html_path = target_dir / f"diff_{name_a}_{name_b}.html"
    _render_unified(
        html_path,
        glb_a=glb_a,
        glb_b=glb_b,
        label_a=resolved_label_a,
        label_b=resolved_label_b,
        default_mode=mode,
        diff_side_png=diff_side_png,
        diff_overlay_png=diff_overlay_png,
        diff_volume_png=diff_volume_png,
        parts=parts,
        parts_model="b",
        part_changes=part_changes,
        groups=groups,
        review=review,
        viewer_context=viewer_context,
        viewer_config=viewer_config,
        previous_parts=previous_parts,
    )
    return html_path, html_path.as_uri(), mode


def _diff_png_path(glb_a, glb_b, out_dir):
    label_a, label_b = _diff_name_parts(glb_a, glb_b)
    return out_dir / f"diff_{label_a}_{label_b}.png"


def _render_diff_png(shape_a, shape_b, glb_a, glb_b, out_dir):
    """Render the four-view side-by-side comparison next to the diff HTML."""
    from agentcad.render import render_diff_side_by_side

    png_path = _diff_png_path(glb_a, glb_b, out_dir)
    label_a, label_b = _diff_display_labels(glb_a, glb_b)
    source_views = render_diff_side_by_side(
        shape_a, shape_b, label_a, label_b, png_path
    )
    return png_path, source_views


def _render_diff_overlay_png(
    shape_a,
    shape_b,
    glb_a,
    glb_b,
    out_dir,
    *,
    source_views=None,
):
    """Render the four-view semantic difference map next to the diff HTML."""
    from agentcad.render import render_diff_overlay

    name_a, name_b = _diff_name_parts(glb_a, glb_b)
    label_a, label_b = _diff_display_labels(glb_a, glb_b)
    png_path = out_dir / f"diff_{name_a}_{name_b}_overlay.png"
    comparison = render_diff_overlay(
        shape_a,
        shape_b,
        label_a,
        label_b,
        png_path,
        source_views=source_views,
    )
    return png_path, comparison


def _render_solid_comparison_artifacts(
    solid_comparison,
    glb_a,
    glb_b,
    out_dir,
):
    """Write colored source-frame Boolean comparison artifacts."""
    from agentcad.solid_compare import write_solid_comparison_artifacts

    label_a, label_b = _diff_name_parts(glb_a, glb_b)
    base = out_dir / f"diff_{label_a}_{label_b}_volume"
    glb_path = base.with_suffix(".glb")
    png_path = base.with_suffix(".png")
    try:
        written = write_solid_comparison_artifacts(
            solid_comparison,
            glb_path,
            png_path,
        )
    except Exception:
        # Numeric comparison remains authoritative if rendering/export fails.
        return None, None
    if not written:
        return None, None
    return glb_path, png_path


def _review_error(message):
    return (
        f"{message} Review mode requires a STEP/STP source model (or BREP) so "
        "agentcad can measure B-rep geometry."
    )


def _load_spec_json(spec_file):
    try:
        data = json.loads(Path(spec_file).read_text())
    except FileNotFoundError:
        return None, f"Spec file '{spec_file}' not found"
    except json.JSONDecodeError as exc:
        return None, f"Spec file '{spec_file}' is not valid JSON: {exc.msg}"

    from agentcad.commands.check_spec import _validate_spec

    errors = _validate_spec(data)
    if errors:
        return None, "Spec file does not match check-spec schema: " + "; ".join(errors)
    return data, None


def _build_review_payload(file_str, *, include_measure=False, spec_file=None, include_validation=False):
    if not include_measure and spec_file is None and not include_validation:
        return None, None

    file_path = Path(file_str).resolve()
    if not file_path.exists():
        return None, f"File '{file_str}' not found"
    if file_path.suffix.lower() not in (".step", ".stp", ".brep"):
        return None, _review_error(f"Unsupported review input '{file_path.suffix}'.")

    from agentcad import file_detect
    from agentcad.commands.measure import measure_tier0_payload, validity_from_metrics

    detection = file_detect.detect_file_type(file_path)
    if detection["category"] != file_detect.TIER0_BREP:
        return None, _review_error(
            f"Could not measure '{file_str}' for viewer review."
        )

    spec = None
    if spec_file is not None:
        spec, err = _load_spec_json(spec_file)
        if err:
            return None, err

    from agentcad.commands.check_spec import (
        _declared_probe_boxes,
        _needs_precise_cylinders,
    )

    try:
        measurement = measure_tier0_payload(
            str(file_path),
            detection,
            with_features=False,
            precise_cylinders=(
                _needs_precise_cylinders(spec) if spec is not None else False
            ),
            probe_boxes=(
                _declared_probe_boxes(spec) if spec is not None else None
            ),
        )
    except Exception as exc:
        return None, f"Could not measure '{file_str}' for viewer review: {exc}"

    review = {"measure": measurement}
    if include_validation:
        from agentcad.step_io import load_cad_shape
        from agentcad.validation_guidance import validation_markers
        review["validation"] = measurement["validation"]
        review["validation_markers"] = validation_markers(load_cad_shape(file_path), measurement["validation"])

    if spec is not None:
        from agentcad.commands.check_spec import check_measurement_against_spec

        check = check_measurement_against_spec(measurement, spec)
        if include_validation:
            review["validation"] = measurement["validation"]
        check.update({
            "command": "check-spec",
            "status": "success",
            "file": str(file_path),
            "spec_file": str(Path(spec_file).resolve()),
            "validity": validity_from_metrics(measurement["metrics"]),
            "metrics": measurement["metrics"],
            "next_actions": [
                "revise the CAD so each missing or failed feature matches the spec",
                f"agentcad check-spec {file_path} {Path(spec_file).resolve()}",
            ] if not check["passed"] else [
                "record this check-spec result with the completed model",
                f"agentcad measure {file_path}",
            ],
        })
        review["check_spec"] = check

    return review, None


@click.command()
@click.argument("file")
@click.argument("file_b", required=False)
@click.option("--overlay", is_flag=True, default=False, help="Tinted overlay mode (single viewport, red/green).")
@click.option("--validation", "with_validation", is_flag=True,
              help="Show validation failures in red with repair guidance (one STEP/BREP file).")
@click.option(
    "--measure",
    "with_measure",
    is_flag=True,
    default=False,
    help="Embed measurement review data in the viewer's Spec check mode.",
)
@click.option(
    "--spec",
    "spec_file",
    help="Run check-spec with this JSON spec and open the viewer in Spec check mode.",
)
@click.option(
    "--mode",
    "viewer_mode",
    type=click.Choice(["single-a", "single-b", "side-by-side", "overlay", "agent-view", "parts", "spec"]),
    default=None,
    help="Initial viewer mode override.",
)
@click.option(
    "--camera",
    "camera_preset",
    type=click.Choice(["iso", "top", "bottom", "front", "back", "left", "right", "lower_iso"]),
    default=None,
    help="Initial camera preset.",
)
@click.option("--isolate", "isolate_ids", multiple=True, help="Part id to isolate in the viewer.")
@click.option("--hide", "hide_ids", multiple=True, help="Part id to hide in the viewer.")
@click.option("--focus", "focus_id", default=None, help="Part id to focus the camera on.")
@click.option("--isolate-group", "isolate_group_ids", multiple=True, help="Group id to isolate in the viewer.")
@click.option("--hide-group", "hide_group_ids", multiple=True, help="Group id to hide in the viewer.")
@click.option("--focus-group", "focus_group_id", default=None, help="Group id to focus the camera on.")
@click.option("--ghost-rest/--no-ghost-rest", default=None, help="Make non-selected parts transparent.")
@click.option("--comments-open/--comments-closed", default=None, help="Open or close the comments panel.")
@click.option("--spec-open/--spec-closed", default=None, help="Open or close the spec/validation panel.")
@click.option(
    "--section",
    "section_spec",
    default=None,
    help="Initial cutaway plane: X|Y|Z[=OFFSET_MM] (default midpoint), '-x=5' to flip, or 'off'.",
)
@click.option("--section-flip/--no-section-flip", default=None, help="Flip the kept side of the interactive section plane.")
@click.option("--label", "handoff_label", default=None, help="Short handoff banner label.")
@click.option("--note", "handoff_note", default=None, help="Human-facing note explaining what to inspect.")
@click.option("--entity-id", "entity_ids", multiple=True, help="Selected geometry entity ID to carry into handoff context.")
@click.option("--config-json", default=None, help="Declarative ViewerConfig JSON object.")
@click.option("--open/--no-open", "open_browser", default=True, help="Open or reuse the live browser tab.")
@project_options
def view(
    file,
    file_b,
    overlay,
    with_measure,
    spec_file,
    with_validation=False,
    viewer_mode=None,
    camera_preset=None,
    isolate_ids=(),
    hide_ids=(),
    focus_id=None,
    isolate_group_ids=(),
    hide_group_ids=(),
    focus_group_id=None,
    ghost_rest=None,
    comments_open=None,
    spec_open=None,
    section_spec=None,
    section_flip=None,
    handoff_label=None,
    handoff_note=None,
    entity_ids=(),
    config_json=None,
    open_browser=True,
):
    """Open a GLB, STEP, or retained revision in the canonical live viewer.

    Routes through the local loopback HTTP viewer service with persistent
    review comments enabled, automatically initializing a project manifest
    when run in an uninitialized directory.

    With one file: single-model viewer (enriched with recorded parts/preview
    when the file belongs to a project version).
    With two files: diff view (side-by-side by default, or --overlay for tinted overlay).
    A retained revision opens its diagnostic geometry and pinned check receipt.
    """
    from agentcad.viewer_config import build_viewer_config

    try:
        viewer_config = build_viewer_config(
            config_json=config_json,
            mode=viewer_mode,
            camera_preset=camera_preset,
            isolate_ids=isolate_ids,
            hide_ids=hide_ids,
            focus_id=focus_id,
            isolate_group_ids=isolate_group_ids,
            hide_group_ids=hide_group_ids,
            focus_group_id=focus_group_id,
            ghost_rest=ghost_rest,
            comments_open=comments_open,
            spec_open=spec_open,
            section_spec=section_spec,
            section_flip=section_flip,
            label=handoff_label,
            note=handoff_note,
            entity_ids=entity_ids,
        )
    except ValueError as exc:
        _error(str(exc))

    selected_entity_ids = (
        list((viewer_config.get("handoff") or {}).get("selected_entity_ids") or [])
        if viewer_config
        else []
    )
    retained_review = None
    revision_id = None
    if file.startswith("r_") and not Path(file).exists():
        if file_b or spec_file or overlay:
            _error("Open a retained revision alone; its requirements are already pinned.")
        from agentcad.canonical_viewer import viewer_capabilities, viewer_handoff_context
        from agentcad.change_store import ChangeStore
        layout = get_project()
        store = ChangeStore(layout.build_root)
        revision_id = file
        if not with_measure and not with_validation:
            try:
                from agentcad.working_viewer import prepare, reference, set_revision_viewer_config
                item = prepare(store.root, revision_id, ensure_live_url=True)
                if item is None:
                    _error("This revision has no renderable geometry. Inspect its retained source and diagnostics; no older model was substituted.")
                set_revision_viewer_config(store.root, revision_id, viewer_config)
                project = reference(
                    store.root,
                    revision_id,
                    open_browser=open_browser,
                    pinned=True,
                    ensure_live=True,
                )
                html = store.root / item["html"]
                canonical_url = project.get("url") or html.as_uri()
                retained_response = {
                    "command": "view",
                    "status": "success",
                    "mode": "checks",
                    "url": canonical_url,
                    "snapshot_url": html.as_uri(),
                    "snapshot": str(html),
                    "model": str(html.parent / "output.glb"),
                    "project_viewer": project,
                    "viewer_capabilities": viewer_capabilities(project, has_review=True),
                    "context": viewer_handoff_context(
                        layout,
                        revision_id=revision_id,
                        label=item.get("label"),
                        selected_ids=selected_entity_ids or None,
                    ),
                    "revision_id": revision_id,
                    "receipt": store.read_checks(revision_id)["receipt_path"],
                    "review": True,
                    "current_advanced": False,
                }
                if viewer_config is not None:
                    retained_response["viewer_config"] = viewer_config
                click.echo(json.dumps(retained_response))
                return
            except (OSError, ValueError, RuntimeError) as exc:
                _error(str(exc))
        try:
            saved = store.read(revision_id)
            checked = store.read_checks(revision_id)
            geometry = next((a for a in (saved["candidate"] or {}).get("inputs", []) if a["role"] == "geometry"), None)
            if geometry is None:
                _error("This revision has no renderable geometry. Inspect its retained source and diagnostics; no older model was substituted.")
            file = str(store.root / geometry["path"])
            retained_review = {"change_receipt": checked["receipt"], "check_policy": saved["policy"]}
        except ValueError as exc:
            _error(str(exc))
    if with_validation and file_b is not None:
        _error("--validation accepts one STEP/BREP file; omit the second file.")
    review, err = _build_review_payload(
        file,
        include_measure=with_measure,
        spec_file=spec_file,
        include_validation=with_validation,
    )
    if err:
        _error(err)
    if retained_review:
        review = {**(review or {}), **retained_review}

    from agentcad import project_viewer as live
    from agentcad.canonical_viewer import (
        build_viewer_context,
        ensure_project_for_view,
        resolve_recorded_version_assets,
        validate_project_for_view,
        viewer_capabilities,
        viewer_handoff_context,
    )

    if file_b is None:
        if overlay:
            _error("--overlay requires two files")
        validate_project_for_view()
        glb_a, _shape_a, err = _resolve_to_glb_and_shape(file, need_shape=False)
        if err:
            _error(err)
        layout, auto_initialized = ensure_project_for_view()
        recorded = None if retained_review else resolve_recorded_version_assets(layout, file)
        source_display = layout.response_path(Path(file))
        label_a = (
            revision_id
            if retained_review
            else (recorded["label"] if recorded and recorded.get("label") else glb_a.name)
        )
        view_id = live.make_view_id()
        viewer_context = build_viewer_context(
            root=layout.build_root,
            label=label_a,
            kind="revision" if retained_review else ("version" if recorded else "view"),
            version=recorded["version"] if recorded else None,
            revision_id=revision_id if retained_review else None,
            receipt_sha256=(
                retained_review["change_receipt"]["content_sha256"]
                if retained_review and retained_review.get("change_receipt")
                else None
            ),
            view_id=None if retained_review else view_id,
            source=source_display,
            ensure_live_url=True,
        )
        html_path, snapshot_url = _render_single(
            glb_a,
            review=review,
            label=label_a,
            parts=recorded["parts"] if recorded else None,
            groups=recorded["groups"] if recorded else None,
            preview_png=recorded["preview_png"] if recorded else None,
            diff_side_png=recorded["diff_side_png"] if recorded else None,
            diff_overlay_png=recorded["diff_overlay_png"] if recorded else None,
            diff_volume_png=recorded["diff_volume_png"] if recorded else None,
            viewer_context=viewer_context,
            viewer_config=viewer_config,
        )
        single_metadata = {
            "version": recorded["version"] if recorded else None,
            "revision_id": revision_id if retained_review else None,
            "source": source_display,
        }
        if viewer_config is not None:
            single_metadata["viewer_config"] = viewer_config
        project_viewer = live.handoff_view(
            layout.build_root,
            html_path,
            label=label_a,
            kind="view",
            view_id=view_id,
            metadata=single_metadata,
            open_browser=open_browser,
        )
        canonical_url = project_viewer.get("url")
        if open_browser and not canonical_url:
            _open_browser(snapshot_url)
        response = {
            "command": "view",
            "status": "success",
            "url": canonical_url or snapshot_url,
            "snapshot_url": snapshot_url,
            "snapshot": str(html_path),
            "model": str(glb_a),
            "project_viewer": project_viewer,
            "viewer_capabilities": viewer_capabilities(
                project_viewer,
                has_parts=bool(recorded and recorded.get("parts")),
                has_agent_view=bool(recorded and recorded.get("preview_png")),
                has_review=bool(review),
            ),
            "context": viewer_handoff_context(
                layout,
                version=recorded["version"] if recorded else None,
                revision_id=revision_id if retained_review else None,
                label=label_a,
                source=source_display,
                selected_ids=selected_entity_ids or None,
            ),
        }
        if viewer_config is not None:
            response["viewer_config"] = viewer_config
        if auto_initialized:
            response["project_initialized"] = True
        if review:
            response["mode"] = "validation" if with_validation else "spec"
            response["review"] = True
            if retained_review:
                response.update(mode="checks", revision_id=revision_id,
                                receipt=checked["receipt_path"], current_advanced=False)
            if with_validation:
                response["validation"] = review["validation"]
                response["is_valid"] = review["validation"]["is_valid"]
        click.echo(json.dumps(response))
        return

    validate_project_for_view()
    phase_recorder = ComparisonPhaseRecorder()
    with phase_recorder.observe("source_loading"):
        glb_a, shape_a, err = _resolve_to_glb_and_shape(file)
        if err:
            _error(err)
        glb_b, shape_b, err = _resolve_to_glb_and_shape(file_b)
    if err:
        _error(err)

    out_dir = (derived_dir("view", Path(file), Path(file_b))
               if get_project().configured else glb_a.parent)
    png_path = None
    overlay_png_path = None
    volume_glb_path = None
    volume_png_path = None
    projection_comparison = None
    solid_comparison = None
    if shape_a is not None and shape_b is not None:
        from agentcad.solid_compare import compare_solid_volumes_with_fallback

        with phase_recorder.observe("comparison_rendering"):
            png_path, source_views = _render_diff_png(
                shape_a, shape_b, glb_a, glb_b, out_dir
            )
        with phase_recorder.observe("projection_comparison"):
            overlay_png_path, projection_comparison = (
                _render_diff_overlay_png(
                    shape_a,
                    shape_b,
                    glb_a,
                    glb_b,
                    out_dir,
                    source_views=source_views,
                )
            )
        try:
            solid_comparison = compare_solid_volumes_with_fallback(
                shape_a,
                shape_b,
                phase_recorder=phase_recorder,
            )
        except Exception:
            solid_comparison = None
        if solid_comparison is not None and solid_comparison.available:
            with phase_recorder.observe(
                "difference_artifact_export"
            ) as phase:
                volume_glb_path, volume_png_path = (
                    _render_solid_comparison_artifacts(
                        solid_comparison,
                        glb_a,
                        glb_b,
                        out_dir,
                    )
                )
                if volume_glb_path is None and volume_png_path is None:
                    phase.status = "unavailable"
                    phase.message = (
                        "3D difference artifacts were not available."
                    )
        else:
            phase_recorder.skip(
                "difference_artifact_export",
                "3D comparison produced no exportable geometry.",
            )
    else:
        for phase_name in (
            "comparison_rendering",
            "projection_comparison",
            "exact_3d_comparison",
            "approximate_3d_comparison",
            "difference_artifact_export",
        ):
            phase_recorder.skip(
                phase_name,
                "Loaded inputs did not include B-rep shapes.",
            )

    layout, auto_initialized = ensure_project_for_view()
    recorded_a = resolve_recorded_version_assets(layout, file)
    recorded_b = resolve_recorded_version_assets(layout, file_b)
    default_a, default_b = _diff_display_labels(glb_a, glb_b)
    label_a = recorded_a["label"] if recorded_a and recorded_a.get("label") else default_a
    label_b = recorded_b["label"] if recorded_b and recorded_b.get("label") else default_b
    source_a = layout.response_path(Path(file))
    source_b = layout.response_path(Path(file_b))
    view_id = live.make_view_id()
    diff_context = build_viewer_context(
        root=layout.build_root,
        label=f"{label_a} vs {label_b}",
        kind="diff",
        version=recorded_b["version"] if recorded_b else None,
        view_id=view_id,
        models={
            "a": {
                "version": recorded_a["version"] if recorded_a else None,
                "label": label_a,
                "source": source_a,
            },
            "b": {
                "version": recorded_b["version"] if recorded_b else None,
                "label": label_b,
                "source": source_b,
            },
        },
        ensure_live_url=True,
    )

    with phase_recorder.observe("viewer_generation"):
        html_path, snapshot_url, mode = _render_diff(
            glb_a,
            glb_b,
            overlay=overlay,
            review=review,
            out_dir=out_dir,
            diff_side_png=png_path,
            diff_overlay_png=overlay_png_path,
            diff_volume_png=volume_png_path,
            parts=recorded_b["parts"] if recorded_b else None,
            groups=recorded_b["groups"] if recorded_b else None,
            previous_parts=recorded_a["parts"] if recorded_a else None,
            viewer_context=diff_context,
            viewer_config=viewer_config,
            label_a=label_a,
            label_b=label_b,
        )

    diff_metadata = {"mode": mode, "source_a": source_a, "source_b": source_b}
    if viewer_config is not None:
        diff_metadata["viewer_config"] = viewer_config
    project_viewer = live.handoff_view(
        layout.build_root,
        html_path,
        label=f"{label_a} vs {label_b}",
        kind="diff",
        view_id=view_id,
        metadata=diff_metadata,
        open_browser=open_browser,
    )
    canonical_url = project_viewer.get("url")
    if open_browser and not canonical_url:
        _open_browser(snapshot_url)

    response = {
        "command": "view",
        "status": "success",
        "mode": mode,
        "url": canonical_url or snapshot_url,
        "snapshot_url": snapshot_url,
        "snapshot": str(html_path),
        "model_a": str(glb_a),
        "model_b": str(glb_b),
        "project_viewer": project_viewer,
        "viewer_capabilities": viewer_capabilities(
            project_viewer,
            has_b=True,
            has_parts=bool(recorded_b and recorded_b.get("parts")),
            has_agent_view=bool(png_path or overlay_png_path or volume_png_path),
            has_review=bool(review),
        ),
        "context": viewer_handoff_context(
            layout,
            version=recorded_b["version"] if recorded_b else None,
            label=f"{label_a} vs {label_b}",
            selected_ids=selected_entity_ids or None,
        ),
        "comparison_phases": phase_recorder.entries,
    }
    if viewer_config is not None:
        response["viewer_config"] = viewer_config
    if auto_initialized:
        response["project_initialized"] = True
    if review:
        response["review"] = True

    if png_path is not None:
        response["png"] = str(png_path)
    if overlay_png_path is not None:
        response["overlay_png"] = str(overlay_png_path)
    if projection_comparison is not None:
        response["projection_comparison"] = projection_comparison
    if solid_comparison is not None:
        response["comparison_3d"] = solid_comparison.data
    if volume_glb_path is not None:
        response["volume_glb"] = str(volume_glb_path)
    if volume_png_path is not None:
        response["volume_png"] = str(volume_png_path)

    click.echo(json.dumps(response))
