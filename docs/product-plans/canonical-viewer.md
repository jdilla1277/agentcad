# Product requirements: One canonical viewer

**Status:** Draft for review

**Umbrella issue:** `#290`

**Tracked issues:** `#290`, `#328`, `#329`, `#330`, `#331`, `#332`

**Product vision:**
1. **A single viewer** across every normal preview and review entry point.
2. **Configurable by the agent** without spawning separate viewer types.
3. **Easy to look at and manipulate by people**, with reliable spatial commenting and unambiguous visual evidence.

---

## Summary

AgentCAD currently renders every 3D preview from the same underlying HTML/Three.js template, yet users and agents routinely land in "partial viewers" with missing comparison modes, missing part controls, or a disabled Comments button. The root cause is architectural: six separate call sites stamp out standalone HTML with different subsets of context, and most entry points bypass the live loopback HTTP project viewer or fail its comment-route gate.

This PRD defines the move to **one canonical local viewer**:

- Every normal 3D preview entry point (`run`, `import`, `view`, `diff --view`, `parts view`, retained revisions, and MCP `view`/`viewer`) routes through a single canonical viewer builder and the loopback HTTP `viewer_service`.
- Opening a file in an uninitialized directory auto-bootstraps the project on behalf of the user/agent so live updates and persistent comments work on the first command.
- Agents steer the live viewer through a declarative **Viewer Configuration** contract (mode, comparison target, part visibility/isolation/focus/ghosting, camera preset, section/cutaway plane, drawer state, handoff note) instead of writing throwaway `file://` HTML files.
- Local MCP exposes `review` tools so MCP-only agents can read, create, reply to, address, and resolve pinned human comments directly.
- Everyday human-review paper cuts in the canonical viewer are fixed: live comments on retained revisions (`#328`), surface pinning in Overlay comparisons (`#331`), non-overlapping responsive topbar layout (`#330`), clear Close/`Escape` dismissal for the review/checks drawer (`#329`), and interactive Section/Cutaway + B-rep evidence for hollow/internal geometry (`#332`).

The work is structured into **four independently shippable, net-beneficial PRs** reviewed one at a time, starting with the canonical viewer foundation (`#290` core + `#328`) so downstream UX and cutaway work builds once on the unified architecture.

---

## Problem

### Why agents trigger partial viewers today

All 3D previews share `_HTML_UNIFIED` in `src/agentcad/commands/view.py`, so every opened tab looks like the same product. In practice, **six call sites** pass different subsets of inputs, and **five normal paths** bypass the live HTTP service or fail its comment gate:

| Entry point | Served via live HTTP? | Comments enabled? | A/B compare | Parts / groups | Agent view PNGs | Checks / validation | Agent config |
|---|---|---|---|---|---|---|---|
| `run` (`commands/run.py`) | Yes (`/artifacts/<n>/viewer.html`) | Yes | Yes (v2+) | Yes | Yes | No | No |
| `import` (`commands/import_cmd.py`) | Yes (`/artifacts/<n>/viewer.html`) | Yes | Yes (v2+) | No | Yes | No | No |
| Retained revision (`working_viewer.py`) | Yes (`/revisions/<id>/<sha>/viewer.html`) | **No** (regex mismatch) | **No** | **No** | **No** | Yes (`change_receipt`) | No |
| `parts view` (`commands/parts.py`) | **No (`file://`)** | **No** | **No** | Yes | Yes | No | Yes (`part_review`) |
| `view <file>` (`commands/view.py`) | **No (`file://`)** | **No** | **No** | **No** | **No** | Optional | No |
| `view <a> <b>` / `diff --view` (`commands/view.py`, `commands/diff.py`) | **No (`file://`)** | **No** | Yes | **No** | Diff PNGs only | Optional | No |

Four specific traps cause repeated failures in real workflows:

