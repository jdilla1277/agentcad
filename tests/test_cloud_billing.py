import asyncio,json
import httpx,pytest
from click.testing import CliRunner
from agentcad.cloud import CloudClient,CloudError
from agentcad.commands.cloud import cloud
BALANCE={'status':'success','currency':'USD','billing_mode':'trial','signup_credit_usd':'100','trial_credit_usd':'100','paid_credit_usd':'0','reserved_credit_usd':'0','available_credit_usd':'100','amount_due_usd':'0','payments_enabled':False,'credit_expires_at':None}
def test_read_balance_and_statement_do_not_change_credit_or_start_payment():
 calls=[]
 def handle(request):
  calls.append(request)
  return httpx.Response(200,json=BALANCE if request.url.path=='/v1/billing' else {'status':'success','currency':'USD','entries':[],'next_cursor':None})
 with CloudClient('https://api.example.test','key_'+'a'*24,'s'*48,transport=httpx.MockTransport(handle)) as c:
  assert c.billing()['available_credit_usd']=='100';assert c.billing_statement(limit=25)['entries']==[]
  with pytest.raises(CloudError):c.billing_statement(limit=101)
 assert [r.method for r in calls]==['GET','GET'];assert calls[1].url.params['limit']=='25'
def test_billing_cli_and_local_mcp_share_adapter(monkeypatch):
 import agentcad.commands.cloud as commands
 import agentcad.mcp.server as server
 calls=[]
 def fake(op,**kw):calls.append((op,kw));return {'status':'success'}
 monkeypatch.setattr(commands,'cloud_call',fake)
 runner=CliRunner();assert runner.invoke(cloud,['billing','status']).exit_code==0
 assert runner.invoke(cloud,['billing','statement','--limit','5']).exit_code==0
 async def tool(op,**kw):return fake(op,**kw)
 monkeypatch.setattr(server,'_cloud_tool',tool)
 asyncio.run(server.cloud_billing());asyncio.run(server.cloud_billing_statement(limit=5))
 assert [v[0] for v in calls]==['billing','billing_statement']*2
@pytest.mark.parametrize('value',[{**BALANCE,'available_credit_usd':'NaN'},{**BALANCE,'available_credit_usd':100},{'status':'success'}])
def test_balance_refuses_unverified_amounts(value):
 with CloudClient('https://api.example.test','key_'+'a'*24,'s'*48,transport=httpx.MockTransport(lambda _:httpx.Response(200,json=value))) as c:
  with pytest.raises(CloudError):c.billing()

def test_real_cli_and_mcp_dispatch_reaches_the_balance_transport(monkeypatch):
 import agentcad.mcp.server as server
 calls=[]
 def handle(request):
  calls.append(request.url.path)
  return httpx.Response(200,json=BALANCE if request.url.path=='/v1/billing' else {'status':'success','currency':'USD','entries':[],'next_cursor':None})
 monkeypatch.setattr(CloudClient,'from_env',classmethod(lambda cls:cls('https://api.example.test','key_'+'a'*24,'s'*48,transport=httpx.MockTransport(handle))))
 for args in [['billing','status'],['billing','statement']]:
  r=CliRunner().invoke(cloud,args);assert r.exit_code==0,r.stdout;assert json.loads(r.stdout)['currency']=='USD'
  if args[-1]=='status':assert json.loads(r.stdout)['billing_mode']=='trial'
 assert asyncio.run(server.cloud_billing())['available_credit_usd']=='100'
 assert asyncio.run(server.cloud_billing_statement())['entries']==[]
 assert calls==['/v1/billing','/v1/billing/statement']*2
