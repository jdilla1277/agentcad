import asyncio,json
import httpx,pytest
from click.testing import CliRunner
from agentcad.cloud import CloudClient,CloudError
from agentcad.commands.cloud import cloud
BALANCE={'status':'success','currency':'USD','environment':'live','payment_shortfall_usd':'0','spending_blocked':False,'billing_mode':'trial','signup_credit_usd':'100','trial_credit_usd':'100','paid_credit_usd':'0','reserved_credit_usd':'0','available_credit_usd':'100','amount_due_usd':'0','payments_enabled':False,'credit_expires_at':None}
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
@pytest.mark.parametrize('value',[{**BALANCE,'available_credit_usd':'NaN'},{**BALANCE,'available_credit_usd':100},{'status':'success'},{**BALANCE,'environment':'test'}])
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

TOPUP='tup_'+'a'*24
CHECKOUT={'status':'success','environment':'test','currency':'USD','top_up_id':TOPUP,'amount_usd':'20.00','checkout_url':'https://checkout.stripe.com/c/pay/cs_test_first','checkout_state':'open'}
def test_test_topup_creation_uses_saved_key_and_never_accepts_a_live_checkout():
 calls=[]
 def handler(request):
  calls.append(request)
  return httpx.Response(200,json=CHECKOUT if request.method=='POST' else {**CHECKOUT,'checkout_state':'paid','credited_usd':'20','dispute_open':False})
 with CloudClient('https://api.example.test','key_'+'a'*24,'s'*48,transport=httpx.MockTransport(handler)) as client:
  result=client.billing_top_up('20.00','request-key-000000','credit-terms-v1',test_mode=True);assert result['environment']=='test'
  assert client.billing_top_up_status(TOPUP,test_mode=True)['credited_usd']=='20'
  with pytest.raises(CloudError):client.billing_top_up('20.00','request-key-000000','credit-terms-v1',test_mode=False)
  with pytest.raises(CloudError):client.billing_top_up('0.10','request-key-000000','credit-terms-v1',test_mode=True)
 assert len(calls)==2;assert json.loads(calls[0].content)['idempotency_key']=='request-key-000000';assert json.loads(calls[0].content)['test_mode'] is True
 for bad in [{**CHECKOUT,'environment':'live'},{**CHECKOUT,'checkout_url':'https://evil.test/pay'},{**CHECKOUT,'amount_usd':'50'}]:
  with CloudClient('https://api.example.test','key_'+'a'*24,'s'*48,transport=httpx.MockTransport(lambda _:httpx.Response(200,json=bad))) as client:
   with pytest.raises(CloudError):client.billing_top_up('20','request-key-000000','credit-terms-v1',test_mode=True)
def test_test_topup_cli_and_mcp_use_the_real_dispatcher(monkeypatch):
 import agentcad.mcp.server as server
 import webbrowser
 opened=[]
 monkeypatch.setattr(webbrowser,'open',lambda url: opened.append(url) or True)
 calls=[]
 def handle(request):calls.append(request);return httpx.Response(200,json=CHECKOUT if request.method=='POST' else {**CHECKOUT,'checkout_state':'paid','credited_usd':'20','dispute_open':False})
 monkeypatch.setattr(CloudClient,'from_env',classmethod(lambda cls:cls('https://api.example.test','key_'+'a'*24,'s'*48,transport=httpx.MockTransport(handle))))
 args=['billing','top-up','--amount-usd','20','--idempotency-key','request-key-000000','--accept-credit-terms','credit-terms-v1','--test-mode']
 result=CliRunner().invoke(cloud,args);assert result.exit_code==0,result.stdout
 assert json.loads(result.stdout)['browser_opened'] is True
 result=CliRunner().invoke(cloud,args+['--no-browser']);assert result.exit_code==0,result.stdout
 assert json.loads(result.stdout)['browser_opened'] is False
 result=CliRunner().invoke(cloud,['billing','top-up-status',TOPUP,'--test-mode']);assert result.exit_code==0,result.stdout
 assert asyncio.run(server.cloud_billing_top_up('20','request-key-000000','credit-terms-v1',test_mode=True))['environment']=='test'
 assert asyncio.run(server.cloud_billing_top_up_status(TOPUP,test_mode=True))['credited_usd']=='20'
 assert len(calls)==5
 assert opened==[CHECKOUT["checkout_url"]]