1. **Normal preview commands open `file://` viewers with Comments disabled (`#290`).** `agentcad view`, MCP `view(file=...)`, `diff --view`, and `parts view` write standalone HTML files and open `file://` URLs directly. Even `import` suggests `agentcad view <step>` in its `next_actions`, steering fresh agents away from the live HTTP viewer that `import` already started. When Comments is greyed out there, agents generalize that into claiming comments are unsupported.
2. **Retained live revisions disable Comments and drop context (`#328`).** The viewer gates comments on `location.pathname` matching `/projects/<64hex>/artifacts/<digits>/viewer.html`. Retained revisions under `--experimental-changes` serve at `/projects/<64hex>/revisions/r_<32hex>/<64hex>/viewer.html`, so Comments is disabled even inside the live HTTP viewer—with a tooltip telling the user to run `agentcad viewer open` while they are already in it. `working_viewer.prepare()` also omits `viewer_context`, `parts`, comparison geometry, and preview images.
3. **Agent configuration forks off the canonical viewer (`#290`).** `agentcad parts view` is currently the only way an agent can configure part focus/isolation/ghosting/notes for a human, and it does so by creating a separate `parts_review_*.html` file on `file://` without persistent comments.
4. **Human manipulation and verification friction in the live viewer (`#329`, `#330`, `#331`, `#332`).**
   - `#331`: Overlay mode renders existing pins and activates the "Click the surface you mean" HUD, but `commentableModel()` returns `null` for `overlay`, blocking placement with an unexplained `"Switch to A or B mode to place a surface pin."` message.
   - `#330`: `#label-left` and `#modes` are independently `position: absolute` at `top: 10px`, causing long revision IDs (`Retained · r_…`) to run underneath the mode toolbar when the right drawer is open or on narrower screens.
   - `#329`: `#spec-panel` (used by standard `--spec`/`--measure`/`--validation` and experimental `Change checks`) has no Close button, no `Escape` dismissal, and no toggle-off behavior.
   - `#332`: Uniform shaded 3D previews make concave hollow cavities (such as an upside-down domed lid) look filled; without an interactive cutaway/section plane or B-rep cutaway evidence, agents fall back to verbal reassurance from script intent rather than proving hollowness from saved geometry.

---

## Goals

1. **One canonical viewer:** Every normal CLI and MCP preview entry point opens or updates the same live loopback HTTP viewer with comments enabled and consistent capabilities.
2. **Zero double-init friction:** Opening a CAD file in an uninitialized folder automatically initializes the project on behalf of the user/agent so comments and live updates work immediately.
3. **Agent-configurable live views:** Agents can configure mode, comparison target, part visibility/isolation/focus/ghosting, camera preset, section/cutaway plane, drawer state, and handoff notes on the active canonical viewer from CLI or MCP.
4. **End-to-end MCP review parity:** MCP-only agents can open/configure the canonical viewer and read, reply to, create, mark addressed, resolve, and reopen spatial review comments directly.
5. **Clean human review UX:** Comments work on retained revisions and in Overlay mode; labels and toolbars never overlap; panels close cleanly while preserving camera and selection.
6. **Visual geometry evidence for cavities:** Both humans (interactive cutaway in the viewer) and agents (B-rep cutaway/underside renders + measured cavity/shell facts) can distinguish an open hollow part from a solid or sealed internal void without altering the model.

---

## Scope and terms

- **Canonical live viewer:** The local loopback HTTP application served by `agentcad.viewer_service` (`http://127.0.0.1:<port>/projects/<token>/...`), consisting of the persistent project shell (`project_viewer_page.py`) and the embedded Three.js viewer (`commands/view.py`).
- **Offline snapshot:** A self-contained HTML file (`viewer.html` or `*_viewer.html`) opened over `file://` for offline archiving or sharing. Explicitly labeled as a snapshot with a handoff back to the canonical live viewer; never presented as the normal interactive preview.
- **Viewer configuration:** A structured, declarative payload describing how the canonical viewer should present a model (mode, comparison target, part isolation/hiding/ghosting/focus, camera preset, section/cutaway plane, panel state, handoff note).
- **Retained revision:** A candidate revision managed under the `--experimental-changes` feature flag (`r_<32hex>`) with pinned check receipts and explicit promotion semantics.
- **Cavity / hollow evidence:** Visual and measured proof derived from the exact saved B-rep geometry (cutaway section, underside view, inner-face highlight, shell count, opening closure check, measured wall/headroom dimensions), strictly separated from design intent or script estimates.

---

## Product principles

