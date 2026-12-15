from textwrap import shorten


MIN_QUESTIONS = 5
MAX_QUESTIONS = 10
PASS_PERCENT = 80


def passed_assessment(correct, total):
    return total > 0 and correct * 100 >= PASS_PERCENT * total


def assessment_questions(module):
    questions = module['questions']
    missing = MIN_QUESTIONS - len(questions)
    if missing <= 0:
        return questions[:MAX_QUESTIONS]

    # Older approved modules can be reused offline. Use their own study milestones
    # for additional application questions, leaving the original answer keys intact.
    title = module['title']
    outcomes = [
        (f'What should you be able to demonstrate after studying “{title}”?', 'learnDone'),
        (f'What evidence shows that you finished the exercise for “{title}”?', 'practiceDone'),
        (f'Which action applies “{title}” to your learning goal?', 'practice'),
    ]
    distractors = [
        'Save related resources and a list of terms for later study.',
        'Summarize the topic and list questions to explore next.',
        'Choose a similar example and compare it with your starting point.',
    ]
    supplements = []
    for prompt, key in outcomes[:missing]:
        correct = (len(questions) + len(supplements)) % 4
        target = module['practiceSteps'][0] if key == 'practice' and module.get('practiceSteps') else module[key]
        options = distractors.copy()
        options.insert(correct, shorten(target, width=300, placeholder='…'))
        supplements.append({'prompt': prompt, 'options': options, 'correct': correct,
                            'explanation': f"The module sets this as its activity or completion criterion. {shorten(target, width=600, placeholder='…')}",
                            'concept': shorten(title, width=120, placeholder='…')})
    return [*questions, *supplements]
