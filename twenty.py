"""Use the local Twenty sign-up and metadata APIs to create a dedicated demo workspace."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import json, requests, os
os.umask(0o077)
base='http://localhost:13000'
root=Path('.local')
key=root/'runtime/twenty'
session=requests.Session()
session.trust_env=False
session.headers.update({'Origin':base})
credentials='email:"operator@example.test",password:'+json.dumps((root/'twenty-password').read_text())
def gql(query,token=None,endpoint='/metadata'):
    headers={'Authorization':'Bearer '+token} if token else {}
    r=session.post(base+endpoint,json={'query':query},headers=headers,timeout=240)
    if not r.ok: raise RuntimeError(f'Twenty {endpoint}: HTTP {r.status_code}')
    data=r.json()
    if data.get('errors'):
        raise RuntimeError(data['errors'][0]['message'].replace((root/'twenty-password').read_text(),'[hidden]')[:170])
    return next(iter(data['data'].values()))
def provision():
    if key.read_text().strip():
        gql('{people(first:1){edges{node{id}}}}',key.read_text().strip(),'/graphql')
        return
    state=root/'workspace'
    if not state.exists():
        op='signIn' if (root/'registered').exists() else 'signUp'
        auth=gql('mutation{'+op+'('+credentials+'){tokens{accessOrWorkspaceAgnosticToken{token}}}}')
        (root/'registered').touch()
        token=auth['tokens']['accessOrWorkspaceAgnosticToken']['token']
        ws=gql('mutation{signUpInNewWorkspace(input:{displayName:"Arivien Foods"}){workspace{id}}}',token)
        state.write_text(ws['workspace']['id'])
    login=gql('mutation{getLoginTokenFromCredentials('+credentials+',origin:"'+base+'"){loginToken{token}}}')
    access=gql('mutation{getAuthTokensFromLoginToken(loginToken:"'+login['loginToken']['token']+'",origin:"'+base+'"){tokens{accessOrWorkspaceAgnosticToken{token}}}}')
    token=access['tokens']['accessOrWorkspaceAgnosticToken']['token']
    if not (root/'activated').exists():
        gql('mutation{activateWorkspace(data:{displayName:"Arivien Foods"}){id}}',token)
        (root/'activated').touch()
    roles=gql('{getRoles{id label}}',token)
    role=next(x['id'] for x in roles if x['label']=='Admin')
    expires=(datetime.now(timezone.utc)+timedelta(days=365)).strftime('%Y-%m-%dT%H:%M:%S.000Z')
    api=gql('mutation{createApiKey(input:{name:"Food Delivery Integration",roleId:"'+role+'",expiresAt:"'+expires+'"}){id}}',token)
    value=gql('mutation{generateApiKeyToken(apiKeyId:"'+api['id']+'",expiresAt:"'+expires+'"){token}}',token)['token']
    gql('{people(first:1){edges{node{id}}}}',value,'/graphql')
    key.write_text(value)
if __name__=='__main__':
    provision()
    print('Twenty CRM connected')
