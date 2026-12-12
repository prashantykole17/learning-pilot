import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from learning_pilot.store import CourseStore


def usage(requests, dollars, priced=None):
    return {'requests': requests, 'reportedRequests': requests, 'pricedRequests': requests if priced is None else priced,
            'inputTokens': requests * 100, 'cachedInputTokens': requests * 20,
            'outputTokens': requests * 10, 'totalTokens': requests * 110, 'estimatedCostUsd': dollars}


class CostReportTests(unittest.TestCase):
    def test_historical_and_live_usage_are_counted_once_per_attempt_and_scoped_to_the_browser(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'costs.sqlite3'
            store = CourseStore(path)
            owner, other_browser = str(uuid4()), str(uuid4())
            store.profile_id(owner, owner)
            store.profile_id(other_browser, other_browser)
            learner = store.save_profile(owner, 'Second learner')['id']
            legacy_id = str(uuid4())
            store.insert(owner, [{'id': legacy_id, 'source': 'model', 'usage': usage(1, '0.00000123')}])
            store.add_turn(learner, 'legacy-material', {'id': 'legacy-turn', 'usage': usage(1, '0.00001001')})
            store = CourseStore(path)
            store = CourseStore(path)

            run_id = str(uuid4())
            attempt = store.usage_recorder(owner, 'material_course', run_id)
            attempt(usage(1, '0.00000011'))
            attempt(usage(2, '0.00000026'))
            store.insert(owner, [{'id': run_id, 'source': 'coach', 'usage': usage(2, '0.00000026')}])
            store.usage_recorder(owner, 'material_course', run_id)(usage(1, None, priced=0))
            store.usage_recorder(other_browser, 'coach_action', str(uuid4()))(usage(1, '1.00'))

            report = CourseStore(path).cost_report(owner, learner)
            self.assertEqual(report['profileId'], learner)
            self.assertEqual(report['overall']['requests'], 5)
            self.assertEqual(report['overall']['pricedRequests'], 4)
            self.assertEqual(report['overall']['estimatedCostUsd'], '0.00001150')
            self.assertEqual(report['features']['material_course']['requests'], 3)
            self.assertEqual(report['profiles'][1]['usage']['estimatedCostUsd'], '0.00001001')
            self.assertEqual(store.cost_report(other_browser, other_browser)['overall']['estimatedCostUsd'], '1.00')

            with closing(store.connect()) as conn, conn:
                conn.execute('DELETE FROM courses WHERE workspace = ? AND id = ?', (owner, legacy_id))
            self.assertEqual(CourseStore(path).cost_report(owner, learner), report)

    def test_empty_cost_report_and_unpriced_usage_are_distinct(self):
        with tempfile.TemporaryDirectory() as folder:
            store = CourseStore(Path(folder) / 'empty.sqlite3')
            workspace = str(uuid4())
            store.profile_id(workspace, workspace)
            self.assertEqual(store.cost_report(workspace, workspace)['overall']['estimatedCostUsd'], '0')
            store.usage_recorder(workspace, 'course_builder', str(uuid4()))(usage(1, None, priced=0))
            self.assertIsNone(store.cost_report(workspace, workspace)['overall']['estimatedCostUsd'])
