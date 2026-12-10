import asyncio
import json

import httpx
import pytest
from click.testing import CliRunner
from agentcad.cloud import CloudClient, CloudError
from agentcad.commands.cloud import cloud


def test_policy_client_uses_exact_confirmation_and_never_retries():
    calls = []
    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={'status':'success'})
    with CloudClient('https://api.example.test', 'key_'+'a'*24, 'secret'*8, transport=httpx.MockTransport(handler)) as client:
        client.retention()
        client.retention_preview(3600)
        client.retention_set(3600, 4, 'a'*64)
        for invalid in [True, 0, '3600']:
            with pytest.raises(CloudError): client.retention_preview(invalid)
    assert [r.method for r in calls] == ['GET','POST','PUT']
    assert [r.url.path for r in calls] == ['/v1/retention','/v1/retention/preview','/v1/retention']
    assert json.loads(calls[-1].content) == {'delete_after_seconds':3600,'expected_revision':4,'confirmation':'a'*64}


def test_cli_and_local_mcp_share_account_policy_adapter(monkeypatch):
    import agentcad.commands.cloud as commands
    import agentcad.mcp.server as server
    calls=[]
    def fake(operation, **kwargs):
        calls.append((operation, kwargs))
        return {'status':'success'}
    monkeypatch.setattr(commands,'cloud_call',fake)
    runner=CliRunner()
    assert runner.invoke(cloud,['retention','status']).exit_code == 0
    assert runner.invoke(cloud,['retention','preview','--after','1h']).exit_code == 0
    assert runner.invoke(cloud,['retention','set','--after','keep','--revision','2','--confirm','a'*64]).exit_code == 0
    assert calls[-1] == ('retention_set',{'delete_after_seconds':None,'expected_revision':2,'confirmation':'a'*64})
    async def tool(operation, **kwargs): return fake(operation,**kwargs)
    monkeypatch.setattr(server,'_cloud_tool',tool)
    asyncio.run(server.cloud_retention())
    asyncio.run(server.cloud_retention_preview(3600))
    asyncio.run(server.cloud_retention_set(None,2,'a'*64))
    assert [c[0] for c in calls] == ['retention','retention_preview','retention_set']*2
