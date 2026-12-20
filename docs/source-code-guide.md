# Learning Pilot source-code guide

The browser sends a request from `dist/app.js` to the Python server in `__main__.py`. The LangGraph workflow in `workflow.py` decides what runs. `model.py` handles public research and course drafting, `coach.py` handles document-based study, and `store.py` saves learner data. The server streams generation progress back to the browser.

## Python backend

| File | What it contains |
| --- | --- |
| [\_\_init\_\_.py](../learning_pilot/__init__.py) | Identifies `learning_pilot` as a Python package and describes it as a single learning agent. |
| [\_\_main\_\_.py](../learning_pilot/__main__.py) | The HTTP server and API entry point. Serves the UI, resolves the selected profile, handles course and Coach requests, streams generation events, and initializes the agent and databases. |
| [workflow.py](../learning_pilot/workflow.py) | Defines the LangGraph state, nodes, and routes for Library First, AI Research, and AI Coach. Handles approval pauses, checkpoint resume, course publication, and assessment-driven updates. |
| [agent.py](../learning_pilot/agent.py) | Defines the `LearningAgent` interface and course logic. Builds dated study sessions, calculates progress, scores answers, and schedules review, retakes, or stretch practice. |
| [model.py](../learning_pilot/model.py) | Implements the OpenAI Responses API client and defines the AWS Knowledge, Microsoft Learn, OpenAI Docs, and Exa MCP providers. Selects providers based on the skill, handles fallback search, checks learning intent, and drafts validated course modules and quizzes. |
| [curriculum.py](../learning_pilot/curriculum.py) | Defines and validates the learning brief. Handles dates, resource links, curated sources, and AWS certification references. |
| [catalog.json](../learning_pilot/catalog.json) | Contains example skills and goals for the UI, sample lesson data, and curated resource links. |
| [assessment.py](../learning_pilot/assessment.py) | Defines the 5–10 question range for new assessments and the 80% passing threshold. Supplies questions from lesson data when needed. |
| [library.py](../learning_pilot/library.py) | Matches and ranks approved plans. Normalizes aliases, checks platform, topic, and certification constraints, uses keyword and optional embedding similarity, and fits reused curricula to the requested duration. |
| [embeddings.py](../learning_pilot/embeddings.py) | Loads and runs the optional local MiniLM encoder. Converts text into vectors for approved-plan matching and Coach retrieval. Includes the optional model download setup. |
| [store.py](../learning_pilot/store.py) | Creates and manages SQLite tables for profiles, courses, progress, uploads, Coach turns, approved curricula, cached vectors, and AI usage. Keeps learner records profile-scoped and approved curricula in the shared library. |
| [materials.py](../learning_pilot/materials.py) | Validates uploads, extracts text from PDF, DOCX, EPUB, TXT, and Markdown, and splits it into passages with source locations. Also ranks passages for retrieval. |
| [coach.py](../learning_pilot/coach.py) | Selects document evidence, builds prompts and cost previews, and generates answers, summaries, quizzes, practice, and courses. Checks that cited quotations appear in the uploaded material. |
| [policy.py](../learning_pilot/policy.py) | Defines local safety and privacy checks, redaction, model limits, policy versions, and the MCP gate for disabled, rate-limited, or repeatedly failing providers. |
| [moderation.py](../learning_pilot/moderation.py) | Runs local checks and calls OpenAI Moderation when configured. Returns a timestamped decision with its source, flagged categories, and latency when available. |
| [observability.py](../learning_pilot/observability.py) | Builds MCP traces covering provider selection, skipped providers, timestamps, call latency, results, and overlap between streamed tool calls. |
| [usage.py](../learning_pilot/usage.py) | Records model requests and reported input, cached input, and output tokens. Estimates cost from configured rates and summarizes usage by stage. |
| [migration.py](../learning_pilot/migration.py) | Validates and imports older course data, restoring compatible progress, assessment history, and resources. |

