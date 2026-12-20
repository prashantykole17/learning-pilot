# Learning Pilot

Learning Pilot is a single Python learning agent orchestrated by LangGraph. It turns a skill and goal into a source-backed course, tracks dated assignments, grades quizzes, and adapts later study sessions based on the results.

See the [evaluation handover](evaluations/README.md) for offline dashboard setup and the [final capstone scorecard](evaluations/evidence/README.md) for the reviewed results.

## Run locally from a clone

Install Git and Python 3.11 or later, then run these commands in PowerShell on Windows:

```powershell
git clone https://github.com/prashantykole17/learning-pilot.git
cd learning-pilot
py -3 start_learning_pilot.py
```

On macOS and Linux, use the same clone commands and run `python3 start_learning_pilot.py`. On Windows, `python start_learning_pilot.py` also works if `python` is on your PATH. The launcher creates `.venv` and installs the app and PDF dependencies. When prompted, enter your OpenAI API key for AI Research and AI Coach, or press Enter to use existing courses and approved library plans. The prompt hides the key and keeps it in memory for that run. If `OPENAI_API_KEY` is already configured in the server environment or a local `.env` file, the launcher uses it automatically.

Open the URL printed in the terminal, usually [http://127.0.0.1:4173/](http://127.0.0.1:4173/). Keep the terminal open while using the app and press **Ctrl+C** to stop it. Startup creates and initializes `runtime/learning-pilot.sqlite3` for profiles, plans, and the shared library, and `runtime/learning-pilot-workflow.sqlite3` for LangGraph checkpoints. Later starts reuse both files. Keep the same browser and local address to reopen the same workspace.

Launcher options:

- `--offline` starts with Library First even if an OpenAI key is configured. First-time dependency installation still requires access to the Python package index.
- `--with-semantic` installs local semantic search and downloads the embedding model. The default setup uses keyword matching unless the local model is already installed.
- `--port 4174` selects another port. Use `--port 0` to let the OS pick an available port if `4173` is occupied. The terminal prints the selected URL.
- `--database PATH` selects an alternate SQLite file and its matching checkpoint file.

The repository ignores `.env`, `.venv`, and `runtime/`. Each clone sets up its local environment and data separately.

## Learner profiles

Open **Profiles** to add a learner or rename the current profile. Use the **Learner profile** picker in the top bar to switch. Each profile keeps its own courses, progress, quiz results, and generation mode preference. The original workspace appears under **My profile**. All profiles can reuse approved plans from the shared library.

Profiles are scoped to the browser and local address. They are intended for a local demo with multiple learners and do not require sign-in.

## AI Learning Coach

Open **AI Coach** and upload a text-based PDF, DOCX, EPUB, TXT, or Markdown file up to 12 MB. The app extracts readable text into passages and keeps them in the learner's SQLite workspace. The launcher installs PDF extraction support. Image-only PDFs need an OCR text layer before upload.

Open an upload and select **Generate custom course**. The Coach organizes passages into weekly readings in document order and uses the goal, experience, and available time to draft explanations, worked examples, exercises, and quizzes. Lessons and exercises include a reading instruction and an excerpt checked against the uploaded text. **Document readings** groups the assignments by study day and links back to each session. Generated courses stay in the learner's workspace and appear in **My courses**.

Use **Study with the Coach** for questions, summaries, quizzes, and practice recommendations. Practice uses the latest relevant course or coach quiz and highlights missed concepts. When the local MiniLM encoder is installed, the Coach combines keyword and vector ranking for question and practice retrieval. It caches document vectors by profile, upload, and model version. Keyword ranking covers encoder outages and uploads with more than 512 passages. Summaries use samples from across the document. Recent turns and a short list of earlier, cited topics give the Coach context. Answers and quizzes require at least one verified quotation from the passages sent to the model. Exact quotation checks verify the excerpt, while factual agreement between the passage and every generated claim still needs evaluation. Only approved Coach requests send selected excerpts to OpenAI. Public MCP research uses the Course Builder skill and experience fields.

The Coach shows a cost preview before each paid action. It estimates input tokens locally from the selected passages, instructions, schema, and learning context, and prices them at the uncached rate with the full output allowance. The estimate includes one possible revision per course batch. With your AI consent, the free moderation check screens your question or course brief before the estimate. Document passages are sent for generation after you approve the estimate. Actual cost depends on reported token usage and appears in **AI costs**. If the configured model has no local price, the dialog shows the token budget and asks for approval to continue without a price. Uploading materials and grading an existing quiz run locally.

To remove an upload, open it from **Your materials**, select **Remove material**, and confirm. This permanently removes the stored passages and the material's Coach history, including its quizzes. Existing courses keep their lessons, saved excerpts, and progress. Prior usage remains visible in **AI costs**.

## Demo the full loop

1. In the course builder, select **Library First** and pick an example such as **AWS**, or enter your own skill and goal. Choose an experience level, duration, weekly time, and start date.
2. Select **Generate study plan** and follow the **Activity** tab in **Agent observability**. The adjacent **Memory**, **MCP**, and **AI usage** tabs show details of the same request. With AI configured, a library miss offers **Approve live research** or **Cancel**. OpenAI and MCP research start after you approve live research. Review the resulting draft and its sources, then select **Approve and share plan** to start studying and add the curriculum to the shared library. Each week starts with a lesson on Day 1, practice on Day 4, and an assessment by Day 7.
3. Take the first assessment. New courses have 5–10 questions per week and require at least 80% to complete the assessment. Choose incorrect answers for at least half the questions to demo a failed attempt.
4. Select **Open this week’s review**. The agent schedules 15–45 minutes of review based on the concepts missed, plus time for a retake, in the assessment’s original week. The plan shows updated weekly and course totals. Mark the review complete and retake the assessment. A perfect first attempt can schedule a stretch exercise.
5. Review the agent's grading and adaptation entries. Open **Resources** to jump to a day linked to a source, and **Progress** to see logged study time and assessment history.

Choose any duration from 1 to 16 weeks and any weekly time budget from 1 to 40 hours, in whole numbers. Larger weekly budgets add study days as needed. AI drafts longer plans in batches of up to four weeks and reports its progress as each batch finishes.

Learning Pilot runs local safety checks before library search or live research. With an OpenAI key configured, it then sends the skill and goal to the free OpenAI moderation endpoint. **Agent observability → Moderation** shows the decision, its source, any flagged categories, and request latency. Both checks run before paid generation and public MCP research. If the configured moderation service fails, the request pauses. With AI disabled or no key, the app uses local rules and shows **Local check only**. The AI Coach screens typed input with the same checks and evaluates selected document passages and generated content locally.

**Library First** is selected on first use. It checks the approved library before offering live research. A library match supplies lessons, resources, exercises, and quizzes. The agent creates a new schedule for the learner's dates, duration, and weekly hours, with fresh progress. Library hits require no API key and use no generation tokens. Creating a course after a library miss requires an OpenAI API key and research approval.

The approved library is a local vector store in the same SQLite file. It recognizes supported aliases such as Google Cloud and GKE for Kubernetes. With the optional local model, it also searches for similar meaning across skill names. It checks the requested platform, recognized topics, and explicit AWS certification goals before ranking by embedding similarity, word overlap, exact skill, and experience level. An AWS Cloud Practitioner request requires an approved plan for that exam. Approved plan embeddings are cached in SQLite the first time they are needed, including for plans approved before semantic search was added. The library is shared across browser workspaces on the same server. Approval shares curriculum content, which can contain details from the original goal. Progress and assessment attempts stay in each learner's workspace. Only drafts with an assigned public MCP source, including sources listed as extra reading, can be shared.

### Enable local semantic search

Run the launcher with `--with-semantic` to download the pinned [all-MiniLM-L6-v2 model](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2) to `runtime/semantic-model`. After setup, embedding generation and comparison run on the local CPU. With AI disabled, Library First also runs entirely locally. The app uses skill and keyword search if the optional model is unavailable.

```powershell
py -3 start_learning_pilot.py --with-semantic
```

## Enable model generation

Set `OPENAI_API_KEY` in the server environment or a local `.env` file in this directory, then start the Python server. Select **AI Research** under **Generation mode** to request a fresh plan and approve the research when prompted. The browser remembers your mode selection for future courses. Optionally set `OPENAI_MODEL` to a Responses API model that supports remote MCP tools and structured outputs. The default is `gpt-4.1-mini`.

During research, Learning Pilot matches the skill to the coverage of [AWS Knowledge MCP](https://awslabs.github.io/mcp/servers/aws-knowledge-mcp-server), [Microsoft Learn MCP](https://learn.microsoft.com/en-us/training/support/mcp), and [OpenAI Docs MCP](https://developers.openai.com/api/docs/guides/tools-connectors-mcp). It prioritizes official documentation for a matching skill and offers [Exa MCP](https://exa.ai/mcp) as a fallback. For broad topics without a specialist, it starts with Exa. The model receives the skill and experience level and can choose among specialists when several match. The full brief goes to the separate course-generation request with the retrieved candidates. The server resolves model-selected source IDs to original tool-result URLs or curated links and labels their provenance. Providers can rate-limit public requests.

**AI usage** shows input, cached input, and output tokens reported by OpenAI during research and drafting. New AI courses retain the breakdown and an estimated USD cost. The estimate uses standard rates for GPT-4.1 mini, GPT-4.1, and GPT-5 mini. If usage or the applicable rates are unavailable, the panel marks the cost as partial or unavailable. The estimate covers OpenAI model tokens only. [OpenAI pricing](https://developers.openai.com/api/docs/pricing)

**AI costs** shows the all-time workspace total and breaks it down by learner profile and feature. New requests are recorded in SQLite as usage is reported. The total includes historical usage still present on saved courses and coach turns. It also retains usage already recorded when a request fails or a course is later deleted. Missing costs are shown separately from priced usage.

**MCP observability** shows why the agent selected each provider, which tools ran, and whether a fallback was needed. To demo the selection, choose **AI Research** and try the **Azure Fundamentals**, **OpenAI Responses API**, or **Python** example. Approve live research and open **MCP → Provider selection**. Each lookup records the provider, response ID, elapsed time, and count of usable links. Call latency is measured between streamed tool events when those events are available. Lookup latency includes the entire Responses API request. [OpenAI MCP tools](https://developers.openai.com/api/docs/guides/tools-connectors-mcp)

## Agent design

See [Architecture and component justification](docs/architecture.md) for the system diagram and the trade-offs behind the agent's workflows, tools, and memory stores.

See the [source-code guide](docs/source-code-guide.md) for a file-by-file reference.

The course graph uses LangGraph interrupts for **Approve live research** and **Approve and share plan**. A saved checkpoint allows the same request to resume after a server restart. If the original tab reloads, **Continue paused request** restores its pending brief. The study workflow runs Coach retrieval and answers, uploaded-material course drafting, session tracking, and assessment-driven updates.

```mermaid
flowchart TD
    A[Validate learning brief] --> B{Requested mode}
    B -->|Library First| C[Search approved library]
    B -->|AI Research| D[Pause for research approval]
    C -->|Match| E[Reuse approved curriculum]
    C -->|Miss with AI configured| D
    C -->|Miss without AI| F[Show AI Research setup]
    D -->|Approve research| G[Search public MCP sources]
    D -->|Cancel| X[End request]
    G --> H[Draft lessons and quizzes]
    E --> I[Schedule and save]
    H --> I
    I -->|Publicly grounded draft| J[Pause for draft review]
    J -->|Approve and share| K[Publish to approved library]
```

| Responsibility | Implementation |
| --- | --- |
| Coordinate the workflow | `learning_pilot/workflow.py` defines the LangGraph nodes, routes, and approval pauses. `learning_pilot/agent.py` exposes the agent and its scheduling and progress tools. |
| Ground the plan in public sources | `learning_pilot/model.py` calls the Responses API with read-only MCP tools, then asks the model to assign resources from the retrieved pool by ID. |
| Track and adapt | Python calculates deadlines and scores answers. A failed assessment adds review and retake time to the assessment’s week. A passing score completes the assessment. |
| Remember progress and approved content | `learning_pilot/store.py` keeps private workspace courses and a shared approved curriculum library in SQLite. `learning_pilot/library.py` creates local search vectors and fits reused content to the new duration. |
| Present the workspace | `dist` contains the HTML, CSS, and browser UI. The Python server streams actual agent events to the interface and sends the next recommended task. |

With OpenAI configured, the learner can approve live research in **AI Research** or when **Library First** finds no match. Python handles grading, scheduling, and progress with deterministic rules in both modes. To run the automated checks, use `python -m unittest discover -s tests -v`. The checks use fixtures for the model and MCP responses and require no API key.

## Journal implementation checklist

The **Memory** tab in **Agent observability** shows memory events from the current request. Use **AI Research** to see the library lookup skipped, the approval checkpoint paused and resumed, and the new course saved. For a draft eligible for sharing, select **Approve and share plan**, then submit the same skill and goal in **Library First** to see the library hit. The saved study plan keeps the same observability tabs. Complete a study session or take a quiz to see long-term progress and episodic assessment events there.

| Journal | How Learning Pilot applies it | Where to verify |
| --- | --- | --- |
| 2 · Agent goals and policy | The learner supplies the goal, experience and time. Versioned prompts define the role, task, context and constraints. JSON schemas define the output. Python enforces approval, input limits, and access. | [Policy versions](learning_pilot/policy.py), [course prompts and schemas](learning_pilot/model.py), [Coach prompts](learning_pilot/coach.py) |
| 3 · Single agent and control loop | LangGraph routes local retrieval or approved research, observes and validates tool results, drafts a course, then schedules and saves it. Quiz outcomes drive later study changes. Checkpoints store pending approvals, and request identifiers deduplicate saved work. | [LangGraph workflows](learning_pilot/workflow.py), [request handling](learning_pilot/__main__.py) |
| 4 · Tools and controlled execution | An allowlist names each public MCP endpoint and permitted search tool. Per-provider limits and a circuit breaker control outgoing lookup requests. Timeouts, fallback, result validation and a source cap bound the research path. The trace records skips, results and latency. | [Provider registry](learning_pilot/model.py), [tool gate](learning_pilot/policy.py), **MCP observability** |
| 5 · Memory, RAG and MCP | SQLite stores learner progress, recent Coach history, and the shared approved curriculum. Section-aware chunks and cached local embeddings support Coach retrieval. Bounded context keeps recent turns and earlier cited topics. Remote public research uses the MCP tool protocol. | [Storage and vector cache](learning_pilot/store.py), [chunking and retrieval](learning_pilot/materials.py), **AI Coach** |
| 6 · Plan, act and evaluate | The Coach sets out weekly readings, drafts lessons, checks the schema and passage assignments, and can revise each invalid batch once. Adaptive assessment reuses evidence from the assessed week. Provider and model failures end or take an explicit fallback path. | [Document drafting and validation](learning_pilot/coach.py), [assessment adaptation](learning_pilot/agent.py) |
| 7 · Agent harness and context engineering | The harness loads the selected learner's data, ranks allowed passages, strips common credentials and payment numbers, bounds the context, and assembles the prompt. The golden fixture measures retrieval recall at three passages. | [Model budget and traces](learning_pilot/usage.py), [golden fixture](tests/data/golden_coach.json), [evaluation](tests/test_journal_evaluation.py) |
| 8 · Multi-agent trade-offs | The project demonstrates the single-agent option from the journal. LangGraph nodes exchange typed state. MCP provides the tool interface and request identifiers correlate traces. A deterministic validator handles the review step. | [Graph state and handoffs](learning_pilot/workflow.py), [tool protocol](learning_pilot/model.py), **AI costs** |
| 9 · Governed production patterns | Library First, AI Research, and the Coach reuse the same access and approval controls. Controls cover paid execution, shared publication, and removal. Golden QA and adversarial checks exercise normal and rejected requests without paid calls. | **Course Builder**, **AI Coach**, [evaluation tests](tests/test_journal_evaluation.py) |
| 10 · Deployment and change management | Versioned prompts, tool registry, retrieval, and request policy show up in traces. The quality workflow runs regression and evaluation tests on changes. Local operating controls can suspend paid AI or selected providers. Pending research approval is refreshed when the policy changes. | [Quality workflow](.github/workflows/quality.yml), [operating controls](#operating-controls), **Recent model requests** under **AI costs** |

## Operating controls

- Run the offline quality gate with `python -m unittest discover -s tests -v`. The golden fixture is synthetic course material. The score measures recall on that fixture. The tests check the agent and provider contracts with simulated replies. Release checks for a live model require a separate approved evaluation on representative documents.
- Set `LEARNING_PILOT_DISABLE_AI=1` before starting the server to keep the local flows available during an incident. Set `LEARNING_PILOT_DISABLED_MCP` to a comma-separated list of provider labels such as `exa,aws_knowledge`, or `*` to skip all public MCP tools. The tool gate limits lookup requests submitted by this app per provider. OpenAI hosts the tool execution within each request.
- Use `python -m learning_pilot --coach-cost-limit-usd 0.15` to enforce a maximum **estimated** USD per Coach action before paid generation. The amount covers all planned batches and eligible repairs. Requests with unavailable pricing pause at the limit check. The model request and output limits apply independently of this optional setting.
- For a release, increment the relevant versions in `learning_pilot/policy.py`, run the offline checks, and verify a copy of the database in a separate server using `--database` and `--port`. Compare retrieval, the cost preview and the recorded traces. For rollback, stop the changed version, restore the validated code and dependencies, and check database compatibility before reconnecting the existing data. Preserve the original database and checkpoint file while investigating.

This project runs as a single local academic agent. Enterprise identity, cross-organization role policies, hosted shadow or blue-green rollouts, and the customer-service and ordering examples are deployment or use-case work beyond this demo. The vector index supports similarity search. A knowledge graph and agent-to-agent protocols would require a separate use case with relationship queries or multiple agents.
