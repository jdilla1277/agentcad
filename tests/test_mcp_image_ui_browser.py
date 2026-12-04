"""Browser bridge checks; actual host support is a separate acceptance gate."""
import json
import os

import pytest

from agentcad.mcp import image_ui

pytestmark = pytest.mark.browser
PNG = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII='


def test_viewer_bridge_switches_images_fits_and_handles_empty_results(tmp_path):
    if os.environ.get('AGENTCAD_BROWSER_SMOKE') != '1':
        pytest.skip('set AGENTCAD_BROWSER_SMOKE=1 to run browser smoke tests')
    from playwright.sync_api import sync_playwright, expect

    # Match the MCP Apps default CSP relevant to this self-contained viewer.
    csp = "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; connect-src 'none'"
    html = image_ui.html().replace('<head>', '<head><meta http-equiv="Content-Security-Policy" content="' + csp + '">')
    fixture = '''<!doctype html><title>Simulated MCP Apps host</title><iframe id="view" sandbox="allow-scripts allow-same-origin" style="width:800px;height:800px"></iframe><script>
    window.messages=[];
    window.addEventListener('message',event=>{
      const frame=document.getElementById('view'); if(event.source!==frame.contentWindow)return;
      const msg=event.data; window.messages.push(msg);
      if(msg.method==='ui/initialize')event.source.postMessage({jsonrpc:'2.0',id:msg.id,result:{protocolVersion:msg.params.protocolVersion,hostInfo:{name:'browser-test',version:'1'},hostCapabilities:{},hostContext:{displayMode:'inline'}}},'*');
    });
    window.deliver=result=>document.getElementById('view').contentWindow.postMessage({jsonrpc:'2.0',method:'ui/notifications/tool-result',params:result},'*');
    document.getElementById('view').srcdoc=__HTML__;
    </script>'''.replace('__HTML__', json.dumps(html).replace('<', '\\u003c'))
    path = tmp_path / 'host.html'; path.write_text(fixture)
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, channel=os.environ.get('AGENTCAD_BROWSER_CHANNEL'))
        try:
            page = browser.new_page()
            errors, network = [], []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.on('request', lambda request: network.append(request.url))
            page.goto(path.as_uri())
            page.wait_for_function("window.messages.some(m=>m.method==='ui/notifications/initialized')")
            frame = page.frames[1]
            payload = {'title': 'Inspection', 'entity_id': 'face_v1_2', 'images': [
                {'label': 'front', 'data': PNG, 'mimeType': 'image/png'},
                {'label': '<img src=x onerror=alert(1)>', 'data': PNG, 'mimeType': 'image/png'},
            ], 'errors': [], 'operation_status': 'success'}
            page.evaluate('result=>window.deliver(result)', {'_meta': {image_ui.PAYLOAD_KEY: payload}})
            frame.wait_for_function("document.getElementById('image').naturalWidth===1")
            expect(frame.get_by_role('heading')).to_have_text('Inspection')
            frame.get_by_role('button', name='<img src=x onerror=alert(1)>', exact=True).click()
            expect(frame.locator('#caption')).to_have_text('face_v1_2 · <img src=x onerror=alert(1)>')
            assert frame.locator('img').count() == 1
            frame.get_by_role('button', name='Actual size', exact=True).click()
            expect(frame.locator('#viewport')).to_have_class('actual')
            frame.get_by_role('button', name='Fit image', exact=True).click()
            expect(frame.locator('#viewport')).not_to_have_class('actual')
            page.evaluate('result=>window.deliver(result)', {'_meta': {image_ui.PAYLOAD_KEY: {'images': [], 'errors': [], 'operation_status': 'success'}}})
            expect(frame.locator('#figure')).to_be_hidden()
            expect(frame.locator('#notice')).to_contain_text('no preview images')
            page.evaluate('result=>window.deliver(result)', {'isError': True})
            expect(frame.locator('#notice')).to_contain_text('could not complete')
            assert not errors
            assert not any(url.startswith(('http:', 'https:')) for url in network)
        finally:
            browser.close()
