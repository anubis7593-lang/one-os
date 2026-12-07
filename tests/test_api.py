import pytest
from fastapi.testclient import TestClient
from src import db
from src.main import app
@pytest.fixture
def client(tmp_path,monkeypatch):
    monkeypatch.setattr(db,'DB',tmp_path/'test.db'); monkeypatch.delenv('ONE_TOKEN',raising=False)
    with TestClient(app) as c: yield c
def create(c,n='项目'):
    r=c.post('/api/projects',json={'name':n,'goal':'测试目标'}); assert r.status_code==201; return r.json()['id']
def detail(c,p): return c.get(f'/api/projects/{p}').json()
def act(c,p,t,a,e='证据'): return c.post(f'/api/projects/{p}/tasks/{t}',json={'action':a,'evidence':e})
def test_projects_and_workflow(client):
    a,b=create(client,'A'),create(client,'B'); x=detail(client,a)['tasks'][0]['id']; y=detail(client,b)['tasks'][0]['id']
    assert act(client,b,x,'start').status_code==404
    assert act(client,a,x,'approve').status_code==409
    assert act(client,a,x,'start').status_code==200
    assert act(client,b,y,'start').status_code==200
    assert act(client,a,x,'submit','').status_code==422
    assert act(client,a,x,'submit').status_code==200
    assert act(client,a,x,'approve').status_code==200
    assert [t['status'] for t in detail(client,a)['tasks']][:2]==['done','ready']
    assert detail(client,b)['tasks'][0]['status']=='running'
def test_rejection(client):
    p=create(client); t=detail(client,p)['tasks'][0]['id']
    for i in range(3):
        for a in ['start','submit','reject']: assert act(client,p,t,a).status_code==200
    assert detail(client,p)['tasks'][0]['status']=='escalated'
    assert act(client,p,t,'start').status_code==409
    assert act(client,p,t,'replace').status_code==200
    assert detail(client,p)['tasks'][0]['attempts']==0
    assert len(detail(client,p)['events'])==11
def test_isolation_and_shared(client):
    a,b=create(client,'A'),create(client,'B')
    def k(scope): return client.post(f'/api/projects/{a}/knowledge',json={'title':scope,'body':'经验','scope':scope}).json()['id']
    priv,shared=k('private'),k('shared'); assert [x['id'] for x in detail(client,b)['knowledge']]==[shared]
    assert client.post(f'/api/projects/{b}/refs',json={'knowledge_id':priv}).status_code==404
    for _ in range(2): assert client.post(f'/api/projects/{b}/refs',json={'knowledge_id':shared}).status_code==200
    assert detail(client,b)['knowledge'][0]['linked']==1
    assert client.post(f'/api/projects/{a}/messages',json={'body':'A的指令'}).status_code==200
    assert detail(client,b)['messages']==[]
    assert len(detail(client,a)['messages'])==2
def test_access(client,monkeypatch):
    monkeypatch.setenv('ONE_TOKEN','secret'); assert client.get('/api/overview').status_code==401
    h={'X-One-Token':'secret'}; assert client.get('/api/overview',headers=h).status_code==200
    assert client.post('/api/projects',json={'name':'a','goal':'b'},headers={**h,'Origin':'https://evil.invalid'}).status_code==403
    assert client.get('/api/projects/999',headers=h).status_code==404
    assert client.get('/').status_code==200
    assert client.get('/static/app.js').status_code==200
def test_validation_and_employee(client):
    assert client.post('/api/projects',json={'name':'','goal':'a'}).status_code==422
    e={'dept':'tech','position':'前端','model':'test-model','state':'trial'}
    assert client.post('/api/employees',json=e).status_code==200
    assert client.post('/api/employees',json={**e,'state':'backup'}).status_code==200
    assert len(client.get('/api/overview').json()['employees'])==1
    assert client.post('/api/employees',json={**e,'dept':'unknown'}).status_code==422
    assert client.post('/api/rules',json={'body':'候选规则'}).status_code==200
    assert len(client.get('/api/overview').json()['rules'])==2
def test_optional_ai(client,monkeypatch):
    from src import gateway
    a,b=create(client,'A'),create(client,'B')
    assert client.post(f'/api/projects/{a}/ask',json={'body':'hi','confirm_paid':True}).status_code==503
    monkeypatch.setattr(gateway,'enabled',lambda:True)
    seen=[]
    monkeypatch.setattr(gateway,'ask',lambda prompt:(seen.append(prompt) or '测试响应',42))
    assert client.post(f'/api/projects/{a}/ask',json={'body':'hi'}).status_code==422
    k=client.post(f'/api/projects/{a}/knowledge',json={'title':'共享','body':'可以复用','scope':'shared'}).json()['id']
    client.post(f'/api/projects/{b}/refs',json={'knowledge_id':k})
    assert client.post(f'/api/projects/{b}/ask',json={'body':'hi','confirm_paid':True,'include_refs':True}).json()['total_tokens']==42
    assert '可以复用' in seen[0]
    assert detail(client,a)['messages']==[]
    assert detail(client,b)['messages'][-1]['role']=='assistant'
def test_project_assets(client):
    import base64
    a,b=create(client,'A'),create(client,'B')
    data={'name':'需求.txt','content':base64.b64encode('需求'.encode()).decode()}
    i=client.post(f'/api/projects/{a}/assets',json=data).json()['id']
    assert detail(client,b)['assets']==[]
    assert client.get(f'/api/projects/{b}/assets/{i}').status_code==404
    assert client.get(f'/api/projects/{a}/assets/{i}').content=='需求'.encode()
    assert client.post(f'/api/projects/{a}/assets',json={**data,'name':'../secret'}).status_code==422
    assert client.post(f'/api/projects/{a}/assets',json={**data,'content':'invalid!'}).status_code==422
def test_concurrent_claim(client):
    from concurrent.futures import ThreadPoolExecutor
    p=create(client); t=detail(client,p)['tasks'][0]['id']
    with ThreadPoolExecutor(max_workers=2) as ex:
        codes=list(ex.map(lambda _:act(client,p,t,'start').status_code,range(2)))
    assert sorted(codes)==[200,409]
def test_full_reference_workflow(client):
    p=create(client)
    for t in detail(client,p)['tasks']:
        for action in ['start','submit','approve']: assert act(client,p,t['id'],action).status_code==200
    assert all(t['status']=='done' for t in detail(client,p)['tasks'])
    assert client.get('/api/overview').json()['projects'][0]['done']==6
def test_evidence_history(client):
    p=create(client);t=detail(client,p)['tasks'][0]['id']
    act(client,p,t,'start');act(client,p,t,'submit','交付成果');act(client,p,t,'reject','接口错误')
    d=detail(client,p);assert d['tasks'][0]['result']=='交付成果';assert d['history'][0]['evidence']=='接口错误'
