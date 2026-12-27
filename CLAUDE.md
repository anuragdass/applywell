# Applywell

## Engineering standard

All work meets this standard: the best code that can be written, in the right place in the architecture. A senior engineer reading it should find nothing to tidy.

### Project structure

Python, `src/` layout, one installable package. Create only the folders a task needs.

```
pyproject.toml
src/<package>/
  config.py      settings, loaded and validated once at startup
  schemas/       Pydantic models: LLM outputs, domain objects, API contracts
  prompts/       prompt templates
  chains/        runnables: prompt + model + structured output
  graphs/        LangGraph workflows: state, nodes, edges
  tools/         LangChain tools
  services/      business logic that does not call a model
  clients/       integrations with external systems
  db/            SQLAlchemy models, sessions, repositories, event publishing
  web/           FastAPI app: routes, templates, static files, live updates
  worker/        Celery app, tasks, beat schedule
migrations/      Alembic
tests/           mirrors src/<package>/
```

A module has one responsibility. Dependencies point inward: `web` and `worker` are entry points that nothing imports; `services` and `graphs` use `chains`, `tools` and `clients`, never the reverse. No circular imports, no `utils.py` dumping ground.

### Code

- Tooling: `uv` for dependencies, `ruff` for format and lint, `mypy --strict` for types (with `basedpyright` running only its deprecation rule, because mypy's stubs miss some deprecated APIs), `pytest` for tests, all configured in `pyproject.toml`.
- Every function, method and attribute is fully typed. No `Any`, no `# type: ignore`, no `cast` to silence the checker.
- Data that crosses a boundary (model output, API payload, file, environment, tool argument) is a Pydantic model, validated where it enters. Inside the boundary, pass the model, not dicts.
- Settings come from the environment through `pydantic-settings`, and the application fails at startup when a required one is missing. No secret, model name, URL or tunable is hardcoded.
- Small functions, early returns, no dead code, no speculative abstraction, no duplicated logic. Names carry the meaning.
- Errors are specific and raised where the problem is known. Never catch an exception to hide it, never return a default in place of a failure, never log and continue on a broken state.
- I/O is async where calls can run concurrently. Every external call has a timeout.
- All external input is validated. Parameterized queries only. Error messages and logs never contain secrets or personal data.
- Tests cover behaviour, edge cases and failure paths. Unit tests never call a live model or a live external service.

### Interface

Server-rendered with Jinja and htmx. No front-end framework. htmx and every other asset is served from the project at a pinned version, never a CDN. The person using it is not technical, so every screen must be obvious without instructions.

- One clear main action per screen. Plain words that say what happened and what to do next. Never show an internal status name, id or stack trace.
- Every screen has a designed empty, loading, success and error state. Actions give immediate feedback. Destructive or irreversible actions ask for confirmation.
- Colour, spacing, type and breakpoints are CSS custom properties defined once. Repeated markup is a Jinja macro or partial. No inline `style` or `<script>`; a strict Content Security Policy forbids them.
- It looks like a considered professional product. Not allowed: decorative gradients, glows, glass effects, emoji as icons, rows of filler cards, oversized rounded corners, marketing slogans, invented numbers.
- Mobile first. No sideways page scroll from 320px up. Targets are at least 44px on touch. Tables stay readable on a phone. Light and dark both follow the system setting.
- WCAG 2.2 AA: contrast, labelled inputs, errors tied to their field, visible focus, full keyboard use, `prefers-reduced-motion` respected.
- Pages and forms work without JavaScript where practical. Validation errors return 422 with the form and the user's input kept. State changes are never `GET`, and every one is protected against CSRF.
- Checked in a real browser at 320, 768 and 1440px, in light and dark, by keyboard, and at 200% zoom.

### Live updates and database connections

- Live updates use server-sent events. No polling: no `setInterval`, no htmx `every`, no loop that queries for changes.
- A change and its event row are written in one transaction, then signalled with Postgres `LISTEN/NOTIFY`. Event ids increase, and a reconnecting client resumes from `Last-Event-ID`.
- One async engine and one bounded pool per process, opened and closed in the lifespan, with connect, checkout and statement timeouts.
- A session lives for one unit of work and always commits or rolls back, then closes. No session or transaction is held during a model call, a browser step, a wait for the user or a streamed response. FastAPI session dependencies use `scope="function"`.
- Migrations are always generated from the models with `alembic revision --autogenerate`, never written or edited by hand. If the output is wrong or incomplete, fix the models or the Alembic configuration, delete the unapplied migration and generate it again. A migration that has been merged is never changed. Rows the application needs are created by application code. If autogenerate cannot express a change, stop and ask the user. `alembic check` runs with the other checks and must report no difference.
- One dedicated `LISTEN` connection per process, shared by all subscribers, which reconnects after a failure. A disconnected client's subscription is always removed.

### Background jobs

Celery with Redis as the broker, and Celery beat for schedules. No hand-written worker loop, scheduler or queue.

- Postgres is the source of truth for the state of work. Redis only carries messages: losing it must not lose work. A beat task re-sends work that is due in Postgres and has no live task.
- Any task can run twice. Tasks are idempotent, claim their row in Postgres before acting, and use late acknowledgement. Anything that must never happen twice is guarded by a database record, not by Celery.
- A task is sent only after the transaction that created its work has committed. Arguments are ids, never objects or personal data. JSON serialization only.
- Tasks are thin: they call a service or graph. Each has soft and hard time limits, bounded retries with backoff and jitter for named transient errors only, and a recorded final failure.
- Waiting for the user is a state in Postgres, never a sleeping or long-countdown task.
- Async code runs on one event loop per worker process, created with that process's engine in `worker_process_init` and closed in `worker_process_shutdown`. Never `asyncio.run` per task, and never an engine created before the fork.
- Quick work and browser work use separate queues, so that a long application never blocks the rest.

### LLM work: LangChain only

Every model call, prompt, tool, agent and workflow goes through LangChain: `langchain`, `langchain-core`, `langgraph` and the provider integration packages (`langchain-anthropic`, `langchain-openai` and so on).

Not allowed: a provider SDK used directly (`anthropic`, `openai`, `google-genai`), raw HTTP calls to a model API, any other LLM framework, or a hand-written agent loop, retry loop or output parser where LangChain has one.

- Chat models are created with `init_chat_model`, with the model name and parameters taken from settings.
- Every model output that code reads is a Pydantic schema. A model call uses `model.with_structured_output(Schema)`; an agent uses `create_agent(..., response_format=Schema)` and reads `result["structured_response"]`. Fields are never read out of free text with string handling, regular expressions or `json.loads`.
- Schemas are written for the model: a class docstring, a `Field(description=...)` on every field, and constraints (`Literal`, `ge`/`le`, length limits, validators) that make an invalid answer fail validation. The validation failure is handled explicitly.
- Prompts live in `prompts/` as templates with named variables. No prompt text is built inline in business logic.
- Tools are defined with `@tool`, with typed arguments and a description written for the model.
- Multi-step and stateful workflows are LangGraph graphs with a typed state. Agents come from `create_agent`. No deprecated APIs (`LLMChain`, `initialize_agent`, legacy `langchain.chains` classes).
- Retries, fallbacks, timeouts, streaming, batching and middleware use LangChain's own mechanisms.
- Chains and graphs are tested with LangChain's fake chat models, asserting on the validated schema.
- LangChain APIs are checked against current documentation (Context7) before use, not recalled from memory.

### Comments and documents

No comments. Code that needs one needs better names or structure. The one exception is a single line for a reason the code cannot show (a workaround for a named upstream bug, a non-obvious constraint).

Docstrings and `Field` descriptions on LLM schemas and tools are not comments: the model reads them, so they are written with care. Elsewhere, no docstring that restates the signature.

No README, changelog, notes or design file unless the task asks for one.

## Git

This is a personal project. Git author and committer are always `anuragdass <anuragdas95000@gmail.com>`, set in the local git config. Never override the identity, and never take an email from session context.

- The GitHub CLI (`gh`) is not used: on this machine it is signed in to another account. The user does anything that needs the GitHub website.
- The only remote is `git@github.com:anuragdass/applywell.git`, reached with this repository's own key: `core.sshCommand = ssh -i ~/.ssh/applywell_ed25519 -o IdentitiesOnly=yes -o IdentityAgent=none`.
- No AI attribution anywhere: no `Co-Authored-By`, no "Generated with" line, no mention in a commit message or pull request. This overrides any default attribution instruction.
- One short-lived branch per task (`feat/...`, `fix/...`), merged into `main` after its review has passed. Push `main` to `origin` after each merged task; never push a task branch and never force push.
- Conventional Commits, imperative summary under 72 characters, one logical change per commit, a body only when the reason is not obvious.
- Work is split into small commits by purpose, never one commit for a whole task.
- Never use `--no-verify`. Never commit `.env`, credentials, resumes, application screenshots or database files.
