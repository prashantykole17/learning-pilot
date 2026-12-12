import json
import tempfile
import unittest
from contextlib import closing, contextmanager
from io import BytesIO
from pathlib import Path
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest.mock import patch
from uuid import uuid4

from learning_pilot.agent import MAX_STUDY_BLOCK_MINUTES, LearningAgent, ResearchApprovalRequired, present_course, progress
from learning_pilot.__main__ import LearningServer
from learning_pilot.curriculum import Brief, CATALOG, DURATIONS, LEVELS, WEEKLY_HOURS, is_aws_documentation
from learning_pilot.migration import import_legacy
from learning_pilot.model import ModelError, read_stream, research_sources
from learning_pilot.store import CourseStore
from learning_pilot.usage import UsageMeter
from learning_pilot.workflow import thread_config


def brief(index=0, **overrides):
    return {**CATALOG['examples'][index], 'level': 'Beginner', 'weeks': 4, 'hours': 3,
            'startDate': '2026-12-07', **overrides}


def identifier():
    return str(uuid4())


class CurriculumFixture:
    model = 'gpt-4.1-mini'

    def __init__(self):
        self.calls = []

    def request(self, request, timeout):
        self.calls.append(request)
        if 'tools' in request:
            return {'model': 'gpt-4.1-mini-2025-04-14', 'service_tier': 'default',
                    'usage': {'input_tokens': 1000, 'input_tokens_details': {'cached_tokens': 250}, 'output_tokens': 200, 'total_tokens': 1200}, 'output': [
                {'type': 'mcp_call', 'server_label': 'exa', 'name': 'web_search_exa',
                 'output': 'Title: Python Tutorial\nURL: https://docs.python.org/3/tutorial/\nHighlights:\nPython examples.'},
                {'type': 'message', 'content': [{'type': 'output_text', 'text': 'https://invented.invalid/'}]},
            ]}
        question = {'prompt': 'Which term names a key-value collection?', 'options': ['loop', 'dictionary', 'string', 'integer'],
                    'correct': 1, 'concept': 'Dictionaries', 'explanation': 'A dictionary associates keys with values.'}
        module = {'title': 'Collect named values', 'outcome': 'Save a small working program.', 'lesson': 'Study key-value collections.',
                  'example': 'Use a dictionary for named amounts.', 'practice': 'Create a dictionary with two keys.',
                  'learnSteps': ['Read the example.', 'Explain how to look up a key.'], 'learnDone': 'Explain a lookup.',
                  'practiceSteps': ['Build the collection.', 'Verify both items.'], 'practiceDone': 'Save the working program.',
                  'learnResources': [{'sourceId': 'source-1', 'kind': 'Tutorial', 'use': 'Read the examples.'},
                                     {'sourceId': 'unverified', 'kind': 'Tutorial', 'use': 'Fake resource.'}],
                  'practiceResources': [], 'questions': [question] * 3}
        data = {'modules': [module] * 2, 'additionalResources': []}
        return {'status': 'completed', 'model': 'gpt-4.1-mini-2025-04-14', 'service_tier': 'default',
                'usage': {'input_tokens': 2500, 'input_tokens_details': {'cached_tokens': 500}, 'output_tokens': 800,
                          'output_tokens_details': {'reasoning_tokens': 120}, 'total_tokens': 3300},
                'output': [{'type': 'message', 'content': [{'type': 'output_text', 'text': json.dumps(data)}]}]}


