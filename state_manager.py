import argparse, json
from pathlib import Path
from preprocessor import save


def validate(state):
    if not isinstance(state,dict) or state.get('version')!=1 or not isinstance(state.get('facts'),dict): raise ValueError('Invalid state schema')
    facts=state['facts']; visiting=set(); done=set()
    def visit(k):
        if k in visiting: raise ValueError('Dependency cycle: '+k)
        if k in done: return
        if k not in facts: raise ValueError('Unknown dependency: '+k)
        f=facts[k]
        if not isinstance(f,dict) or not isinstance(f.get('description'),str) or 'value' not in f: raise ValueError('Invalid fact: '+k)
        if f.get('kind') not in {'observed','derived','inferred'}: raise ValueError('Invalid kind: '+k)
        if f.get('status') not in {'unverified','verified','stale'}: raise ValueError('Invalid status: '+k)
        deps=f.get('dependencies',[])
        if not isinstance(deps,list) or any(not isinstance(d,str) for d in deps): raise ValueError('Invalid dependencies: '+k)
        if f['kind']=='observed' and (not isinstance(f.get('source'),dict) or not f['source'].get('file_id') or not isinstance(f['source'].get('location'),dict)): raise ValueError('Observed fact requires source: '+k)
        if f['kind']=='derived' and not deps: raise ValueError('Derived fact requires dependencies: '+k)
        if f['status']=='verified' and not f.get('verification'): raise ValueError('Missing verification evidence: '+k)
        visiting.add(k)
        for d in deps:
            visit(d)
            if f['status']=='verified' and facts[d]['status']!='verified': raise ValueError('Unverified dependency: '+d)
        visiting.remove(k); done.add(k)
    for k in facts: visit(k)
    json.dumps(state,allow_nan=False)
    return state


def load(path): return validate(json.loads(Path(path).read_text(encoding='utf-8')))


def invalidate(state, key):
    affected={key}; changed=True
    while changed:
        changed=False
        for k,f in state['facts'].items():
            if k not in affected and affected.intersection(f.get('dependencies',[])):
                affected.add(k); changed=True
    for k in affected-{key}:
        state['facts'][k]['status']='stale'; state['facts'][k].pop('verification',None)
    return sorted(affected-{key})


def put(state,key,fact):
    fact=dict(fact); fact['status']='unverified'; fact.pop('verification',None); fact.setdefault('dependencies',[])
    state['facts'][key]=fact; invalidate(state,key); return validate(state)


def mark_verified(state,key,evidence):
    if not isinstance(evidence,dict) or not evidence.get('method') or not evidence.get('details'): raise ValueError('Provide method and details')
    f=state['facts'][key]; f['status']='verified'; f['verification']=evidence
    return validate(state)

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('state')
    sub=p.add_subparsers(dest='command',required=True)

    sub.add_parser('init')
    sub.add_parser('validate')
    sub.add_parser('pending')

    q=sub.add_parser('get')
    q.add_argument('id')

    for cmd in ('put','verify'):
        q=sub.add_parser(cmd)
        q.add_argument('id')
        q.add_argument('json_file')

    a=p.parse_args()
    path=Path(a.state)

    if a.command=='init':
        if path.exists(): raise FileExistsError(path)
        save(path,{'version':1,'facts':{}})

    else:
        state=load(path)

        if a.command=='pending':
            print(json.dumps({
                k:v for k,v in state['facts'].items()
                if v['status']!='verified'
            },indent=2))

        elif a.command=='validate':
            print('State valid')

        # NEW: Retrieve a specific fact
        elif a.command=='get':
            fact=state['facts'].get(a.id)

            if fact is None:
                print(json.dumps({
                    'error':'Fact not found',
                    'id':a.id
                }))
                raise SystemExit(1)

            print(json.dumps({
                'id':a.id,
                **fact
            },indent=2,ensure_ascii=False))

        else:
            data=json.loads(
                Path(a.json_file).read_text(encoding='utf-8')
            )

            if a.command=='put':
                put(state,a.id,data)
            else:
                mark_verified(state,a.id,data)

            save(path,state)
