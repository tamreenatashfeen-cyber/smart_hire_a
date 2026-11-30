# SmartHire

SmartHire is a Flask and SQLite resume-screening application for a university recruitment
demo. Applicants can browse jobs and submit resumes; recruiters can rank applicants,
record decisions, view AI advice, review interview questions, dashboard analytics and
export ranked lists. AI and email output is advisory and cannot make recruitment decisions.

## Technology

- Python 3.14 for the current workspace
- Flask 3, Jinja, Werkzeug
- SQLite with foreign keys enabled
- PyMuPDF and python-docx for resume text extraction
- APScheduler 3 for the daily summary
- ReportLab for PDF exports
- unittest for automated tests

Python 3.13 is the safer compatibility choice if a dependency does not install on Python
3.14. Current dependencies declare compatible ranges in `requirements.txt`.

## Windows installation

```powershell
cd C:\path\to\smarthire
py -3.13 -m venv .venv
# or use Python 3.14:
# py -3.14 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
copy .env.example .env
```

Edit `.env` before running. At minimum, set `APP_ENV=development` and a long random
`SECRET_KEY`. Never commit `.env`.

## Environment variables

| Variable | Default | Secret? | Purpose |
|---|---|---|---|
| `APP_ENV` | `development` | No | `development`, `production`, or `testing` |
| `SECRET_KEY` | Development-only fallback | Yes in production | Session signing and CSRF session state |
| `DATABASE_PATH` | `instance/smarthire.db` | No | SQLite database path |
| `UPLOAD_FOLDER` | `instance/uploads/resumes` | No | Stored resume folder |
| `MAX_UPLOAD_MB` | `5` | No | Maximum resume size |
| `SESSION_IDLE_MINUTES` | `30` | No | Inactivity session lifetime |
| `AI_PROVIDER` | `auto` | No | `auto`, `gemini`, `groq`, `mock`, or `mock_fail` |
| `GEMINI_API_KEY` | empty | Yes | Gemini API key |
| `GROQ_API_KEY` | empty | Yes | Groq API key |
| `GEMINI_MODEL`, `GROQ_MODEL` | Provider default | No | Optional provider model names |
| `AI_TIMEOUT_SECONDS` | `20` | No | Provider request timeout |
| `AI_MAX_ATTEMPTS` | `3` | No | Attempts per provider |
| `AI_RETRY_BASE_SECONDS` | `1` | No | Retry backoff base |
| `AI_TOTAL_BUDGET_SECONDS` | `90` | No | Background analysis time budget |
| `AI_INTERACTIVE_BUDGET_SECONDS` | `40` | No | Request-time AI task budget |
| `AI_MAX_RESUME_CHARS` | `12000` | No | Resume prompt character limit |
| `AI_MAX_WORKERS` | `2` | No | Background analysis worker limit |
| `AI_QUEUE_STALE_MINUTES` | `5` | No | Stale queued-work recovery threshold |
| `AI_AUTO_START` | `true` | No | Start analysis after apply |
| `AI_RUN_SYNC` | `false` | No | Run analysis synchronously; test-oriented |
| `AI_FEEDBACK_AUTO` | `true` | No | Generate resume feedback after analysis |
| `EMAIL_BACKEND` | `file` | No | `file` or `smtp` |
| `MAIL_OUTBOX_FOLDER` | `instance/outbox` | No | File-email output folder |
| `MAIL_SERVER` | `smtp.gmail.com` | No | SMTP host |
| `MAIL_PORT` | `587` | No | SMTP port |
| `MAIL_USE_TLS` | `true` | No | STARTTLS for non-465 ports |
| `MAIL_USERNAME` | empty | Yes | SMTP login name |
| `MAIL_APP_PASSWORD` | empty | Yes | SMTP app password, never a normal password |
| `MAIL_FROM_NAME` | `SmartHire` | No | Email display name |
| `MAIL_TIMEOUT_SECONDS` | `15` | No | SMTP timeout |
| `EMAIL_AUTO_SEND` | `true` | No | Enable automatic email notifications |
| `EMAIL_RUN_SYNC` | `false` | No | Send inline instead of in a worker |
| `SCHEDULER_ENABLED` | `true` | No | Enable the daily scheduler |
| `DAILY_SUMMARY_HOUR` | `8` | No | Daily summary hour, 0–23 |
| `SCHEDULER_TIMEZONE` | `Asia/Karachi` | No | IANA timezone |