## Browser UI

| File | What it contains |
| --- | --- |
| [dist/index.html](../dist/index.html) | The page shell, sidebar, and dialogs for research approval, Coach cost review, and upload removal. |
| [dist/app.js](../dist/app.js) | The main UI controller. Handles navigation, profile selection, form submissions, API calls, and streamed events. Renders the Course Builder, Study Plan, Assessments, Progress, AI Costs, and Agent Observability. |
| [dist/coach.js](../dist/coach.js) | Renders the AI Coach workspace, upload forms, document citations, Coach answers, and quiz feedback. |
| [dist/styles.css](../dist/styles.css) | Defines layout, typography, responsive behavior, and styles for the interface and observability panels. |
| [dist/hero.png](../dist/hero.png) | The graphic shown on the Course Builder page. |

## Startup, documentation, and tests

| File | What it contains |
| --- | --- |
| [start_learning_pilot.py](../start_learning_pilot.py) | Creates the local Python environment, installs dependencies, optionally prepares semantic search, and starts the application. |
| [requirements.txt](../requirements.txt) | Core LangGraph and SQLite checkpoint dependencies. |
| [requirements-coach.txt](../requirements-coach.txt) | The `pypdf` dependency for extracting text from PDFs. |
| [requirements-semantic.txt](../requirements-semantic.txt) | Optional NumPy, ONNX Runtime, and tokenizer dependencies for local embeddings. |
| [README.md](../README.md) | Setup, feature walkthroughs, demo steps, and operating controls. |
| [docs/architecture.md](architecture.md) | Architecture diagram and explanations for the workflow, tool, and memory choices. |
| [.gitignore](../.gitignore) | Excludes local secrets, virtual environments, runtime data, caches, and logs from Git. |
| [.github/workflows/quality.yml](../.github/workflows/quality.yml) | Runs automated Python checks in GitHub Actions on pushes and pull requests. |
| [tests/test_learning_pilot.py](../tests/test_learning_pilot.py) | Tests course generation, approval and checkpoint recovery, library relevance, profile isolation, MCP fallback, assessments, and traces. |
| [tests/test_coach.py](../tests/test_coach.py) | Tests document extraction, document-based courses, and the Coach question and quiz workflows. |
| [tests/test_costs.py](../tests/test_costs.py) | Tests usage and cost aggregation, profile scope, and counting each attempt once. |
| [tests/test_journal_evaluation.py](../tests/test_journal_evaluation.py) | Tests Coach retrieval, citation verification, scope checks, and model and tool limits. |
| [tests/test_startup.py](../tests/test_startup.py) | Tests launcher behavior, API key handling, and database initialization. |
| [tests/data/golden_coach.json](../tests/data/golden_coach.json) | Synthetic passages and expected matches used to evaluate retrieval. |

## Common demo questions

**Where does the agent decide what runs next?** `workflow.py` defines the LangGraph branches. Inside the research branch, `model.py` selects which MCP providers to offer. The tool gate in `policy.py` can skip unavailable providers.

**What happens when a learner fails a quiz?** `workflow.py` coordinates grading and adaptation. `agent.py` schedules targeted review and a retake within the same week and updates the time required. `assessment.py` defines the passing threshold.

**What do the two SQLite files store?** The application database, `runtime/learning-pilot.sqlite3`, stores learner records, approved curricula, and AI usage. The workflow database, `runtime/learning-pilot-workflow.sqlite3`, stores LangGraph checkpoints so a paused request can resume after restart.

**Why are library matching and embeddings in separate files?** `embeddings.py` converts text to vectors. `library.py` applies eligibility rules and ranks plans. A high similarity score cannot override a platform or certification mismatch.

**Where do the timestamps and cost estimates in the UI come from?** `observability.py` records MCP timing, `usage.py` records model usage and estimates cost, and `dist/app.js` formats and displays those values.