1. **One viewer, not viewer families.** Users and agents should never need to know the difference between a "standalone viewer," a "parts review viewer," a "diff viewer," and a "live project viewer."
2. **Never silently drop capabilities.** If a feature is unavailable in a specific state (for example, an offline snapshot or disconnected local server), report the exact state and a concrete recovery action—never misrepresent it as globally unsupported or tell a user already in the live viewer to open the live viewer again.
3. **Preserve provenance and never mutate acceptance.** Viewing, configuring, slicing, or commenting on a model must never promote a candidate, advance the working revision, alter saved CAD bytes, or silently attach feedback to the wrong revision.
4. **Preserve security boundaries.** Keep loopback-only (`127.0.0.1`) binding, `Host`/`Origin`/`Sec-Fetch-Site` enforcement, `X-AgentCAD-Review-Token` project capability checks, and symlink/path-escape validation intact across all routes.
5. **Visual and measured proof over verbal reassurance.** When geometry is questioned, inspect the exact displayed artifact and show geometry-backed visual evidence.

---

## Requirements

### V1. Canonical viewer pipeline & entry-point unification (`#290`)

1. **Single canonical viewer builder:** Consolidate all `_render_unified` callers (`run`, `import`, `view`, `diff --view`, `parts view`, `working_viewer`) behind one builder module/helper that consistently populates `viewer_context`, `parts`/`groups` (when available), comparison geometry (when available), and preview/diff assets.
2. **Unified live HTTP routes:** Extend `viewer_service` and `project_viewer` to register and serve canonical view artifacts under `/projects/<token>/views/<view_id>/viewer.html` alongside `/projects/<token>/artifacts/<n>/viewer.html` and `/projects/<token>/revisions/<r_id>/<receipt_sha>/viewer.html`.
3. **Route every normal entry point to the live viewer:**
   - `agentcad view <file>` and MCP `view(file=...)` register the view in `viewer_service` and open/reuse the canonical HTTP URL rather than opening `file://`.
   - `agentcad view <file_a> <file_b>` and `agentcad diff --view` register the comparison view in `viewer_service` and open the canonical HTTP URL.
   - `agentcad parts view` registers/applies the configured part view in `viewer_service` and opens the canonical HTTP URL with comments enabled.
   - `agentcad view r_<id>` (with or without `--measure`/`--validation`) routes through the live HTTP viewer rather than falling back to `file://`.
4. **Auto-initialize on behalf of user/agent:**
   - When `agentcad view` (CLI or MCP) is invoked in a directory with no existing `agentcad.json` manifest (and no ancestor project), automatically bootstrap the project using `_bootstrap_manifest()` (matching `import --init`) after verifying build-root writability (`layout.preflight()`).
   - When an initialized project already exists in the current directory, ancestor, or configured `--build-dir`, reuse that project without re-initializing.
   - Report `project_initialized: true` in the JSON response when auto-init occurred so callers have clear provenance.
5. **Offline snapshots and existing `*_viewer.html` links:**
   - Standalone HTML files remain valid offline snapshots, clearly badged as offline snapshots rather than normal previews.
   - Embed the project's canonical live viewer URL/metadata in generated snapshots so opening a `file://` snapshot displays a clear banner and recovery action (`Open in live viewer to comment`) rather than a dead disabled Comments button.
   - If the local viewer service is not running when following a snapshot handoff, explain the connection state and provide the exact recovery action.
6. **Consistent structured responses and accurate wording:**
   - Standardize `project_viewer` (`url`, `canonical_url`, `comments_enabled`, `opened`, `reused`), `viewer_capabilities`, and `context` (`project_root`, `build_root`, `version`, `revision_id`, `selected_ids`) across `run`, `import`, `view`, `viewer`, `parts view`, and `inspect`.
   - Update `import_cmd.py` `next_actions`, `guide.py`, `docs.py`, and MCP tool docstrings so agents never choose a `file://` viewer over the canonical live viewer.
   - Ensure image-delivery wording in MCP and docs distinguishes image data attached to the tool response from confirmed human-visible display.

### V2. Live comments on retained revisions and all canonical routes (`#328`)

