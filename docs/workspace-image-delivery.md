# Deliver local images to a chat workspace

AgentCAD can return an image to an agent without the chat showing a usable image to the human. Local MCP workspace delivery copies the saved PNG into a directory supplied by the current client, so the agent can use that copy in its final reply. It preserves the original render and image bytes.

This capability is available in source builds exposing `deliver_image`. Check MCP discovery before using it; AgentCAD 0.8.3 does not support these parameters. The first implementation covers `inspect(image=True)`, `render`, and independent retries. `import_cad`, cloud tools and the CLI are unchanged.

## Prefer the built-in image viewer

In source builds with MCP Apps support, local `inspect(image=True)`, image-bearing inspection reports, and `render` have an attached image viewer. A compatible host displays the saved PNGs directly, with view selection and fit/actual-size viewing. No workspace path or `delivery_dir` is required. Inspection reports reuse only their already-delivered image attachments, preserving the report's image and response budgets. Render's model-visible response remains JSON; its viewer images travel in UI-only metadata. Ordinary tool-only clients retain their existing responses.

Local MCP Apps display was verified in **ChatGPT Work on Mac**. Use Work for that setup. A separate ordinary Chat session did not expose the local server; that is a tool-availability distinction, not a PNG-rendering failure. Other clients and versions require their own display check. The standalone compatibility test passed in two fresh Work chats; the integrated inspect/render viewer needs its own end-to-end acceptance check before release.

The UI transport is bounded to nine images and 16 MiB of raw PNG bytes per result. Larger or unavailable views are reported in the viewer; the original saved image references remain in the tool response. A changed, missing or expired PNG is not silently regenerated. Tool success and prepared viewer data do not prove human-visible display. The viewer needs no external image URL and does not fabricate a `sandbox:` URL.

## Optional shared-filesystem fallback

`delivery_dir` is an optional AgentCAD convention for an explicitly shared local filesystem, not automatic ChatGPT workspace injection or a portable MCP display guarantee. For a user-visible integration, OpenAI recommends [MCP Apps](https://developers.openai.com/plugins/build/chatgpt-ui), associating tools with a UI resource. Its [desktop file-opening extension](https://github.com/openai/mcp-extensions/blob/main/docs/spec.md#opening-local-files) is available to MCP Apps only when the host advertises the capability. Plain MCP servers cannot assume that UI bridge exists.

Workspace copy support can remain a fallback for clients with a proven file presentation path. It does not replace host-level UI testing.

## Supply this chat's destination

The client/runtime supplies its current writable workspace path. The agent passes that path explicitly as `delivery_dir`; automatic injection would require separate host integration. Do not guess a path, create a lookalike directory, or remember a previous chat's workspace.

The directory must already exist and be writable on the **MCP server's filesystem**. A path in a remote chat container is not a shared directory on the Mac. If the filesystems differ, use [artifact retrieval](inspection-artifacts.md) and let the client save/register the received bytes instead.

## Inspect and deliver a highlighted face

Use a baseline and version-local face ID actually returned by AgentCAD:

```json
{
  "file": "/projects/holder/v1_original/output.step",
  "cwd": "/projects/holder",
  "entity_id": "face_v1_31",
  "image": true,
  "delivery_dir": "/current-chat-workspace"
}
```

The existing PNG attachment remains available to the model. The response also includes:

```json
{
  "workspace_delivery": {
    "status": "copied",
    "display_status": "not_verified",
    "files": [{
      "source_path": "/projects/holder/v1_original/inspection/face_....png",
      "delivered_path": "/current-chat-workspace/agentcad-<full-image-sha256>.png",
      "sha256": "<full-image-sha256>",
      "status": "copied"
    }]
  }
}
```

Use `delivered_path` with the client's supported file reference/presentation. Do not manufacture a `sandbox:` reference for a Mac filesystem path. Workspace copying does not establish that the host registered an artifact or that its final link will open. Verify the final link; verify inline image display separately.

Direct image requests support workspace delivery independently of report attachment budgets. For report/job/snapshot/artifact workflows, obtain a saved PNG reference and its hash, then use `deliver_image`. Combining `delivery_dir` with report or job controls is rejected before inspection work.

## Render and deliver several views

```json
{
  "step_file": "/projects/holder/v1_original/output.step",
  "view": "front,right,top,iso",
  "cwd": "/projects/holder",
  "delivery_dir": "/current-chat-workspace"
}
```

`image_artifacts` identifies each saved view by its source path and SHA-256 even when no delivery directory is supplied. When requested, `workspace_delivery.files` identifies the original and delivered copy for each view. The existing `renders` paths remain unchanged.

## Retry delivery without repeating CAD work

Call the local MCP `deliver_image` tool with a returned image path and hash:

```json
{
  "file": "/projects/holder/v1_original/inspection/face_....png",
  "sha256": "<full-image-sha256>",
  "delivery_dir": "/current-chat-workspace",
  "cwd": "/projects/holder"
}
```

No geometry loading, inspection or rendering occurs. Identical repeated requests verify and reuse the content-addressed destination. A new chat supplies its own directory to receive the same saved bytes. A changed, missing or expired source fails rather than producing new evidence. Source PNGs are limited to 128 MiB per image.

Copies are published atomically, and existing destination files are never overwritten. If a destination already contains different bytes or a symlink at the generated filename, delivery fails and leaves that path unchanged. Copies remain in the client workspace under the client's normal file lifecycle; they are not new project versions or managed inspection-cache entries.

## Distinguish the results

- Inspection/render status describes the CAD/image operation.
- `workspace_delivery.status` is `copied`, `partial`, `failed`, or `no_images`. Each file is `copied`, `reused`, or `failed`.
- Failed files retain their source reference and, when a hash is known, a `retry` action for `deliver_image`. Fix the destination and retry the copy instead of rendering again.
- `display_status: not_verified` means AgentCAD has not verified a final client link or inline display. Never interpret `copied` as `displayed`.

## Validate in the actual client

In two fresh chats, obtain two independently supplied workspace paths and explicitly pass each into a local MCP request. Confirm that the MCP process writes the copy, the source/copy hashes match, and a final link opens in each chat. Track inline display as a separate pass/fail result. Unit tests or seeing an image content block do not replace this client test.
