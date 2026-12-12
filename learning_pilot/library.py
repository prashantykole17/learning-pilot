import re
from collections import Counter
from dataclasses import dataclass
from math import sqrt
from unicodedata import normalize

from .curriculum import LABS, aws_exam_code, practice_lab, unique_resources


GOOGLE_CLOUD_SKILLS = ('google cloud', 'google cloud platform', 'gcp')
GOOGLE_KUBERNETES_SKILLS = ('google cloud kubernetes', 'google kubernetes engine', 'gke')
KUBERNETES_SKILLS = ('kubernetes', 'k8s')
KUBERNETES_TERMS = {*KUBERNETES_SKILLS, 'gke'}
PLATFORM_TERMS = {
    'aws': {'aws', 'eks', 'ec2'},
    'google cloud': {'gcp', 'gke'},
    'azure': {'azure', 'aks'},
}
LANGUAGE_TERMS = {
    'python': {'python', 'pandas', 'numpy'},
    'java': {'java'},
    'javascript': {'javascript'},
    'typescript': {'typescript'},
    'sql': {'sql', 'postgresql', 'mysql'},
}
MIN_SEMANTIC_MATCH = .58
MIN_KEYWORD_MATCH = .35
DATA_ENGINEERING = re.compile(r'\bdata (?:engineers?|engineering|pipelines?)\b')
AWS_DATA_ENGINEERING = 'aws data engineering'
AWS_DATA_ENGINEERING_SKILLS = (AWS_DATA_ENGINEERING, 'aws data engineer', 'aws data engineers',
                               'aws data pipeline', 'aws data pipelines', 'aws date engineer')
DATA_ENGINEERING_TYPO = re.compile(r'\bdate (engineers?|engineering)\b', re.I)
GENERIC_GOAL_TERMS = {
    'a', 'an', 'and', 'for', 'from', 'how', 'in', 'of', 'on', 'the', 'to', 'using', 'with',
    'advanced', 'basics', 'beginner', 'engineer', 'engineering', 'learn', 'learning', 'professional',
}


@dataclass
class ApprovedCandidate:
    id: str
    key: str
    level: str
    weeks: int
    goal: dict
    embedding: list | None = None


def words(text):
    return re.findall(r'\.?\w+[+#]*', normalize('NFKC', text).casefold())


def skill_key(skill):
    key = ' '.join(words(skill))
    return key.replace('amazon web services', 'aws') if key else normalize('NFKC', skill).casefold().strip()


def curriculum_key(skill, goal_terms):
    key = skill_key(skill)
    if key in AWS_DATA_ENGINEERING_SKILLS or (key == 'aws' and DATA_ENGINEERING.search(' '.join(goal_terms))):
        return AWS_DATA_ENGINEERING
    if key in GOOGLE_KUBERNETES_SKILLS:
        return 'google cloud kubernetes'
    if key in (*GOOGLE_CLOUD_SKILLS, 'google') and not KUBERNETES_TERMS.isdisjoint(goal_terms):
        return 'google cloud kubernetes'
    if key in KUBERNETES_SKILLS:
        google_cloud = 'gke' in goal_terms or 'gcp' in goal_terms or {'google', 'cloud'}.issubset(goal_terms)
        return 'google cloud kubernetes' if google_cloud else 'kubernetes'
    if key in GOOGLE_CLOUD_SKILLS:
        return 'google cloud'
    return key


def indexed_skills(key):
    # Existing approvals use the original skill spelling. Include compatible keys
    # and check their stored goal terms before ranking them.
    if key == 'google cloud kubernetes':
        return (*GOOGLE_KUBERNETES_SKILLS, *GOOGLE_CLOUD_SKILLS, *KUBERNETES_SKILLS, 'google')
    if key == 'google cloud':
        return GOOGLE_CLOUD_SKILLS
    if key == 'kubernetes':
        return KUBERNETES_SKILLS
    if key == AWS_DATA_ENGINEERING:
        return (*AWS_DATA_ENGINEERING_SKILLS, 'aws')
    return (key,)


def library_goal(skill, goal):
    if skill_key(skill) in ('aws', *AWS_DATA_ENGINEERING_SKILLS):
        return DATA_ENGINEERING_TYPO.sub(r'data \1', goal)
    return goal


def goal_vector(goal):
    """Return a sparse unit vector for local cosine similarity."""
    counts = Counter(words(goal))
    length = sqrt(sum(count ** 2 for count in counts.values()))
    return {word: count / length for word, count in counts.items()}


def similarity(query, vector):
    return sum(weight * vector.get(word, 0) for word, weight in query.items())


