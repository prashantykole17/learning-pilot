import json
import logging
import sqlite3
from contextlib import closing, contextmanager
from heapq import nlargest
from uuid import uuid4

from .agent import event, remember, score_answers
from .library import (ApprovedCandidate, curriculum_key, curriculum_text, goal_vector, has_certification, indexed_skills,
                      library_goal, rank_approved, search_constraints)
from .materials import label_passages
from .policy import redact, validate_learning_content, validate_learning_request
from .usage import total_usage


class CourseStore:
    def __init__(self, path, encoder=None, *, coach_encoder=None):
        self.path = path
        self.encoder = encoder
        self.coach_encoder = coach_encoder if coach_encoder is not None else encoder
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as conn, conn:
            conn.execute('''CREATE TABLE IF NOT EXISTS courses (
                workspace TEXT NOT NULL, id TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY (workspace, id)
            )''')
            conn.execute('''CREATE TABLE IF NOT EXISTS learner_profiles (
                id TEXT PRIMARY KEY, browser TEXT NOT NULL, name TEXT NOT NULL,
                name_key TEXT NOT NULL, UNIQUE (browser, name_key)
            )''')
            conn.execute('''CREATE TABLE IF NOT EXISTS approved_plans (
                id TEXT PRIMARY KEY, skill TEXT NOT NULL, level TEXT NOT NULL,
                weeks INTEGER NOT NULL, goal_vector TEXT NOT NULL, curriculum TEXT NOT NULL
            )''')
            conn.execute('CREATE INDEX IF NOT EXISTS approved_plans_skill ON approved_plans (skill)')
            conn.execute('''CREATE TABLE IF NOT EXISTS approved_plan_embeddings (
                plan_id TEXT NOT NULL, model TEXT NOT NULL, vector TEXT NOT NULL, PRIMARY KEY (plan_id, model)
            )''')
            conn.execute('''CREATE TABLE IF NOT EXISTS coach_materials (
                workspace TEXT NOT NULL, id TEXT NOT NULL, name TEXT NOT NULL, format TEXT NOT NULL,
                characters INTEGER NOT NULL, passage_count INTEGER NOT NULL, passages TEXT NOT NULL,
                PRIMARY KEY (workspace, id)
            )''')
            conn.execute('''CREATE TABLE IF NOT EXISTS coach_turns (
                workspace TEXT NOT NULL, material_id TEXT NOT NULL, id TEXT NOT NULL, data TEXT NOT NULL,
                PRIMARY KEY (workspace, material_id, id)
            )''')
            conn.execute('''CREATE TABLE IF NOT EXISTS coach_passage_embeddings (
                workspace TEXT NOT NULL, material_id TEXT NOT NULL, model TEXT NOT NULL, vectors TEXT NOT NULL,
                PRIMARY KEY (workspace, material_id, model)
            )''')
            conn.execute('''CREATE TABLE IF NOT EXISTS ai_usage (
                workspace TEXT NOT NULL, feature TEXT NOT NULL, request_id TEXT NOT NULL,
                attempt_id TEXT NOT NULL, usage TEXT NOT NULL,
                PRIMARY KEY (workspace, feature, request_id, attempt_id)
            )''')
            self.backfill_usage(conn)

    def connect(self):
        return sqlite3.connect(self.path, timeout=10)

    @staticmethod
    def backfill_usage(conn):
        # Historical costs are already recorded in completed courses and coach turns.
        # An existing ledger entry takes precedence over the saved copy of that usage.
        conn.execute('''WITH saved AS (
                    SELECT workspace, CASE WHEN json_extract(data, '$.source') = 'coach'
                        THEN 'material_course' ELSE 'course_builder' END AS feature,
                        id, json_extract(data, '$.usage') AS usage
                    FROM courses WHERE json_type(data, '$.usage') = 'object'
                    UNION ALL
                    SELECT workspace, 'coach_action', material_id || '/' || id, json_extract(data, '$.usage')
                    FROM coach_turns WHERE json_type(data, '$.usage') = 'object')
                INSERT OR IGNORE INTO ai_usage
                SELECT s.workspace, s.feature, s.id, 'historical', s.usage FROM saved s
                WHERE json_extract(s.usage, '$.requests') > 0
                  AND NOT EXISTS (SELECT 1 FROM ai_usage a WHERE a.workspace = s.workspace
                                  AND a.feature = s.feature AND a.request_id = s.id)''')

    def usage_recorder(self, workspace, feature, request_id):
        attempt_id = str(uuid4())

        def record(usage):
            # Each model response updates the same cumulative attempt total.
            with closing(self.connect()) as conn, conn:
                conn.execute('''INSERT INTO ai_usage VALUES (?, ?, ?, ?, ?)
                                ON CONFLICT (workspace, feature, request_id, attempt_id)
                                DO UPDATE SET usage = excluded.usage''',
                             (workspace, feature, request_id, attempt_id, json.dumps(usage)))

        return record

    def cost_report(self, browser, profile):
        with closing(self.connect()) as conn:
            rows = conn.execute('''SELECT p.id, p.name, u.feature, u.request_id, u.usage FROM learner_profiles p
                                   LEFT JOIN ai_usage u ON u.workspace = p.id WHERE p.browser = ?
                                   ORDER BY p.rowid''', (browser,)).fetchall()
        profiles, features, overall, recent = {}, {}, [], []
        for profile_id, name, feature, request_id, snapshot in rows:
            entry = profiles.setdefault(profile_id, {'id': profile_id, 'name': name, 'snapshots': []})
            if snapshot is not None:
                usage = json.loads(snapshot)
                entry['snapshots'].append(usage)
                features.setdefault(feature, []).append(usage)
                overall.append(usage)
                recent.extend({**call, 'feature': feature, 'profileName': name, 'runId': request_id}
                              for call in usage.get('calls', []) if call.get('startedAt'))
        return {'profileId': profile, 'overall': total_usage(overall),
                'profiles': [{'id': item['id'], 'name': item['name'], 'usage': total_usage(item['snapshots'])}
                             for item in profiles.values()],
                'features': {name: total_usage(usages) for name, usages in features.items()},
                'recentCalls': nlargest(12, recent, key=lambda call: call['startedAt'])}

    def profile_id(self, browser, profile):
        with closing(self.connect()) as conn, conn:
            # The original workspace becomes the default profile without moving its courses.
            conn.execute('INSERT OR IGNORE INTO learner_profiles VALUES (?, ?, ?, ?)',
                         (browser, browser, 'My profile', 'my profile'))
            row = conn.execute('SELECT id FROM learner_profiles WHERE browser = ? AND id = ?',
                               (browser, profile)).fetchone()
            return row[0] if row else None

    def list_profiles(self, browser):
        with closing(self.connect()) as conn:
            rows = conn.execute('SELECT id, name FROM learner_profiles WHERE browser = ? ORDER BY rowid', (browser,))
            return [{'id': profile, 'name': name} for profile, name in rows]

    def save_profile(self, browser, name, profile=None):
        name = ' '.join(name.split()) if isinstance(name, str) else ''
        if not 1 <= len(name) <= 50 or not name.isprintable():
            raise ValueError('Enter a profile name between 1 and 50 characters.')
        try:
            with closing(self.connect()) as conn, conn:
                if profile is None:
                    profile = str(uuid4())
                    conn.execute('INSERT INTO learner_profiles VALUES (?, ?, ?, ?)',
                                 (profile, browser, name, name.casefold()))
                else:
                    result = conn.execute('UPDATE learner_profiles SET name = ?, name_key = ? WHERE browser = ? AND id = ?',
                                          (name, name.casefold(), browser, profile))
                    if not result.rowcount:
                        raise KeyError(profile)
        except sqlite3.IntegrityError:
            raise ValueError('A profile with that name already exists in this browser.') from None
        return {'id': profile, 'name': name}

    def list_courses(self, workspace):
        with closing(self.connect()) as conn:
            rows = conn.execute('SELECT data FROM courses WHERE workspace = ? ORDER BY rowid DESC', (workspace,))
            return [json.loads(row[0]) for row in rows]

    def materials(self, workspace):
        with closing(self.connect()) as conn:
            rows = conn.execute('''SELECT id, name, format, characters, passage_count FROM coach_materials
                                   WHERE workspace = ? ORDER BY rowid DESC''', (workspace,))
            return [dict(zip(('id', 'name', 'format', 'characters', 'passageCount'), row)) for row in rows]

    def add_material(self, workspace, material):
        material_id = str(uuid4())
        metadata = {'id': material_id, 'name': material['name'], 'format': material['format'],
                    'characters': material['characters'], 'passageCount': len(material['passages'])}
        with closing(self.connect()) as conn, conn:
            conn.execute('INSERT INTO coach_materials VALUES (?, ?, ?, ?, ?, ?, ?)',
                         (workspace, material_id, material['name'], material['format'], material['characters'],
                          metadata['passageCount'], json.dumps(material['passages'], ensure_ascii=False)))
        return metadata

    def get_material(self, workspace, material_id):
        with closing(self.connect()) as conn:
            row = conn.execute('''SELECT name, format, characters, passage_count, passages FROM coach_materials
                                  WHERE workspace = ? AND id = ?''', (workspace, material_id)).fetchone()
            if row is None:
                return None
            return {'id': material_id, **dict(zip(('name', 'format', 'characters', 'passageCount'), row[:4])),
                    'passages': label_passages(json.loads(row[4]))}

    def remove_material(self, workspace, material_id):
        with closing(self.connect()) as conn, conn:
            key = (workspace, material_id)
            removed = conn.execute('DELETE FROM coach_materials WHERE workspace = ? AND id = ?', key)
            if removed.rowcount == 0:
                raise KeyError(material_id)
            conn.execute('DELETE FROM coach_turns WHERE workspace = ? AND material_id = ?', key)
            conn.execute('DELETE FROM coach_passage_embeddings WHERE workspace = ? AND material_id = ?', key)

    def material_similarity(self, workspace, material, query):
        passages = material['passages']
        encoder = self.coach_encoder
        if encoder is None or not query.strip() or len(passages) > 512:
            return None
        version = encoder.version
        key = (workspace, material['id'], version)
        with closing(self.connect()) as conn:
            row = conn.execute('''SELECT vectors FROM coach_passage_embeddings
                                  WHERE workspace = ? AND material_id = ? AND model = ?''', key).fetchone()
        try:
            query_vector, = encoder.encode([redact(query)])
            vectors = json.loads(row[0]) if row else [vector for start in range(0, len(passages), 16)
                                                     for vector in encoder.encode([redact(item['text'])
                                                         for item in passages[start:start + 16]])]
            if len(vectors) != len(passages):
                raise ValueError('Passage index size does not match the document.')
            scores = [sum(left * right for left, right in zip(query_vector, vector, strict=True)) for vector in vectors]
        except (ValueError, RuntimeError, TypeError) as error:
            logging.warning('Local document embeddings unavailable. Using keyword retrieval. %s', error)
            return None
        if row is None:
            with closing(self.connect()) as conn, conn:
                conn.execute('''INSERT OR IGNORE INTO coach_passage_embeddings
                                SELECT ?, ?, ?, ? WHERE EXISTS
                                (SELECT 1 FROM coach_materials WHERE workspace = ? AND id = ?)''',
                             (*key, json.dumps(vectors), workspace, material['id']))
        return scores

    def coach_turns(self, workspace, material_id):
        with closing(self.connect()) as conn:
            rows = conn.execute('''SELECT data FROM coach_turns WHERE workspace = ? AND material_id = ?
                                   ORDER BY rowid DESC LIMIT 30''', (workspace, material_id)).fetchall()
            return [json.loads(row[0]) for row in reversed(rows)]

    @staticmethod
    def read_turn(conn, workspace, material_id, turn_id):
        row = conn.execute('SELECT data FROM coach_turns WHERE workspace = ? AND material_id = ? AND id = ?',
                           (workspace, material_id, turn_id)).fetchone()
        return json.loads(row[0]) if row else None

    def get_turn(self, workspace, material_id, turn_id):
        with closing(self.connect()) as conn:
            return self.read_turn(conn, workspace, material_id, turn_id)

    def add_turn(self, workspace, material_id, turn):
        with closing(self.connect()) as conn, conn:
            conn.execute('INSERT OR IGNORE INTO coach_turns VALUES (?, ?, ?, ?)',
                         (workspace, material_id, turn['id'], json.dumps(turn, ensure_ascii=False)))

    def grade_coach_quiz(self, workspace, material_id, turn_id, answers):
        with closing(self.connect()) as conn, conn:
            conn.execute('BEGIN IMMEDIATE')
            turn = self.read_turn(conn, workspace, material_id, turn_id)
            if not turn or not turn.get('questions'):
                raise KeyError(turn_id)
            questions = turn['questions']
            missed = score_answers(questions, answers)
            total = len(questions)
            correct = total - len(missed)
            turn['attempt'] = {'answers': answers, 'correct': correct, 'total': total,
                               'percent': int(correct * 100 / total + .5)}
            conn.execute('UPDATE coach_turns SET data = ? WHERE workspace = ? AND material_id = ? AND id = ?',
                         (json.dumps(turn, ensure_ascii=False), workspace, material_id, turn_id))
            return turn

    @staticmethod
    def read(conn, workspace, course_id):
        row = conn.execute('SELECT data FROM courses WHERE workspace = ? AND id = ?', (workspace, course_id)).fetchone()
        return json.loads(row[0]) if row else None

    def get(self, workspace, course_id):
        with closing(self.connect()) as conn:
            return self.read(conn, workspace, course_id)

    def insert(self, workspace, courses):
        with closing(self.connect()) as conn, conn:
            conn.executemany('INSERT OR IGNORE INTO courses (workspace, id, data) VALUES (?, ?, ?)',
                             ((workspace, course['id'], json.dumps(course, ensure_ascii=False)) for course in courses))

    @contextmanager
    def edit(self, workspace, course_id):
        with closing(self.connect()) as conn, conn:
            # The transaction reads, changes, and writes one consistent version of the plan.
            conn.execute('BEGIN IMMEDIATE')
            course = self.read(conn, workspace, course_id)
            if course is None:
                raise KeyError(course_id)
            yield conn, course
            conn.execute('UPDATE courses SET data = ? WHERE workspace = ? AND id = ?',
                         (json.dumps(course, ensure_ascii=False), workspace, course_id))

    def update(self, workspace, course_id, change):
        with self.edit(workspace, course_id) as (_, course):
            change(course)
        return course

    def approve_plan(self, workspace, course_id):
        with self.edit(workspace, course_id) as (conn, course):
            status = course.get('approval', {}).get('status')
            if status == 'approved':
                return course
            if status != 'pending' or course['source'] != 'model' or course['research']['status'] != 'mcp':
                raise ValueError('Only a draft with public research can be shared.')
            validate_learning_request(course['skill'], course['goal'])
            approved = {'modules': course['draftModules'], 'research': course['research']}
            validate_learning_content(approved)
            del course['draftModules']
            vector = goal_vector(library_goal(course['skill'], course['goal']))
            conn.execute('INSERT INTO approved_plans VALUES (?, ?, ?, ?, ?, ?)',
                         (str(uuid4()), curriculum_key(course['skill'], vector), course['level'], len(approved['modules']),
                          json.dumps(vector), json.dumps(approved, ensure_ascii=False)))
            entry = event('Memory', 'Study plan approved and shared', 'Learners can reuse this curriculum through Library First.',
                          memory=('semantic', 'Saved'))
            course['approval'] = {'status': 'approved', 'at': entry['at']}
            remember(course, entry)
        return course

    def find_approved(self, brief):
        goal = library_goal(brief.skill, brief.goal)
        query = goal_vector(goal)
        key = curriculum_key(brief.skill, query)
        constraints = search_constraints(key, query)
        with closing(self.connect()) as conn:
            candidates = self.approved_candidates(conn, key, constraints)
            embedding = None
            if self.encoder is not None and candidates:
                embedding = self.embed_candidates(conn, candidates, f'{brief.skill}. {goal}')
            best = rank_approved(candidates, brief, key, query, constraints, embedding)
            if best is None:
                return None
            row = conn.execute('SELECT curriculum FROM approved_plans WHERE id = ?', (best.id,)).fetchone()
            return {**json.loads(row[0]), 'level': best.level, 'weeks': best.weeks,
                    'semanticMatch': embedding is not None}

    def approved_candidates(self, conn, key, constraints):
        if self.encoder is None and has_certification(constraints):
            # Older exam plans can use a vendor name, certification title, or code as their skill.
            rows = conn.execute('SELECT id, level, weeks, skill, goal_vector, NULL FROM approved_plans ORDER BY rowid DESC')
        elif self.encoder is None:
            skills = indexed_skills(key)
            placeholders = ', '.join('?' for _ in skills)
            rows = conn.execute(f'''SELECT id, level, weeks, skill, goal_vector, NULL FROM approved_plans
                                    WHERE skill IN ({placeholders}) ORDER BY rowid DESC''', skills)
        else:
            rows = conn.execute('''SELECT p.id, p.level, p.weeks, p.skill, p.goal_vector, e.vector
                                   FROM approved_plans p LEFT JOIN approved_plan_embeddings e
                                   ON e.plan_id = p.id AND e.model = ? ORDER BY p.rowid DESC''',
                                (self.encoder.version,))
        candidates = []
        for plan_id, level, weeks, skill, goal_json, embedding in rows:
            goal = json.loads(goal_json)
            candidate_key = curriculum_key(skill, goal)
            if constraints.issubset(search_constraints(candidate_key, goal)):
                candidates.append(ApprovedCandidate(plan_id, candidate_key, level, weeks, goal,
                                                    json.loads(embedding) if embedding else None))
        return candidates

    def embed_candidates(self, conn, candidates, text):
        missing = [candidate for candidate in candidates if candidate.embedding is None]
        try:
            query, = self.encoder.encode([text])
            for offset in range(0, len(missing), 16):
                batch = missing[offset:offset + 16]
                placeholders = ', '.join('?' for _ in batch)
                rows = conn.execute(f'SELECT id, curriculum FROM approved_plans WHERE id IN ({placeholders})',
                                    [candidate.id for candidate in batch])
                modules = {plan_id: json.loads(curriculum)['modules'] for plan_id, curriculum in rows}
                vectors = self.encoder.encode([curriculum_text(item, modules[item.id]) for item in batch])
                for candidate, vector in zip(batch, vectors, strict=True):
                    candidate.embedding = vector
        except (ValueError, RuntimeError) as error:
            logging.warning('Local semantic search unavailable. Using keyword search. %s', error)
            return None
        if missing:
            with conn:
                conn.executemany('INSERT OR IGNORE INTO approved_plan_embeddings VALUES (?, ?, ?)',
                                 [(item.id, self.encoder.version, json.dumps(item.embedding)) for item in missing])
        return query
