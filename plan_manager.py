"""Single-writer execution DAG manager, Python 3.10+, no model calls."""
import argparse
import hashlib
import json
from pathlib import Path
from preprocessor import save
from state_manager import load as load_state


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def validate(plan):
    if not isinstance(plan, dict) or not isinstance(plan.get('goal'), str) or not isinstance(plan.get('steps'), list):
        raise ValueError('Expected goal and steps')
    steps = {}
    for s in plan['steps']:
        if not isinstance(s, dict) or not isinstance(s.get('id'), str) or not s['id'] or s['id'] in steps:
            raise ValueError('Missing or duplicate step ID')
        if not isinstance(s.get('description'), str) or not s['description'].strip():
            raise ValueError('Missing description')
        for field in ('depends_on', 'required_facts', 'produced_facts'):
            v = s.get(field, [])
            if not isinstance(v, list) or any(not isinstance(x, str) or not x for x in v) or len(set(v)) != len(v):
                raise ValueError(f'Invalid {field}: {s["id"]}')
        if s.get('status') not in ('pending', 'running', 'completed', 'failed', 'stale'):
            raise ValueError('Invalid step status')
        if set(s.get('required_facts', [])) & set(s.get('produced_facts', [])):
            raise ValueError('A step cannot require and produce the same fact')
        steps[s['id']] = s
    visiting, done = set(), set()
    def visit(k):
        if k in visiting: raise ValueError('Dependency cycle: '+k)
        if k in done: return
        if k not in steps: raise ValueError('Unknown step: '+k)
        visiting.add(k)
        for d in steps[k].get('depends_on', []): visit(d)
        visiting.remove(k); done.add(k)
    for k in steps: visit(k)
    return steps


def fingerprint(fact):
    return hashlib.sha256(json.dumps(fact, sort_keys=True, allow_nan=False).encode()).hexdigest()


def snapshot(s, facts):
    ids = set(s.get('required_facts', [])) | set(s.get('produced_facts', []))
    return {k: fingerprint(facts[k]) for k in sorted(ids) if k in facts and facts[k]['status'] == 'verified'}


def sync(steps, facts):
    # Detect changed, missing or no-longer-verified facts, even after re-verification.
    changed = True
    while changed:
        changed = False
        for s in steps.values():
            if s['status'] not in ('completed', 'running'): continue
            deps_ok = all(steps[d]['status'] == 'completed' for d in s.get('depends_on', []))
            ids = set(s.get('required_facts', []))
            if s['status'] == 'completed': ids.update(s.get('produced_facts', []))
            current = {k: fingerprint(facts[k]) for k in ids if k in facts and facts[k]['status'] == 'verified'}
            if not deps_ok or len(current) != len(ids) or current != s.get('snapshot', {}):
                s['status'] = 'stale'; s.pop('snapshot', None); changed = True


def ready(s, steps, facts):
    return (s['status'] in ('pending', 'stale', 'failed')
            and all(steps[d]['status'] == 'completed' for d in s.get('depends_on', []))
            and all(k in facts and facts[k]['status'] == 'verified' for k in s.get('required_facts', [])))


def fresh(draft):
    # Never trust statuses or completion evidence supplied by the model.
    plan = {'goal': draft['goal'], 'steps': []}
    for s in draft['steps']:
        plan['steps'].append({**{k:s[k] for k in ('id','description')}, **{k:s.get(k,[]) for k in ('depends_on','required_facts','produced_facts')}, 'status':'pending'})
    validate(plan)
    return plan


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('plan', type=Path)
    p.add_argument('state', type=Path)

    sub = p.add_subparsers(dest='cmd', required=True)

    for cmd in ('init', 'revise'):
        sub.add_parser(cmd).add_argument('draft', type=Path)

    for cmd in ('validate', 'ready', 'progress', 'sync'):
        sub.add_parser(cmd)

    sub.add_parser('start').add_argument('id')

    for cmd in ('complete', 'fail'):
        q = sub.add_parser(cmd)
        q.add_argument('id')
        q.add_argument('note')

    a = p.parse_args()
    facts = load_state(a.state)['facts']

    if a.cmd in ('init', 'revise'):
        if a.cmd == 'init' and a.plan.exists():
            raise FileExistsError(a.plan)

        if a.cmd == 'revise' and not a.plan.exists():
            raise FileNotFoundError(a.plan)

        # Conservative revision: reset progress
        # rather than trust obsolete steps.
        save(a.plan, fresh(read(a.draft)))
        return

    plan = read(a.plan)
    steps = validate(plan)

    sync(steps, facts)
    save(a.plan, plan)

    if a.cmd == 'validate':
        print('DAG valid')
        return

    if a.cmd == 'sync':
        return

    if a.cmd == 'ready':
        print(json.dumps([
            s for s in steps.values()
            if ready(s, steps, facts)
        ], indent=2))
        return

    if a.cmd == 'progress':
        print(json.dumps({
            'all_completed': all(
                s['status'] == 'completed'
                for s in steps.values()
            ),
            'steps': [
                {
                    'id': s['id'],
                    'status': s['status'],
                    'description': s['description'],
                    'ready': ready(s, steps, facts)
                }
                for s in steps.values()
            ]
        }, indent=2))
        return

    s = steps[a.id]

    if a.cmd == 'start':
        if not ready(s, steps, facts):
            raise ValueError('Step not ready')

        s['status'] = 'running'

        s['snapshot'] = {
            k: fingerprint(facts[k])
            for k in s.get('required_facts', [])
        }

        s.pop('note', None)

        # NEW: Save execution status before returning context.
        save(a.plan, plan)

        # NEW: Return only the information required
        # for the current execution step.
        context = {
            'step_id': s['id'],
            'description': s['description'],
            'status': s['status'],
            'required_facts': {
                k: facts[k]
                for k in s.get('required_facts', [])
            },
            'produced_facts': s.get('produced_facts', [])
        }

        print(json.dumps(
            context,
            indent=2,
            ensure_ascii=False
        ))

        return

    elif a.cmd == 'complete':
        if s['status'] != 'running':
            raise ValueError(
                'Step not running or inputs changed'
            )

        if not a.note.strip():
            raise ValueError('Completion evidence required')

        if any(
            k not in facts or facts[k]['status'] != 'verified'
            for k in s.get('produced_facts', [])
        ):
            raise ValueError('Produced facts must be verified')

        s['status'] = 'completed'
        s['snapshot'] = snapshot(s, facts)
        s['note'] = a.note

    elif a.cmd == 'fail':
        if s['status'] != 'running':
            raise ValueError('Step not running')

        s['status'] = 'failed'
        s['note'] = a.note
        s.pop('snapshot', None)

    save(a.plan, plan)


if __name__ == '__main__':
    main()

if __name__=='__main__': main()