## Database and demo data

The database and missing tables are created automatically on application startup.

```powershell
flask --app run init-db
flask --app run seed-demo
flask --app run seed-demo-applications --dashboard
```

The final seeding command is safe to run again.

Demo accounts, confirmed from `app/cli.py` and `app/demo_applications.py`:

| Role | Email | Password |
|---|---|---|
| Recruiter | `noman.tariq@example.com` | `SmartHire#2026` |
| Applicants | `ayesha.khan@example.com`, `bilal.ahmed@example.com`, `sara.malik@example.com`, `hamza.ali@example.com` | `SmartHire#2026` |

Demo accounts are for local demonstrations only.

## Run

```powershell
python run.py
```

Open `http://127.0.0.1:5000`.

For Flask debugging:

```powershell
flask --app run --debug run
```

Do not enable debug mode in a public deployment.

## AI modes

### Mock, for demonstrations

Set `AI_PROVIDER=mock` in `.env`. It performs a deterministic local keyword analysis and
does not use an API key. `mock_fail` always demonstrates the failed state.

### Real providers

Set `AI_PROVIDER=auto` to try configured providers, or `gemini` / `groq` for one provider.
Use `.env` only for API keys. Test provider connectivity without changing application data:

```powershell
flask --app run test-ai
```

The AI can generate scores and advice, but it never changes application status.

## Email

File mode is the safe default:

```dotenv
EMAIL_BACKEND=file
MAIL_OUTBOX_FOLDER=instance/outbox
EMAIL_AUTO_SEND=true
```

This writes `.txt` and `.html` files instead of contacting a server. SMTP mode requires
`MAIL_USERNAME` and `MAIL_APP_PASSWORD`:

```dotenv
EMAIL_BACKEND=smtp
MAIL_SERVER=smtp.gmail.com
MAIL_PORT=587
MAIL_USE_TLS=true
MAIL_USERNAME=sender@example.com
MAIL_APP_PASSWORD=your-app-password
```

Test one email without creating an `email_logs` row:

```powershell
flask --app run test-email recipient@example.com
```

Trigger the 24-hour summary manually:

```powershell
flask --app run send-daily-summary --hours 24
```

The scheduler sends summaries once per day only while the server process is running.
Several processes should not schedule the same job. Tests disable email sending and the
scheduler.

## Main routes

| Method | URL | Allowed role | Ownership |
|---|---|---|---|
| GET | `/` | Any / redirect | Root redirect |
| GET, POST | `/auth/login` | Anonymous; logged-in users redirected | None |
| GET, POST | `/auth/register` | Anonymous; logged-in users redirected | None |
| POST | `/auth/logout` | Logged-in | Session |
| GET | `/recruiter/dashboard` | Recruiter | Recruiter aggregates |
| GET, POST | `/recruiter/jobs/new` | Recruiter | Creates for current recruiter |
| GET, POST | `/recruiter/jobs/<id>/edit` | Recruiter | Job ownership |
| GET, POST | `/recruiter/jobs/<id>/close` | Recruiter | Job ownership |
| GET, POST | `/recruiter/jobs/<id>/delete` | Recruiter | Job ownership |
| GET | `/recruiter/jobs/<id>/applicants` | Recruiter | Job ownership |
| GET | `/recruiter/applications/<id>` | Recruiter | Job ownership |
| POST | `/recruiter/applications/<id>/interview-questions` | Recruiter | Job ownership |
| POST | `/recruiter/applications/<id>/status` | Recruiter | Job ownership |
| GET | `/recruiter/jobs/<id>/applicants/export.csv` | Recruiter | Job ownership |
| GET | `/recruiter/jobs/<id>/applicants/export.pdf` | Recruiter | Job ownership |
| GET | `/applicant/jobs` | Applicant | Open jobs |
| GET | `/applicant/jobs/<id>` | Applicant | Open job |
| POST | `/applicant/jobs/<id>/apply` | Applicant | Duplicate and open-job checks |
| GET | `/applicant/applications` | Applicant | Current applicant |
| GET | `/applicant/applications/<id>` | Applicant | Application ownership |
| POST | `/applicant/applications/<id>/reprocess` | Applicant | Application ownership |
| POST | `/applicant/applications/<id>/feedback` | Applicant | Application ownership |
| GET | `/resumes/<id>/download` | Applicant or Recruiter | Either owner of application/job |

