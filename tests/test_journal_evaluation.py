import json
import tempfile
import unittest
from contextlib import closing
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from learning_pilot.agent import LearningAgent
from learning_pilot.curriculum import Brief
from learning_pilot.materials import select_passages
from learning_pilot.model import ModelError, research_sources, source_candidates, EXA
from learning_pilot.observability import McpTrace
from learning_pilot.policy import McpGate
from learning_pilot.store import CourseStore
from learning_pilot.usage import UsageMeter
from test_coach import CoachFixture, STUDY_TEXT


GOLDEN = json.loads(Path(__file__).with_name('data').joinpath('golden_coach.json').read_text(encoding='utf-8'))
FAKE_CREDENTIAL = 'sk-' + 'examplecredential000001'


def reply(result):
    return {'status': 'completed', 'model': 'gpt-4.1-mini', 'id': 'fixture-response',
            'usage': {'input_tokens': 100, 'output_tokens': 50},
            'output': [{'type': 'message', 'content': [{'type': 'output_text', 'text': json.dumps(result)}]}]}


class JournalEvaluation(unittest.TestCase):
    def test_golden_retrieval_and_verified_answers(self):
        class GoldenModel:
            model = 'gpt-4.1-mini'

            def request(self, payload, timeout):
                context = json.loads(payload['input'])
                matches = {item['id']: item['text'] for item in context['passages']}
                text = matches.get(self.expected, '')
                self.last_payload = payload
                if text:
                    return reply({'answer': text, 'concepts': [], 'questions': [],
                                  'evidence': [{'sourceId': self.expected, 'quote': text}]})
                return reply({'answer': 'There is no evidence.', 'concepts': [], 'questions': [], 'evidence': []})

        passages = GOLDEN['passages']
        questions = GOLDEN['questions']
        hits = sum(any(passage['id'] == item['source'] for passage in select_passages(passages, item['question'], 3))
                   for item in questions)
        recall = hits / len(questions)
        print(f'Golden retrieval recall@3: {hits}/{len(questions)} ({recall:.0%})')
        self.assertGreaterEqual(recall, .9)
        material = {'id': 'golden', 'name': 'Grounded learning', 'passages': passages}
        model = GoldenModel()
        agent = LearningAgent(model)
        for item in questions:
            with self.subTest(question=item['question']):
                model.expected = item['source']
                data = {'action': 'answer', 'question': item['question'], 'allowAI': True}
                turn = agent.coach_turn(data, material, [], None, lambda _: True)['turn']
                evidence, = turn['references']
                self.assertEqual(evidence['id'], model.expected)
                self.assertEqual(turn['answer'], evidence['excerpt'])
                self.assertNotIn('tools', model.last_payload)
                self.assertEqual(turn['usage']['calls'][0]['promptVersion'], 'coach-turn-v2')

    def test_model_cannot_promote_a_fabricated_quote_to_evidence(self):
        class FabricationFixture:
            model = 'gpt-4.1-mini'
            requests = 0

            def request(self, payload, timeout):
                self.requests += 1
                self.context = json.loads(payload['input'])
                self.tools = payload.get('tools')
                passage = self.context['passages'][0]
                return reply({'answer': 'Unverified statement.', 'concepts': [], 'questions': [],
                              'evidence': [{'sourceId': passage['id'], 'quote': 'This quote does not exist.'}]})

        model = FabricationFixture()
        agent = LearningAgent(model)
        material = {'id': 'adversarial', 'name': 'Example',
                    'passages': [{'id': 'p1', 'location': 'Page 1', 'text': f'{STUDY_TEXT} Example token {FAKE_CREDENTIAL}.'}]}
        data = {'action': 'answer', 'question': 'What claims does the passage support?', 'allowAI': True}
        with self.assertRaisesRegex(ValueError, 'Remove credentials'):
            agent.coach_turn({**data, 'question': FAKE_CREDENTIAL}, material, [], None, lambda _: True)
        with self.assertRaisesRegex(ValueError, 'Remove credentials'):
            agent.coach_turn({**data, 'question': '4111 1111 1111 1111'}, material, [], None, lambda _: True)
        self.assertEqual(model.requests, 0)
        self.assertIn('costEstimate', agent.coach_turn(data, material, [], None, lambda _: False))
        self.assertEqual(model.requests, 0)
        turn = agent.coach_turn(data, material, [], None, lambda _: True)['turn']
        self.assertIn('could not ground', turn['answer'])
        self.assertEqual(turn['references'], [])
        self.assertIn('[redacted credential]', model.context['passages'][0]['text'])
        self.assertNotIn(FAKE_CREDENTIAL, json.dumps(turn))
        self.assertIsNone(model.tools)

        capped_model = FabricationFixture()
        with self.assertRaisesRegex(ValueError, 'exceeds the local'):
            LearningAgent(capped_model, coach_cost_limit=Decimal('0.001')).coach_turn(
                data, material, [], None, lambda _: True)
        self.assertEqual(capped_model.requests, 0)

    def test_vector_cache_reuses_passages_and_is_removed_with_the_document(self):
        class Encoder:
            version = 'golden-encoder'

            def __init__(self):
                self.sizes = []

            def encode(self, texts):
                self.sizes.append(len(texts))
                return [[1, 0] if 'embedding' in text.lower() or 'semantic similarity' in text.lower() else [0, 1]
                        for text in texts]

        encoder = Encoder()
        with tempfile.TemporaryDirectory() as folder:
            store = CourseStore(Path(folder) / 'test.sqlite3', encoder)
            scope = str(uuid4())
            document = store.add_material(scope, {'name': 'golden.txt', 'format': 'TXT', 'characters': 800,
                                                  'passages': GOLDEN['passages']})
            material = store.get_material(scope, document['id'])
            query = 'semantic similarity'
            scores = store.material_similarity(scope, material, query)
            self.assertEqual(select_passages(material['passages'], query, 1, scores)[0]['id'], 'source-retrieval')
            self.assertEqual(store.material_similarity(scope, material, query), scores)
            self.assertEqual(encoder.sizes, [1, len(GOLDEN['passages']), 1])
            store.remove_material(scope, document['id'])
            self.assertIsNone(store.get_material(scope, document['id']))
            with closing(store.connect()) as conn:
                self.assertEqual(conn.execute('SELECT count(*) FROM coach_passage_embeddings').fetchone()[0], 0)

    def test_one_document_course_revision_within_the_previewed_budget(self):
        class RevisionFixture(CoachFixture):
            def __init__(self, always_invalid):
                super().__init__()
                self.always_invalid = always_invalid

            def request(self, payload, timeout):
                if self.always_invalid or 'Revise the entire batch' not in payload['instructions']:
                    self.calls.append(('invalid draft', {}))
                    return reply({'modules': [{}]})
                return super().request(payload, timeout)

        material = {'id': 'sample', 'name': 'water.txt',
                    'passages': [{'id': 'p1', 'location': 'Line 1', 'text': STUDY_TEXT}]}
        data = {'skill': 'Water cycle', 'goal': 'Explain evaporation.', 'level': 'Beginner',
                'weeks': 1, 'hours': 2, 'allowAI': True}
        model = RevisionFixture(False)
        agent = LearningAgent(model)
        estimate = agent.generate_material_course(data, str(uuid4()), material, lambda _: False)['costEstimate']
        self.assertEqual((estimate['requests'], estimate['maxRequests']), (1, 2))
        self.assertEqual(model.calls, [])
        course = agent.generate_material_course(data, str(uuid4()), material, lambda _: True)['course']
        self.assertEqual(len(model.calls), 2)
        self.assertEqual(course['usage']['requests'], 2)
        self.assertTrue(any(entry['tool'] == 'Verification' for entry in course['activity']))

        broken = RevisionFixture(True)
        with self.assertRaises(ModelError):
            LearningAgent(broken).generate_material_course(data, str(uuid4()), material, lambda _: True)
        self.assertEqual(len(broken.calls), 2)

    def test_tool_policy_and_model_limits(self):
        class Client:
            model = 'gpt-4.1-mini'
            count = 0

            def request(self, payload, timeout):
                self.count += 1
                return reply({})

        now = [0.0]
        limited = McpGate(limit=1, clock=lambda: now[0])
        self.assertIsNone(limited.reserve('exa'))
        self.assertIn('rate limit', limited.reserve('exa'))
        now[0] = 61
        self.assertIsNone(limited.reserve('exa'))

        gate = McpGate(threshold=2, clock=lambda: now[0])
        gate.observe('exa', True)
        self.assertIsNone(gate.reserve('exa'))
        gate.observe('exa', True)
        self.assertIn('Cooling down', gate.reserve('exa'))
        now[0] += 121
        self.assertIsNone(gate.reserve('exa'))

        client = Client()
        trace = McpTrace()
        request = Brief.read({'skill': 'Python', 'goal': 'Learn modern Python.', 'level': 'Beginner', 'weeks': 1, 'hours': 2})
        self.assertTrue(research_sources(client, request, trace, McpGate(disabled=('exa',))))
        self.assertEqual(client.count, 0)
        self.assertIn('Disabled', trace.snapshot()['skipped'][0]['reason'])
        self.assertEqual(source_candidates([{'type': 'mcp_call', 'server_label': 'unknown', 'name': 'search',
                                             'output': {'url': 'https://docs.python.org/3/'}}], [EXA]), [])

        meter = UsageMeter(client, max_requests=1)
        with self.assertRaisesRegex(ModelError, 'context is too large'):
            meter.request({'max_output_tokens': 20, 'input': 'x' * 250_000}, timeout=1)
        meter.request({'max_output_tokens': 20}, timeout=1)
        with self.assertRaisesRegex(ModelError, 'request budget'):
            meter.request({'max_output_tokens': 20}, timeout=1)
        self.assertEqual(client.count, 1)
        self.assertEqual(meter.snapshot()['calls'][0]['responseId'], 'fixture-response')
        self.assertEqual(meter.snapshot()['calls'][0]['outputTokenLimit'], 20)
