# Learning Pilot architecture and component justification

Learning Pilot turns a skill, goal, experience level, and time budget into a dated course. The browser UI collects the brief, presents sources, and gives the learner a place to approve work and track progress. A one-off course generator would leave the learner to manage study sessions and follow up on quiz results separately.

```mermaid
flowchart TD
    UI["Browser UI"] --> ROUTE["Single Python agent · LangGraph"]
    ROUTE --> VALIDATE["Validate request and run safety checks"]
    VALIDATE -->|Library First| LIBRARY["Search approved curricula"]
    VALIDATE -->|AI Research| APPROVE["Ask for live research approval"]
    VALIDATE -->|AI Coach| RETRIEVE["Retrieve passages from uploaded material"]
    LIBRARY -->|Approved match| SCHEDULE["Schedule and save course"]
    LIBRARY -->|Miss with AI configured| APPROVE
    APPROVE -->|Approved| SEARCH["Check learning intent, then search public MCP tools"]
    SEARCH --> DRAFT["Draft lessons and quizzes with OpenAI"]
    DRAFT --> SCHEDULE
    RETRIEVE --> COST["Preview and approve Coach cost"]
    COST -->|Course| MATERIAL["Draft course from selected passages"]
    MATERIAL --> SCHEDULE
    COST -->|Other Coach action| COACH["Answers, summaries, quizzes, or practice"]
    SCHEDULE -->|Eligible draft approved| SHARE["Publish to shared library"]
    SCHEDULE -->|Active course| ASSESS["Grade assessments and adapt the plan"]
    SHARE --> ASSESS
    ROUTE <-->|Store and resume| STORAGE["SQLite data and LangGraph checkpoints"]
    ROUTE -->|Stream events| TRACE["Agent Observability"]
```

## Agentic AI concepts

| Concept | How Learning Pilot uses it |
| --- | --- |
| **Goal-driven planning** | Turns a skill, learning goal, experience level, and available study time into a day-by-day plan. |
| **Workflow routing** | Uses LangGraph to route requests through Library First, AI Research, or AI Coach and to pause and resume at approval steps. |
| **Tool use and selection** | Selects public MCP tools based on the requested skill, such as AWS Knowledge for AWS documentation or Exa for broader search. |
| **Retrieval-augmented generation (RAG)** | Uses retrieved public sources to draft courses and selected passages from uploaded documents to ground AI Coach responses. |
| **Agent memory** | Holds the current goal in short-term memory, approved curricula in semantic memory, quiz attempts in episodic memory, and learner progress in long-term memory. LangGraph checkpoints serve as an external scratchpad for paused workflows. |
| **Human-in-the-loop** | Asks the learner to approve live research, confirm the AI Coach cost estimate, and review eligible drafts before sharing them. |
| **Assessment-driven adaptation** | Uses missed quiz concepts to add targeted review and retake time within the same week. |
| **Guardrails and observability** | Runs safety checks and displays timestamped activity, memory events, MCP latency, moderation decisions, token usage, and estimated cost. |

## Workflow and approvals

**LangGraph and routing.** One Python agent directs requests through Library First, AI Research, or AI Coach. A library match supplies reusable lessons and quizzes. A miss can lead to approved live research when AI is configured. A linear model call would lose the local reuse path and the ability to resume a specific approval step. [Workflow implementation](../learning_pilot/workflow.py)

**Human approval.** The learner approves live research, reviews eligible drafts before sharing them, and confirms the Coach's local cost estimate before excerpts are sent for generation. These decisions control different actions. A blanket confirmation would combine paid work, sending document excerpts, and publishing to the shared library. [Workflow and approval handlers](../learning_pilot/__main__.py)

**Safety and learning intent.** Local safety and privacy rules screen requests, and configured OpenAI Moderation screens typed input. After research approval, a separate intent check evaluates whether the brief expresses a learning goal before any MCP search. Keyword rules alone miss context, and safety classification alone cannot establish that a safe request belongs in a course. [Moderation](../learning_pilot/moderation.py), [learning intent](../learning_pilot/model.py)

## Public research tools

**AWS Knowledge MCP.** Searches official AWS documentation for AWS services and certifications. Broad web search alone can rank third-party material ahead of the primary reference.

**Microsoft Learn MCP.** Searches official Azure and Microsoft documentation. Removing it gives up a direct source for product guidance on those topics.

**OpenAI Docs MCP.** Searches official OpenAI API and SDK documentation. Removing it leaves those topics dependent on broader results that may include outdated examples.

**Exa MCP.** Searches for public tutorials and exercises across subjects and acts as a fallback when specialists return no usable links. A specialist-only registry leaves general skills uncovered.

