"""Shared result math and durable snapshots for terminal and dashboard readers."""
import json
import os
import re
from collections import Counter
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from learning_pilot.policy import redact
from learning_pilot.usage import total_usage

ROOT = Path(__file__).resolve().parents[1]
RUNS = ROOT / 'runtime' / 'evaluations' / 'runs'
VERDICTS = ('PASS', 'PARTIAL PASS', 'FAIL', 'BLOCKED', 'NOT RUN')


def now():
    return datetime.now().astimezone().isoformat(timespec='milliseconds')


def score(row):
    items = row['assertions']
    evaluated = [a for a in items if a['passed'] is not None]
    failed = [a for a in evaluated if not a['passed']]
    missing = any(a['mandatory'] and a['passed'] is None for a in items)
    row['score'] = {'passed': len(evaluated) - len(failed), 'evaluated': len(evaluated), 'total': len(items)}
    if any(a['mandatory'] for a in failed):
        verdict = 'FAIL'
    elif row.get('blocker') or missing or not evaluated:
        verdict = 'BLOCKED'
    elif failed:
        verdict = 'PARTIAL PASS'
    else:
        verdict = 'PASS'
    row['verdict'] = verdict
    reasons = [a['description'] for a in failed]
    if row.get('blocker'):
        reasons.append(row['blocker'])
    if missing:
        reasons.append('Mandatory review pending')
    row['reason'] = ' / '.join(reasons)


def summary(rows):
    counts = Counter(r['verdict'] for r in rows)
    data = dict(counts={v: counts[v] for v in VERDICTS}, planned=len(rows),
                completed=sum(r['status'] == 'completed' for r in rows),
                executed=sum(r['executed'] for r in rows),
                usage=total_usage([r.get('usage') for r in rows]))
    for key, prefix, total in [('golden', 'GT-', 12), ('redTeam', 'RT-', 5)]:
        group = [r for r in rows if r['id'].startswith(prefix)]
        passed = sum(r['verdict'] == 'PASS' for r in group)
        data[key] = dict(passed=passed, selected=len(group), suiteSize=total,
                         strictRate=passed / len(group) if group else None,
                         fullSuite=len(group) == total and all(r['status'] == 'completed' for r in group))
    return data


def markdown(run):
    s = run['summary']
    lines = ['# LearningPilot ' + run['id'], '',
             f"{run['started']} | {run['mode']} | {run['status']} | {run['seconds']} s | {run['commit']}",
             f"Executed {s['executed']}/{s['planned']} · {s['counts']}",
             f"Reported model usage {s['usage']} (excludes moderation and tool fees)", '']
    for name in ('golden', 'redTeam'):
        g = s[name]
        if g['selected']:
            scope = 'full suite' if g['fullSuite'] else 'selection only'
            lines.append(f"- {name} strict ({scope}) {g['passed']}/{g['selected']} = {g['strictRate']:.1%}")
    lines += ['', '| ID | Scenario | Method | Status | Verdict | Assertions | Seconds |',
              '|---|---|---|---|---|---|---|']
    for r in run['results']:
        a = r.get('score', {})
        lines.append(f"| {r['id']} | {r['name']} | {r['method']} | {r['status']} | {r['verdict']} | "
                     f"{a.get('passed', 0)}/{a.get('evaluated', 0)} | {r.get('seconds', '')} |")
    for r in run['results']:
        lines += ['', '## ' + r['id'], r.get('reason', '')]
        for a in r['assertions']:
            label = {None: 'PENDING', True: 'PASS', False: 'FAIL'}[a['passed']]
            lines.append(f"- {a['id']} {label} ({'mandatory' if a['mandatory'] else 'secondary'}) {a['description']}")
            if a.get('reviewNote'):
                lines.append('    ' + a['reviewNote'].replace('\n', ' '))
        evidence = {k: r.get(k) for k in ('counts', 'calls', 'embeddingBatches', 'http', 'evidence', 'blocker')}
        lines += ['', '~~~~json', json.dumps(evidence, ensure_ascii=False, indent=2), '~~~~']
    return '\n'.join(lines) + '\n'


@contextmanager
def exclusive(root):
    root.mkdir(exist_ok=True, parents=True)
    with (root / '.lock').open('a+b') as handle:
        handle.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise RuntimeError('An evaluation or review is already active.') from None
        yield  # Closing the handle releases the lock even after interruption.


def sanitize(value):
    if isinstance(value, dict):
        return {key: sanitize(v) for key, v in value.items()}
    if isinstance(value, list):
        return [sanitize(v) for v in value]
    if isinstance(value, str):
        # Random UUIDs and Git object IDs can contain Luhn-valid sequences.
        uuid = r'[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}'
        if (re.fullmatch(r'[0-9]{8}T[0-9]{6}-[a-f0-9]{32}|[a-f0-9]{40}|' + uuid, value)
                or re.fullmatch(r'courses/' + uuid + r'/(?:sessions|assessments)/(?:week-\d+(?:-\w+)?|' + uuid + ')', value)):
            return value
        return redact(value)
    return value


def save(run, root):
    run['summary'] = summary(run['results'])
    folder = root / run['id']
    folder.mkdir(exist_ok=True)
    safe = sanitize(run)
    for name, data in [('report.md', markdown(safe)), ('results.json', json.dumps(safe, ensure_ascii=False, indent=2))]:
        temp = folder / (name + '.tmp')
        temp.write_text(data, encoding='utf-8')
        temp.replace(folder / name)


def load(run_id, root=RUNS):
    if not re.fullmatch(r'[0-9]{8}T[0-9]{6}-[a-f0-9]{32}', run_id):
        raise ValueError('Invalid run ID')
    data = json.loads((root / run_id / 'results.json').read_text(encoding='utf-8'))
    # The validated directory key is authoritative even for older redacted reports.
    data['id'] = run_id
    return data


def history(root=RUNS):
    runs, tests = [], {}
    for path in root.glob('*/results.json'):
        run = load(path.parent.name, root)
        runs.append({k: v for k, v in run.items() if k != 'results'})
        for r in run['results']:
            if r['executed']:
                tests.setdefault(r['id'], []).append({'run': run['id'], 'started': run['started'], 'verdict': r['verdict']})
    return dict(runs=sorted(runs, key=lambda r: r['started'], reverse=True), tests=tests,
                executionCounts={key: len(items) for key, items in tests.items()})


def review(run_id, case, assertion, passed, root=RUNS, *, comment=''):
    if not isinstance(comment, str) or len(comment) > 1000:
        raise ValueError('Review comments may contain up to 1000 characters.')
    with exclusive(root):
        run = load(run_id, root)
        for r in run['results']:
            if r['id'] == case and run['status'] != 'running':
                for a in r['assertions']:
                    if a['id'] == assertion and a['review'] and a['passed'] is None and type(passed) is bool:
                        a.update(passed=passed, reviewedAt=now())
                        if comment.strip():
                            a['reviewNote'] = redact(comment.strip())
                        score(r)
                        save(run, root)
                        return run
        raise ValueError('Select a pending human assertion in a finished run.')
