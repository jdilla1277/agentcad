"""Staged cloud clients preserve opt-in, retry identity and exact diagnostic bytes."""
import asyncio
import hashlib
import json

import httpx
import pytest
from click.testing import CliRunner
from agentcad.cli import cli
from agentcad.cloud import CloudClient, CloudError
from agentcad.mcp import server

P='prj_'+'a'*24
J='job_'+'b'*24
R='r_'+'c'*32
ROOT=f'/v1/projects/{P}'
SOURCE=b'broken Python'

def record():
    return {'project_id':P,'revision_id':R,'completed':True,'promotion_mode':'staged','current_advanced':False,
            'validation_state':'invalid','execution_status':'failed','experimental_changes':{'status':'work_in_progress'},
            'receipt':{'promotion_ready':False,'checks':[]},'artifacts':{'geometry':None,'source':{
                'path':f'revisions/{R}/source.py','available':True,'url':'https://untrusted.example/ignored',
                'sha256':hashlib.sha256(SOURCE).hexdigest(),'size_bytes':len(SOURCE)}}}

def client(handler):
    return CloudClient('https://api.example.test','key_'+'d'*24,'not-a-real-secret-'+'e'*24,transport=httpx.MockTransport(handler))

def test_stage_requires_opt_in_and_caller_key_before_io(tmp_path):
    with client(lambda r: pytest.fail('Unexpected network I/O')) as api:
        for options in ({'experimental_changes':False,'idempotency_key':'saved'}, {'experimental_changes':True},
                        {'experimental_changes':1,'idempotency_key':'saved'}):
            with pytest.raises(CloudError):api.stage(P,'missing.py','trial',cwd=str(tmp_path),**options)

def test_stage_uploads_only_selected_files_and_preserves_recovery_flag(tmp_path):
    (tmp_path/'model.py').write_bytes(SOURCE)
    (tmp_path/'checks.json').write_text('{"schema_version":1,"checks":[]}')
    calls=[]
    def handler(req):
        calls.append(req)
        assert req.url.path==ROOT+'/changes/runs'
        assert req.headers['Idempotency-Key']=='known-key'
        assert b'name="experimental_changes"\r\n\r\ntrue' in req.content
        assert b'name="requirements"' in req.content
        return httpx.Response(202,json={'id':J,'project_id':P,'kind':'staged_run','status':'queued'})
    with client(handler) as api:
        result=api.stage(P,'model.py','trial with spaces',cwd=str(tmp_path),idempotency_key='known-key',experimental_changes=True,requirements_file='checks.json')
    assert len(calls)==1 and result['idempotency_key']=='known-key'
    assert '--experimental-changes' in result['next_actions'][0]

def test_lost_staged_response_keeps_key_without_resubmitting(tmp_path):
    (tmp_path/'model.py').write_bytes(SOURCE)
    calls=[]
    def handler(req):
        calls.append(req);raise httpx.ReadTimeout('lost',request=req)
    with client(handler) as api,pytest.raises(CloudError) as caught:
        api.stage(P,'model.py','trial',cwd=str(tmp_path),idempotency_key='known',experimental_changes=True)
    assert len(calls)==1
    assert caught.value.details['idempotency_key']=='known'

def test_staged_job_fetches_retained_failure_without_claiming_acceptance():
    calls=[]
    def handler(req):
        calls.append(req)
        assert req.url.params['experimental_changes']=='true'
        if '/changes/' in req.url.path:return httpx.Response(200,json=record())
        return httpx.Response(200,json={'id':J,'project_id':P,'kind':'staged_run','status':'succeeded','revision_id':R,'execution_status':'failed','validation_state':'invalid'})
    with client(handler) as api:result=api.job(P,J,experimental_changes=True)
    assert len(calls)==2 and result['status']=='succeeded'
    assert result['change']['validation_state']=='invalid' and result['change']['current_advanced'] is False

def test_change_download_ignores_supplied_url_and_hash_checks_before_publish(tmp_path):
    wrong=[True]
    def handler(req):
        assert req.url.host=='api.example.test'
        assert req.url.params['experimental_changes']=='true'
        if '/artifact-info/' in req.url.path:
            info=record()['artifacts']['source'] if req.url.path.endswith('/source') else None
            return httpx.Response(404,json={}) if info is None else httpx.Response(200,json={**info,'project_id':P,'revision_id':R,'kind':'source'})
        if '/artifacts/' not in req.url.path:return httpx.Response(200,json=record())
        return httpx.Response(200,content=b'damaged source' if wrong[0] else SOURCE)
    target=tmp_path/'source.py';target.write_text('keep existing')
    with client(handler) as api:
        with pytest.raises(CloudError):
            api.change_download(P,R,str(target),kind='source',experimental_changes=True,overwrite=True)
        assert target.read_text()=='keep existing'
        wrong[0]=False
        result=api.change_download(P,R,str(target),kind='source',experimental_changes=True,overwrite=True)
        assert target.read_bytes()==SOURCE and result['sha256']==hashlib.sha256(SOURCE).hexdigest()
        with pytest.raises(CloudError):api.change_download(P,R,str(tmp_path/'none.step'),experimental_changes=True)
    assert not (tmp_path/'none.step').exists()
    assert not list(tmp_path.glob('.agentcad-download-*'))

