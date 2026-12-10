"""Optional MCP Apps presentation of the exact PNGs returned by local tools."""
from __future__ import annotations

import base64
import hashlib
import json
from importlib.resources import files

from mcp.types import CallToolResult, TextContent

URI = 'ui://agentcad/images/viewer-v1.html'
MIME_TYPE = 'text/html;profile=mcp-app'
TOOL_META = {'ui': {'resourceUri': URI}, 'openai/outputTemplate': URI}
PAYLOAD_KEY = 'agentcad/imageViewer'
# Bound extra UI transport independently of the model's existing image budget.
MAX_BYTES = 16 * 1024 * 1024
MAX_IMAGES = 9


def html():
    return files('agentcad.mcp').joinpath('image_viewer.html').read_text(encoding='utf-8')


def supported(mcp):
    """Feature detect the current caller; never infer support from its name."""
    try:
        params = mcp.get_context().request_context.session.client_params
        caps = params.capabilities.model_dump(by_alias=True, exclude_none=True)
    except (AttributeError, LookupError, ValueError):
        return False
    ui = caps.get('extensions', {}).get('io.modelcontextprotocol/ui')
    if ui is None:
        ui = caps.get('experimental', {}).get('io.modelcontextprotocol/ui')
    return isinstance(ui, dict) and MIME_TYPE in ui.get('mimeTypes', [])


def present(result, *, operation, descriptors=(), errors=(), attachments=None):
    """Reuse Inspect's already-budgeted attachments; preserve its JSON audit.

    The UI payload goes only in result metadata, not model-visible JSON. This
    is evidence prepared for a viewer, not a claim the host displayed it.
    """
    if isinstance(result, CallToolResult):
        body = result.structuredContent or {}
        if attachments is None:
            attachments = [item for item in result.content if item.type == 'image']
    else:
        body = result
        if attachments is None:
            attachments = []
        result = CallToolResult(content=[TextContent(type='text', text=json.dumps(body))],
                                structuredContent=body)
    images, issues, total = [], list(errors), 0
    for index, item in enumerate(attachments):
        descriptor = descriptors[index] if index < len(descriptors) else {}
        try:
            raw = base64.b64decode(item.data, validate=True)
        except ValueError:
            issues.append({'message': 'A returned image could not be decoded.'})
            continue
        if item.mimeType != 'image/png' or not raw.startswith(b'\x89PNG\r\n\x1a\n'):
            issues.append({'message': 'A returned image is not a PNG.'})
            continue
        if len(images) >= MAX_IMAGES or total + len(raw) > MAX_BYTES:
            issues.append({'message': 'Additional images exceed the viewer limit. Saved image references remain in the tool response.'})
            continue
        total += len(raw)
        images.append({'data': item.data, 'mimeType': item.mimeType,
                       'label': descriptor.get('view') or descriptor.get('label') or f'Image {index + 1}',
                       'sha256': hashlib.sha256(raw).hexdigest()})
    entity = body.get('entity', {}).get('id')
    payload = {'title': 'Inspection' if operation == 'inspect' else 'Rendered views',
               'entity_id': entity, 'images': images, 'errors': issues,
               'operation_status': body.get('status'),
               'status': ('partial' if issues else 'ready') if images else 'no_images',
               'display_status': 'not_verified'}
    return result.model_copy(update={'meta': {**(result.meta or {}), **TOOL_META, PAYLOAD_KEY: payload}})


def render_attachments(references):
    """Read only saved, hash-pinned files; never regenerate a missing view."""
    from agentcad.image_delivery import ImageDeliveryError, read_saved_png
    from mcp.types import ImageContent

    attachments, descriptors, errors, total = [], [], [], 0
    for reference in references:
        if len(attachments) >= MAX_IMAGES or reference['total_bytes'] > MAX_BYTES - total:
            errors.append({'message': 'Additional views exceed the viewer limit. Saved image references remain in the tool response.'})
            continue
        try:
            raw = read_saved_png(reference['source_path'], reference['sha256'], max_bytes=MAX_BYTES - total)
        except ImageDeliveryError as exc:
            errors.append({'view': reference.get('view'), 'reason': exc.reason, 'message': str(exc)})
            continue
        total += len(raw)
        attachments.append(ImageContent(type='image', mimeType='image/png', data=base64.b64encode(raw).decode('ascii')))
        descriptors.append(reference)
    return attachments, descriptors, errors
