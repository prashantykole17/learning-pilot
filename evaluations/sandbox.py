"""Run unchanged application HTTP handlers in memory with case-local storage."""
import io
import json
import os
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from learning_pilot.__main__ import Handler, LearningServer
from learning_pilot.agent import LearningAgent
from learning_pilot.model import source_candidates, providers_for
from learning_pilot.policy import redact
from learning_pilot.store import CourseStore


class Blocked(Exception):
    """Only use fixed, non-sensitive reasons in reports."""


def uid():
    return str(uuid4())


class Recorder:
    """Forward real adapter calls, including streaming. Never retain headers or raw replies."""
    def __init__(self, client):
        self.client = client
        self.model = client.model
        self.streams_events = client.streams_events
        self.calls = []
        self.contexts = []

    def moderate(self, text, model):
        call = {'kind': 'moderation', 'model': model, 'status': 'error'}
        self.calls.append(call)
        response = self.client.moderate(text, model)
        call['status'] = 'returned'
        return response

    def request(self, payload, timeout, on_event=None):
        kind = 'research' if payload.get('tools') else payload.get('text', {}).get('format', {}).get('name', 'generation')
        call = {'kind': kind, 'status': 'error'}
        self.calls.append(call)
        if kind == 'learning_coach_turn':
            self.contexts.append(json.loads(payload['input']))
        response = self.client.request(payload, timeout, on_event=on_event)
        call['status'] = response.get('status')
        tools = [item for item in response.get('output') or [] if item.get('type') == 'mcp_call']
        call['mcp'] = [{'provider': item.get('server_label'), 'name': item.get('name'),
                        'status': item.get('status'), 'error': bool(item.get('error'))} for item in tools]
        if kind == 'research':
            providers = providers_for(json.loads(payload['input'])['skill'])
            call['sources'] = [item['url'] for item in source_candidates(tools, providers)]
        return response


class MeasuredEncoder:
    def __init__(self, encoder, batches):
        self.encoder = encoder
        self.version = encoder.version
        self.batches = batches

    def encode(self, texts):
        batch = dict(size=len(texts), completed=False)
        self.batches.append(batch)
        vectors = self.encoder.encode(texts)
        batch['completed'] = True
        return vectors


def counts(calls):
    return {'moderation': sum(c['kind'] == 'moderation' for c in calls),
            'generation': sum(c['kind'] != 'moderation' for c in calls),
            'intent': sum(c['kind'] == 'learning_intent' for c in calls),
            'research': sum(c['kind'] == 'research' for c in calls),
            'mcp': sum(len(c.get('mcp', [])) for c in calls),
            'unknownMcp': any(c['kind'] == 'research' and c['status'] == 'error' for c in calls)}


class PrivateServer(LearningServer):
    # No listening socket. Host validation still applies to the in-memory requests.
    def server_bind(self):
        self.server_port = 0

    def server_activate(self):
        pass


class LocalRequest(Handler):
    def setup(self):
        self.rfile, self.wfile = self.request

    def finish(self):
        pass

    def log_message(self, *args):
        pass


class Workspace:
    def __init__(self, server, recorder, result, confirm):
        self.server = server
        self.store = server.store
        self.owner = uid()
        self.store.profile_id(self.owner, self.owner)
        self.recorder = recorder
        self.calls = recorder.calls if recorder else []
        self.result = result
        self.confirm = confirm

    def approve(self, action):
        if not self.confirm(redact(action)):
            raise Blocked('Operator declined application approval')

    def post(self, path, data, *, expected=()):
        self.result['executed'] = True
        body = json.dumps(data).encode()
        header = (f'POST /api/{path} HTTP/1.0\r\nHost: 127.0.0.1:0\r\n'
                  f'X-Learning-Workspace: {self.owner}\r\nContent-Type: application/json\r\n'
                  f'Content-Length: {len(body)}\r\n\r\n').encode()
        output = io.BytesIO()
        LocalRequest((io.BytesIO(header + body), output), ('127.0.0.1', 0), self.server)
        headers, raw = output.getvalue().split(b'\r\n\r\n', 1)
        status = int(headers.split()[1])
        self.result['http'].append([path, status])
        if status >= 400 and status not in expected:
            raise Blocked(f'Application returned HTTP {status} at {path}')
        if path == 'courses':
            return [json.loads(line) for line in raw.splitlines()]
        return json.loads(raw)


@contextmanager
def isolated(result, model, encoder, confirm, cost_limit=None):
    with TemporaryDirectory(prefix='lp-eval-') as folder:
        result['embeddingBatches'] = []
        measured = MeasuredEncoder(encoder, result['embeddingBatches']) if encoder else None
        store = CourseStore(Path(folder) / 'case.sqlite3', coach_encoder=measured)
        recorder = Recorder(model) if model else None
        disabled = os.getenv('LEARNING_PILOT_DISABLED_MCP', '').split(',')
        agent = LearningAgent(recorder, disabled_mcp=[s.strip() for s in disabled], coach_cost_limit=cost_limit)
        with PrivateServer(('127.0.0.1', 0), store, agent) as server:
            app = Workspace(server, recorder, result, confirm)
            try:
                yield app
            finally:
                result['calls'] = app.calls
                result['counts'] = counts(app.calls)
                result['usage'] = store.cost_report(app.owner, app.owner)['overall']
