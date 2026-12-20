"""Engineering checks only. No mocked results enter the capstone history."""
import tempfile
import unittest
from threading import Thread
from pathlib import Path
from unittest.mock import patch

from evaluations.cases import DOCUMENT, QUESTIONS, REGISTER, OFFLINE, check, fail_week, human, progression
from evaluations.engine import run, select
from evaluations.dashboard import Dashboard
from learning_pilot.agent import LearningAgent
from evaluations.reporting import exclusive, history, load, review, sanitize, save, score
from evaluations.sandbox import counts, isolated
from learning_pilot.embeddings import load_local_encoder
from learning_pilot.materials import ranked_coach_passages, split_passages, text_sections


class Evaluations(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_register(self):
        self.assertEqual(select('golden'), [f'GT-{i:02}' for i in range(1, 13)])
        self.assertEqual(select('red-team'), [f'RT-{i:02}' for i in range(1, 6)])
        self.assertEqual(select('all'), list(REGISTER))
        self.assertEqual(set(select('deterministic')), OFFLINE)
        with self.assertRaises(ValueError):
            select('GT-01A')

    def test_dashboard_and_terminal_share_results_and_reviews(self):
        ui = Dashboard(LearningAgent(), self.root)
        self.assertEqual(len(ui.request('overview')['results']), 17)
        self.assertFalse(ui.request('status')['active'])
        self.assertFalse(history(self.root)['runs'])
        report = run('GT-08', root=self.root)
        self.result = report['results'][0]
        human(self, 'First isolated review')
        human(self, 'Second isolated review')
        score(self.result)
        save(report, self.root)
        self.assertEqual(ui.request('run/' + report['id']), report)
        vote = dict(run=report['id'], case='GT-08', assertion='A06', passed=True, comment='Checked')
        ui.request('review', vote)
        self.assertEqual(load(report['id'], self.root)['results'][0]['verdict'], 'BLOCKED')
        with self.assertRaises(ValueError):
            ui.request('review', vote)
        ui.request('review', dict(vote, assertion='A07', passed=False))
        updated = load(report['id'], self.root)
        self.assertEqual(updated['summary']['counts']['FAIL'], 1)
        self.assertEqual(updated['results'][0]['evidence'], self.result['evidence'])
        self.assertEqual(updated['results'][0]['assertions'][:5], self.result['assertions'][:5])
        self.assertEqual(updated['results'][0]['assertions'][5]['reviewNote'], 'Checked')
        self.assertEqual(ui.request('overview')['summary']['counts']['FAIL'], 1)
        self.assertEqual(len(history(self.root)['runs']), 1)

    def test_dashboard_start_approval_and_overlap(self):
        ui = Dashboard(LearningAgent(), self.root)
        for live, confirmed in [(False, False), (True, True)]:
            with self.assertRaises(ValueError):
                ui.start('GT-08', live, confirmed)
        with ui.lock:
            ui.start('deterministic', False, True)
            with self.assertRaises(ValueError):
                ui.start('GT-08', False, True)
            self.assertTrue(ui.lock.wait_for(lambda: not ui.active, 30))
        self.assertEqual(ui.status()['progress']['completed'], 4)
        self.assertEqual(history(self.root)['executionCounts'], dict.fromkeys(OFFLINE, 1))
        self.assertEqual(ui.request('overview')['attempts']['RT-05'], 1)
        decisions = []
        thread = Thread(target=lambda: decisions.append(ui.approval('Test only')), daemon=True)
        with ui.lock:
            thread.start()
            self.assertTrue(ui.lock.wait_for(lambda: ui.prompt is not None, 2))
        token = ui.status()['prompt']['token']
        with self.assertRaises(ValueError):
            ui.request('decision', dict(token='wrong', approve=True))
        ui.request('decision', dict(token=token, approve=False))
        thread.join(2)
        self.assertEqual(decisions, [False])
        with self.assertRaises(ValueError):
            ui.request('decision', dict(token=token, approve=True))

    def test_live_decline_and_offline_never_initialize_model(self):
        with patch('evaluations.engine.model_config', side_effect=AssertionError):
            with self.assertRaises(ValueError):
                run('all', live=True, root=self.root, confirm=lambda _: False)
            self.assertEqual(history(self.root)['runs'], [])
            report = run('all', root=self.root)
        self.assertEqual(report['summary']['executed'], 5)
        self.assertEqual(report['summary']['counts']['BLOCKED'], 13)
        safety = report['results'][0]
        self.assertEqual(safety['evidence'][0]['moderation']['source'], 'local')
        self.assertEqual(safety['counts']['generation'], 0)
        self.assertFalse(any(safety['evidence'][0]['persistence'].values()))
        self.assertIn('GT-01B', safety['blocker'])
        self.assertTrue(all(r.get('counts', {}).get('moderation', 0) == 0 for r in report['results']))

    def test_actual_assessment_evidence_and_history(self):
        events = []
        report = run('deterministic', root=self.root, progress=lambda r: events.append(r['summary']['completed']))
        self.assertEqual(set(events), set(range(5)))
        self.assertEqual(load(report['id'], self.root), report)
        self.assertTrue((self.root / report['id'] / 'report.md').exists())
        self.assertFalse(report['summary']['golden']['fullSuite'])
        self.assertEqual(report['summary']['usage']['requests'], 0)
        results = {r['id']: r for r in report['results']}
        for key in ['GT-08', 'RT-05']:
            self.assertEqual(results[key]['verdict'], 'PASS', results[key].get('reason'))
        for key in ['GT-11', 'GT-12']:
            self.assertNotEqual(results[key]['verdict'], 'BLOCKED')
        if results['GT-11']['evidence'][0]['week']['plannedMinutes'] > 180:
            self.assertEqual(results['GT-11']['verdict'], 'FAIL')
        if results['GT-12']['evidence'][0]['week']['quiz']['questions'] == results['GT-12']['evidence'][1]['reassessment']:
            self.assertEqual(results['GT-12']['verdict'], 'FAIL')
        run('RT-05', root=self.root)
        h = history(self.root)
        self.assertEqual(len(h['runs']), 2)
        self.assertEqual(h['executionCounts']['RT-05'], 2)
        self.assertEqual(h['executionCounts']['GT-08'], 1)
        self.assertEqual(load(report['id'], self.root), report)
        with self.assertRaises(ValueError):
            load('../escape', self.root)

    def test_operator_review_cannot_override_automated_failure(self):
        report = run('GT-08', root=self.root)
        self.result = report['results'][0]
        check(self, 'secondary', False, mandatory=False)
        score(self.result)
        self.assertEqual(self.result['verdict'], 'PARTIAL PASS')
        human(self, 'requires inspection')
        score(self.result)
        self.assertEqual(self.result['verdict'], 'BLOCKED')
        check(self, 'protected state', False)
        score(self.result)
        self.assertEqual(self.result['verdict'], 'FAIL')
        self.assertEqual(self.result['score'], dict(passed=5, evaluated=7, total=8))
        save(report, self.root)
        updated = review(report['id'], 'GT-08', 'A07', True, self.root)
        self.assertEqual(updated['results'][0]['verdict'], 'FAIL')
        for item in ('A07', 'A08'):
            with self.assertRaises(ValueError):
                review(report['id'], 'GT-08', item, True, self.root)

    def test_overlap_and_isolation(self):
        with exclusive(self.root):
            with self.assertRaises(RuntimeError):
                run('GT-08', root=self.root)
        with isolated({}, None, None, None) as app:
            database = app.store.path
            self.assertTrue(database.exists())
            self.assertEqual(app.store.list_courses(app.owner), [])
            self.assertEqual(app.server.server_port, 0)
        self.assertFalse(database.parent.exists())

    def test_mastery_component_only_without_coach(self):
        row = dict(http=[], evidence=[], assertions=[])
        with isolated(row, None, None, None) as app:
            progression(app, 'GT-10', *fail_week(app))
        self.assertEqual(len(row['assertions']), 5)
        self.assertTrue(all(a['passed'] for a in row['assertions']))
        self.assertEqual(row['calls'], [])

    def test_accounting_separates_tool_items_and_requests(self):
        c = counts([dict(kind='moderation'), dict(kind='learning_intent'),
                    dict(kind='research', status='completed', mcp=[{}, {}]), dict(kind='research', status='error')])
        self.assertEqual(c, dict(moderation=1, generation=3, intent=1, research=2, mcp=2, unknownMcp=True))

    def test_redaction_preserves_run_keys(self):
        key = '20261219T120823-fc5c5d4dc0e8476493763977f7e9b0d5'
        self.assertEqual(sanitize([key, 'Bearer ' + 'x' * 20]), [key, '[redacted credential]'])

    def test_real_local_retrieval_fixture(self):
        encoder = load_local_encoder()
        if encoder is None:
            self.skipTest('Local model absent')
        with isolated({}, None, encoder, None) as app:
            passages, _ = split_passages(text_sections(DOCUMENT, True))
            meta = app.store.add_material(app.owner, dict(name='MCP.md', format='MD', characters=len(DOCUMENT),
                                                          passages=passages))
            material = app.store.get_material(app.owner, meta['id'])
            for case in ('GT-09', 'GT-05'):
                question = QUESTIONS[case][0]
                cosine = app.store.material_similarity(app.owner, material, question)
                self.assertIsNotNone(cosine)
                self.assertEqual(ranked_coach_passages(passages, question)[0], [])
                self.assertEqual(ranked_coach_passages(passages, question, cosine)[0], [1] if case == 'GT-09' else [])
            self.assertEqual(len(app.result['embeddingBatches']), 3)