1. **Route-general review gate:** Update the viewer's review-availability check (`commands/view.py`) to accept all canonical live HTTP project routes (`/artifacts/\d+/viewer.html`, `/revisions/r_[a-f0-9]{32}/[a-f0-9]{64}/viewer.html`, and `/views/[a-zA-Z0-9_-]+/viewer.html`) while keeping `location.protocol === 'http:'`, same-origin, and `X-AgentCAD-Review-Token` enforcement intact.
2. **Exact revision provenance:**
   - `working_viewer.prepare()` populates `viewer_context` with exact `revision_id`, `receipt_sha256`, `label`, and `models` (and accepted baseline metadata where available).
   - `reviews.py` validates and stores optional `source_revision` and `receipt_sha256` alongside `source_version` and `source_label` so retained-revision comments bind strictly to the displayed revision and never silently attach to a different accepted/current numeric version.
   - Reopening the same retained revision displays its saved pins and comment threads accurately; switching to another revision keeps comments scoped accurately.
3. **No mutation of acceptance:** Creating, editing, submitting, replying to, or resolving comments on a retained revision must never accept/promote a candidate or advance the working revision.
4. **CLI/MCP read-back:** `agentcad review list/show/reply/mark-addressed/resolve/reopen` works seamlessly on comments created on retained revisions (as well as standard versions and ad-hoc views).
5. **Honest unavailable states:** When review genuinely cannot be reached (e.g., offline `file://` snapshot or stopped service), explain the real reason and concrete recovery step. Never instruct a user already in the live HTTP viewer to run `agentcad viewer open`.

### V3. Agent viewer configuration & MCP review parity (`#290`)

1. **Declarative Viewer Configuration contract:** Define a versioned JSON schema (`viewer_config`) supporting:
   - `mode`: `"single-a"`, `"single-b"`, `"side-by-side"`, `"overlay"`, `"agent-view"`, `"parts"`, `"spec"`
   - `parts`: `selected`, `focus`, `isolated`, `hidden`, `focus_group`, `isolated_groups`, `hidden_groups`, `ghost_rest`
   - `camera`: preset (`"iso"`, `"top"`, `"bottom"`, `"front"`, `"back"`, `"left"`, `"right"`, `"lower_iso"`) or explicit `[position, target]`
   - `section`: `{ enabled, axis: "x"|"y"|"z", offset_mm, flip }` (wired in PR 4)
   - `panels`: `{ spec_open?, comments_open? }`
   - `handoff`: `{ label, note, selected_entity_ids? }`
2. **Live tab steering:**
   - Expose configuration options via CLI (`agentcad viewer open` / `agentcad view` / `agentcad parts view`) and MCP (`viewer` / `view`).
   - Persist the active agent configuration revision/nonce on the project viewer state so `project_viewer_page.py` distinguishes **background rebuild swaps** (preserve user's current camera/mode/panels) from **explicit agent configuration updates** (apply the agent's requested view cleanly in the existing live tab without spawning a second viewer or losing unsent comment drafts).
3. **Local MCP review tools:** Expose local MCP tools in `src/agentcad/mcp/server.py` wrapping `agentcad review`:
   - `review_list(cwd, status=None, build_dir=None)`
   - `review_show(comment_id, cwd, build_dir=None)`
   - `review_comment(message, part_id, cwd, scope="current", version="current", point_mm=None, build_dir=None)`
   - `review_reply(comment_id, message, cwd, version=None, build_dir=None)`
   - `review_mark_addressed(comment_id, version, cwd, message=None, build_dir=None)`
   - `review_resolve(comment_id, cwd, message=None, version=None, build_dir=None)`
   - `review_reopen(comment_id, cwd, message=None, build_dir=None)`
4. **Inspect-to-viewer context handoff:** Ensure `inspect` responses carry project root, baseline/version/revision, and selected entity IDs plus a direct canonical viewer handoff action so moving from inspection images to 3D review preserves full context even across a fresh conversation.

### V4. Surface pin placement in Overlay mode (`#331`)