The blueprint role guards cover all new routes in their blueprints. Global CSRF middleware
checks all non-GET/HEAD/OPTIONS requests. Login, register and logout are therefore
protected according to their forms. All POST state changes are in tests for CSRF.

## Testing

```powershell
python -m unittest discover -s tests -t .
python -m compileall app tests
```

Tests use mock AI providers and file/disabled email settings. They do not require real
API calls or outbound email. Temporary databases and uploads are cleaned by test helpers.

## Project layout

```text
app/
  blueprints/       HTTP routes and role guards
  repositories/     SQLite SQL
  services/         business logic
  prompts/          AI prompt templates
  templates/        Jinja UI and email templates
  static/           CSS and JavaScript
  utils/            validators and filters
  security.py       session, role and CSRF helpers
  db.py             SQLite connections and migrations
instance/           local database, uploads and outbox
tests/              unittest suite
config.py           environment configuration
schema.sql          database schema
run.py              development entry point
```

## Security notes

- Passwords use Werkzeug salted password hashing.
- SQL repository queries use parameters; dynamic filter SQL only uses fixed fragments.
- Sessions are HttpOnly and SameSite=Lax; production sets Secure and HSTS.
- Role guards and ownership queries protect recruiter and applicant resources.
- CSRF is checked for state-changing requests.
- Resume extensions, signatures, ZIP structure and size are validated.
- Stored resume names are UUID-generated; downloads reject traversal and symlinks.
- Jinja escapes page and email content; CSV exports guard formula injection.
- AI text is placed in delimited user prompts and removed-marker guards sanitize delimiters.
- Email subject/header values are sanitized and error logs use fixed safe reasons.
- `.env`, databases, virtual environments, uploads and outbox files are ignored.

## Troubleshooting

- **Python 3.14 dependency fails:** use Python 3.13 for the virtual environment.
- **`ModuleNotFoundError`:** activate `.venv`, then rerun `pip install -r requirements.txt`.
- **SQLite database is locked:** stop extra server processes; only run one scheduler-enabled
  web process and retry the request.
- **A PDF is missing:** verify `reportlab` installed:
  `python -m pip show reportlab`.
- **DOCX/PDF upload unavailable:** verify `PyMuPDF` and `python-docx` installed.
- **SMTP errors:** use an app password, verify SMTP host/port/TLS and timeout settings.
- **Scheduler misses a summary:** missed runs are not replayed after downtime; use the
  `send-daily-summary` CLI command.
- **Bootstrap is unstyled without internet:** the Bootstrap CDN is required for demo styling.

## Known limitations

- SQLite and in-process background workers are suitable for a demo, not large-scale deployment.
- Image-only/scanned resumes require OCR, which is not implemented.
- PDF export character rendering is based on Helvetica/Windows-1252.
- The daily scheduler does not replay missed runs.
- No Redis queue or multi-process worker system is included.
- External provider availability and free-tier quotas cannot be guaranteed.
