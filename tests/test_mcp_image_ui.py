"""MCP Apps preserves saved evidence, budgets, and tool-only clients."""
import asyncio
import base64
import hashlib
import json
from types import SimpleNamespace

import pytest
from mcp.types import CallToolResult, ImageContent, TextContent

from agentcad.image_delivery import image_reference
from agentcad.mcp import image_ui, server

PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=')


def attachment():
    return ImageContent(type='image', mimeType='image/png', data=base64.b64encode(PNG).decode())


def test_ui_resource_and_tool_metadata_are_discoverable_without_changing_cloud():
    tools = {tool.name: tool for tool in asyncio.run(server.mcp.list_tools())}
    for name in ('inspect', 'render'):
        assert tools[name].meta['ui']['resourceUri'] == image_ui.URI
    assert tools['inspect'].outputSchema is None
    assert tools['render'].outputSchema is None
    assert not tools['cloud_inspect'].meta
    assert not tools['import_cad'].meta
    resources = asyncio.run(server.mcp.list_resources())
    ui = next(row for row in resources if str(row.uri) == image_ui.URI)
    assert ui.mimeType == image_ui.MIME_TYPE
    assert ui.meta['ui']['csp'] == {'connectDomains': [], 'resourceDomains': []}
    assert 'ui/notifications/tool-result' in server.image_viewer()


@pytest.mark.parametrize('caps,expected', [
    ({'extensions': {'io.modelcontextprotocol/ui': {'mimeTypes': [image_ui.MIME_TYPE]}}}, True),
    ({'experimental': {'io.modelcontextprotocol/ui': {'mimeTypes': [image_ui.MIME_TYPE]}}}, True),
    ({'extensions': {'io.modelcontextprotocol/ui': {'mimeTypes': ['text/plain']}}}, False),
    ({}, False),
])
def test_capability_negotiation_uses_current_session_not_client_name(caps, expected):
    params = SimpleNamespace(capabilities=SimpleNamespace(model_dump=lambda **kw: caps))
    context = SimpleNamespace(request_context=SimpleNamespace(session=SimpleNamespace(client_params=params)))
    assert image_ui.supported(SimpleNamespace(get_context=lambda: context)) is expected


def test_no_client_context_is_tool_only():
    assert image_ui.supported(server.mcp) is False


def test_tool_only_render_keeps_its_json_protocol_response(monkeypatch):
    original = {'status': 'error', 'message': 'Example render result', '_exit_code': 1}
    monkeypatch.setattr(server, '_invoke', lambda *a, **kw: original)
    content = asyncio.run(server.mcp.call_tool('render', {'step_file': 'missing.step', 'view': 'iso', 'cwd': '/tmp'}))
    assert len(content) == 1
    assert content[0].type == 'text'
    assert json.loads(content[0].text) == original


def test_inspect_ui_reuses_attachments_and_preserves_exact_budgeted_response():
    body = {'status': 'success', 'entity': {'id': 'face_v1_2'},
            'delivery': {'budget_satisfied': True, 'scope': 'complete_response'}}
    text = json.dumps(body)
    result = CallToolResult(content=[TextContent(type='text', text=text), attachment()],
                           structuredContent=body, _meta={'other': 'preserved'})
    shown = image_ui.present(result, operation='inspect')
    assert shown.content == result.content
    assert shown.content[0].text == text
    assert shown.structuredContent == body
    assert shown.meta['other'] == 'preserved'
    view = shown.meta[image_ui.PAYLOAD_KEY]
    assert view['entity_id'] == 'face_v1_2'
    assert base64.b64decode(view['images'][0]['data']) == PNG
    assert view['images'][0]['sha256'] == hashlib.sha256(PNG).hexdigest()
    assert view['display_status'] == 'not_verified'


def test_omitted_report_images_cannot_be_reintroduced_by_the_viewer():
    body = {'status': 'success', 'delivery': {'omitted_images': 3}}
    shown = image_ui.present(body, operation='inspect', descriptors=[{'png': '/not/read.png'}])
    assert shown.meta[image_ui.PAYLOAD_KEY]['images'] == []
    assert shown.structuredContent == body


def test_render_ui_keeps_all_source_references_and_does_not_add_model_images(tmp_path, monkeypatch):
    paths = []
    for name in ('front', 'right', 'top', 'iso'):
        path = tmp_path / (name + '.png'); path.write_bytes(PNG); paths.append(path)
    monkeypatch.setattr(image_ui, 'supported', lambda mcp: True)
    monkeypatch.setattr(server, '_invoke', lambda *a, **kw: {'status': 'success', 'renders': dict(zip(('front', 'right', 'top', 'iso'), map(str, paths)))})
    result = server.render('model.step', 'front,right,top,iso', str(tmp_path))
    assert isinstance(result, CallToolResult)
    view = result.meta[image_ui.PAYLOAD_KEY]
    assert [row['label'] for row in view['images']] == ['front', 'right', 'top', 'iso']
    assert len(result.structuredContent['image_artifacts']) == 4
    assert [block.type for block in result.content] == ['text']
    assert all(base64.b64decode(row['data']) == PNG for row in view['images'])


def test_changed_or_missing_render_fails_presentation_without_rerendering(tmp_path):
    path = tmp_path / 'original.png'; path.write_bytes(PNG)
    reference = image_reference(path)
    path.write_bytes(PNG + b'changed')
    attachments, descriptors, errors = image_ui.render_attachments([reference])
    assert attachments == descriptors == []
    assert errors[0]['reason'] == 'image_hash_mismatch'
    path.unlink()
    assert image_ui.render_attachments([reference])[2][0]['reason'] == 'image_unavailable'


def test_ui_limits_are_separate_from_and_do_not_remove_model_evidence(monkeypatch):
    monkeypatch.setattr(image_ui, 'MAX_IMAGES', 1)
    original = CallToolResult(content=[TextContent(type='text', text='{}'), attachment(), attachment()], structuredContent={'status': 'success'})
    result = image_ui.present(original, operation='inspect')
    assert result.content == original.content
    assert len(result.meta[image_ui.PAYLOAD_KEY]['images']) == 1
    assert result.meta[image_ui.PAYLOAD_KEY]['status'] == 'partial'


def test_failed_render_keeps_cad_failure_and_returns_no_preview(monkeypatch):
    monkeypatch.setattr(image_ui, 'supported', lambda mcp: True)
    monkeypatch.setattr(server, '_invoke', lambda *a, **kw: {'status': 'error', 'message': 'Invalid STEP', '_exit_code': 1})
    result = server.render('invalid.step', 'iso', '/tmp')
    assert result.structuredContent['status'] == 'error'
    assert result.meta[image_ui.PAYLOAD_KEY]['operation_status'] == 'error'
    assert result.meta[image_ui.PAYLOAD_KEY]['images'] == []