1. **Overlay raycasting and target selection:**
   - Support `currentMode === 'overlay'` in `commentableModel()`, `placementModelForRole()`, `surfaceCommentHit()`, and `onSurfaceCommentClick()`.
   - When arming placement in Overlay mode, show an explicit **Pin target** selector in the placement HUD using actual model labels (`Previous` / `Current`, with revision/model subtitles).
   - **Visibility rules:**
     - If only one model is visible (`visible-a` or `visible-b` checked, non-zero opacity), target that visible model automatically and reflect it in the HUD.
     - If both models are visible, default to `Current` (switchable to `Previous` in one click before placing) and clearly indicate on the hover preview which surface will be pinned.
     - If both models are hidden, do not invite clicks into empty space; display actionable status (`Show Previous or Current in Overlay controls to place a pin`).
2. **Exact coordinate and revision binding:**
   - Verify `overlayModelA.worldToLocal(hit.point)` and `overlayModelB.worldToLocal(hit.point)` produce the exact same CAD `point_mm` as single and side-by-side modes.
   - Store the exact `source_model`, `source_version` / `source_revision`, and `part_id` for the chosen target.
   - When `Both` scope is selected in the composer, retain the explicit `source_model` and `source_version`/`source_revision` of the hit surface and validate that both comparison models are present.
3. **Preserve comparison context:** Saving, sending, or canceling a comment in Overlay preserves `overlay` mode, camera pose, visibility checkboxes, and opacity sliders. Clicking a saved Overlay comment restores it accurately on the bound geometry.
4. **Consistent human-facing terminology:** Replace unexplained `A`/`B` references in placement/status/tooltip strings with `Previous`/`Current` (or `Retained` / model labels).

### V5. Coordinated non-overlapping topbar layout (`#330`)

1. **Coordinated layout container:** Replace independently positioned `#label-left` and `#modes` (`position: absolute; top: 10px`) with a single flex `#viewer-topbar` spanning `var(--viewer-width, 100vw)` (`flex-wrap: wrap; justify-content: space-between; gap: 8px 12px`).
2. **Safe label truncation with full identity access:**
   - Long revision IDs (e.g., `Retained · r_<32hex>`) and friendly names truncate cleanly (`text-overflow: ellipsis` or middle-elided display) without ever pushing into or sliding underneath `#modes`.
   - Preserve the full un-truncated identity in viewer state (`data-full-label`), native tooltip (`title`), and a compact click-to-copy button/interaction.
3. **Dynamic offset coordination:**
   - Track `#viewer-topbar`'s rendered height via `--topbar-height` (updated on resize, mode change, and `ResizeObserver`) and position `#overlay-controls`, `#part-controls`, `#label-right` (side-by-side), and `#comment-placement-hud` below it so wrapped toolbars never collide with floating panels or HUDs.
4. **All modes remain accessible:** Every enabled mode button remains visible, clickable, and keyboard-accessible with `#spec-panel` and/or `#comments-panel` open or closed, at both desktop (`1370×900`, `1400×900`) and narrow (`900×700`, `640×700`) viewports.

### V6. Clear close action for review/checks panel (`#329`)

1. **Visible Close control on `#spec-panel`:** Add a visible, keyboard-accessible Close button (`Close` / `×`, with accessible name e.g. `Close Change checks` / `Close Spec check` / `Close Validation`) in `#spec-panel .head`.
2. **Toggle & `Escape` dismissal:**
   - Clicking Close, clicking the active `#btn-spec` toolbar button, or pressing `Escape` (when not inside comment placement or an active text input) closes `#spec-panel` and restores the previous usable 3D mode (defaulting to `single-a` / `Retained` if opened directly in `spec` mode) and full canvas width.
   - Maintain explicit `aria-expanded` / `aria-pressed` state on `#btn-spec`.
3. **Preserve state and immutability:**
   - Closing restores canvas width while preserving camera pose (compensating aspect/distance so the model does not jump), part selection, and auto-rotate state.
   - Reopening `#spec-panel` shows the exact same pinned receipt/results; opening or closing never re-runs checks, mutates the revision, or changes acceptance.
4. **Experimental outer shell boundary:** The outer live shell's `Checks and diagnostics` panel (`#evidence-panel` in `project_viewer_page.py`) is gated behind `--experimental-changes`. A minimal Close button may be added if trivial, but full consolidation or visual polish of the `--experimental-changes` shell is intentionally deferred until that workflow leaves experimental status.

