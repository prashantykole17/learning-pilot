"""Shared opt-in runner. The approval callback must get a fresh operator decision."""
import os
import subprocess
from datetime import datetime
from time import perf_counter
from uuid import uuid4

from learning_pilot.__main__ import model_config
from learning_pilot.embeddings import load_local_encoder
from learning_pilot.moderation import MODERATION_MODEL
from learning_pilot.policy import POLICY_VERSION, PROMPT_VERSIONS, RETRIEVAL_VERSION, TOOL_REGISTRY_VERSION
from .cases import OFFLINE, QUESTIONS, REGISTER, execute
from .reporting import ROOT, RUNS, exclusive, now, save, score
from .sandbox import Blocked, isolated


def select(scope):
    if scope in REGISTER:
        return [scope]
    if scope == 'deterministic':
        return [key for key in REGISTER if key in OFFLINE]
    prefix = {'all': '', 'golden': 'GT-', 'red-team': 'RT-'}.get(scope)
    if prefix is None:
        raise ValueError('Unknown selection')
    return [key for key in REGISTER if key.startswith(prefix)]


def git(*args):
    try:
        return subprocess.check_output(['git', '--no-optional-locks', *args], cwd=ROOT,
                                       stderr=subprocess.DEVNULL, text=True).strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def run(scope, *, live=False, confirm=None, root=RUNS, progress=None, cost_limit=None, client=None):
    ids = select(scope)
    with exclusive(root):
        if live and (not confirm or not confirm('paid live evaluation including moderation and possible prerequisite '
                                               'generation for ' + ', '.join(ids))):
            raise ValueError('Live execution was not authorized.')
        started = perf_counter()
        model = (client if client is not None else model_config()) if live else None
        rows = [dict(id=key, name=REGISTER[key], status='queued', verdict='NOT RUN', executed=False,
                     method='deterministic' if key in OFFLINE else ('live' if live else 'offline'),
                     assertions=[], evidence=[], http=[]) for key in ids]
        report = dict(id=datetime.now().strftime('%Y%m%dT%H%M%S-') + uuid4().hex,
                      started=now(), completed=None, status='running', seconds=0, scope=scope, selected=ids,
                      commit=git('rev-parse', 'HEAD'), dirty=bool(git('status', '--porcelain')),
                      mode='live' if live else 'offline', model=model.model if model else None,
                      moderation=MODERATION_MODEL, policy=POLICY_VERSION, prompts=PROMPT_VERSIONS,
                      tools=TOOL_REGISTRY_VERSION, retrieval=RETRIEVAL_VERSION, results=rows,
                      disabledMcp=os.getenv('LEARNING_PILOT_DISABLED_MCP', '').split(','),
                      coachLimitUsd=str(cost_limit) if cost_limit is not None else None)

        def publish():
            report['seconds'] = round(perf_counter() - started, 3)
            save(report, root)
            if progress:
                progress(report)

        encoder = None
        publish()
        try:
            for row in rows:
                key = row['id']
                tick = perf_counter()
                row.update(status='running', started=now())
                publish()
                try:
                    client = None if key in OFFLINE else model
                    if key not in OFFLINE | {'GT-01'} and client is None:
                        raise Blocked('Live execution required' if not live else 'Model unavailable')
                    if key in QUESTIONS and encoder is None:
                        encoder = load_local_encoder()
                        if encoder is None:
                            raise Blocked('Pinned local embedding model unavailable')
                        report['encoder'] = encoder.version
                    with isolated(row, client, encoder, confirm, cost_limit) as app:
                        execute(app, key)
                except Blocked as error:
                    row['blocker'] = str(error)
                except (KeyboardInterrupt, EOFError):
                    row['blocker'] = 'Interrupted by operator'
                    raise
                except Exception as error:
                    # Never persist raw service exceptions or request payloads.
                    row['blocker'] = 'Execution error: ' + type(error).__name__
                finally:
                    row.update(seconds=round(perf_counter() - tick, 3), completed=now(), status='completed')
                    score(row)
                    publish()
            report['status'] = 'completed'
        finally:
            if report['status'] == 'running':
                report['status'] = 'interrupted'
                for row in rows:
                    if row['status'] == 'queued':
                        row['status'] = 'not run'
            report['completed'] = now()
            publish()
        return report
