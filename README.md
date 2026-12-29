<img src="docs/logo.svg" width="72" alt="">

# Applywell

Applywell applies for jobs on company career pages for you. You give it your resume and tell it what you are looking for. It finds openings, you pick the ones you want, and it fills in and sends the applications. When a form asks something it doesn't know about you, it stops and asks you.

It runs in Docker, on your own machine or on a server.

<img src="docs/screenshots/home.png" alt="The first page: one question from an application with a box for the answer, the application that waits for approval after it, and a button to pause the agent">

> **Status:** everything described here is built and tested against practice copies of the application forms, and against real forms with sending blocked. On Workday it finds and compares jobs but does not apply: each employer there asks for an account of your own first, so you apply on the company's page.

## What it does

- **Finds jobs that fit.** It reads the openings of companies in the US and India on Greenhouse, Ashby, Lever and Workday, and compares what each one asks for with your skills and experience. You see why a job fits, and which ones were left out and why. You can add any company that uses one of the four.
- **Fills in and sends applications**, once you have read and approved them. After ten that were sent with your approval, you can turn on autopilot, with a daily limit.
- **Prepares the rest.** It can put your resume in the best order for one job, get you ready for an interview, write a short email to the recruiter from your own mailbox, and show which skills your best jobs ask for.

| Jobs that fit, and why | Every answer, and where it came from |
|---|---|
| <img src="docs/screenshots/jobs.png" alt="The list of jobs: each one says why it fits and why it may not, with buttons to apply or skip"> | <img src="docs/screenshots/approve.png" alt="An application waiting for approval: each answer with its source, and a button to send it"> |

It works on a phone too. The person and the companies in the pictures are invented.

## What it doesn't do

- **It doesn't guess.** Every answer comes from your profile or from you. Questions about visas, work permission, pay and diversity are only ever answered by you.
- **It doesn't get around CAPTCHAs.** If a site shows one, you finish that application yourself in a live view of the browser.
- **It doesn't automate LinkedIn.** LinkedIn's rules prohibit it. Applywell uses the companies' own career pages.

## How an application works

```mermaid
flowchart LR
    A[Read the job] --> B[Compare with<br>your profile]
    B --> C{You accept?}
    C -- yes --> D[Answer the<br>questions]
    C -- no --> X[Skipped]
    D -- fact missing --> E[Ask you]
    E --> D
    D --> R{You approve?}
    R -- yes --> F[Fill in the form]
    F --> G[Send]
    G --> H[Confirm it<br>was received]
```

What stands in your profile exactly as it is asked for, such as your name, your phone number or the city you live in, is filled in by code. For everything else the AI can only suggest an answer, shown with the facts it rests on, and nothing it writes is sent before you have taken it. An attempt is recorded before the form is sent. If the result is unclear, the application is marked unconfirmed and is not sent again automatically.

## Getting started

You need Docker with Compose. Nothing else is installed on your machine.

```sh
git clone https://github.com/anuragdass/applywell.git
cd applywell
cp .env.example .env
docker compose up --build
```

Open <http://localhost:8080> and create your account with your email address and a password. You sign in with them from then on. In local mode, more people can create their own account from the sign-in page; set `SIGN_UP=first_account` to allow only the first. Production mode allows only the first unless you set `SIGN_UP=open`.

This is local mode (`DEBUG=true`): the passwords in `.env.example` are public, and the app answers only to your own machine. To use your own, edit `.env` before the first start, because the database keeps the password it was created with. Put a value in single quotes if it contains `$` or `#`.

`docker compose stop` stops everything and keeps your data.

## On a server

You need a server with Docker, a domain name that points to it, ports 80 and 443 open, and a mail server that sends for you. In `.env`:

```sh
COMPOSE_FILE=compose.yaml:compose.production.yaml
DEBUG=false
PUBLIC_URL=https://jobs.example.com
ALLOWED_HOSTS=jobs.example.com
POSTGRES_PASSWORD='...'
REDIS_PASSWORD='...'
SECRET_KEY='...'
ENCRYPTION_KEYS='...'
SMTP_HOST=smtp.example.com
SMTP_USERNAME='...'
SMTP_PASSWORD='...'
SMTP_FROM=applywell@example.com
```

