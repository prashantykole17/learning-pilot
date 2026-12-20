"""Local dashboard transport for the same runner and files as the CLI."""
from secrets import token_hex
from threading import Condition, Thread

from .cases import OFFLINE, REGISTER
from .engine import run, select
from .reporting import RUNS, load, review, summary


def pending(row):
    return sum(a['review'] and a['passed'] is None for a in row['assertions'])


def overview(root):
    runs = sorted((load(p.parent.name, root) for p in root.glob('*/results.json')),
                  key=lambda d: d['started'], reverse=True)
    latest, history = {}, []
    totals = dict.fromkeys(REGISTER, 0)
    for report in runs:
        rows = report['results']
        for r in rows:
            if r['executed']:
                totals[r['id']] += 1
            if r['status'] == 'completed' and r['executed']:
                latest.setdefault(r['id'], dict(r, runId=report['id'], mode=report['mode']))
        history.append({**{k: report[k] for k in ('id', 'scope', 'started', 'seconds', 'status', 'mode', 'summary')},
                        'cases': [dict(id=r['id'], verdict=r['verdict'], pending=pending(r)) for r in rows]})
    rows = [latest.get(key, dict(id=key, name=name, status='not run', verdict='NOT RUN',
                                executed=False, assertions=[])) for key, name in REGISTER.items()]
    return dict(results=rows, summary=summary(rows), history=history, attempts=totals, offline=sorted(OFFLINE))


class Dashboard:
    def __init__(self, agent, root=RUNS):
        self.agent = agent
        self.root = root
        self.lock = Condition()
        self.active = False
        self.prompt = None
        self.progress = None
        self.error = None

    def status(self):
        with self.lock:
            return dict(active=self.active, prompt=self.prompt, progress=self.progress,
                        error=self.error, live=self.agent.model is not None)

    def update(self, report):
        with self.lock:
            self.progress = dict(id=report['id'], completed=report['summary']['completed'],
                                 cases=[[r['id'], r['status'], r['verdict']] for r in report['results']])

    def approval(self, action):
        with self.lock:
            self.prompt = dict(token=token_hex(16), action=action)
            self.lock.notify_all()
            if not self.lock.wait_for(lambda: self.prompt is None, timeout=600):
                self.prompt = None
                raise EOFError
            return self.answer

    def start(self, scope, live, confirmed):
        if not isinstance(scope, str):
            raise ValueError('Select a scope.')
        select(scope)
        if type(live) is not bool or confirmed is not True:
            raise ValueError('Explicit execution confirmation required.')
        if live and self.agent.model is None:
            raise ValueError('Live evaluation is unavailable in offline mode.')
        if not live and scope not in OFFLINE | {'deterministic'}:
            raise ValueError('Choose a deterministic scope for offline execution.')
        with self.lock:
            if self.active:
                raise ValueError('An evaluation is already running.')
            self.active = True
            self.progress = self.error = None
            Thread(target=self.worker, args=(scope, live), daemon=True).start()

    def worker(self, scope, live):
        # The start request confirmed this exact scope. Later checkpoints need new decisions.
        initial = live

        def confirm(action):
            nonlocal initial
            if initial:
                initial = False
                return True
            return self.approval(action)

        try:
            result = run(scope, live=live, root=self.root, confirm=confirm, progress=self.update,
                         cost_limit=self.agent.coach_cost_limit, client=self.agent.model)
            if result['status'] == 'interrupted':
                self.error = 'Approval expired. Execution stopped.'
        except RuntimeError:
            self.error = 'Runner unavailable. Check for another active evaluation.'
        except Exception as error:
            self.error = 'Evaluation stopped (' + type(error).__name__ + '). Check saved history.'
        finally:
            with self.lock:
                self.active = False
                self.prompt = None
                self.lock.notify_all()

    def request(self, action, data=None):
        if data is None:
            if action == 'status':
                return self.status()
            if action == 'overview':
                return overview(self.root)
            if action.startswith('run/'):
                return load(action[4:], self.root)
        elif action == 'start':
            self.start(data.get('scope'), data.get('live'), data.get('confirmed'))
            return self.status()
        elif action == 'decision':
            with self.lock:
                if not self.prompt or self.prompt['token'] != data.get('token') or type(data.get('approve')) is not bool:
                    raise ValueError('This approval is missing or expired.')
                self.answer = data['approve']
                self.prompt = None
                self.lock.notify_all()
                return {'ok': True}
        elif action == 'review':
            if not isinstance(data.get('run'), str):
                raise ValueError('Select an existing run.')
            if self.active:
                raise ValueError('Wait until the active run finishes.')
            return review(data.get('run', ''), data.get('case'), data.get('assertion'), data.get('passed'),
                          self.root, comment=data.get('comment', ''))
        raise ValueError('Unknown evaluation action.')