### V7. Hollow geometry visual evidence & interactive Section/Cutaway (`#332`)

1. **Interactive Section/Cutaway in the canonical 3D viewer:**
   - Add a `Section` control in `#viewer-tools` exposing axis (`X`, `Y`, `Z`), position slider in CAD mm across the model's bounding box, flip-side toggle, and reset.
   - Implement **stencil-capped solid cross-sections** in Three.js (`localClippingEnabled = true` + stencil cap pass) so slicing a solid displays a clearly filled cut cap, slicing an open hollow shell displays its wall cross-section surrounding an empty cavity, and slicing a sealed internal void displays both the void and the closing wall/floor.
   - Wire `section` state into `V3`'s declarative `ViewerConfig` (and `captureLiveState`/`restoreLiveState`) so agents can open or update the canonical viewer already sliced through the disputed feature, without creating a competing viewer.
2. **Deterministic B-rep cutaway & underside evidence for agents:**
   - Add `--section X|Y|Z[=offset_mm]` cutaway rendering to `agentcad render` (and MCP `render`) using OCCT B-rep half-space subtraction (`BRepAlgoAPI_Cut` with a bounding half-space) so cut faces are physically exact and visually unambiguous.
   - Support underside (`bottom` / `lower_iso`) views alongside existing `inspect` inner-face highlighting, transparent surroundings, and isolation while preserving exact project/revision/entity context.
   - Expose saved-geometry cavity/shell facts (solid/shell count to detect sealed internal voids, bottom-plane closure check, measured wall thickness / cavity headroom from saved B-rep geometry), keeping measured facts strictly separate from design estimates and explicitly stating what remains unverified if tools cannot establish a claim.
3. **Agent workflow guidance:**
   - Update `guide.py`, `docs.py`, and MCP docstrings so when a user questions whether a feature is hollow/open (e.g., *"it doesn't look empty"*), the agent inspects the exact displayed project/revision's saved CAD, provides visual + measured evidence (cutaway/underside/inner-face views and/or configured live viewer section), preserves the existing model, and never reassures from source-script intent alone.

---

## Illustrative Viewer Configuration contract

```json
{
  "schema_version": 1,
  "config_nonce": "cfg_01j...",
  "mode": "single-a",
  "camera": {
    "preset": "lower_iso"
  },
  "parts": {
    "focus": "lid",
    "isolated": ["lid"],
    "hidden": [],
    "ghost_rest": true
  },
  "section": {
    "enabled": true,
    "axis": "x",
    "offset_mm": 0.0,
    "flip": false
  },
  "panels": {
    "spec_open": false,
    "comments_open": true
  },
  "handoff": {
    "label": "Lid interior check",
    "note": "Sliced at X=0 mm to show 3.0 mm wall thickness and open underside."
  }
}
```

---

## Non-goals for this PRD

- **Polishing or redesigning the `--experimental-changes` outer shell:** The `Checks and diagnostics` panel and experimental header remain behind `--experimental-changes`; only the shared `#spec-panel` dismissal (`#329`) and live comment support (`#328`) are in scope.
- **Weakening viewer security:** Loopback-only binding, same-origin checks, `X-AgentCAD-Review-Token` validation, and symlink/path checks must not be relaxed.
- **Exact topological entity-bound comments and retry-safe writes:** Tracked separately in `#293` (this PRD preserves compatibility with future entity-targeted anchors without expanding into `#293`).
- **Hosted/cloud interactive 3D viewer:** The canonical viewer remains local-first on loopback HTTP.
- **Changing valid user geometry for preview clarity:** `#332` is an inspection/evidence improvement; correct designs must never be modified just to look hollow.

---

## Implementation boundaries

