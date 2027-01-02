"""Persistent project shell; model snapshots remain independently usable."""

import base64

FAVICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="512" height="512" viewBox="0 0 100 100" '
    'role="img" aria-label="AgentCAD AC logo">'
    '<rect width="100" height="100" rx="20" fill="#4a2a4a"/>'
    '<g transform="translate(-3 -3) scale(1.06)">'
    '<path d="M13 74L13 35L29 26L45 35L45 74L34 74L34 60L24 60L24 74ZM24 41L29 38L34 41L34 49L24 49Z" fill="#b79bae" fill-rule="evenodd" transform="translate(3 -2.5)"/>'
    '<polygon points="13,74 13,35 16,32.5 16,71.5" fill="#b79bae"/>'
    '<polygon points="13,35 29,26 32,23.5 16,32.5" fill="#e8bbcc"/>'
    '<polygon points="29,26 45,35 48,32.5 32,23.5" fill="#e8bbcc"/>'
    '<polygon points="45,35 45,74 48,71.5 48,32.5" fill="#b79bae"/>'
    '<polygon points="45,74 34,74 37,71.5 48,71.5" fill="#e8bbcc"/>'
    '<polygon points="34,74 34,60 37,57.5 37,71.5" fill="#b79bae"/>'
    '<polygon points="34,60 24,60 27,57.5 37,57.5" fill="#e8bbcc"/>'
    '<polygon points="24,60 24,74 27,71.5 27,57.5" fill="#b79bae"/>'
    '<polygon points="24,74 13,74 16,71.5 27,71.5" fill="#e8bbcc"/>'
    '<polygon points="24,41 29,38 32,35.5 27,38.5" fill="#e8bbcc"/>'
    '<polygon points="29,38 34,41 37,38.5 32,35.5" fill="#e8bbcc"/>'
    '<polygon points="34,41 34,49 37,46.5 37,38.5" fill="#b79bae"/>'
    '<polygon points="34,49 24,49 27,46.5 37,46.5" fill="#e8bbcc"/>'
    '<polygon points="24,49 24,41 27,38.5 27,46.5" fill="#b79bae"/>'
    '<path d="M13 74L13 35L29 26L45 35L45 74L34 74L34 60L24 60L24 74ZM24 41L29 38L34 41L34 49L24 49Z" fill="#faf4e1" fill-rule="evenodd"/>'
    '<path d="M85 35L69 26L53 35L53 65L69 74L85 65L76 60L69 64L63 60L63 40L69 36L76 40Z" fill="#b79bae" fill-rule="evenodd" transform="translate(3 -2.5)"/>'
    '<polygon points="85,35 69,26 72,23.5 88,32.5" fill="#e8bbcc"/>'
    '<polygon points="69,26 53,35 56,32.5 72,23.5" fill="#e8bbcc"/>'
    '<polygon points="53,35 53,65 56,62.5 56,32.5" fill="#b79bae"/>'
    '<polygon points="53,65 69,74 72,71.5 56,62.5" fill="#e8bbcc"/>'
    '<polygon points="69,74 85,65 88,62.5 72,71.5" fill="#e8bbcc"/>'
    '<polygon points="85,65 76,60 79,57.5 88,62.5" fill="#e8bbcc"/>'
    '<polygon points="76,60 69,64 72,61.5 79,57.5" fill="#e8bbcc"/>'
    '<polygon points="69,64 63,60 66,57.5 72,61.5" fill="#e8bbcc"/>'
    '<polygon points="63,60 63,40 66,37.5 66,57.5" fill="#b79bae"/>'
    '<polygon points="63,40 69,36 72,33.5 66,37.5" fill="#e8bbcc"/>'
    '<polygon points="69,36 76,40 79,37.5 72,33.5" fill="#e8bbcc"/>'
    '<polygon points="76,40 85,35 88,32.5 79,37.5" fill="#e8bbcc"/>'
    '<path d="M85 35L69 26L53 35L53 65L69 74L85 65L76 60L69 64L63 60L63 40L69 36L76 40Z" fill="#faf4e1" fill-rule="evenodd"/>'
    '</g></svg>'
)
FAVICON_DATA_URI = "data:image/svg+xml;base64," + base64.b64encode(FAVICON_SVG.encode("utf-8")).decode("ascii")