def test_invalid_requirement_json_and_traversal_never_submits(tmp_path):
    (tmp_path/'model.py').write_bytes(SOURCE)
    (tmp_path/'checks.json').write_text('{"checks":NaN}')
    with client(lambda r:pytest.fail('Unexpected request')) as api:
        with pytest.raises(CloudError):api.stage(P,'model.py','trial',cwd=str(tmp_path),experimental_changes=True,idempotency_key='known',requirements_file='checks.json')
        with pytest.raises(CloudError):api.change(P,'../escape',experimental_changes=True)

def test_cli_and_local_mcp_preserve_staged_contract(tmp_path,monkeypatch):
    (tmp_path/'model.py').write_bytes(SOURCE)
    def handler(req):
        if req.method=='POST':return httpx.Response(202,json={'id':J,'project_id':P,'kind':'staged_run','status':'queued'})
        return httpx.Response(200,json=record())
    monkeypatch.setattr(CloudClient,'from_env',classmethod(lambda cls:client(handler)))
    args=['cloud','changes','run',P,str(tmp_path/'model.py'),'--label','trial','--idempotency-key','saved','--experimental-changes']
    response=CliRunner().invoke(cli,args)
    assert response.exit_code==0,response.output
    assert json.loads(response.stdout)['kind']=='staged_run'
    response=asyncio.run(server.cloud_stage(P,str(tmp_path/'model.py'),'trial',idempotency_key='saved',experimental_changes=True))
    assert response['_exit_code']==0 and response['kind']=='staged_run'
    shown=asyncio.run(server.cloud_change(P,R,experimental_changes=True))
    assert shown['current_advanced'] is False
    tools={t.name:t for t in asyncio.run(server.mcp.list_tools())}
    assert {'cloud_stage','cloud_change','cloud_change_download'}<=tools.keys()
    assert all(tools[n].inputSchema['additionalProperties'] is False for n in ('cloud_stage','cloud_change','cloud_change_download'))


def test_staged_poll_preserves_job_when_retained_evidence_is_damaged():
    def handler(req):
        if '/changes/' in req.url.path:return httpx.Response(404,json={'detail':'damaged evidence'})
        return httpx.Response(200,json={'id':J,'project_id':P,'kind':'staged_run','status':'failed','revision_id':R})
    with client(handler) as api,pytest.raises(CloudError) as caught:
        api.job(P,J,experimental_changes=True)
    assert caught.value.details['job']['id']==J


def test_pending_candidate_source_remains_readable_without_a_receipt():
    def handler(req):
        if '/changes/' in req.url.path:return httpx.Response(200,json={**record(),'completed':False,'receipt':None})
        return httpx.Response(200,json={'id':J,'project_id':P,'kind':'staged_run','status':'running','revision_id':R})
    with client(handler) as api:result=api.job(P,J,experimental_changes=True)
    assert result['change']['receipt'] is None
    assert '--experimental-changes' in result['next_actions'][0]


def test_artifact_only_download_does_not_need_receipt(tmp_path):
    def handler(req):
        if '/artifact-info/' in req.url.path:
            return httpx.Response(200,json={**record()['artifacts']['source'],'project_id':P,'revision_id':R,'kind':'source'})
        assert req.url.path==ROOT+f'/changes/{R}/artifacts/source.py'
        return httpx.Response(200,content=SOURCE)
    with client(handler) as api:
        result=api.change_download(P,R,str(tmp_path/'source.py'),kind='source',experimental_changes=True)
    assert result['diagnostic'] is True and (tmp_path/'source.py').read_bytes()==SOURCE


def test_original_staged_api_download_compatibility(tmp_path):
    def handler(req):
        if '/artifact-info/' in req.url.path:return httpx.Response(404,json={})
        if '/artifacts/' in req.url.path:return httpx.Response(200,content=SOURCE)
        return httpx.Response(200,json=record())
    with client(handler) as api:
        api.change_download(P,R,str(tmp_path/'source.py'),kind='source',experimental_changes=True)
    assert (tmp_path/'source.py').read_bytes()==SOURCE


def test_real_module_invocation_rejected_opt_in_has_nonzero_exit():
    import os,subprocess,sys
    from pathlib import Path
    env={**os.environ,'PYTHONPATH':str(Path(__file__).parents[1]/'src'),
         'AGENTCAD_API_URL':'https://api.example.test','AGENTCAD_KEY_ID':'key_'+'d'*24,
         'AGENTCAD_KEY_SECRET':'not-a-real-secret-'+'e'*24,'AGENTCAD_NO_LOG':'1'}
    env.pop('AGENTCAD_API_KEY',None)
    result=subprocess.run([sys.executable,'-m','agentcad','cloud','changes','show',P,R],env=env,
                           text=True,capture_output=True,timeout=30)
    assert result.returncode==1,result.stdout
    assert json.loads(result.stdout)['reason']=='experimental_changes_required'


def test_expired_artifact_does_not_fall_back_or_replace_existing_file(tmp_path):
    calls=[]
    def handler(req):
        calls.append(req)
        return httpx.Response(410,json={'detail':{'reason':'content_expired','message':'Expired content cannot be restored.'}})
    target=tmp_path/'source.py';target.write_text('keep existing')
    with client(handler) as api,pytest.raises(CloudError) as caught:
        api.change_download(P,R,str(target),kind='source',experimental_changes=True,overwrite=True)
    assert caught.value.reason=='content_expired'
    assert len(calls)==1 and '/artifact-info/' in calls[0].url.path
    assert target.read_text()=='keep existing'