- **Viewer core & HTTP service:** `src/agentcad/commands/view.py`, `src/agentcad/viewer_service.py`, `src/agentcad/project_viewer.py`, `src/agentcad/project_viewer_page.py`, `src/agentcad/working_viewer.py` (plus a focused shared viewer-builder module if extracting Python assembly logic out of the 4,000-line `view.py` improves clarity).
- **Entry points & auto-init:** `src/agentcad/commands/run.py`, `src/agentcad/commands/import_cmd.py`, `src/agentcad/commands/diff.py`, `src/agentcad/commands/parts.py`, `src/agentcad/commands/viewer.py`, `src/agentcad/commands/init.py` (`_bootstrap_manifest`).
- **Reviews & MCP parity:** `src/agentcad/reviews.py`, `src/agentcad/commands/review.py`, `src/agentcad/mcp/server.py`.
- **Cutaway & geometry evidence:** `src/agentcad/render.py`, `src/agentcad/commands/render.py`, `src/agentcad/geometry_images.py`, `src/agentcad/commands/inspect_cmd.py`.
- **Agent-facing docs & public surface:** `src/agentcad/guide.py`, `src/agentcad/commands/docs.py`.
  - Keep CLI changes under existing top-level commands (`viewer`, `view`, `parts`, `review`, `render`, `inspect`) where possible so `tests/test_public_surface.py` stays stable; if any top-level command or `agentcad docs` section is added or removed, regenerate `tests/fixtures/public_surface.json` and mirror the update on `agentcad.dev/docs` in `jdilla1277/agentcad-internal`.
  - Bump `project_viewer.PROTOCOL` only when the control/service HTTP protocol changes, preserving the authenticated `agentcad viewer stop` upgrade path.

---

## Acceptance and evaluation

### Automated test coverage

- **Unit & CLI tests (`pytest`):**
  - Canonical viewer builder populates consistent `viewer_context`, parts, comparison, and capability fields across all entry points.
  - Auto-init on `agentcad view` in an uninitialized folder creates a valid project manifest once, reuses existing projects without overwriting, and fails cleanly on unwritable paths.
  - Retained-revision comments persist exact `source_revision`/`receipt_sha256`, survive reload, never alter acceptance/working selection, and reject invalid origin/token/paths.
  - MCP `review_*` tools and MCP `view`/`viewer` configuration options round-trip structured JSON cleanly.
  - B-rep cutaway render (`--section`) and cavity/shell measurements accurately separate all three `#332` geometries: (1) truly hollow open domed lid, (2) solid lookalike with identical outer silhouette, and (3) domed lid with a closed bottom (sealed internal void).
- **Browser tests (`AGENTCAD_BROWSER_SMOKE=1 pytest -m browser` on Chromium & WebKit):**
  - Comments create, draft, edit, send, reply, resolve, and reload across: standard numeric builds, `view <file>`, `parts view`, `diff --view`, pinned retained revisions, and live rebuild swaps.
  - Offline `file://` snapshots display the offline-snapshot banner and live-viewer handoff without claiming comments are globally unsupported.
  - Overlay mode (`#331`): both models visible at varying opacities, one model hidden, both hidden, overlapping surfaces, `Previous`/`Current` target switch, `Both` scope validation, cancel, and switching modes after save.
  - Topbar non-overlap (`#330`): explicit bounding-box non-overlap assertions for `#label-left`, `#label-right`, `#modes`, `#overlay-controls`, `#part-controls`, and `#comment-placement-hud` at `1400×900`, `1370×900`, `900×700`, and `640×700`, with drawers open and closed.
  - Panel dismissal (`#329`): open, close via Close button, close via active mode toggle, close via `Escape`, reopen with unchanged receipt, and verified camera/selection preservation.
  - Interactive Section/Cutaway (`#332`): toggling axis/offset/flip updates clipping planes and renders cleanly without WebGL errors, and survives live agent configuration updates.

### Agent friction checks

Per repository validation standards (`CLAUDE.md`), run a narrow fresh-agent friction check before finalizing PR 1, PR 2, and PR 4 (keeping friction artifacts under `.context/`):

- **Pre-registered scenarios:**
  1. **Unprompted canonical review (`#290` / `#328`):** Fresh agent imports or opens a CAD assembly in a fresh directory and is asked *"show me these four face IDs and let me leave feedback."* Verify it opens the canonical live comments-capable viewer without user explanation, preserves context, and retrieves a saved human comment.
  2. **Hollow cavity verification (`#332`):** Fresh agent is given each of the three lid fixtures (open hollow, solid lookalike, closed-bottom sealed void) with a neutral prompt (*"oh, it doesn't look empty currently — am I misunderstanding the design?"*). Verify it inspects the exact saved model, produces visual + measured evidence, distinguishes all three cases accurately, and never reassures from source intent alone.