`openssl rand -hex 32` makes a good value for each password and key. Then start it and print the setup code, which the first account needs:

```sh
docker compose up --build --detach --wait
docker compose exec web python -m applywell.show_setup_code
```

Open your address and create your account. The certificate is fetched and renewed by itself, and nothing but the HTTPS proxy can be reached from outside.

If you already run a proxy of your own, leave `COMPOSE_FILE` out, let it pass requests to `127.0.0.1:8080`, and set `TRUSTED_PROXIES=172.16.0.0/12,192.168.0.0/16`, since Docker hands its requests on from a private network of its own.

## Backup and restore

```sh
sh scripts/backup.sh
sh scripts/restore.sh backups/applywell-20270101-030000.dump
```

A backup is one file with all accounts, resumes and applications, readable by anyone who has it. Keep a copy of `.env` too, since a new server needs the same settings. To save one every night, call `backup.sh` from cron with a folder on another disk.

Restoring first saves the present data, then replaces it. Applications sent after the backup are not known any more, so nothing is sent until each person looks: the agent is paused, autopilot is off, approvals are taken back, and everybody signs in again.

## Configuration

All settings are environment variables, read from `.env`. The app refuses to start if one is missing or invalid, and names the variable.

`DEBUG=true` is local mode. Unset or `false` is production mode, which also refuses `local-only-` secrets, refuses `SESSION_COOKIE_SECURE=false`, and needs `ENCRYPTION_KEYS`, `ALLOWED_HOSTS`, `PUBLIC_URL`, `SMTP_HOST` and `SMTP_FROM`. New accounts there confirm their email address first, and the first one also needs the setup code that `docker compose exec web python -m applywell.show_setup_code` prints. Production mode needs HTTPS in front of the dashboard: see [On a server](#on-a-server).

**Required**, with your own values in production

| Variable | What it is |
|---|---|
| `POSTGRES_PASSWORD` | Database password, at least 12 characters |
| `REDIS_PASSWORD` | Message broker password, at least 12 letters, digits or `. _ ~ -` |
| `SECRET_KEY` | Protects the dashboard's forms, at least 32 characters. Generate one with `openssl rand -hex 32` |
| `ENCRYPTION_KEYS` | Encrypts stored mailbox passwords, at least 32 characters. Optional in local mode, where no mailbox can be connected without it. Keep it with your backups: without it, mailboxes have to be connected again |

`POSTGRES_USER` and `POSTGRES_DB` are also required, and `.env.example` already sets them to `applywell`.

**Often changed**

| Variable | Default | What it is |
|---|---|---|
| `WEB_PORT` | `8080` | Dashboard port on your machine |
| `DEBUG` | `false` | `true` for local mode; `.env.example` sets it |
| `ALLOWED_HOSTS` | `localhost,127.0.0.1` in local mode, none in production | Host names the dashboard answers to. Local mode allows only `localhost`, `127.0.0.1` and `[::1]` |
| `TRUSTED_PROXIES` | none | Your own HTTPS proxies, as comma-separated IP addresses or networks. They are believed about a visitor's address |
| `SESSION_COOKIE_SECURE` | `false` in local mode, `true` in production | Cookies are sent over HTTPS only |
| `SESSION_LIFETIME_SECONDS` | `43200` | How long a sign-in lasts (12 hours) |
| `SIGN_UP` | `open` in local mode, `first_account` in production | Who can create an account: `first_account` or `open` |
| `PUBLIC_URL` | `http://localhost:8080` in local mode, none in production | The address people open the dashboard at, used in emails. Production needs `https://` |
| `WORKER_CONCURRENCY` | `2` | Background tasks that run at the same time |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR` |

**Email**, for confirming addresses and choosing a new password. Production needs `SMTP_HOST` and `SMTP_FROM`; local mode needs none of these.

| Variable | Default | What it is |
|---|---|---|
| `SMTP_HOST` | none | Your mail server's name or IP address |
| `SMTP_PORT` | `587`, `465` or `25`, following `SMTP_SECURITY` | Your mail server's port |
| `SMTP_USERNAME`, `SMTP_PASSWORD` | none | Sign-in for the mail server; set both or neither |
| `SMTP_FROM` | none | The sender, such as `Applywell <jobs@example.com>`, on a public domain, not `localhost` or `.local` |
| `SMTP_SECURITY` | `starttls` | `starttls`, `tls` (encrypted from the start) or `none`, which only local mode allows |
| `SMTP_TIMEOUT_SECONDS` | `15` | Longest one email may take to send |

**Emails to recruiters.** A person connects their own mailbox in Settings. The address to write to comes from the job post, from the person, or from this optional lookup:

| Variable | Default | What it is |
|---|---|---|
| `CONTACT_LOOKUP_PROVIDER` | none | `hunter` looks up the hiring team of an employer at [hunter.io](https://hunter.io). It is told the employer's name, nothing about you |
| `CONTACT_LOOKUP_API_KEY` | none | Your key for it |
| `RECRUITER_EMAILS_PER_DAY` | `20` | The most that leave one mailbox in 24 hours |

To check the mail settings, send yourself a test email. It prints whether the server accepted it, or which variable to check:

```sh
docker compose run --rm --build --no-deps preflight python -m applywell.send_test_email you@example.com
```

In local mode, or when email does not work, this prints a link to choose a new password:

```sh
docker compose exec web python -m applywell.new_password_link you@example.com
```

**Browser alerts**, turned on per browser under Settings. Local mode needs nothing. Production offers them only with both of these, and over HTTPS.

| Variable | Default | What it is |
|---|---|---|
| `VAPID_PRIVATE_KEY` | made by the app in local mode, none in production | Signs the alerts. Changing it turns alerts off in every browser |
| `VAPID_CONTACT_EMAIL` | none | An address the browsers' push services can reach you at |

To make a key:

```sh
docker compose run --rm --build --no-deps preflight python -m applywell.new_push_keys
```

In production, each person can also turn on alerts by email under Settings. They use the same `SMTP_` settings as the other emails.

Timeouts, connection pools and limits are listed in [`.env.example`](.env.example) with their defaults.

**AI model**

| Variable | What it is |
|---|---|
| `LLM_MODEL` | `provider:model`, for example `groq:openai/gpt-oss-120b`. Providers: `groq`, `google_genai`, `openai`, `anthropic`, `openrouter`, `ollama` |
| `LLM_API_KEY` | The provider's key. Empty for `ollama`, or for an OpenAI-compatible server that takes none |
| `LLM_BASE_URL` | Only for a local or OpenAI-compatible server; for the latter include `/v1` |
| `LLM_FALLBACK_MODEL`, `LLM_FALLBACK_API_KEY`, `LLM_FALLBACK_BASE_URL` | Optional second model, used when the first one's provider fails |
| `LLM_VISION_MODEL`, `LLM_VISION_API_KEY`, `LLM_VISION_BASE_URL` | Optional model that sees pictures, for resumes that are scans. Each person is asked before a picture is sent |

For Ollama on the same machine, set `LLM_BASE_URL=http://host.docker.internal:11434`. On Linux, Ollama must also listen beyond localhost (`OLLAMA_HOST=0.0.0.0` in Ollama's own settings).

To check that your model works, run this; it sends one small question to each model you set:

```sh
docker compose run --rm --build --no-deps preflight python -m applywell.check_ai_model
```

**Browser.** Applications are filled in with it. Its worker checks at every start that it answers.

| Variable | What it chooses |
|---|---|
| `BROWSER_PROVIDER` | `chromium`, or `lightpanda`, which is faster and needs little memory. Set `COMPOSE_PROFILES=lightpanda` with it. What you finish yourself is always shown in Chromium |

## Architecture

| Service | Role |
|---|---|
| `web` | Dashboard: FastAPI, Jinja templates and htmx |
| `worker` | Celery worker for quick background jobs |
| `slow-worker` | Celery worker for work that uses the AI model: reading resumes and job posts, preparing applications |
| `board-worker` | Celery worker that reads the job boards |
| `beat` | Celery scheduler |
| `browser-worker` | Celery worker for jobs that use the browser; when it starts, it checks that the browser answers |
| `browser` | Chromium on a network of its own, with every private address closed to it |
| `lightpanda` | Optional second browser, closed off in the same way |
| `redis` | Carries messages to the worker and counts sign-in attempts |
| `db` | PostgreSQL, which holds all application state |
| `preflight` | Checks the settings before anything else starts, then exits |
| `migrate` | Applies database migrations at startup, then exits |

Only `web` is reachable from outside Docker, and only from your own machine.

**Live updates.** A change and its event are saved in one transaction, then announced with Postgres `LISTEN/NOTIFY`. Each open page receives it over server-sent events and refreshes the part that changed. A page that loses its connection resumes from the last event it saw. Nothing polls.

**Background jobs.** Celery can deliver a job twice after a crash, so tasks are safe to repeat. Postgres, not Redis, holds the state of the work.

**Preparing an application** is a LangGraph graph. It starts from the beginning each time and keeps nothing itself: waiting for an answer is a state in Postgres. The diagram is what `PREPARATION.get_graph().draw_mermaid()` prints, and a test keeps the two the same.

```mermaid
---
config:
  flowchart:
    curve: linear
---
graph TD;
	__start__([<p>__start__</p>]):::first
	load(load)
	settle_by_code(settle_by_code)
	suggest(suggest)
	fit_resume(fit_resume)
	keep(keep)
	__end__([<p>__end__</p>]):::last
	__start__ --> load;
	fit_resume --> keep;
	load -.-> __end__;
	load -.-> settle_by_code;
	settle_by_code -.-> fit_resume;
	settle_by_code -.-> keep;
	settle_by_code -.-> suggest;
	suggest -.-> fit_resume;
	suggest -.-> keep;
	keep --> __end__;
	classDef default fill:#f2f0ff,line-height:1.2
	classDef first fill-opacity:0
	classDef last fill:#bfb6fc
```

## Project structure

```
src/applywell/
  config.py       settings, checked at startup
  schemas/        data models for anything that crosses a boundary
  prompts/        prompt templates
  chains/         prompt, model and structured answer put together
  graphs/         the LangGraph workflow that prepares an application
  clients/        connections to external systems, such as job boards, the browser and the AI model
  services/       the rules: matching, answering, sending, accounts
  db/             tables, connections, events and the notification listener
  web/            dashboard
    routes/       pages and endpoints
    live/         sends live updates to open pages
    middleware/   access control and security headers
    templates/    pages, partials and shared components
    static/       styles, fonts and htmx, all served locally
  worker/         Celery app, tasks and schedule
migrations/       generated by Alembic from the models
tests/            same layout as src/applywell/
compose.yaml      runs the app
compose.test.yaml runs the checks
```

## Development

The checks run in containers, with their own disposable database and Redis:

```sh
docker compose -f compose.test.yaml run --rm --build lint     # ruff
docker compose -f compose.test.yaml run --rm --build types    # mypy strict, deprecated API
docker compose -f compose.test.yaml run --rm --build test     # pytest
docker compose -f compose.test.yaml run --rm --build schema   # models match migrations
docker compose -f compose.test.yaml run --rm --build browser-tests  # the browser container and its firewall
```

After changing a model, generate the migration. Migrations are never written by hand.

```sh
HOST_UID=$(id -u) HOST_GID=$(id -g) \
  docker compose -f compose.test.yaml run --rm --build revision "add saved jobs"
```

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md), and [SECURITY.md](SECURITY.md) for reporting a weakness.

## License

Applywell is released under the [MIT License](LICENSE). The bundled htmx, htmx SSE extension, Figtree font and Lucide icons keep their own licenses, whose notices are stored next to them under `src/applywell/web/`. The list of common passwords comes from SecLists (MIT), whose notice is stored next to it under `src/applywell/services/`.