class LearningPilotTests(unittest.TestCase):
    def test_memory_demo_exercises_real_storage_without_mutating_the_workspace(self):
        browser = identifier()
        with tempfile.TemporaryDirectory() as directory:
            store = CourseStore(Path(directory) / 'user.sqlite3')
            model = CurriculumFixture()
            with LearningServer(('127.0.0.1', 0), store, LearningAgent(model)) as server:
                worker = Thread(target=server.serve_forever, daemon=True)
                worker.start()
                try:
                    request = Request(f'http://127.0.0.1:{server.server_port}/api/memory-demo', data=b'{}',
                                      headers={'Content-Type': 'application/json', 'X-Learning-Workspace': browser})
                    with urlopen(request, timeout=10) as response:
                        demo = json.load(response)
                finally:
                    server.shutdown()
                    worker.join()

            self.assertEqual(demo['shortTerm']['goal'], demo['scratchpad']['storedGoal'])
            self.assertEqual(demo['scratchpad']['pendingNode'], 'await_research_approval')
            self.assertTrue(demo['scratchpad']['sameCheckpoint'])
            self.assertTrue(demo['scratchpad']['sameRequest'])
            self.assertEqual(demo['scratchpad']['resumedAs'], 'demo')
            self.assertTrue(demo['episodic']['missedConcepts'])
            self.assertTrue(demo['episodic']['scheduledSession'].startswith('Review'))
            self.assertEqual(demo['longTerm']['completedSessions'], 1)
            self.assertEqual(demo['longTerm']['savedAssessments'], 1)
            self.assertEqual(demo['longTerm']['robinCoursesBeforeReuse'], 0)
            self.assertEqual(demo['semantic']['source'], 'library')
            self.assertEqual(demo['semantic']['weeklyHours'], 5)
            self.assertEqual(demo['semantic']['completedSessions'], 0)
            self.assertEqual(demo['semantic']['savedAssessments'], 0)
            self.assertEqual(demo['externalCalls'], 0)
            self.assertEqual(store.list_courses(browser), [])
            self.assertEqual([item['name'] for item in store.list_profiles(browser)], ['My profile'])
            self.assertEqual(store.cost_report(browser, browser)['overall']['requests'], 0)
            self.assertIsNone(store.find_approved(Brief.read(brief())))
            self.assertEqual(model.calls, [])

    def setUp(self):
        self.agent = LearningAgent()

    def build(self, **overrides):
        return self.agent.generate(brief(**overrides), identifier(), lambda _: None)

    def test_all_demo_durations_preserve_budget_and_deadlines(self):
        self.assertEqual(DURATIONS, tuple(range(1, 17)))
        self.assertEqual(WEEKLY_HOURS, tuple(range(1, 41)))
        for weeks in DURATIONS:
            for hours in WEEKLY_HOURS:
                course = self.build(weeks=weeks, hours=hours)
                self.assertEqual(len(course['weeks']), weeks)
                for week in course['weeks']:
                    self.assertEqual(sum(item['minutes'] for item in week['sessions']) + week['quiz']['minutes'], hours * 60)
                    self.assertTrue(all(0 < item['minutes'] <= MAX_STUDY_BLOCK_MINUTES for item in week['sessions']))
                    self.assertEqual(sorted({item['day'] for item in week['sessions']}), [item['day'] for item in week['sessions']])
                    self.assertLess(week['sessions'][-1]['day'], 7)
        for skill in [*CATALOG['examples'], {'skill': 'Watercolor', 'goal': 'Paint a landscape with layered washes.'}]:
            for level in LEVELS:
                shown = present_course(self.build(**skill, weeks=16, hours=40, level=level))
                first_week = shown['weeks'][0]
                practice = next(item for item in first_week['sessions'] if item['id'] == 'week-1-practice')
                self.assertEqual(practice['dueDate'], '2026-12-10')
                self.assertEqual(first_week['quiz']['dueDay'], 7)
                self.assertNotIn('correct', first_week['quiz']['questions'][0])

    def test_ai_drafts_sixteen_weeks_in_order_using_the_full_brief(self):
        class LongCourseFixture(CurriculumFixture):
            def request(self, payload, timeout):
                reply = super().request(payload, timeout)
                if 'tools' in payload:
                    return reply
                context = json.loads(payload['input'])
                window = context['weekRange']
                first, last = window['first'], window['last']
                assert context['brief']['weeks'] == 16
                assert len(context['priorMilestones']) == first - 1
                content = reply['output'][0]['content'][0]
                draft = json.loads(content['text'])
                draft['modules'] = [{**draft['modules'][0], 'title': f'Milestone {i}'} for i in range(first, last + 1)]
                content['text'] = json.dumps(draft)
                return reply

        events = []
        course = LearningAgent(LongCourseFixture()).generate(brief(weeks=16, hours=40, mode='ai'), identifier(),
                                                             events.append, research_choice='live')
        self.assertEqual([week['title'] for week in course['weeks']], [f'Milestone {i}' for i in range(1, 17)])
        self.assertEqual(course['usage']['stages']['drafting']['requests'], 4)
        self.assertEqual(course['weeks'][-1]['quiz']['id'], 'week-16')
        self.assertTrue(any(event['title'] == 'Weeks 13–16 drafted' for event in events))

    def test_retake_adapts_existing_followup_without_changing_budget(self):
        course = self.build()
        self.agent.track(course, 'week-1-learn', True)
        wrong_attempt = identifier()
        self.agent.assess(course, 'week-1', [0, 2], wrong_attempt, '2026-12-14')
        self.agent.assess(course, 'week-1', [0, 2], wrong_attempt, '2026-12-14')
        shown = present_course(course)
        review, *_ = shown['weeks'][1]['sessions']
        self.assertEqual(review['dueDay'], 8)
        self.assertTrue(review['resources'])
        self.assertEqual(len(shown['attempts']), 1)
        self.assertEqual(shown['progress']['latest']['percent'], 50)
        self.assertEqual(shown['weeks'][0]['quiz']['questions'][0]['correct'], 1)
        self.agent.assess(course, 'week-1', [1, 2], identifier(), '2026-12-14')
        stages = course['weeks'][1]['sessions']
        self.assertEqual(stages[0]['id'], review['id'])
        self.assertIn('Stretch practice', stages[0]['title'])
        self.assertEqual(sum(item['minutes'] for item in stages) + 10, 180)
        self.assertEqual(progress(course)['minutes'], 70)

    def test_invalid_answers_leave_course_untouched(self):
        course = self.build()
        with self.assertRaises(ValueError):
            self.agent.assess(course, 'week-1', [True, 2], identifier())
        self.assertEqual(course['attempts'], [])
        self.assertEqual(len(course['weeks'][1]['sessions']), 2)

    def test_legacy_data_restores_progress_and_resources(self):
        course = self.build()
        del course['scheduleVersion']
        course['startDate'] = None
        self.agent.track(course, 'week-1-learn', True)
        for week in course['weeks']:
            for item in week['sessions']:
                for key in ('day', 'resources', 'steps', 'doneWhen'):
                    del item[key]
        restored, = import_legacy([course, {'id': 'invalid'}])
        self.assertEqual(progress(restored)['done'], 1)
        self.assertIn('csv', restored['weeks'][2]['sessions'][0]['resources'][0]['url'])
        self.assertEqual(present_course(restored)['weeks'][0]['quiz']['dueDate'], None)

    def test_store_persists_course_and_workspace_isolation(self):
        course = self.build()
        workspace = identifier()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'test.sqlite3'
            store = CourseStore(path)
            store.insert(workspace, [course])
            store.update(workspace, course['id'], lambda record: self.agent.track(record, 'week-1-learn', True))
            store = CourseStore(path)
            self.assertEqual(progress(store.get(workspace, course['id']))['done'], 1)
            self.assertEqual(store.list_courses(identifier()), [])

    def test_learner_profiles_keep_existing_courses_and_isolate_progress(self):
        browser = identifier()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'test.sqlite3'
            store = CourseStore(path)
            original = self.build(mode='demo')
            store.insert(browser, [original])
            store.update(browser, original['id'], lambda course: self.agent.track(course, 'week-1-learn', True))
            with LearningServer(('127.0.0.1', 0), store, self.agent) as server:
                worker = Thread(target=server.serve_forever, daemon=True)
                worker.start()

                def request(route, data=None, profile=None, workspace=browser):
                    headers = {'X-Learning-Workspace': workspace, 'Content-Type': 'application/json'}
                    if profile is not None:
                        headers['X-Learning-Profile'] = profile
                    req = Request(f'http://127.0.0.1:{server.server_port}{route}', headers=headers,
                                  data=json.dumps(data).encode() if data is not None else None)
                    with urlopen(req, timeout=5) as response:
                        if route == '/api/courses':
                            return [json.loads(line) for line in response][-1]['course']
                        return json.load(response)

                try:
                    default = request('/api/workspace')
                    self.assertEqual(default['profileId'], browser)
                    self.assertEqual(default['courses'][0]['progress']['done'], 1)
                    second = request('/api/profiles', {'name': '  Maya Chen  '}, browser)
                    self.assertEqual(second['courses'], [])
                    self.assertNotEqual(second['profileId'], browser)
                    learner = second['profileId']
                    self.assertEqual(second['profiles'][-1]['name'], 'Maya Chen')
                    with self.assertRaises(HTTPError) as duplicate:
                        request('/api/profiles', {'name': 'maya  chen'}, browser)
                    self.assertEqual(duplicate.exception.code, 400)
                    renamed = request('/api/profiles/rename', {'name': 'Maya'}, learner)
                    self.assertEqual(renamed['profiles'][-1]['name'], 'Maya')

                    with self.assertRaises(HTTPError) as other_browser:
                        request('/api/workspace', profile=learner, workspace=identifier())
                    self.assertEqual(other_browser.exception.code, 404)
                    with self.assertRaises(HTTPError) as profile_as_workspace:
                        request('/api/workspace', workspace=learner)
                    self.assertEqual(profile_as_workspace.exception.code, 404)
                    with self.assertRaises(HTTPError) as wrong_learner:
                        request(f"/api/courses/{original['id']}/sessions/week-1-learn", {'complete': False}, learner)
                    self.assertEqual(wrong_learner.exception.code, 404)

                    # The same request ID belongs to separate courses under the two profiles.
                    new = request('/api/courses', brief(mode='demo', requestId=original['id']), learner)
                    self.assertEqual(new['progress']['done'], 0)
                    server.store = CourseStore(path)
                    self.assertEqual(request('/api/workspace', profile=browser)['courses'][0]['progress']['done'], 1)
                    refreshed = request('/api/workspace', profile=learner)
                    self.assertEqual(refreshed['profiles'][-1]['name'], 'Maya')
                    self.assertEqual(refreshed['courses'][0]['progress']['done'], 0)
                finally:
                    server.shutdown()
                    worker.join()

    def test_live_workflow_links_only_sources_returned_by_mcp(self):
        fake = CurriculumFixture()
        activity = []
        course = LearningAgent(fake).generate(brief(weeks=2, mode='ai'), identifier(), activity.append, research_choice='live')
        self.assertEqual(course['source'], 'model')
        self.assertEqual(course['research']['status'], 'mcp')
        self.assertEqual(fake.calls[0]['tools'][0]['allowed_tools'], ['web_search_exa'])
        self.assertNotIn('goal', json.loads(fake.calls[0]['input']))
        self.assertEqual(len(fake.calls), 2)
        modules = fake.calls[1]['text']['format']['schema']['properties']['modules']
        self.assertEqual((modules['minItems'], modules['maxItems']), (2, 2))
        self.assertEqual(modules['items']['properties']['questions']['minItems'], 3)
        links = course['weeks'][0]['sessions'][0]['resources']
        self.assertEqual([link['url'] for link in links], ['https://docs.python.org/3/tutorial/'])
        self.assertIn('Public sources retrieved', [entry['title'] for entry in activity])

    def test_demo_mode_uses_no_model_when_ai_is_configured(self):
        fake = CurriculumFixture()
        course = LearningAgent(fake).generate(brief(weeks=2, mode='demo'), identifier(), lambda _: None)
        self.assertEqual(course['source'], 'demo')
        self.assertEqual(fake.calls, [])
        self.assertNotIn('usage', course)
        self.assertNotIn('mcpTrace', course)

    def test_approval_publishes_curriculum_and_demo_reuses_it_across_workspaces(self):
        model = CurriculumFixture()
        owner, learner = identifier(), identifier()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'test.sqlite3'
            with LearningServer(('127.0.0.1', 0), CourseStore(path), LearningAgent(model)) as server:
                worker = Thread(target=server.serve_forever, daemon=True)
                worker.start()

                def post(route, workspace, data):
                    request = Request(f'http://127.0.0.1:{server.server_port}{route}', data=json.dumps(data).encode(),
                                      headers={'Content-Type': 'application/json', 'X-Learning-Workspace': workspace})
                    with urlopen(request, timeout=5) as response:
                        if route == '/api/courses':
                            return [json.loads(line) for line in response]
                        return json.load(response)

                try:
                    course_id = identifier()
                    request = brief(weeks=2, mode='demo', requestId=course_id)
                    result = post('/api/courses', owner, request)
                    challenge = result[-1]
                    self.assertEqual(challenge['type'], 'research_approval')
                    self.assertEqual(challenge['reason'], 'library_miss')
                    self.assertNotIn('usage', {entry['type'] for entry in result})
                    self.assertNotIn('mcp_trace', {entry['type'] for entry in result})
                    self.assertIsNone(server.store.get(owner, course_id))
                    consent = {**request, 'researchDecision': {'choice': 'live', 'token': challenge['token']}}
                    self.assertEqual(post('/api/courses', learner, consent)[-1]['type'], 'error')
                    self.assertEqual(post('/api/courses', owner, {**consent, 'goal': 'Another goal'})[-1]['type'], 'error')
                    self.assertEqual(model.calls, [])
                    result = post('/api/courses', owner, consent)
                    draft = result[-1]['course']
                    self.assertEqual(draft['approval']['status'], 'pending')
                    self.assertEqual(draft['generationMode'], 'demo')
                    self.assertNotIn('draftModules', draft)
                    self.assertNotIn('correct', draft['weeks'][0]['quiz']['questions'][0])
                    self.assertEqual(len(model.calls), 2)
                    self.assertIsNone(server.store.find_approved(Brief.read(request)))
                    self.assertEqual(post('/api/courses', owner, consent)[-1]['course']['id'], course_id)
                    self.assertEqual(len(model.calls), 2)

                    with urlopen(Request(f'http://127.0.0.1:{server.server_port}/api/costs',
                                         headers={'X-Learning-Workspace': owner}), timeout=5) as response:
                        billed = json.load(response)
                    self.assertEqual(billed['features']['course_builder']['requests'], 2)
                    self.assertEqual(billed['overall']['estimatedCostUsd'], '0.002775')

                    offline_request = brief(weeks=2, mode='ai', requestId=identifier())
                    offline_challenge = post('/api/courses', learner, offline_request)[-1]
                    self.assertEqual(offline_challenge['reason'], 'fresh_plan')
                    offline = post('/api/courses', learner, {
                        **offline_request, 'researchDecision': {'choice': 'builtin', 'token': offline_challenge['token']},
                    })[-1]['course']
                    self.assertEqual(offline['source'], 'demo')
                    self.assertNotIn('usage', offline)
                    self.assertEqual(len(model.calls), 2)

                    approval = f'/api/courses/{course_id}/approve'
                    with self.assertRaises(HTTPError) as foreign_approval:
                        post(approval, learner, {})
                    self.assertEqual(foreign_approval.exception.code, 404)
                    session = f'/api/courses/{course_id}/sessions/week-1-learn'
                    with self.assertRaises(HTTPError) as blocked:
                        post(session, owner, {'complete': True})
                    self.assertEqual(blocked.exception.code, 400)
                    self.assertEqual(post(approval, owner, {})['course']['approval']['status'], 'approved')
                    post(approval, owner, {})
                    post(session, owner, {'complete': True})
                    self.assertEqual(post('/api/courses', owner, request)[-1]['course']['progress']['done'], 1)

                    server.store = CourseStore(path)
                    with closing(server.store.connect()) as conn:
                        count, = conn.execute('SELECT COUNT(*) FROM approved_plans').fetchone()
                    self.assertEqual(count, 1)
                    next_request = brief(skill=request['skill'].upper(), goal='Build a small script.',
                                         weeks=5, hours=7, startDate='2027-01-04', mode='demo', requestId=identifier())
                    reused = post('/api/courses', learner, next_request)[-1]['course']
                    self.assertEqual(reused['source'], 'library')
                    self.assertEqual(len(reused['weeks']), 5)
                    self.assertEqual(reused['progress']['done'], 0)
                    self.assertEqual(reused['attempts'], [])
                    self.assertNotIn('usage', reused)
                    self.assertNotIn('mcpTrace', reused)
                    self.assertNotIn('correct', reused['weeks'][0]['quiz']['questions'][0])
                    self.assertEqual(reused['weeks'][0]['sessions'][0]['dueDate'], '2027-01-04')
                    self.assertEqual(reused['weeks'][0]['sessions'][0]['resources'],
                                     draft['weeks'][0]['sessions'][0]['resources'])
                    for week in reused['weeks']:
                        self.assertEqual(sum(item['minutes'] for item in week['sessions']) + week['quiz']['minutes'], 420)
                    quiz = f"/api/courses/{reused['id']}/assessments/week-1"
                    result = post(quiz, learner, {'answers': [0, 1, 1], 'requestId': identifier(), 'today': '2027-01-11'})
                    self.assertIn('Dictionaries', result['course']['attempts'][0]['change'])
                    self.assertEqual(len(model.calls), 2)
                finally:
                    server.shutdown()
                    worker.join()

    def test_approved_library_ranks_goals_for_the_same_skill(self):
        model = CurriculumFixture()
        with tempfile.TemporaryDirectory() as folder:
            store = CourseStore(Path(folder) / 'test.sqlite3')
            agent = LearningAgent(model)
            owner = identifier()
            for goal in ('Build dashboards with Python', 'Automate file backups with Python'):
                course = agent.generate(brief(goal=goal, weeks=2, mode='ai'), identifier(), lambda _: None,
                                        library=store, research_choice='live')
                course['draftModules'][0]['title'] = goal
                store.insert(owner, [course])
                store.approve_plan(owner, course['id'])
            model.calls.clear()
            reused = agent.generate(brief(goal='Build a Python dashboard with dashboards', weeks=1, mode='demo'),
                                    identifier(), lambda _: None, library=store)
            self.assertEqual(reused['weeks'][0]['title'], 'Build dashboards with Python')
            self.assertIsNone(store.find_approved(Brief.read(brief(skill='Python security'))))
            self.assertEqual(model.calls, [])

    def test_langgraph_resumes_both_approvals_after_restarting_the_server(self):
        owner, course_id = identifier(), identifier()
        model = CurriculumFixture()
        scope = thread_config(owner, course_id)
        data = brief(weeks=2, mode='demo', requestId=course_id)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'courses.sqlite3'

            @contextmanager
            def serving():
                with LearningServer(('127.0.0.1', 0), CourseStore(path), LearningAgent(model)) as server:
                    worker = Thread(target=server.serve_forever, daemon=True)
                    worker.start()
                    try:
                        yield server
                    finally:
                        server.shutdown()
                        worker.join()

            def post(server, route, body, *, include_stream=False):
                request = Request(f'http://127.0.0.1:{server.server_port}{route}', data=json.dumps(body).encode(),
                                  headers={'X-Learning-Workspace': owner, 'Content-Type': 'application/json'})
                with urlopen(request, timeout=8) as response:
                    if route == '/api/courses':
                        stream = list(map(json.loads, response))
                        return stream if include_stream else stream[-1]
                    return json.load(response)

            with serving() as first:
                stream = post(first, '/api/courses', data, include_stream=True)
                prompt = stream[-1]
                self.assertEqual([row['activity']['memory'] for row in stream[:-1]], [
                    {'kind': 'shortTerm', 'action': 'Loaded'}, {'kind': 'semantic', 'action': 'Read'},
                    {'kind': 'semantic', 'action': 'Miss'}, {'kind': 'scratchpad', 'action': 'Paused'},
                ])
                self.assertEqual(prompt['type'], 'research_approval')
                self.assertEqual(first.course_graph.get_state(scope).next, ('await_research_approval',))
                self.assertEqual(model.calls, [])

            with serving() as second:
                self.assertEqual(post(second, '/api/courses', data), prompt)
                resume = {**data, 'researchDecision': {'choice': 'live', 'token': prompt['token']}}
                draft = post(second, '/api/courses', resume)['course']
                self.assertEqual(draft['approval']['status'], 'pending')
                self.assertIn({'kind': 'scratchpad', 'action': 'Resumed'}, [item.get('memory') for item in draft['activity']])
                self.assertIn({'kind': 'longTerm', 'action': 'Saved'}, [item.get('memory') for item in draft['activity']])
                self.assertEqual(second.course_graph.get_state(scope).next, ('await_draft_review',))
                self.assertIsNone(second.store.find_approved(Brief.read(data)))
                self.assertEqual(len(model.calls), 2)

            with serving() as third:
                path_to_approve = f'/api/courses/{course_id}/approve'
                published = post(third, path_to_approve, {})['course']
                self.assertEqual(published['approval']['status'], 'approved')
                self.assertEqual(published['activity'][-1]['memory'], {'kind': 'semantic', 'action': 'Saved'})
                self.assertIsNotNone(third.store.find_approved(Brief.read(data)))
                self.assertEqual(len(model.calls), 2)
                self.assertEqual(third.store.cost_report(owner, owner)['overall']['requests'], 2)
                self.assertFalse(third.course_graph.get_state(scope).values)

                hit = post(third, '/api/courses', {**data, 'requestId': identifier()})['course']
                self.assertEqual(hit['source'], 'library')
                self.assertIn({'kind': 'semantic', 'action': 'Hit'}, [item.get('memory') for item in hit['activity']])
                self.assertNotIn('usage', hit)

                cancelled_id = identifier()
                new = {**data, 'mode': 'ai', 'requestId': cancelled_id}
                stream = post(third, '/api/courses', new, include_stream=True)
                self.assertEqual(stream[1]['activity']['memory'], {'kind': 'semantic', 'action': 'Skipped'})
                cancelled = post(third, f'/api/courses/{cancelled_id}/cancel-research', {'token': stream[-1]['token']})
                self.assertEqual(cancelled['activity']['memory'], {'kind': 'scratchpad', 'action': 'Cleared'})
                self.assertFalse(third.course_graph.get_state(thread_config(owner, cancelled_id)).values)
                self.assertEqual(len(model.calls), 2)

    def test_demo_reuses_approved_google_cloud_kubernetes_for_equivalent_skills(self):
        model = CurriculumFixture()
        with tempfile.TemporaryDirectory() as folder:
            store = CourseStore(Path(folder) / 'test.sqlite3')
            agent = LearningAgent(model)
            alice, zen = identifier(), identifier()
            approved = agent.generate(
                brief(skill='Google Cloud', goal='Manage Kubernetes workloads.', mode='ai', weeks=2, level='Intermediate'),
                identifier(), lambda _: None, library=store, research_choice='live')
            store.insert(alice, [approved])
            store.approve_plan(alice, approved['id'])

            requests = (
                ('Google', 'Learn Kubernetes.'),
                ('GKE', 'Deploy an application.'),
                ('Kubernetes', 'Run containers on Google Cloud.'),
            )
            for storage_key in ('google cloud kubernetes', 'google cloud'):
                # The second pass emulates approvals saved before skill aliases existed.
                with closing(store.connect()) as conn, conn:
                    conn.execute('UPDATE approved_plans SET skill = ?', (storage_key,))
                model.calls.clear()
                for skill, goal in requests:
                    with self.subTest(skill=skill, storage_key=storage_key):
                        request = brief(skill=skill, goal=goal, mode='demo', weeks=3, level='Beginner')
                        reused = agent.generate(request, identifier(), lambda _: None, library=store)
                        store.insert(zen, [reused])
                        self.assertEqual(reused['source'], 'library')
                        self.assertEqual(len(reused['weeks']), 3)
                        self.assertEqual(reused['weeks'][0]['title'], approved['weeks'][0]['title'])
                        self.assertNotIn('usage', reused)
                self.assertEqual(model.calls, [])
                self.assertIsNone(store.find_approved(Brief.read(brief(skill='Google', goal='Analyze data in Google Sheets.'))))
                self.assertIsNone(store.find_approved(Brief.read(brief(skill='Google Cloud', goal='Learn Cloud Storage.'))))
                self.assertIsNone(store.find_approved(Brief.read(brief(skill='Kubernetes', goal='Run containers on AWS.'))))

    def test_semantic_search_reuses_cross_skill_courses_and_caches_approved_vectors(self):
        class Encoder:
            version = 'fixture'

            def __init__(self):
                self.calls = []

            def encode(self, texts):
                self.calls.append(texts)
                return [[1, 0] if 'container' in text.lower() else [0, 1] for text in texts]

        encoder = Encoder()
        model = CurriculumFixture()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'test.sqlite3'
            store = CourseStore(path, encoder)
            agent = LearningAgent(model)
            owner = identifier()
            for skill, goal in (('Google Cloud', 'Orchestrate containers on Kubernetes.'),
                                ('AWS EKS', 'Orchestrate containers on Kubernetes.')):
                course = agent.generate(brief(skill='Kubernetes', goal=goal, mode='ai', weeks=2), identifier(),
                                        lambda _: None, library=store, research_choice='live')
                course['skill'] = skill
                course['draftModules'][0]['title'] = skill
                store.insert(owner, [course])
                store.approve_plan(owner, course['id'])
            model.calls.clear()

            data = brief(skill='Managed containers for Google Cloud', goal='Deploy an app to Kubernetes.', mode='demo')
            found = agent.generate(data, identifier(), lambda _: None, library=store)
            self.assertEqual(found['source'], 'library')
            self.assertEqual(found['weeks'][0]['title'], 'Google Cloud')
            self.assertNotIn('usage', found)
            self.assertEqual(model.calls, [])
            self.assertEqual(len(encoder.calls), 2)
            self.assertEqual(len(encoder.calls[1]), 1)  # AWS is filtered before embedding.
            self.assertIn('Local semantic search', [entry['body'] for entry in found['activity']
                                                   if entry['title'] == 'Approved curriculum loaded'][0])
            store = CourseStore(path, encoder)
            self.assertIsNotNone(store.find_approved(Brief.read(data)))
            self.assertEqual(len(encoder.calls), 3)  # Only the new query needs an embedding.
            self.assertIsNone(store.find_approved(Brief.read(brief(skill='Watercolor', goal='Paint a landscape.'))))

    def test_local_embedding_failure_falls_back_to_skill_matching(self):
        class UnavailableEncoder:
            version = 'fixture'

            def encode(self, _texts):
                raise RuntimeError('Unavailable')

        with tempfile.TemporaryDirectory() as folder:
            store = CourseStore(Path(folder) / 'test.sqlite3', UnavailableEncoder())
            model = CurriculumFixture()
            agent = LearningAgent(model)
            owner = identifier()
            course = agent.generate(brief(weeks=2, mode='ai'), identifier(), lambda _: None,
                                    library=store, research_choice='live')
            store.insert(owner, [course])
            store.approve_plan(owner, course['id'])
            model.calls.clear()
            with self.assertLogs(level='WARNING'):
                reused = agent.generate(brief(weeks=2, mode='demo'), identifier(), lambda _: None, library=store)
            self.assertEqual(reused['source'], 'library')
            self.assertEqual(model.calls, [])

    def test_aws_data_engineering_reuses_its_own_plan_with_typo_or_skill_alias(self):
        class Encoder:
            version = 'similar-cloud-fixture'

            def encode(self, texts):
                return [[1, 0] for _ in texts]

        model = CurriculumFixture()
        learner = identifier()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'test.sqlite3'
            store = CourseStore(path, Encoder())
            agent = LearningAgent(model)
            approved = agent.generate(brief(weeks=2, mode='ai', goal='Machine learning engineer'), identifier(),
                                      lambda _: None, library=store, research_choice='live')
            approved['skill'] = 'AWS'
            store.insert(learner, [approved])
            store.approve_plan(learner, approved['id'])
            model.calls.clear()

            for library in (store, CourseStore(path)):
                data = brief(skill='AWS', goal='Data engineer', mode='demo')
                with self.assertRaises(ResearchApprovalRequired) as caught:
                    agent.generate(data, identifier(), lambda _: None, library=library)
                self.assertEqual(caught.exception.reason, 'library_miss')
                self.assertIsNone(library.find_approved(Brief.read(brief(skill='AWS', goal='Build data pipelines'))))

                data['goal'] = 'Professional Machine learning'
                same_topic = agent.generate(data, identifier(), lambda _: None, library=library)
                self.assertEqual(same_topic['source'], 'library')
            self.assertEqual(model.calls, [])

            approved = agent.generate(brief(weeks=2, mode='ai', goal='Data engineer'), identifier(),
                                      lambda _: None, library=store, research_choice='live')
            approved['skill'] = 'AWS'
            approved['draftModules'][0]['title'] = 'Build a data pipeline on AWS'
            store.insert(learner, [approved])
            store.approve_plan(learner, approved['id'])
            with closing(store.connect()) as conn, conn:
                conn.execute("UPDATE approved_plans SET skill = 'aws' WHERE skill = 'aws data engineering'")
            model.calls.clear()
            for library in (store, CourseStore(path)):
                for skill, goal in (('AWS', 'Data engineer'), ('AWS', 'Date engineer'),
                                    ('AWS Data Engineer', 'Build a pipeline')):
                    with self.subTest(semantic=library.encoder is not None, skill=skill, goal=goal):
                        data = brief(skill=skill, goal=goal, mode='demo', weeks=2)
                        course = agent.generate(data, identifier(), lambda _: None, library=library)
                        self.assertEqual(course['source'], 'library')
                        self.assertEqual(course['weeks'][0]['title'], 'Build a data pipeline on AWS')
            self.assertEqual(model.calls, [])

    def test_shared_skill_alone_does_not_make_a_low_relevance_plan_eligible(self):
        class Encoder:
            version = 'different-goals-fixture'

            def encode(self, texts):
                return [[1, 0] if 'manage access' in text.casefold() else [0, 1] for text in texts]

        model = CurriculumFixture()
        owner = identifier()
        with tempfile.TemporaryDirectory() as folder:
            store = CourseStore(Path(folder) / 'test.sqlite3', Encoder())
            agent = LearningAgent(model)
            approved = agent.generate(brief(weeks=2, mode='ai', goal='Manage access to production services'),
                                      identifier(), lambda _: None, library=store, research_choice='live')
            approved['skill'] = 'AWS'
            store.insert(owner, [approved])
            store.approve_plan(owner, approved['id'])
            self.assertIsNone(store.find_approved(Brief.read(brief(skill='AWS', goal='Deploy a website'))))

    def test_aws_certification_lookup_requires_the_requested_exam(self):
        class Encoder:
            version = 'similar-cloud-fixture'

            def encode(self, texts):
                return [[1, 0] for _ in texts]

        model = CurriculumFixture()
        agent = LearningAgent(model)
        owner = identifier()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'test.sqlite3'
            store = CourseStore(path, Encoder())

            def approve(skill, goal):
                course = agent.generate(brief(weeks=2, mode='ai', goal=goal), identifier(), lambda _: None,
                                          library=store, research_choice='live')
                course['skill'] = skill
                course['draftModules'][0]['title'] = goal
                store.insert(owner, [course])
                store.approve_plan(owner, course['id'])

            approve('AWS', 'Machine learning engineer')
            model.calls.clear()
            for goal in ('Cloud Practitioner', 'Cloud Pracitioner', 'Pass CLF-C02'):
                data = brief(skill='AWS', goal=goal, mode='demo')
                with self.subTest(goal=goal), self.assertRaises(ResearchApprovalRequired) as caught:
                    agent.generate(data, identifier(), lambda _: None, library=store)
                self.assertEqual(caught.exception.reason, 'library_miss')
            self.assertEqual(model.calls, [])

            approve('AWS', 'Pass CLF-C02')
            model.calls.clear()
            for library in (store, CourseStore(path)):
                with self.subTest(semantic=library.encoder is not None):
                    exam = brief(skill='AWS Cloud Practitioner', goal='Prepare for exam day.', mode='demo')
                    reused = agent.generate(exam, identifier(), lambda _: None, library=library)
                    self.assertEqual(reused['source'], 'library')
                    self.assertEqual(reused['weeks'][0]['title'], 'Pass CLF-C02')
                    self.assertIsNone(library.find_approved(Brief.read(brief(skill='AWS', goal='Pass SAA-C03'))))
            self.assertEqual(model.calls, [])

    def test_streamed_mcp_call_reports_latency_and_is_saved_with_the_course(self):
        class StreamFixture(CurriculumFixture):
            streams_events = True

            def request(self, payload, timeout, on_event=None):
                reply = super().request(payload, timeout)
                if on_event:
                    call = {**reply['output'][0], 'id': 'mcp_example', 'status': 'completed',
                            'arguments': json.dumps({'query': 'Python tutorial', 'authorization': 'ignored'})}
                    reply['id'] = 'resp_example'
                    events = [
                        {'type': 'response.output_item.added', 'output_index': 0, 'item': {**call, 'status': 'calling'}},
                        {'type': 'response.mcp_call.in_progress', 'item_id': call['id']},
                        {'type': 'response.mcp_call_arguments.done', 'item_id': call['id'], 'arguments': call['arguments']},
                        {'type': 'response.mcp_call.completed', 'item_id': call['id']},
                        {'type': 'response.output_item.done', 'output_index': 0, 'item': call},
                        {'type': 'response.completed', 'response': {**reply, 'output': None}},
                    ]
                    body = BytesIO(b''.join(b'data: ' + json.dumps(event).encode() + b'\n\n' for event in events))
                    return read_stream(body, on_event)
                return reply

        updates = []
        with patch('learning_pilot.observability.perf_counter', side_effect=[1, 1.1, 1.325, 1.5]):
            course = LearningAgent(StreamFixture()).generate(brief(weeks=2, mode='ai'), identifier(), lambda _: None,
                                                             emit_trace=updates.append, research_choice='live')
        self.assertEqual(updates[0]['lookups'][0]['status'], 'running')
        self.assertTrue(any(call['status'] == 'running' for update in updates for call in update['lookups'][0]['calls']))
        trace = present_course(course)['mcpTrace']
        lookup = trace['lookups'][0]
        call = lookup['calls'][0]
        self.assertEqual((lookup['latencyMs'], lookup['resultCount'], lookup['responseId']), (500, 1, 'resp_example'))
        self.assertEqual((call['provider'], call['tool'], call['query']), ('Exa MCP', 'web_search_exa', 'Python tutorial'))
        self.assertEqual((call['latencyMs'], call['resultCount'], call['status']), (225, 1, 'completed'))
        self.assertNotIn('authorization', json.dumps(trace))
        self.assertEqual(trace['outcome']['liveSources'], 1)
        self.assertEqual(course['usage']['stages']['research']['totalTokens'], 1200)

    def test_observability_records_failed_lookups_and_curated_fallback(self):
        class FailingResearch(CurriculumFixture):
            def request(self, payload, timeout):
                if 'tools' in payload:
                    raise ModelError('The model service returned HTTP 429.')
                return super().request(payload, timeout)

        course = LearningAgent(FailingResearch()).generate(brief(weeks=2, mode='ai', skill='AWS'), identifier(),
                                                           lambda _: None, research_choice='live')
        trace = course['mcpTrace']
        self.assertEqual([lookup['status'] for lookup in trace['lookups']], ['failed', 'failed'])
        self.assertEqual([lookup['providers'][0]['name'] for lookup in trace['lookups']], ['AWS Knowledge MCP', 'Exa MCP'])
        self.assertIn('429', trace['lookups'][0]['error'])
        self.assertEqual(trace['lookups'][0]['calls'], [])
        self.assertEqual(trace['outcome']['liveSources'], 0)
        self.assertGreater(trace['outcome']['curatedSources'], 0)

    def test_ai_usage_counts_both_stages_and_prices_cached_tokens_separately(self):
        updates = []
        course = LearningAgent(CurriculumFixture()).generate(brief(weeks=2, mode='ai'), identifier(), lambda _: None,
                                                              updates.append, research_choice='live')
        usage = present_course(course)['usage']
        self.assertEqual(usage, updates[-1])
        self.assertEqual(updates[0]['totalTokens'], 1200)
        self.assertEqual(usage['inputTokens'], 3500)
        self.assertEqual(usage['outputTokens'], 1000)
        self.assertEqual(usage['cachedInputTokens'], 750)
        self.assertEqual(usage['totalTokens'], 4500)
        self.assertEqual(usage['estimatedCostUsd'], '0.002775')
        self.assertEqual(usage['stages']['research']['estimatedCostUsd'], '0.000645')

    def test_missing_usage_and_unknown_rates_keep_cost_partial(self):
        class Client:
            def request(self, payload, timeout):
                if payload.get('fail'):
                    raise ModelError('Request failed.')
                return {'model': payload['model'], 'usage': {'input_tokens': 100, 'output_tokens': 50}}

        meter = UsageMeter(Client())
        with self.assertRaises(ModelError):
            meter.request({'tools': [], 'fail': True, 'max_output_tokens': 16}, 1)
        meter.request({'tools': [], 'model': 'unpriced-model', 'max_output_tokens': 16}, 1)
        self.assertIsNone(meter.snapshot()['estimatedCostUsd'])
        meter.request({'model': 'gpt-4.1-mini', 'max_output_tokens': 16}, 1)
        usage = meter.snapshot()
        self.assertEqual((usage['requests'], usage['reportedRequests'], usage['pricedRequests']), (3, 2, 1))
        self.assertEqual(usage['totalTokens'], 300)
        self.assertEqual(usage['estimatedCostUsd'], '0.00012')

    def test_ai_mode_requires_model_configuration(self):
        with self.assertRaisesRegex(ValueError, 'OPENAI_API_KEY'):
            self.build(mode='ai')

    def test_agent_requires_a_decision_before_openai_even_in_ai_mode(self):
        model = CurriculumFixture()
        with self.assertRaises(ResearchApprovalRequired):
            LearningAgent(model).generate(brief(mode='ai'), identifier(), lambda _: None)
        self.assertEqual(model.calls, [])

    def test_unknown_mode_is_rejected(self):
        with self.assertRaisesRegex(ValueError, 'Choose Library First or AI Research'):
            self.build(mode='other')

    def test_aws_demo_attaches_official_documentation_and_the_requested_exam_guide(self):
        course = self.build(skill='Amazon Web Services', goal='Prepare for AWS Cloud Practitioner')
        shown = present_course(course)
        self.assertEqual(shown['weeks'][0]['title'], 'AWS cloud fundamentals')
        first = shown['weeks'][0]['sessions'][0]
        self.assertTrue(all(map(is_aws_documentation, first['resources'])))
        self.assertIn('cloud-practitioner-02/', first['resources'][0]['url'])
        self.assertTrue(all(session['resources'] for week in shown['weeks'] for session in week['sessions']))

    def test_existing_aws_course_gets_links_and_keeps_completed_sessions(self):
        course = self.build(skill='Cloud fundamentals', goal='Study for an AWS certification.')
        course['skill'] = 'AWS'
        self.agent.track(course, 'week-1-learn', True)
        original_title = course['weeks'][0]['title']
        shown = present_course(course)
        self.assertEqual(shown['weeks'][0]['title'], original_title)
        self.assertEqual(shown['progress']['done'], 1)
        self.assertIn('/examguides/', shown['weeks'][0]['sessions'][0]['resources'][0]['url'])
        self.assertEqual(course['weeks'][0]['sessions'][0]['resources'], [])

    def test_aws_live_search_uses_the_read_only_mcp_and_keeps_curated_links(self):
        class AwsFixture:
            def request(self, payload, timeout):
                self.tools = payload['tools']
                self.choice = payload['tool_choice']
                return {'output': [{'type': 'mcp_call', 'server_label': 'aws_knowledge', 'name': 'aws___search_documentation',
                                    'output': json.dumps({'search_results': [
                                        {'title': 'IAM resources', 'url': 'https://docs.aws.amazon.com/IAM/latest/UserGuide/', 'context': 'Official reference'},
                                        {'title': 'Wrong host', 'url': 'https://example.com/aws'},
                                    ]})}]}

        fake = AwsFixture()
        sources = research_sources(fake, Brief.read(brief(skill='AWS', goal='Study for an AWS certification.')))
        self.assertEqual(fake.tools[0]['allowed_tools'], ['aws___search_documentation'])
        self.assertEqual(fake.choice, {'type': 'mcp', 'server_label': 'aws_knowledge', 'name': 'aws___search_documentation'})
        self.assertEqual(sources[0]['origin'], 'AWS Knowledge MCP')
        self.assertTrue(all(map(is_aws_documentation, sources)))
        self.assertTrue(any(source['origin'] == 'Curated' for source in sources))

    def test_mixed_curated_and_mcp_sources_report_the_actual_lookup(self):
        entries = []
        LearningAgent(CurriculumFixture()).generate(brief(weeks=2, skill='AWS'), identifier(), entries.append, research_choice='live')
        lookup = next(item for item in entries if item['title'] == 'Public sources retrieved')
        self.assertIn('Exa MCP', lookup['body'])


if __name__ == '__main__':
    unittest.main()
