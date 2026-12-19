import base64
import json
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4
from zipfile import ZipFile

from learning_pilot.__main__ import LearningServer
from learning_pilot.agent import LearningAgent
from learning_pilot.coach import assigned_readings
from learning_pilot.materials import read_material, split_passages
from learning_pilot.store import CourseStore


STUDY_TEXT = ('Evaporation turns liquid water into water vapor when heat adds energy. '
              'Condensation turns water vapor into liquid droplets when it cools.')


def encoded(name, data):
    return {'name': name, 'content': base64.b64encode(data).decode()}


def archive(files):
    buffer = BytesIO()
    with ZipFile(buffer, 'w') as zip_file:
        for name, contents in files.items():
            zip_file.writestr(name, contents)
    return buffer.getvalue()


class CoachFixture:
    model = 'gpt-4.1-mini'

    def __init__(self):
        self.calls = []

    def request(self, payload, timeout):
        assert 'tools' not in payload
        context = json.loads(payload['input'])
        mode = payload['text']['format']['name']
        self.calls.append((mode, context))
        passage = context['passages'][0]['id'] if context['passages'] else None
        question = {'prompt': 'What process changes liquid water into a gas?',
                    'options': ['Condensation', 'Evaporation', 'Freezing', 'Melting'], 'correct': 1,
                    'concept': 'Evaporation', 'explanation': 'Evaporation changes liquid water into vapor.'}
        if mode == 'learning_material_curriculum':
            module = {'title': 'Trace changes of state', 'outcome': 'Explain the water cycle.',
                      'lesson': 'Distinguish evaporation from condensation.', 'example': 'Observe steam on a cold lid.',
                      'practice': 'Sketch how water changes state.',
                      'learnSteps': ['Read the passage.', 'Explain both processes.'],
                      'practiceSteps': ['Draw two arrows.', 'Label each process.'],
                      'learnDone': 'Name the processes.', 'practiceDone': 'Label your sketch.',
                      'questions': [question] * 5}
            passage_text = {item['id']: item['text'] for item in context['passages']}
            modules = []
            for week in context['weekSources']:
                source = week['sourceIds'][0]
                quote = passage_text[source].rsplit('. ', 1)[-1]
                reading = {'sourceId': source, 'quote': quote, 'use': 'Explain the process described in the excerpt.'}
                practice = {**reading, 'use': 'Use the process in your water-cycle sketch.'}
                modules.append({**module, 'learnResources': [reading], 'practiceResources': [practice]})
            result = {'modules': modules}
        elif not passage:
            result = {'scope': 'educational', 'support': 'insufficient', 'answer': 'No source.',
                      'concepts': [], 'evidence': [], 'questions': []}
        else:
            result = {'scope': 'educational', 'support': 'full', 'answer': 'Evaporation turns liquid water into vapor.', 'concepts': ['Evaporation', 'Condensation'],
                      'evidence': [{'sourceId': 'unknown-passage' if context['request'] == 'Unknown source' else passage,
                                    'quote': context['passages'][0]['text'][:340]}],
                      'questions': [question] * 5}
        return {'status': 'completed', 'model': self.model, 'usage': {'input_tokens': 100, 'output_tokens': 50},
                'output': [{'type': 'message', 'content': [{'type': 'output_text', 'text': json.dumps(result)}]}]}


