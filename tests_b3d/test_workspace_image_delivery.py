"""Real saved geometry -> image attachment -> independently retryable workspace copy."""
import base64
import hashlib
import json
from pathlib import Path

from mcp.types import CallToolResult

from agentcad.mcp import server

REAL = Path(__file__).resolve().parents[1] / 'tests/fixtures/real_world/pump_manifold.step'


def _payload(result):
    return result.structuredContent if isinstance(result, CallToolResult) else result


def test_real_inspect_and_four_renders_deliver_to_two_chat_workspaces(tmp_path, monkeypatch):
    monkeypatch.setattr(server.image_ui, 'supported', lambda mcp: True)
    project = tmp_path / 'CAD project with spaces'; project.mkdir()
    workspace_one, workspace_two = tmp_path / 'chat one', tmp_path / 'chat two'
    workspace_one.mkdir(); workspace_two.mkdir()
    imported = _payload(server.import_cad(str(REAL), str(project), initialize=True,
                                         view=False, diff=False, report=False, full_response=True))
    assert imported['core']['status'] == 'success', imported
    step = project / imported['outputs']['step']
    saved = json.loads(step.with_name('geometry_manifest.json').read_text())
    face_id = next(key for key, row in saved['entities'].items() if row.get('kind') == 'face')
    result = server.inspect(str(step), str(project), entity_id=face_id, image=True,
                            delivery_dir=str(workspace_one))
    body = _payload(result)
    assert body['status'] == 'success', body
    assert body['entity']['id'] == face_id
    assert [item.type for item in result.content] == ['text', 'image']
    receipt = body['workspace_delivery']['files'][0]
    source = Path(receipt['source_path']); copied = Path(receipt['delivered_path'])
    assert source.read_bytes() == copied.read_bytes() == base64.b64decode(result.content[1].data)
    assert hashlib.sha256(copied.read_bytes()).hexdigest() == receipt['sha256']
    assert body['workspace_delivery']['display_status'] == 'not_verified'
    viewer = result.meta[server.image_ui.PAYLOAD_KEY]
    assert base64.b64decode(viewer['images'][0]['data']) == source.read_bytes()
    assert viewer['images'][0]['sha256'] == receipt['sha256']
    render_result = server.render(str(step), 'front,right,top,iso', str(project), delivery_dir=str(workspace_two))
    rendered = _payload(render_result)
    assert rendered['status'] == 'success', rendered
    assert len(rendered['image_artifacts']) == len(rendered['workspace_delivery']['files']) == 4
    render_images = render_result.meta[server.image_ui.PAYLOAD_KEY]['images']
    assert [row['label'] for row in render_images] == ['front', 'right', 'top', 'iso']
    for row, reference in zip(render_images, rendered['image_artifacts']):
        assert base64.b64decode(row['data']) == Path(reference['source_path']).read_bytes()
        assert row['sha256'] == reference['sha256']
    before = source.stat().st_mtime_ns
    def forbidden(*args, **kwargs):
        raise AssertionError('Independent delivery must not invoke CLI or CAD')
    monkeypatch.setattr(server, '_invoke', forbidden)
    retry = server.deliver_image(str(source), receipt['sha256'], str(workspace_two), str(project))
    assert retry['status'] == 'success', retry
    assert Path(retry['workspace_delivery']['files'][0]['delivered_path']).read_bytes() == copied.read_bytes()
    assert source.stat().st_mtime_ns == before
    assert len(json.loads((project / 'agentcad.json').read_text())['versions']) == 1