---

## Delivery plan (one PR at a time)

Each PR is independently valuable, merges cleanly on `main`, and is reviewed before starting the next.

### PR 1 — Canonical live viewer, auto-init, and live comments everywhere (`#290` core + `#328`)

**Net benefit on merge:** Eliminates partial `file://` viewers across all normal commands, auto-initializes projects on `view`, and unblocks live comments on retained revisions.

- Introduce a single canonical viewer builder shared by `run`, `import`, `view`, `diff --view`, `parts view`, and `working_viewer`.
- Add `/projects/<token>/views/<view_id>/viewer.html` route in `viewer_service` and route `view`, `diff --view`, and `parts view` through the live HTTP viewer.
- Auto-bootstrap project initialization via `_bootstrap_manifest()` when `view` runs outside an initialized project.
- Fix `#328`: generalize the viewer's review-route check to all canonical live routes (keeping token/origin/path checks intact), pass full `viewer_context` from `working_viewer.py`, persist `source_revision`/`receipt_sha256` in `reviews.py`, support retained revisions in `agentcad review`, and replace misleading disabled-comment messages.
- Label standalone `file://` files as offline snapshots with a live-viewer handoff banner; fix `import` `next_actions`, `guide.py`, and `docs.py`.
- Tests: unit + CLI + Playwright browser suite + friction check.

### PR 2 — Agent viewer configuration and MCP review tools (`#290` completion)

**Net benefit on merge:** Agents can configure the live viewer tab directly from CLI or MCP and complete the full human-comment loop over MCP without shell access.

- Implement the declarative `ViewerConfig` contract across CLI (`viewer`, `view`, `parts view`), MCP (`viewer`, `view`), `viewer_service`, `project_viewer_page.py`, and `commands/view.py` (mode, comparison, parts/groups isolate/hide/focus/ghost, camera preset, drawer state, handoff note).
- Expose `review_list`, `review_show`, `review_comment`, `review_reply`, `review_mark_addressed`, `review_resolve`, and `review_reopen` in `src/agentcad/mcp/server.py`.
- Standardize `viewer_capabilities` and `context` across preview and `inspect` responses; tighten image-attachment vs human-visible wording.
- Tests: MCP + CLI + live-tab steering browser tests + end-to-end fresh-agent friction check.

### PR 3 — Overlay surface pinning, topbar layout, and panel close (`#331`, `#330`, `#329`)

**Net benefit on merge:** Fixes the three core everyday UI bugs in the canonical viewer (can optionally be split into PR 3a for `#331` and PR 3b for `#330` + `#329`).

- `#331`: Overlay pin placement with `Previous`/`Current` target selector, visibility awareness, exact CAD coordinate binding, preserved camera/opacity, validated `Both` scope, and removal of `A`/`B` jargon.
- `#330`: Coordinated wrapping `#viewer-topbar`, clean truncation + copy/tooltip for long revision IDs, and `--topbar-height`-driven offsets for controls and HUDs.
- `#329`: Visible Close button, `Escape` dismissal, and toggle behavior on `#spec-panel` with camera/selection preservation (leaving the `--experimental-changes` outer shell out of scope for visual redesign).
- Tests: Playwright tests for Overlay pinning matrix, multi-viewport bounding-box non-overlap checks, and open/close/reopen flows.

### PR 4 — Hollow geometry visual evidence and Section/Cutaway (`#332`)

**Net benefit on merge:** Gives humans an interactive cutaway right in the canonical viewer and gives agents deterministic cutaway/cavity evidence so hollowness is proven rather than asserted.

- Interactive Section/Cutaway plane in the canonical viewer (X/Y/Z axis, mm slider, flip, reset, stencil-capped solid cross-sections), integrated into PR 2's `ViewerConfig`.
- OCCT B-rep `--section` cutaway rendering + underside views + saved-geometry cavity/shell facts in `render` / `inspect` (CLI & MCP).
- Agent guidance updates + 3-fixture test suite (hollow open lid, solid lookalike, closed-bottom sealed void) + sub-agent friction check.