def cloud_platforms(skill, goal_terms):
    def detect(terms):
        matches = {platform for platform, aliases in PLATFORM_TERMS.items() if not aliases.isdisjoint(terms)}
        if {'google', 'cloud'}.issubset(terms) or {'google', 'kubernetes', 'engine'}.issubset(terms):
            matches.add('google cloud')
        if {'amazon', 'web', 'services'}.issubset(terms):
            matches.add('aws')
        return matches

    return detect(set(words(skill_key(skill)))) or detect(goal_terms)


def search_constraints(skill, goal_terms):
    skill_terms = set(words(skill))
    terms = skill_terms | set(goal_terms)
    platforms = cloud_platforms(skill, goal_terms)
    languages = {language for language, aliases in LANGUAGE_TERMS.items() if not aliases.isdisjoint(skill_terms)}
    tags = {f'platform:{platform}' for platform in platforms}
    tags.update(f'language:{language}' for language in languages)
    if not KUBERNETES_TERMS.isdisjoint(terms):
        tags.add('topic:kubernetes')
    if ({'machine', 'learning'}.issubset(terms) or {'mlops', 'sagemaker'}.intersection(terms)):
        tags.add('topic:machine learning')
    subject = f"{' '.join(words(skill))}. {' '.join(goal_terms)}"
    if exam := aws_exam_code(subject):
        tags.update(('platform:aws', f'certification:{exam}'))
    if DATA_ENGINEERING.search(subject) or {'etl', 'elt'}.intersection(terms):
        tags.add('topic:data engineering')
    return tags


def curriculum_text(candidate, modules):
    headings = '. '.join(module['title'] for module in modules)
    outcomes = '. '.join(module['outcome'] for module in modules if module.get('outcome'))
    # Older approvals retain first-occurrence goal terms in their sparse vector.
    return f"{candidate.key}. {' '.join(candidate.goal)}. {headings}. {outcomes}"


def rank_approved(candidates, brief, key, query, constraints, query_embedding=None):
    ranked = []
    goal_terms = set(query) - GENERIC_GOAL_TERMS - set(words(key))
    focused = any(tag.startswith('topic:') for tag in constraints)
    specific_exam = has_certification(constraints)
    for candidate in candidates:
        same_skill = candidate.key == key
        same_level = candidate.level == brief.level
        lexical = similarity(query, candidate.goal)
        duration = -abs(candidate.weeks - brief.weeks)
        keyword_match = same_skill and lexical >= MIN_KEYWORD_MATCH and not goal_terms.isdisjoint(candidate.goal)
        aws_data_track = same_skill and key == AWS_DATA_ENGINEERING
        if query_embedding is None:
            if specific_exam or keyword_match or (same_skill and focused):
                ranked.append(((same_level, lexical, duration), candidate))
            continue

        semantic = sum(left * right for left, right in zip(query_embedding, candidate.embedding))
        if specific_exam or aws_data_track or keyword_match or semantic >= MIN_SEMANTIC_MATCH:
            score = .8 * semantic + .2 * lexical + .08 * same_skill + .05 * same_level
            ranked.append(((score, duration), candidate))
    return max(ranked, key=lambda item: item[0], default=(None, None))[1]


def has_certification(constraints):
    return any(tag.startswith('certification:') for tag in constraints)


def reuse_curriculum(brief, approved):
    modules = approved['modules']
    research = approved['research']
    if brief.weeks < len(modules):
        # Keep the first milestone and, when there is room, the final deliverable.
        indices = ([0] if brief.weeks == 1 else
                   [round(i * (len(modules) - 1) / (brief.weeks - 1)) for i in range(brief.weeks)])
        reading = [source for i, module in enumerate(modules) if i not in indices
                   for key in ('learnResources', 'practiceResources') for source in module[key]]
        research = {**research, 'additionalResources': unique_resources([*research['additionalResources'], *reading])}
        modules = [modules[i] for i in indices]
    elif brief.weeks > len(modules):
        groups = [[module] for module in modules]
        lab_kinds = tuple(LABS)
        # Leave the last approved deliverable at the end of a multi-module plan.
        practice_groups = max(1, len(modules) - 1)
        for offset in range(brief.weeks - len(modules)):
            cycle, index = divmod(offset, practice_groups)
            kind = lab_kinds[cycle % len(lab_kinds)]
            lab = practice_lab(modules[index], brief, kind)
            lab['outcome'] = lab['practiceDone']
            lab.pop('practiceSteps', None)
            groups[index].append(lab)
        modules = [module for group in groups for module in group]
    return modules, research