class CoachTests(unittest.TestCase):
    def test_upload_extracts_readable_text_from_supported_documents(self):
        docx = archive({'word/document.xml': '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                        f'<w:body><w:p><w:r><w:t>{STUDY_TEXT}</w:t></w:r></w:p></w:body></w:document>'})
        epub = archive({'META-INF/container.xml': '<container><rootfiles><rootfile full-path="book.opf"/></rootfiles></container>',
                        'book.opf': '<package><manifest><item id="a" href="chapter.xhtml"/></manifest>'
                        '<spine><itemref idref="a"/></spine></package>',
                        'chapter.xhtml': f'<html><body><p>{STUDY_TEXT}</p><script>ignore this</script></body></html>'})
        for name, content, location in (('reading.docx', docx, 'Paragraph 1'), ('reading.epub', epub, 'Chapter 1'),
                                         ('reading.txt', STUDY_TEXT.encode(), 'Line 1')):
            with self.subTest(filename=name):
                material = read_material(encoded(name, content))
                self.assertEqual(material['passages'][0]['location'], location)
                self.assertEqual(material['passages'][0]['text'], STUDY_TEXT)
        with self.assertRaisesRegex(ValueError, 'No readable'):
            read_material(encoded('empty.md', b'   '))

    def test_material_course_reads_distinct_sections_and_uses_the_assigned_excerpt(self):
        sentences = [
            'Evaporation turns liquid water into vapor when its molecules gain energy.',
            'Condensation produces droplets when vapor cools around particles in the air.',
            'Runoff carries rainfall over the ground toward streams and rivers.',
        ]
        document = '\n\n'.join(f'# {title}\nThis section describes a phase in the water cycle. {sentence}'
                               for title, sentence in zip(('Evaporation', 'Condensation', 'Runoff'), sentences))
        material = {'id': str(uuid4()), **read_material(encoded('cycle.md', document.encode()))}
        model = CoachFixture()
        agent = LearningAgent(model)
        brief = {'skill': 'Water cycle', 'goal': 'Sketch the three stages.', 'level': 'Beginner',
                 'weeks': 3, 'hours': 3, 'startDate': '2026-12-07', 'allowAI': True}
        course = agent.generate_material_course(brief, str(uuid4()), material, lambda _: True)['course']
        self.assertEqual(course['materialCoverage'], {'used': 3, 'assigned': 3, 'total': 3})
        locations = ['Evaporation · Lines 1–3', 'Condensation · Lines 4–6', 'Runoff · Lines 7–8']
        for week, location, sentence in zip(course['weeks'], locations, sentences):
            for session in week['sessions']:
                reference, = session['references']
                self.assertEqual(reference['location'], location)
                self.assertEqual(reference['excerpt'], sentence)
                self.assertTrue(session['content'])
        plan = model.calls[0][1]
        self.assertEqual(plan['brief']['goal'], brief['goal'])
        self.assertEqual([week['sourceIds'] for week in plan['weekSources']], [['passage-1'], ['passage-2'], ['passage-3']])

        page, _ = split_passages([('Page 7', 'Introductory text. ' * 110 + sentences[0])])
        self.assertEqual([item['location'] for item in page], ['Page 7 · part 1', 'Page 7 · part 2'])
        reading, = assigned_readings(material, page[1:], [
            {'sourceId': page[0]['id'], 'use': 'Ignore a passage assigned to a different week.'},
            {'sourceId': page[1]['id'], 'quote': 'An invented quotation.', 'use': 'Describe how evaporation turns water into vapor.'},
        ], 'Evaporation')
        self.assertEqual(reading['excerpt'], sentences[0])

    def test_private_coach_flow_answers_grades_and_creates_a_course(self):
        model = CoachFixture()
        owner, another = str(uuid4()), str(uuid4())
        with tempfile.TemporaryDirectory() as folder:
            store = CourseStore(Path(folder) / 'coach.sqlite3')
            with LearningServer(('127.0.0.1', 0), store, LearningAgent(model)) as server:
                worker = Thread(target=server.serve_forever, daemon=True)
                worker.start()

                def request(path, body=None, workspace=owner):
                    message = Request(f'http://127.0.0.1:{server.server_port}{path}',
                                      headers={'X-Learning-Workspace': workspace, 'Content-Type': 'application/json'},
                                      data=json.dumps(body).encode() if body is not None else None)
                    with urlopen(message, timeout=5) as response:
                        return json.load(response)

                def turn(base, action, question=''):
                    body = {'action': action, 'question': question, 'allowAI': True, 'requestId': str(uuid4())}
                    quote = request(base + '/turns', body)
                    return request(base + '/turns', {**body, 'costApproval': quote['costApproval']})['turn']

                try:
                    material = request('/api/coach/materials', encoded('water-cycle.txt', STUDY_TEXT.encode()))['material']
                    self.assertEqual(model.calls, [])
                    base = '/api/coach/materials/' + material['id']
                    with self.assertRaises(HTTPError) as foreign:
                        request(base, workspace=another)
                    self.assertEqual(foreign.exception.code, 404)
                    with self.assertRaises(HTTPError) as declined:
                        request(base + '/turns', {'action': 'summary', 'requestId': str(uuid4())})
                    self.assertEqual(declined.exception.code, 400)
                    self.assertEqual(model.calls, [])

                    summary_body = {'action': 'summary', 'allowAI': True, 'requestId': str(uuid4())}
                    preview = request(base + '/turns', summary_body)
                    estimate = preview['costEstimate']
                    self.assertEqual(estimate['model'], model.model)
                    self.assertEqual(estimate['requests'], 1)
                    self.assertGreater(estimate['estimatedInputTokens'], 0)
                    self.assertEqual(estimate['maxOutputTokens'], 3600)
                    self.assertGreater(float(estimate['estimatedCostUsd']), 0)
                    approved = {**summary_body, 'costApproval': preview['costApproval']}
                    changed = request(base + '/turns', {**approved, 'action': 'quiz'})
                    self.assertNotEqual(changed['costApproval'], preview['costApproval'])
                    model.model = 'unpriced-model'
                    unpriced = request(base + '/turns', approved)
                    self.assertIsNone(unpriced['costEstimate']['estimatedCostUsd'])
                    model.model = 'gpt-4.1-mini'
                    self.assertEqual(model.calls, [])
                    self.assertEqual(request('/api/costs')['overall']['requests'], 0)
                    self.assertEqual(request(base)['turns'], [])

                    summary = request(base + '/turns', approved)['turn']
                    self.assertEqual(request(base + '/turns', approved)['turn'], summary)
                    self.assertEqual(len(model.calls), 1)
                    self.assertEqual(summary['references'][0]['excerpt'], STUDY_TEXT)
                    self.assertEqual(summary['usage']['totalTokens'], 150)
                    self.assertEqual(turn(base, 'answer', 'Unknown source')['references'], [])
                    self.assertTrue(turn(base, 'answer', 'How does evaporation happen?')['references'])
                    quiz = turn(base, 'quiz')
                    self.assertNotIn('correct', quiz['questions'][0])
                    result = request(base + '/quiz/' + quiz['id'], {'answers': [0, 0, 1, 1, 1]})
                    self.assertEqual(result['turn']['attempt']['percent'], 60)
                    self.assertFalse(result['turn']['attempt']['passed'])
                    turn(base, 'practice')
                    self.assertEqual(model.calls[-1][1]['progress']['missedConcepts'], ['Evaporation'])

                    course_body = {'skill': 'The water cycle', 'goal': 'Explain phases of water.',
                                   'level': 'Beginner', 'weeks': 5, 'hours': 3,
                                   'startDate': '2026-12-07', 'allowAI': True, 'requestId': str(uuid4())}
                    course_preview = request(base + '/course', course_body)
                    self.assertEqual(course_preview['costEstimate']['requests'], 2)
                    self.assertEqual(course_preview['costEstimate']['maxRequests'], 4)
                    self.assertEqual(course_preview['costEstimate']['maxOutputTokens'], 64000)
                    self.assertEqual(len(model.calls), 5)
                    course = request(base + '/course', {**course_body, 'costApproval': course_preview['costApproval']})['course']
                    self.assertEqual(course['source'], 'coach')
                    self.assertEqual(course['materialId'], material['id'])
                    self.assertEqual(len(course['weeks']), 5)
                    self.assertEqual(course['weeks'][0]['sessions'][0]['references'][0]['materialId'], material['id'])
                    self.assertNotIn('correct', course['weeks'][0]['quiz']['questions'][0])
                    request(f"/api/courses/{course['id']}/sessions/week-1-learn", {'complete': True})
                    request(f"/api/courses/{course['id']}/assessments/week-1",
                            {'answers': [0, 0, 1, 1, 1], 'requestId': str(uuid4()), 'today': '2026-12-08'})
                    turn(base, 'practice')
                    self.assertEqual(model.calls[-1][1]['progress']['sessions']['done'], 1)
                    self.assertEqual(model.calls[-1][1]['progress']['latestCourseScore'], 60)
                    with self.assertRaises(HTTPError) as private:
                        request(f"/api/courses/{course['id']}/approve", {})
                    self.assertEqual(private.exception.code, 400)
                    self.assertEqual(len(request(base)['turns']), 6)
                    self.assertEqual(request('/api/workspace', workspace=another)['materials'], [])
                    costs = request('/api/costs')
                    self.assertEqual(costs['overall']['requests'], 8)
                    self.assertEqual(costs['overall']['estimatedCostUsd'], '0.00096')
                    self.assertEqual(costs['features']['coach_action']['requests'], 6)
                    self.assertEqual(costs['features']['material_course']['requests'], 2)
                    self.assertEqual(request('/api/costs', workspace=another)['overall']['requests'], 0)

                    retained = request('/api/coach/materials', encoded('keep.txt', STUDY_TEXT.encode()))['material']
                    with self.assertRaises(HTTPError) as foreign_removal:
                        request(base + '/remove', {}, workspace=another)
                    self.assertEqual(foreign_removal.exception.code, 404)
                    with server.material_request(owner, material['id']):
                        with self.assertRaises(HTTPError) as busy_removal:
                            request(base + '/remove', {})
                        self.assertEqual(busy_removal.exception.code, 409)
                    self.assertEqual(len(request(base)['turns']), 6)

                    self.assertEqual(request(base + '/remove', {})['materials'], [retained])
                    with self.assertRaises(HTTPError) as removed:
                        request(base)
                    self.assertEqual(removed.exception.code, 404)
                    with self.assertRaises(HTTPError) as stale_approval:
                        request(base + '/turns', approved)
                    self.assertEqual(stale_approval.exception.code, 404)
                    self.assertIsNone(store.get_material(owner, material['id']))
                    self.assertEqual(store.coach_turns(owner, material['id']), [])
                    remaining = request('/api/workspace')
                    self.assertEqual(remaining['materials'], [retained])
                    saved_course, = remaining['courses']
                    self.assertEqual(saved_course['id'], course['id'])
                    self.assertTrue(saved_course['completed']['week-1-learn'])
                    self.assertEqual(saved_course['weeks'][0]['sessions'][0]['references'][0]['excerpt'],
                                     STUDY_TEXT.rsplit('. ', 1)[-1])
                    self.assertEqual(request('/api/costs')['overall'], costs['overall'])
                    self.assertEqual(len(model.calls), 8)
                finally:
                    server.shutdown()
                    worker.join()