**Tool routing and fallback.** The agent prioritizes matching specialists. An allowlist, timeouts, and provider limits bound read-only calls. Curated links can cover some search failures. Querying every provider would add calls and latency, while a single provider would leave fewer recovery options. [Provider registry](../learning_pilot/model.py), [tool policy](../learning_pilot/policy.py)

## Generation and document grounding

**OpenAI Responses API.** The API supports public MCP research and drafts lessons and quizzes from a bounded source pool. Python validates the structured output and resolves source IDs to links. Static templates would lose goal-specific explanations, while free-text output would make answer keys and resource links harder to verify. Batching long drafts keeps individual requests bounded. [Model requests and validation](../learning_pilot/model.py)

**AI Coach document retrieval.** The Coach extracts passages, using pypdf for text-based PDFs. It combines keyword and local vector ranking when available, selects passages for the action, and checks quoted evidence against the upload. Sending an entire file would add irrelevant context and input cost. Scope checks and one repair per invalid course batch help keep outputs grounded and educational. [Document extraction](../learning_pilot/materials.py), [Coach retrieval and generation](../learning_pilot/coach.py)

## Database diagram

Learning Pilot uses two SQLite files. The arrows show relationships managed by the application.

```mermaid
flowchart TB
    subgraph APP["learning-pilot.sqlite3 — Application data"]
        PROFILE["learner_profiles<br/>Learner name and browser workspace"]
        COURSE["courses<br/>Study plan, quizzes, progress, and attempts"]
        MATERIAL["coach_materials<br/>Uploaded document passages"]
        TURN["coach_turns<br/>Coach replies, quizzes, and attempts"]
        DOCVEC["coach_passage_embeddings<br/>Cached document vectors"]
        USAGE["ai_usage<br/>Model requests, token usage, and estimated cost"]
        APPROVED["approved_plans<br/>Shared curriculum for Library First"]
        PLANVEC["approved_plan_embeddings<br/>Cached curriculum vectors"]

        PROFILE -->|Owns| COURSE
        PROFILE -->|Owns| MATERIAL
        PROFILE -->|Tracks| USAGE
        MATERIAL -->|Has| TURN
        MATERIAL -->|Has| DOCVEC
        COURSE -.->|Approval publishes curriculum| APPROVED
        APPROVED -->|Has| PLANVEC
    end

    subgraph WORKFLOW["learning-pilot-workflow.sqlite3 — LangGraph state"]
        CHECKPOINT["checkpoints<br/>Saved workflow state and approval steps"]
        WRITES["writes<br/>Intermediate node outputs"]
        CHECKPOINT -->|Associated by checkpoint ID| WRITES
    end
```

**Course assessments.** The `courses.data` JSON stores questions and answer keys under `weeks[].quiz.questions[]`. The `attempts` array stores learner submissions and scores. AI Coach quizzes and their attempts live in `coach_turns.data`. [Application tables](../learning_pilot/store.py)

**Workflow checkpoints.** LangGraph uses a `thread_id` scoped to the learner profile and course request, so a paused approval can resume after a restart. [Checkpoint configuration](../learning_pilot/workflow.py)

## Memory, adaptation, and observability

**Short-term memory.** Typed workflow state carries the current brief and evidence between steps. A stateless pipeline would need to reconstruct that context for each step. [Workflow state](../learning_pilot/workflow.py)

**External scratchpad.** A separate SQLite checkpoint database saves paused LangGraph state and approval steps. An in-memory pause would be lost when the server restarts. [Checkpoint setup](../learning_pilot/__main__.py)

**Semantic memory.** SQLite holds the approved curriculum library and optional MiniLM vectors. Platform, topic, and certification checks constrain matching. Exact names alone miss paraphrases, and a separate vector database adds deployment overhead for the local corpus. [Library matching](../learning_pilot/library.py), [local embeddings](../learning_pilot/embeddings.py)

**Long-term memory.** Profile-scoped SQLite records preserve courses, uploads, and progress across visits. Browser-only state would make learner records harder to manage and update consistently. [Course store](../learning_pilot/store.py)

**Episodic memory.** Saved quiz attempts and Coach turns retain specific interactions. A completion flag alone would lose evidence about missed concepts and earlier coaching discussions. [Course and Coach records](../learning_pilot/store.py)

**Assessment-driven adaptation.** Python applies a fixed passing rule, schedules targeted review and a retake in the same week after failure, and updates the required time. A static plan would leave identified gaps unaddressed. [Grading and adaptation](../learning_pilot/workflow.py)

**Observability and usage ledger.** Timestamped activity, memory events, MCP timing, and moderation decisions explain the agent's path. SQLite retains reported usage and estimated cost by feature and profile. A final success message would hide delays, fallbacks, and recorded usage from failed requests. [MCP traces](../learning_pilot/observability.py), [usage metering](../learning_pilot/usage.py)
