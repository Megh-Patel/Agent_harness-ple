"""Controller for stage-isolated Pi reasoning. Runs in the serve container."""
from __future__ import annotations

import json
import shlex
from collections import Counter
from pathlib import PurePosixPath

from stage_prompts import build_stage_prompt


class WorkflowError(RuntimeError):
    pass


class WorkflowManager:
    def __init__(self, session, runner, workspace, *, max_retries=2,
                 reserve_sec=90, max_step_attempts=3, max_steps=60):
        self.session = session
        self.runner = runner
        self.workspace = workspace
        self.max_retries = max_retries
        self.reserve_sec = reserve_sec
        self.max_step_attempts = max_step_attempts
        self.max_steps = max_steps
        self.attempts = Counter()
        self.requirements = None
        self.phase = 'initialization'
        self.last_response = ''

    def budget(self, cap, fraction=1.0):
        left = self.session.time_left()
        if left is None:
            raise WorkflowError('Task deadline required by PiRunner')
        available = int(left - self.reserve_sec)
        if available < 10:
            raise WorkflowError('Insufficient time for another operation')
        return max(1, min(cap, available, max(10, int(available * fraction))))

    async def command(self, *args, timeout=30, allow_failure=False):
        command = 'cd ' + shlex.quote(self.workspace) + ' && ' + shlex.join(args)
        result = await self.session.exec(command, timeout_sec=self.budget(timeout))
        if result['exit_code'] != 0 and not allow_failure:
            raise WorkflowError('Deterministic command failed: ' + str(args[0]))
        return result['exit_code'] == 0

    async def read(self, name):
        return json.loads(await self.session.read_file(f'{self.workspace}/{name}'))

    async def write(self, name, value):
        await self.session.write_file(f'{self.workspace}/{name}',
                                      json.dumps(value, allow_nan=False).encode())

    async def clear(self, name):
        await self.command('rm', '-f', '--', name)

    async def stage(self, name, *, context=None, output=None, cap=180, fraction=.4):
        self.phase = name
        if output:
            await self.clear(output)
        prompt = build_stage_prompt(
            stage=name, scratch_dir=self.workspace,
            task_workdir=self.session.workdir,
            original_instruction=self.session.instruction, context=context)
        result = await self.runner.run(stage=name, prompt=prompt,
                                       timeout_sec=self.budget(cap, fraction))
        if not result.success:
            raise WorkflowError(f'Subprocess failed: {name}')
        self.last_response = result.response
        return await self.read(output) if output else None

    @staticmethod
    def validate_requirements(data):
        if not isinstance(data, dict) or not isinstance(data.get('objective'), str) or not data['objective'].strip():
            raise WorkflowError('Missing objective')
        for field in ('requirements', 'constraints', 'assumptions', 'source_roots',
                      'source_files', 'deliverables', 'calculation_requirements',
                      'success_criteria', 'uncertainties'):
            if not isinstance(data.get(field), list):
                raise WorkflowError('Invalid requirements field: ' + field)
        for field in ('requirements', 'deliverables'):
            ids = set()
            for item in data[field]:
                if not isinstance(item, dict) or not isinstance(item.get('id'), str) or not item['id'] or item['id'] in ids or not isinstance(item.get('description'), str) or not item['description'].strip():
                    raise WorkflowError('Invalid or duplicate item: ' + field)
                ids.add(item['id'])
        for path in data['source_roots'] + data['source_files']:
            if not isinstance(path, str) or not PurePosixPath(path).is_absolute() or '..' in PurePosixPath(path).parts:
                raise WorkflowError('Source paths must be absolute and normalized')
        ids = {r['id'] for r in data['requirements']}
        for item in data['deliverables']:
            path = item.get('path')
            if 'path' not in item or (path is not None and (not isinstance(path, str) or not PurePosixPath(path).is_absolute() or '..' in PurePosixPath(path).parts)):
                raise WorkflowError('Invalid deliverable path')
            if not isinstance(item.get('requirements'), list) or not set(item['requirements']) <= ids:
                raise WorkflowError('Invalid deliverable requirement references')

    async def understand(self):
        for _ in range(self.max_retries + 1):
            try:
                data = await self.stage('understand_task', output='task_requirements.json', cap=120, fraction=.18)
                self.validate_requirements(data)
                self.requirements = data
                return
            except (WorkflowError, ValueError, KeyError, TypeError, OSError):
                await self.session.log('workflow: requirements attempt rejected')
        raise WorkflowError('Requirements validation exhausted')

    async def preprocess(self):
        self.phase = 'preprocessing'
        roots = self.requirements['source_roots']
        files = self.requirements['source_files']
        # A single authorized root can use the existing preprocessor directly.
        if len(roots) == 1 and roots[0] != '/' and all(PurePosixPath(f).is_relative_to(PurePosixPath(roots[0])) for f in files):
            await self.command('python3', 'preprocessor.py', roots[0], self.workspace, timeout=120)
        else:
            # Targeted inventory for disjoint roots/files; no broad common-root scan.
            # Paths are relative to / for compatibility with the current verifier.
            code = '''
import hashlib, json, os
from pathlib import Path
from preprocessor import save
r = json.loads(Path('task_requirements.json').read_text())
scratch = Path.cwd().resolve()
paths = set()
for root in r['source_roots']:
    p = Path(root).resolve()
    if p == Path('/') or not p.is_dir() or p.is_relative_to(scratch):
        raise ValueError('Invalid source root')
    for folder, dirs, files in os.walk(p, followlinks=False):
        dirs[:] = [d for d in dirs if not (Path(folder)/d).is_symlink() and not (Path(folder)/d).resolve().is_relative_to(scratch)]
        paths.update(Path(folder)/f for f in files)
for name in r['source_files']:
    p = Path(name)
    if not p.is_file(): raise ValueError('Missing source file')
    paths.add(p)
entries = []
for p in sorted(paths):
    if p.is_symlink() or not p.is_file() or p.resolve().is_relative_to(scratch): continue
    p = p.resolve()
    rel = p.relative_to('/').as_posix()
    h = hashlib.sha256()
    with p.open('rb') as f:
        for chunk in iter(lambda: f.read(1048576), b''): h.update(chunk)
    entries.append({'id':hashlib.sha256(rel.encode()).hexdigest()[:24], 'path':rel, 'size':p.stat().st_size, 'sha256':h.hexdigest(), 'status':'deferred', 'records':0, 'reason':'Targeted inventory; inspect original source'})
save('file_inventory.json', {'root':'/', 'files':entries})
'''
            await self.command('python3', '-c', code, timeout=120)
        inventory = await self.read('file_inventory.json')
        if not isinstance(inventory.get('files'), list) or not isinstance(inventory.get('root'), str):
            raise WorkflowError('Invalid source inventory')

    async def verify(self, ids=None):
        self.phase = 'verification'
        await self.command('python3', 'state_manager.py', 'project_state.json', 'validate')
        facts = (await self.read('project_state.json'))['facts']
        selected = list(facts) if ids is None else list(dict.fromkeys(ids))
        if not selected:
            # An empty state is legitimate for tasks without factual inputs.
            report = {'passed': True, 'scope': 'full' if ids is None else 'targeted', 'checks': [], 'empty_selection': True}
            await self.write('verification.json', report)
            return report
        await self.clear('verification.json')
        args = ['python3', 'verifier.py', 'project_state.json', 'file_inventory.json', '--report', 'verification.json']
        if ids is not None:
            for key in selected:
                args.extend(['--fact', key])
        ok = await self.command(*args, timeout=90, allow_failure=True)
        report = await self.read('verification.json')
        expected_scope = 'full' if ids is None else 'targeted'
        if report.get('scope') != expected_scope or not isinstance(report.get('checks'), list):
            raise WorkflowError('Incompatible or invalid verifier report')
        report['passed'] = bool(ok and report.get('passed') is True and not report.get('has_failures') and not report.get('requires_review') and all(k in facts and facts[k]['status'] == 'verified' for k in selected))
        return report

    async def verify_and_correct(self, ids=None):
        for attempt in range(self.max_retries + 1):
            report = await self.verify(ids)
            if report['passed']:
                return
            if attempt == self.max_retries:
                break
            await self.stage('correct_facts', context={'fact_ids': ids}, cap=150, fraction=.35)
        raise WorkflowError('Fact verification gate failed')

    async def extract(self):
        notes = await self.stage('extract_facts', output='extraction_notes.json', cap=240, fraction=.35)
        if not isinstance(notes, dict) or any(not isinstance(notes.get(k), list) for k in ('requirements_covered','requirements_unresolved','missing_information','inspection_limitations')):
            raise WorkflowError('Invalid extraction notes')
        await self.verify_and_correct()

    async def plan_command(self, *args, allow_failure=False):
        return await self.command('python3', 'plan_manager.py', 'plan.json', 'project_state.json', *args, allow_failure=allow_failure)

    async def validate_draft(self):
        # Strengthen existing DAG validation with producer ancestry checks.
        code = '''
from plan_manager import fresh, read, validate
from state_manager import load
steps = validate(fresh(read('plan_draft.json')))
facts = load('project_state.json')['facts']
if not steps: raise ValueError('Empty plan')
producers = {}
for k,s in steps.items():
    for f in s['produced_facts']:
        if f in producers: raise ValueError('Duplicate fact producer')
        producers[f] = k
def ancestors(k):
    result = set(steps[k]['depends_on'])
    for d in steps[k]['depends_on']: result.update(ancestors(d))
    return result
for k,s in steps.items():
    for f in s['required_facts']:
        if f in producers:
            if producers[f] not in ancestors(k): raise ValueError('Missing producer dependency')
        elif f not in facts or facts[f]['status'] != 'verified':
            raise ValueError('Required fact unavailable')
'''
        return await self.command('python3', '-c', code, allow_failure=True)

    async def create_plan(self):
        for attempt in range(self.max_retries + 1):
            name = 'create_plan' if attempt == 0 else 'correct_plan'
            try:
                # Correction needs the previous draft, so do not clear it.
                await self.stage(name, output='plan_draft.json' if attempt == 0 else None,
                                 context={'validation': 'Check DAG, unique producers, prerequisite ancestry and verified inputs'} if attempt else None,
                                 cap=150, fraction=.25)
                if await self.validate_draft():
                    await self.plan_command('init', 'plan_draft.json')
                    return
            except (WorkflowError, ValueError, KeyError, TypeError, OSError):
                await self.session.log('workflow: plan attempt rejected')
        raise WorkflowError('Plan validation exhausted')

    async def execute_plan(self):
        for _ in range(self.max_steps):
            await self.plan_command('sync')
            plan = await self.read('plan.json')
            steps = {s['id']: s for s in plan['steps']}
            facts = (await self.read('project_state.json'))['facts']
            if all(s['status'] == 'completed' for s in steps.values()):
                return
            ready = [s for s in steps.values() if s['status'] in ('pending','failed','stale')
                     and all(steps[d]['status'] == 'completed' for d in s['depends_on'])
                     and all(f in facts and facts[f]['status'] == 'verified' for f in s['required_facts'])
                     and self.attempts[s['id']] < self.max_step_attempts]
            if not ready:
                raise WorkflowError('No eligible DAG step; blocked or retry limit reached')
            step = ready[0]
            key = step['id']
            self.attempts[key] += 1
            await self.plan_command('start', key)
            context = {'step_id': key, 'description': step['description'],
                       'required_facts': {f:facts[f] for f in step['required_facts']},
                       'produced_facts': step['produced_facts']}
            try:
                name = 'execute_step' if self.attempts[key] == 1 else 'correct_step'
                report = await self.stage(name, context=context, output='step_result.json', cap=240, fraction=.55)
                if report.get('step_id') != key or report.get('status') != 'completed' or set(report.get('produced_facts', [])) != set(step['produced_facts']) or report.get('additional_dependencies'):
                    raise WorkflowError('Step report rejected')
                await self.verify_and_correct(step['required_facts'] + step['produced_facts'])
                await self.check_artifacts(report.get('artifacts', []))
                # plan_manager rechecks fingerprints and prerequisites on completion.
                await self.plan_command('complete', key, 'Controller checked report, facts and declared artifacts')
            except (WorkflowError, ValueError, KeyError, TypeError, OSError):
                await self.plan_command('fail', key, 'Controller rejected execution attempt', allow_failure=True)
                await self.session.log('workflow: step attempt rejected')
        raise WorkflowError('Maximum execution iterations reached')

    async def check_artifacts(self, paths):
        if not isinstance(paths, list) or any(not isinstance(p, str) or not PurePosixPath(p).is_absolute() for p in paths):
            raise WorkflowError('Artifact paths must be absolute strings')
        code = '''
import json, sys
from pathlib import Path
for name in json.loads(sys.argv[1]):
    p = Path(name).resolve()
    if p.is_relative_to(Path.cwd().resolve()) or not p.is_file() or p.stat().st_size == 0:
        raise ValueError('Missing, empty or scratch-only artifact')
'''
        await self.command('python3', '-c', code, json.dumps(paths))

    def review_passed(self, report):
        if not isinstance(report, dict) or report.get('passed') is not True or report.get('issues') != []:
            return False
        for field in ('requirements', 'deliverables'):
            rows = report.get(field)
            if not isinstance(rows, list): return False
            expected = {r['id'] for r in self.requirements[field]}
            if len(rows) != len(expected) or {r.get('id') for r in rows} != expected:
                return False
            if any(r.get('status') != 'pass' or not r.get('evidence') for r in rows):
                return False
        return True

    async def final_review(self):
        for attempt in range(self.max_retries + 1):
            await self.verify_and_correct()
            await self.execute_plan()
            report = await self.stage('review_deliverables', output='final_review.json', cap=180, fraction=.65)
            if self.review_passed(report):
                paths = [d['path'] for d in self.requirements['deliverables'] if d['path'] is not None]
                await self.check_artifacts(paths)
                if not (await self.verify())['passed']:
                    raise WorkflowError('Fresh final verification failed')
                await self.plan_command('sync')
                if not all(s['status'] == 'completed' for s in (await self.read('plan.json'))['steps']):
                    raise WorkflowError('Plan no longer complete')
                return
            if attempt == self.max_retries:
                break
            await self.stage('correct_deliverables', output='correction_result.json', cap=180, fraction=.55)
        raise WorkflowError('Final review gate failed')

    async def run(self):
        try:
            await self.understand()
            await self.preprocess()
            await self.extract()
            await self.create_plan()
            await self.execute_plan()
            await self.final_review()
            self.phase = 'completed'
            # Non-file answers must be included in the review agent's final text.
            return self.last_response or 'Workflow completed; required deliverables checked.'
        except Exception as exc:
            # Preserve existing deliverables. Never claim that a failed gate passed.
            await self.session.log(f'workflow: stopped at {self.phase}; {type(exc).__name__}')
            return f'Workflow stopped at {self.phase}. Required validation was not completed. Any existing deliverables may be incomplete.'
        finally:
            await self.session.log('workflow: usage ' + json.dumps(self.runner.usage_summary()))