PAGE = (r'''<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="icon" type="image/svg+xml" href="__FAVICON_URL__">
<title>AgentCAD · Live project</title>''').replace("__FAVICON_URL__", FAVICON_DATA_URI) + r'''
<style>
* { box-sizing:border-box } body { margin:0; background:#efefef; color:#222;
font:14px system-ui,sans-serif } header { height:46px; display:flex; gap:16px;
align-items:center; padding:0 16px; border-bottom:1px solid #ccc; }
#status { flex:1; min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap } a { color:#365a74 } #frames { position:absolute; inset:46px 0 0 }
iframe { position:absolute; width:100%; height:100%; border:0; background:#efefef }
iframe.pending { opacity:0; pointer-events:none } .warning { color:#9a4916 } .static-mode { color:#52606d }
button { font:inherit; cursor:pointer } [hidden] { display:none !important }
#version-switcher { font:inherit; max-width:260px; padding:2px 6px; border:1px solid #bbb; border-radius:4px; background:#fff; color:#222; cursor:pointer }
#version-switcher:disabled { opacity:0.6; cursor:default }
body.experimental header { height:108px; flex-wrap:wrap; gap:6px 12px }
body.experimental #status { flex-basis:100%; order:2; font-size:12px; overflow:auto; max-height:58px; white-space:normal; text-overflow:clip }
body.experimental #frames { top:108px }
#evidence-panel { position:absolute; top:108px; right:0; z-index:5; width:min(480px,100%);
 max-height:calc(100vh - 108px); overflow:auto; background:#fff; border:1px solid #bbb; padding:16px }
#evidence-panel pre { white-space:pre-wrap; overflow-wrap:anywhere; font-size:12px }
#evidence-panel p { margin:6px 0 16px; font-size:13px }
#feedback-panel { position:fixed; inset:55px 12px auto auto; z-index:10; width:min(520px,calc(100vw - 24px)); max-height:calc(100vh - 70px); overflow:auto; padding:20px; background:white; border:1px solid #aaa; box-shadow:0 4px 24px #0003 }
#feedback-panel label { display:block; margin:12px 0 }
#feedback-payload { width:100%; height:220px; font:12px monospace; white-space:pre; overflow:auto }
#feedback-panel p { overflow-wrap:anywhere }
</style></head><body>
<header><button id="feedback-toggle">Feedback sharing: loading…</button><strong>AgentCAD · Live</strong><select id="version-switcher" aria-label="Switch version" hidden></select><span id="status" role="status">Connecting…</span>
<button id="pin" hidden>Pin this revision</button><button id="follow" hidden>Follow working</button>
<a id="accepted" hidden>Review accepted</a><a id="latest-build" title="Return to the latest build and follow new runs" hidden>Latest build</a><button id="evidence-toggle" hidden>Checks and diagnostics</button>
<a id="snapshot" target="_blank" rel="noopener" title="Open standalone static HTML snapshot in a new tab" hidden>Static snapshot ↗</a></header>
<main id="frames"></main>
<aside id="feedback-panel" aria-label="Feedback sharing" hidden>
<button id="feedback-close">Close</button><h2>Feedback sharing</h2>
<p>Help improve AgentCAD by sharing brief tool feedback automatically.</p>
<p id="feedback-recipient"></p><p id="feedback-scope"></p>
<p>Off by default. When enabled, future brief agent observations (up to 2,000 characters) and the AgentCAD version go to the AgentCAD team at the recipient above. No command history, results, project files, paths or runtime details are attached. Observation text itself is shared: agents should omit private design details. Files and longer reports require a separate one-off sharing request. The receiving service also records your IP address. Enabling does not upload saved observations.</p>
<label><input id="feedback-enabled" type="checkbox" disabled> Share brief tool feedback automatically for this build root</label>
<button id="feedback-save" disabled>Save sharing choice</button>
<p>This choice persists across restarts for this build root and recipient only. Uncheck and save to revoke it. A request already in flight may finish.</p>
<h3>Share diagnostics separately</h3>
<p>Prepare a local payload with <code>agentcad feedback "observation" --diagnostics</code>. Open its JSON file here. Review the complete payload below; remove fields or redact values before sending. Only this edited JSON object will be uploaded to the recipient above.</p>
<input id="feedback-file" type="file" accept="application/json,.json" aria-label="Open local diagnostic JSON">
<textarea id="feedback-payload" aria-label="Complete diagnostic payload; edit to redact" spellcheck="false"></textarea>
<label><input id="feedback-authorize" type="checkbox"> I reviewed the complete edited payload and authorize this diagnostic upload to the recipient above.</label>
<button id="feedback-send" disabled>Send reviewed diagnostics once</button>
<p id="feedback-result" role="status"></p>
</aside>
<aside id="evidence-panel" hidden><h2>Checks and diagnostics</h2><div id="evidence-content"></div></aside>
<script>
const feedbackPanel = document.querySelector('#feedback-panel');
const feedbackToggle = document.querySelector('#feedback-toggle');
const feedbackEnabled = document.querySelector('#feedback-enabled');
const feedbackSave = document.querySelector('#feedback-save');
const feedbackPayload = document.querySelector('#feedback-payload');
const feedbackAuthorize = document.querySelector('#feedback-authorize');
const feedbackSend = document.querySelector('#feedback-send');
const feedbackResult = document.querySelector('#feedback-result');
let feedbackPolicy = null, feedbackFileSequence = 0;
const feedbackToken = location.pathname.split('/')[2];
async function feedbackRequest(route, payload) {
  const response = await fetch('feedback/' + route, {
    method:payload ? 'POST' : 'GET', cache:'no-store',
    headers:{'Content-Type':'application/json', 'X-AgentCAD-Feedback-Token':feedbackToken},
    ...(payload ? {body:JSON.stringify({...payload, human_authorized:true, recipient:feedbackPolicy.recipient})} : {})
  });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || 'Feedback unavailable');
  return data;
}
async function loadFeedbackPolicy() {
  feedbackSave.disabled = true; feedbackEnabled.disabled = true;
  try {
    feedbackPolicy = await feedbackRequest('policy');
    feedbackEnabled.checked = feedbackPolicy.enabled;
    feedbackToggle.textContent = 'Feedback sharing: ' + (feedbackPolicy.enabled ? 'on' : 'off');
    document.querySelector('#feedback-recipient').textContent = 'Recipient: AgentCAD team — ' + feedbackPolicy.recipient;
    document.querySelector('#feedback-scope').textContent = 'Build root: ' + feedbackPolicy.scope;
    feedbackSave.disabled = false; feedbackEnabled.disabled = false;
    feedbackSend.disabled = !feedbackAuthorize.checked;
  } catch (error) {
    feedbackPolicy = null; feedbackSend.disabled = true;
    feedbackToggle.textContent = 'Feedback sharing: unavailable';
    feedbackResult.textContent = error.message;
  }
}
feedbackToggle.onclick = () => { feedbackPanel.hidden = !feedbackPanel.hidden; if (!feedbackPanel.hidden) loadFeedbackPolicy(); };
document.querySelector('#feedback-close').onclick = () => { feedbackPanel.hidden = true; };
feedbackSave.onclick = async () => {
  feedbackSave.disabled = true;
  try {
    await feedbackRequest('policy', {enabled:feedbackEnabled.checked});
    await loadFeedbackPolicy();
    feedbackResult.textContent = 'Sharing choice saved.';
  } catch (error) { feedbackResult.textContent = error.message; feedbackSave.disabled = false; }
};
function resetDiagnosticAuthorization() { feedbackAuthorize.checked = false; feedbackSend.disabled = true; }
feedbackPayload.oninput = resetDiagnosticAuthorization;
document.querySelector('#feedback-file').onchange = async event => {
  resetDiagnosticAuthorization();
  const file = event.target.files[0], sequence = ++feedbackFileSequence;
  if (!file) return;
  try {
    if (file.size > 2_000_000) throw new Error('Choose diagnostic JSON smaller than 2 MB.');
    const text = await file.text();
    if (sequence !== feedbackFileSequence) return;
    feedbackPayload.value = text;
    resetDiagnosticAuthorization();
  } catch (error) { feedbackResult.textContent = error.message; }
};
feedbackAuthorize.onchange = () => { feedbackSend.disabled = !feedbackPolicy || !feedbackAuthorize.checked; };
feedbackSend.onclick = async () => {
  feedbackSend.disabled = true;
  try {
    const payload = JSON.parse(feedbackPayload.value);
    if (!payload || Array.isArray(payload) || typeof payload !== 'object' || !Object.keys(payload).length) throw new Error('Enter a nonempty JSON object.');
    const result = await feedbackRequest('diagnostics', {payload});
    feedbackResult.textContent = result.remote === 'sent'
      ? 'Diagnostics stored remotely. Notification: ' + (result.discord || 'unknown') + '.'
      : 'Upload not confirmed; local copy saved. ' + result.remote;
    resetDiagnosticAuthorization();
  } catch (error) { feedbackResult.textContent = error.message; resetDiagnosticAuthorization(); }
};
loadFeedbackPolicy();
const status = document.querySelector('#status');
const frames = document.querySelector('#frames');
const snapshot = document.querySelector('#snapshot');
const versionSwitcher = document.querySelector('#version-switcher');
let versionSwitcherKey = '';
const client = crypto.randomUUID();
const OFFLINE_GRACE_FAILURES = 3;
const OFFLINE_BACKOFF_MS = [1000, 1000, 2000, 5000, 15000];
let current = null, pending = null, latestState = null;
let connectionState = 'live'; // 'live' | 'offline' | 'archived'
let archivedReason = '';
let missingViewerReason = '';
let consecutiveFailures = 0;
let pollTimer = null;
let pollInFlight = false;
let restoreWarning = '';
let lastAppliedConfigNonce = null;
let lastAppliedResetNonce = undefined;
let pinnedRevision = new URL(location.href).searchParams.get('revision');
let pinnedView = new URL(location.href).searchParams.get('view');
let pinnedVersion = new URL(location.href).searchParams.get('version');
let evidenceKey = null;
let evidenceInFlight = null, evidenceSequence = 0;
function acceptedIdentity(value) {
  return JSON.stringify([value?.revision_id ?? null, value?.version ?? null]);
}
function evidenceContext() {
  return JSON.stringify([latestState?.selected?.revision_id, latestState?.selected?.status,
    pinnedRevision, acceptedIdentity(latestState?.accepted)]);
}
const pin = document.querySelector('#pin'), follow = document.querySelector('#follow');
const accepted = document.querySelector('#accepted');
const latestBuildLink = document.querySelector('#latest-build');
const evidenceToggle = document.querySelector('#evidence-toggle');
const evidencePanel = document.querySelector('#evidence-panel');
function setPin(revision) {
  pinnedRevision = revision;
  const url = new URL(location.href);
  if (revision) url.searchParams.set('revision', revision); else url.searchParams.delete('revision');
  history.replaceState(null, '', url);
  discardPending(''); evidenceKey = null; showStatus();
}
pin.onclick = () => { if (current?.revision_id) setPin(current.revision_id); };
follow.onclick = () => setPin(null);
evidenceToggle.onclick = () => { evidencePanel.hidden = !evidencePanel.hidden; if (!evidencePanel.hidden) loadEvidence(); };
async function loadEvidence() {
  const revision = latestState?.selected?.revision_id;
  if (!revision || (pinnedRevision && pinnedRevision !== revision)) return;
  const key = evidenceContext();
  if (key === evidenceKey || key === evidenceInFlight) return;
  const baseline = acceptedIdentity(latestState?.accepted);
  const sequence = ++evidenceSequence;
  evidenceInFlight = key;
  const container = document.querySelector('#evidence-content');
  container.textContent = 'Loading saved checks…';
  try {
    const response = await fetch('evidence/' + revision + '.json', {cache:'no-store', signal:AbortSignal.timeout(4000)});
    if (!response.ok) throw new Error('Saved evidence unavailable');
    const data = await response.json();
    // A late response must not replace evidence for a newer accepted target,
    // including legacy accepted versions that have no retained revision ID.
    if (sequence !== evidenceSequence || key !== evidenceContext()
        || acceptedIdentity(data.accepted) !== baseline) return;
    container.textContent = '';
    const text = (tag, value) => { const node = document.createElement(tag); node.textContent = value; container.appendChild(node); };
    text('p', 'Revision ' + revision + '. Viewing does not accept this candidate.');
    for (const check of data.checks.results || []) {
      const observed = check.observed;
      text('strong', check.check_id + ' — ' + check.state);
      text('p', observed?.expected_mm !== undefined
        ? `Expected ${observed.expected_mm} mm ± ${observed.tolerance_mm} mm; measured ${observed.measured_mm ?? 'unavailable'} mm.`
        : observed?.reason || (typeof observed === 'object' ? JSON.stringify(observed) : String(observed ?? 'unavailable')));
    }
    text('h3', 'Diagnostics');
    for (const name of ['message','error','script_output','traceback']) {
      if (data.diagnostics[name]) text('pre', data.diagnostics[name]);
    }
    if (data.diagnostics.static_checks?.length) {
      for (const check of data.diagnostics.static_checks) text('p', check.message);
    }
    const acceptedLabel = data.accepted?.revision_id || (data.accepted?.version ? 'v' + data.accepted.version : 'none');
    text('h3', 'Compared with accepted ' + acceptedLabel);
    text('p', data.comparison ? data.notes.join(' ') : 'No retained accepted revision is available for comparison.');
    if (data.comparison) { const details = document.createElement('details'); const title = document.createElement('summary'); title.textContent = 'Saved measurement and check differences'; details.appendChild(title); const pre = document.createElement('pre'); pre.textContent = JSON.stringify(data.comparison, null, 2); details.appendChild(pre); container.appendChild(details); }
    evidenceKey = key;
  } catch (_) {
    if (sequence === evidenceSequence && key === evidenceContext()) {
      container.textContent = 'Saved evidence unavailable. Retry after checking the retained revision.';
    }
  } finally {
    if (sequence === evidenceSequence) evidenceInFlight = null;
  }
}
function snapshotFilename(item) {
  const raw = (item?.label || (item?.version ? 'v' + item.version : '') || item?.view_id || 'snapshot')
    .toLowerCase().replace(/[^a-z0-9._-]+/g, '-').replace(/^-+|-+$/g, '');
  return `agentcad-${raw || 'snapshot'}.html`;
}
function revokeSnapshotBlob(item) {
  if (item?.snapshotBlobUrl) {
    URL.revokeObjectURL(item.snapshotBlobUrl);
    item.snapshotBlobUrl = null;
  }
}
async function cacheSnapshotBlob(item) {
  if (!item?.artifact || item.snapshotCaching || item.snapshotBlobUrl) return;
  item.snapshotCaching = true;
  try {
    const resp = await fetch(item.artifact, {cache:'no-store', signal:AbortSignal.timeout(8000)});
    if (!resp.ok) return;
    const html = await resp.text();
    if (current !== item && pending !== item) return;
    revokeSnapshotBlob(item);
    item.snapshotBlobUrl = URL.createObjectURL(new Blob([html], {type:'text/html; charset=utf-8'}));
    if (current === item) syncSnapshotLink();
  } catch (_) {}
  finally {
    item.snapshotCaching = false;
  }
}
function syncSnapshotLink() {
  if (!current?.artifact) {
    snapshot.hidden = true;
    return;
  }
  if (connectionState === 'live') {
    snapshot.hidden = false;
    snapshot.textContent = 'Static snapshot ↗';
    snapshot.href = current.artifact;
    snapshot.target = '_blank';
    snapshot.rel = 'noopener';
    snapshot.removeAttribute('download');
    snapshot.title = 'Open standalone static HTML snapshot in a new tab';
    return;
  }
  if (current.snapshotBlobUrl) {
    snapshot.hidden = false;
    snapshot.textContent = 'Save snapshot (.html)';
    snapshot.href = current.snapshotBlobUrl;
    snapshot.removeAttribute('target');
    snapshot.removeAttribute('rel');
    snapshot.setAttribute('download', snapshotFilename(current));
    snapshot.title = 'Download the loaded standalone HTML snapshot (works offline)';
  } else {
    snapshot.hidden = true;
  }
}
function connectionStatusSuffix(liveSuffix) {
  if (connectionState === 'offline') return current ? ' — Offline · Static view' : ' — Offline';
  if (connectionState === 'archived') return current ? ' — Archived · Static view' : ' — Project unavailable';
  return liveSuffix;
}
function applyConnectionMeta(isWarning) {
  status.dataset.connectionState = connectionState;
  status.classList.toggle('warning', Boolean(isWarning));
  status.classList.toggle('static-mode', connectionState !== 'live' && !isWarning);
  if (connectionState === 'offline') {
    status.title = current
      ? 'Live server is offline. The loaded 3D view remains interactive; run "agentcad viewer open" to resume live updates and comments.'
      : 'Live server is offline. Run "agentcad viewer open" to start it.';
  } else if (connectionState === 'archived') {
    status.title = current
      ? `${archivedReason || 'Project is no longer available'}. Live updates stopped; the loaded 3D view remains interactive and can be saved as a standalone HTML snapshot.`
      : `${archivedReason || 'Project is no longer available'}. Live updates stopped.`;
  } else {
    status.title = status.textContent || '';
  }
}
function notifyFrameConnection(targetFrame = current) {
  if (targetFrame?.element?.contentWindow) {
    send(targetFrame, 'agentcad:connection', {state: connectionState});
  }
}
function formatVersionLabel(item) {
  const tag = 'v' + item.version;
  return item.label && item.label !== tag ? `${tag} · ${item.label}` : tag;
}
function syncVersionSwitcher() {
  const versions = Array.isArray(latestState?.versions) ? latestState.versions : [];
  const show = Boolean(
    !missingViewerReason
    && !latestState?.experimental_changes
    && versions.length > 1
  );
  versionSwitcher.hidden = !show;
  if (!show) return;
  const latestBuild = latestState?.latest_build;
  const latestOptionLabel = latestBuild ? `Latest (${formatVersionLabel(latestBuild)})` : 'Latest';
  const options = [];
  let selectedValue = 'latest';
  if (pinnedView) {
    const viewItem = current || latestState?.pinned_view;
    options.push({value: 'view', label: `View: ${viewItem?.label || viewItem?.view_id || pinnedView}`});
    options.push({value: 'latest', label: latestOptionLabel});
    selectedValue = 'view';
  } else if (pinnedVersion) {
    options.push({value: 'latest', label: latestOptionLabel});
    selectedValue = String(pinnedVersion);
  } else if (latestState?.latest?.view_id) {
    const viewItem = current || latestState.latest;
    options.push({value: 'active-view', label: `View: ${viewItem?.label || viewItem?.view_id}`});
    selectedValue = 'active-view';
  } else {
    options.push({value: 'latest', label: latestOptionLabel});
    selectedValue = 'latest';
  }
  const key = JSON.stringify({options, versions, selectedValue});
  if (key !== versionSwitcherKey) {
    versionSwitcher.textContent = '';
    for (const opt of options) {
      const el = document.createElement('option');
      el.value = opt.value;
      el.textContent = opt.label;
      versionSwitcher.appendChild(el);
    }
    const group = document.createElement('optgroup');
    group.label = 'Pin version';
    for (const entry of versions) {
      const el = document.createElement('option');
      el.value = String(entry.version);
      el.textContent = formatVersionLabel(entry);
      group.appendChild(el);
    }
    versionSwitcher.appendChild(group);
    versionSwitcher.value = selectedValue;
    versionSwitcherKey = key;
  }
  const offline = connectionState !== 'live';
  versionSwitcher.disabled = offline;
  versionSwitcher.title = offline
    ? (connectionState === 'archived'
        ? 'Version switching is unavailable; project is archived'
        : 'Version switching is unavailable while offline')
    : 'Switch between Latest and recorded versions';
}
versionSwitcher.onchange = () => {
  if (connectionState !== 'live') {
    syncVersionSwitcher();
    return;
  }
  const choice = versionSwitcher.value;
  if (choice === 'view' || choice === 'active-view') return;
  const url = new URL(location.href);
  url.searchParams.delete('view');
  url.searchParams.delete('revision');
  if (choice === 'latest') {
    url.searchParams.delete('version');
  } else if (/^\d+$/.test(choice)) {
    url.searchParams.set('version', choice);
  } else {
    return;
  }
  if (url.toString() !== location.href) {
    location.assign(url.toString());
  }
};
function showStatus() {
  syncVersionSwitcher();
  if (missingViewerReason && connectionState === 'live') {
    document.body.classList.remove('experimental');
    pin.hidden = follow.hidden = accepted.hidden = evidenceToggle.hidden = true;
    evidencePanel.hidden = true;
    latestBuildLink.href = location.pathname;
    latestBuildLink.hidden = false;
    status.textContent = `${missingViewerReason} — Open Latest build to view the active project.`;
    status.dataset.connectionState = 'live';
    status.classList.add('warning');
    status.classList.remove('static-mode');
    status.title = 'This pinned version or view does not exist in the current project.';
    return;
  }
  if (latestState?.experimental_changes) {
    document.body.classList.add('experimental');
    const selected = latestState.selected, shown = current;
    const target = latestState.latest;
    pin.hidden = !shown?.revision_id || Boolean(pinnedRevision);
    follow.hidden = !pinnedRevision;
    accepted.hidden = !latestState.accepted?.revision_id;
    if (!accepted.hidden) accepted.href = '?revision=' + latestState.accepted.revision_id;
    evidenceToggle.hidden = !selected?.revision_id;
    const identity = item => item?.revision_id || (item?.version ? 'v' + item.version : 'none');
    const older = shown && shown.revision_id !== selected?.revision_id;
    status.textContent = `${pinnedRevision ? 'Pinned' : 'Working'} — ${selected?.status || 'Checking'} · ${selected?.label || ''} · ${identity(selected)}`
      + ` — ${older ? 'Showing older geometry' : 'Showing'} ${identity(shown)}`
      + ` — Accepted deliverable: ${identity(latestState.accepted)}`
      + (selected?.geometry_available === false ? ' — Candidate has no usable geometry; see diagnostics' : '')
      + connectionStatusSuffix(target?.artifact !== shown?.artifact ? ' — Loading candidate…' : '')
      + (selected?.message ? ' — ' + selected.message : '') + restoreWarning;
    status.dataset.selectedRevision = selected?.revision_id || '';
    status.dataset.displayedRevision = shown?.revision_id || '';
    status.dataset.acceptedRevision = latestState.accepted?.revision_id || '';
    applyConnectionMeta(Boolean(older) || ['Failed','Unavailable','Not accepted'].includes(selected?.status));
    if (!evidencePanel.hidden) loadEvidence();
    return;
  }
  document.body.classList.remove('experimental');
  pin.hidden = follow.hidden = accepted.hidden = evidenceToggle.hidden = true;
  evidencePanel.hidden = true;
  if (pinnedView) {
    latestBuildLink.hidden = !latestState?.latest_build || connectionState !== 'live';
    if (!latestBuildLink.hidden) latestBuildLink.href = location.pathname;
    const item = current || latestState?.pinned_view;
    const label = item ? `Viewing ${item.label || item.view_id}` : 'Loading view…';
    status.textContent = label + connectionStatusSuffix(' — Live comments enabled') + restoreWarning;
    applyConnectionMeta(Boolean(restoreWarning));
    return;
  }
  if (pinnedVersion) {
    latestBuildLink.hidden = !latestState?.latest_build || latestState.latest_build.version === Number(pinnedVersion) || connectionState !== 'live';
    if (!latestBuildLink.hidden) latestBuildLink.href = location.pathname;
    const item = current || latestState?.pinned_version;
    const label = item ? `Showing v${item.version} · ${item.label}` : `Loading v${pinnedVersion}…`;
    status.textContent = label + connectionStatusSuffix(' — Pinned version') + restoreWarning;
    applyConnectionMeta(Boolean(restoreWarning));
    return;
  }
  latestBuildLink.hidden = true;
  const attempt = latestState?.attempt;
  const failed = attempt && attempt.status !== 'success';
  const label = current ? (current.revision_id ? `Showing retained revision ${current.revision_id}` : current.view_id ? `Viewing ${current.label || current.view_id}` : `Showing v${current.version} · ${current.label}`) : 'Waiting for a completed viewer';
  const newer = latestState?.latest?.artifact !== current?.artifact;
  const checkStatus = {
    checks_failed: 'blocked by failed checks',
    checks_pending: 'awaiting checks',
    checks_unavailable: 'blocked by unavailable checks',
    not_promoted: 'not accepted; selection or evidence changed',
    staged: 'staged; checks passed',
  }[attempt?.status];
  const liveSuffix = attempt?.status === 'preview_unavailable' ? ' — Latest build succeeded; preview unavailable'
    : attempt?.status === 'accepted_without_viewer' ? ` — Accepted ${attempt.label}; showing previous model. Open the accepted STEP to review.`
    : checkStatus ? ` — Latest edit ${checkStatus} (${attempt.label || 'unlabeled'}); keeping last accepted model`
    : failed ? ` — Latest build failed (${attempt.label || 'unlabeled'}); keeping last good model`
    : newer ? ' — Loading latest build…' : ' — Up to date';
  status.textContent = label + connectionStatusSuffix(liveSuffix) + restoreWarning;
  applyConnectionMeta(Boolean(failed) || Boolean(restoreWarning));
}
function send(frame, type, extra = {}) {
  frame.element.contentWindow.postMessage({type, ...extra}, location.origin);
}
function discardPending(message) {
  if (!pending) return;
  clearTimeout(pending.timer);
  revokeSnapshotBlob(pending);
  pending.element.remove(); pending = null;
  restoreWarning = message; showStatus();
}
function load(latest) {
  const element = document.createElement('iframe');
  element.className = 'pending'; element.title = latest.version ? `Version ${latest.version}` : (latest.label || latest.view_id || 'Model viewer');
  const item = {...latest, element};
  pending = item;
  item.timer = setTimeout(() => discardPending(' — Preview did not load; retrying'), 45000);
  element.src = latest.artifact + '?live=1';
  frames.appendChild(element);
  cacheSnapshotBlob(item);
}
function maybeApplyViewerConfig() {
  if (!current || pending) return;
  const cfg = latestState?.viewer_config;
  const resetNonce = latestState?.viewer_config_reset_nonce || null;
  if (lastAppliedResetNonce === undefined) {
    lastAppliedResetNonce = resetNonce;
  }
  if (!cfg || !cfg.config_nonce) {
    const freshReset = Boolean(resetNonce && resetNonce !== lastAppliedResetNonce);
    if (lastAppliedConfigNonce !== null || freshReset) {
      send(current, 'agentcad:configure', {config: null, reset: true});
    }
    return;
  }
  if (cfg.config_nonce === lastAppliedConfigNonce) return;
  send(current, 'agentcad:configure', {config: cfg, reset: false});
}
window.addEventListener('message', event => {
  if (event.origin !== location.origin) return;
  const data = event.data || {};
  const fromCurrent = current && event.source === current.element.contentWindow;
  if (fromCurrent && data.type === 'agentcad:configured') {
    if (data.busy) {
      restoreWarning = ' — ' + (data.busyReason || 'Finish current action to apply viewer update');
      showStatus(); return;
    }
    lastAppliedConfigNonce = data.reset
      ? null
      : (data.nonce || latestState?.viewer_config?.config_nonce || lastAppliedConfigNonce);
    if (data.reset) {
      lastAppliedResetNonce = latestState?.viewer_config_reset_nonce || null;
    }
    restoreWarning = Array.isArray(data.warnings) && data.warnings.length ? ' — ' + data.warnings[0] : '';
    showStatus();
    return;
  }
  if (!pending) return;
  const fromPending = event.source === pending.element.contentWindow;
  if (fromPending && data.type === 'agentcad:ready') {
    pending.ready = true;
    clearTimeout(pending.timer);
    if (current) send(current, 'agentcad:capture');
    else send(pending, 'agentcad:restore', {state:null, handoff: Boolean(pending.view_id)});
  } else if (fromCurrent && data.type === 'agentcad:state') {
    if (data.busy) {
      restoreWarning = ' — ' + (data.busyReason || 'Waiting for GIF export');
      showStatus(); return;
    }
    send(pending, 'agentcad:restore', {
      state: data.state,
      handoff: Boolean(pending.view_id || current?.view_id),
    });
  } else if (fromPending && data.type === 'agentcad:restored') {
    const old = current;
    current = pending; pending = null;
    clearTimeout(current.timer);
    current.element.classList.remove('pending');
    if (old) {
      revokeSnapshotBlob(old);
      old.element.remove();
    }
    syncSnapshotLink();
    cacheSnapshotBlob(current);
    notifyFrameConnection(current);
    if (current.viewer_config?.config_nonce) {
      lastAppliedConfigNonce = current.viewer_config.config_nonce;
    } else if (!latestState?.viewer_config) {
      lastAppliedConfigNonce = null;
    }
    restoreWarning = data.fallback ? ' — Previous mode unavailable; showing current model' : '';
    showStatus();
    maybeApplyViewerConfig();
  } else if (fromPending && data.type === 'agentcad:load-error') {
    discardPending(' — Preview did not load; keeping last good model');
  }
});
function schedulePoll(delayMs) {
  if (connectionState === 'archived' || missingViewerReason) return;
  if (pollTimer !== null) clearTimeout(pollTimer);
  pollTimer = setTimeout(() => {
    pollTimer = null;
    poll();
  }, delayMs);
}
function triggerPollNow({ allowArchived = false } = {}) {
  if ((connectionState === 'archived' && !allowArchived) || missingViewerReason || pollInFlight) return;
  if (pollTimer !== null) {
    clearTimeout(pollTimer);
    pollTimer = null;
  }
  poll({ allowArchived });
}
async function poll({ allowArchived = false } = {}) {
  if (pollInFlight || (connectionState === 'archived' && !allowArchived) || missingViewerReason) return;
  pollInFlight = true;
  let nextDelay = document.hidden ? 10000 : 1000;
  const prevConnectionState = connectionState;
  try {
    const requestedPin = pinnedRevision;
    const requestedView = pinnedView;
    const requestedVersion = pinnedVersion;
    const query = 'state?client=' + client
      + (requestedView ? '&view=' + encodeURIComponent(requestedView) : '')
      + (!requestedView && requestedVersion ? '&version=' + encodeURIComponent(requestedVersion) : '')
      + (!requestedView && !requestedVersion && requestedPin ? '&revision=' + encodeURIComponent(requestedPin) : '');
    const response = await fetch(query, {cache:'no-store', signal:AbortSignal.timeout(4000)});
    if (response.status === 403 || response.status === 404) {
      const errBody = await response.json().catch(() => ({}));
      if (response.status === 404 && errBody?.error === 'Unknown viewer') {
        connectionState = 'live';
        archivedReason = '';
        consecutiveFailures = 0;
        missingViewerReason = requestedVersion
          ? `Version v${requestedVersion} was not found`
          : (requestedView ? `View ${requestedView} was not found` : 'Requested viewer was not found');
        showStatus();
        syncSnapshotLink();
        if (prevConnectionState !== connectionState) notifyFrameConnection();
        return;
      }
      connectionState = 'archived';
      archivedReason = errBody?.error || 'Project is no longer available';
      missingViewerReason = '';
      consecutiveFailures = 0;
      try { navigator.sendBeacon('leave', JSON.stringify({client})); } catch (_) {}
      showStatus();
      syncSnapshotLink();
      if (prevConnectionState !== connectionState) notifyFrameConnection();
      return;
    }
    if (!response.ok) throw new Error('unavailable');
    const result = await response.json();
    if (requestedPin !== pinnedRevision || requestedView !== pinnedView || requestedVersion !== pinnedVersion) {
      nextDelay = 0;
    } else {
      const wasOffline = connectionState !== 'live';
      latestState = result;
      connectionState = 'live';
      archivedReason = '';
      missingViewerReason = '';
      consecutiveFailures = 0;
      if (wasOffline && !feedbackPolicy) loadFeedbackPolicy();
      const latest = latestState.latest;
      if (pending && latest && pending.artifact !== latest.artifact) discardPending('');
      if (latest && latest.artifact !== current?.artifact && !pending) load(latest);
      else if (pending?.ready && current) send(current, 'agentcad:capture');
      else maybeApplyViewerConfig();
      if (current && !current.snapshotBlobUrl && !current.snapshotCaching) cacheSnapshotBlob(current);
    }
  } catch (_) {
    if (document.hidden) {
      nextDelay = 15000;
    } else {
      consecutiveFailures += 1;
      if (consecutiveFailures >= OFFLINE_GRACE_FAILURES) {
        connectionState = 'offline';
      }
      const idx = Math.min(consecutiveFailures - 1, OFFLINE_BACKOFF_MS.length - 1);
      nextDelay = OFFLINE_BACKOFF_MS[Math.max(0, idx)];
    }
  } finally {
    pollInFlight = false;
  }
  showStatus();
  syncSnapshotLink();
  if (prevConnectionState !== connectionState) notifyFrameConnection();
  schedulePoll(nextDelay);
}
poll();
document.addEventListener('visibilitychange', () => {
  if (document.visibilityState === 'visible') {
    if (connectionState === 'live') consecutiveFailures = 0;
    triggerPollNow({ allowArchived: true });
  }
});
window.addEventListener('online', () => triggerPollNow());
window.addEventListener('pagehide', () => {
  revokeSnapshotBlob(pending);
  revokeSnapshotBlob(current);
  navigator.sendBeacon('leave', JSON.stringify({client}));
});
</script></body></html>'''
