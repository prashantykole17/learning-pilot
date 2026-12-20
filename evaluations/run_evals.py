"""python -m evaluations.run_evals --help"""
import argparse
from decimal import Decimal

from .cases import REGISTER
from .engine import run
from .reporting import RUNS, history, load, markdown, review


def confirm(action):
    print('Approve', action)
    return input('Type YES to proceed > ').strip() == 'YES'


def show(run):
    s = run['summary']
    print(f"{run['id']} {run['started']} {run['scope']} {run['status']} "
          f"{s['executed']}/{s['planned']} executed {run['seconds']}s {s['counts']}")


def progress(report):
    active = next((r['id'] for r in report['results'] if r['status'] == 'running'), '')
    print(report['id'], report['summary']['completed'], '/', len(report['results']), active, flush=True)


def main():
    parser = argparse.ArgumentParser(description='Explicit LearningPilot evaluation and evidence review')
    command = parser.add_mutually_exclusive_group(required=True)
    for name in ('offline', 'live', 'history', 'report-only', 'list'):
        command.add_argument('--' + name, action='store_true')
    command.add_argument('--review', nargs=3, metavar=('CASE', 'ASSERTION', 'pass|fail'))
    target = parser.add_mutually_exclusive_group()
    target.add_argument('--all', action='store_const', dest='scope', const='all')
    target.add_argument('--case', dest='scope', choices=REGISTER)
    target.add_argument('--group', dest='scope', choices=['golden', 'red-team', 'deterministic'])
    parser.add_argument('--run-id')
    parser.add_argument('--coach-cost-limit-usd', type=Decimal)
    args = parser.parse_args()
    limit = args.coach_cost_limit_usd
    if limit is not None and (not limit.is_finite() or limit < 0):
        parser.error('Use a finite nonnegative limit')
    if args.live or args.offline:
        if args.run_id or (args.live and not args.scope):
            parser.error('Choose a new execution scope')
        report = run(args.scope or 'deterministic', live=args.live, confirm=confirm, progress=progress, cost_limit=limit)
        show(report)
        for r in report['results']:
            print(r['id'], r['verdict'], r['score'], r['reason'])
        print(RUNS / report['id'])
        return int(any(r['verdict'] != 'PASS' for r in report['results']))
    if args.list:
        for key, name in REGISTER.items():
            print(key, name)
    elif args.history:
        h = history()
        for item in h['runs']:
            show(item)
        for key in REGISTER:
            print(key, h['executionCounts'].get(key, 0),
                  [(r['run'], r['verdict']) for r in h['tests'].get(key, [])])
    elif args.review:
        case, assertion, verdict = args.review
        if not args.run_id or verdict not in ('pass', 'fail'):
            parser.error('Specify --run-id and a pass or fail decision')
        show(review(args.run_id, case, assertion, verdict == 'pass'))
    else:
        if not args.run_id and not (runs := history()['runs']):
            parser.error('No saved reports')
        print(markdown(load(args.run_id or runs[0]['id'])))


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (RuntimeError, ValueError, OSError, EOFError, KeyboardInterrupt) as error:
        raise SystemExit(str(error) or 'Interrupted') from None
