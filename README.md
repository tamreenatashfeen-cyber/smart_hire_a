# SmartHire

AI-powered resume screening and interview preparation (Flask + SQLite).

**Build status:** Step 3 of 9 (applying and resume handling). Accounts, roles, database and
theme (step 1), job posting and browsing (step 2), and applying with a resume upload plus
plain text extraction (step 3) are done. There is **no AI yet**: AI screening, review,
emails, dashboard and reports follow in later steps.

## Run it

Python 3.10 or later.

```bash
python -m venv .venv
# Windows:  .venv\Scripts\activate        Linux/macOS:  source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env          # Windows: copy .env.example .env
# edit .env and set SECRET_KEY to a long random string

flask --app run seed-demo     # optional: demo accounts and jobs
python run.py                 # http://127.0.0.1:5000
```

The database (`instance/smarthire.db`) is created automatically on first start. An older
database (from step 1 or 2) is upgraded automatically: the one new column
(`applications.resume_original_name`) is added at startup, and your data is kept.

**Dependencies:** `pip install -r requirements.txt` now also installs **PyMuPDF** (reads
PDF resumes) and **python-docx** (reads DOCX resumes). If one is missing, the app still
starts, and uploading that file type shows a clear "not available on this server" message.

**Uploaded resumes** are saved in `instance/uploads/resumes/` (outside `static/`, so they
are never public), under random names. Change the folder with `UPLOAD_FOLDER` and the size
limit with `MAX_UPLOAD_MB` (default 5) in `.env`. Resumes can only be downloaded through
the protected `/resumes/<id>/download` route.
Bootstrap and the Inter font load from a CDN, so the first page load needs internet.

Demo accounts (password for all: `SmartHire#2026`; local development only):

| Role | Email |
|---|---|
| Recruiter | noman.tariq@example.com |
| Applicant | ayesha.khan@example.com, bilal.ahmed@example.com, sara.malik@example.com, hamza.ali@example.com |

`seed-demo` is safe to run again: it skips accounts and jobs that already exist.
Example output:

```
Added 5 demo account(s). Password for all: SmartHire#2026
  Recruiter noman.tariq@example.com
  Applicant ayesha.khan@example.com
  ...
Added 6 demo job(s) for noman.tariq@example.com.
```

The demo recruiter gets five open jobs and one closed job (Content Writer).

## Demo flow (steps 2 and 3)

1. `flask --app run seed-demo`, then `python run.py`.
2. Log in as `sara.malik@example.com`, open **Browse Jobs**, open a job.
3. Choose a text-based PDF or DOCX resume and press **Submit application**.
4. You land on **My Applications**. Open the application to see its status, download the
   resume, and check the temporary "Extracted text preview".
5. Log in as `noman.tariq@example.com` (the recruiter who owns the demo jobs): the same
   resume can be downloaded from `/resumes/<application id>/download`. Recruiter pages
   that list applicants arrive in step 5.

## Routes added in step 2

Recruiter (all scoped to the logged-in recruiter; another recruiter's job gives 404):

| Method and URL | Endpoint | What it does |
|---|---|---|
| GET `/recruiter/jobs` | `recruiter.jobs` | List my jobs, newest first |
| GET, POST `/recruiter/jobs/new` | `recruiter.job_new` | Post a job |
| GET, POST `/recruiter/jobs/<id>/edit` | `recruiter.job_edit` | Edit an open job |
| GET, POST `/recruiter/jobs/<id>/close` | `recruiter.job_close` | Confirm, then close (final) |
| GET, POST `/recruiter/jobs/<id>/delete` | `recruiter.job_delete` | Confirm, then delete job, applications and resume files |

Applicant:

| Method and URL | Endpoint | What it does |
|---|---|---|
| GET `/applicant/jobs?q=` | `applicant.jobs` | Open jobs, optional keyword search (every word must match) |
| GET `/applicant/jobs/<id>` | `applicant.job_detail` | One open job (closed or missing gives 404) |

## Routes added in step 3

| Method and URL | Endpoint | Who | What it does |
|---|---|---|---|
| POST `/applicant/jobs/<id>/apply` | `applicant.apply` | Applicant | Upload a resume and apply (open jobs only). File problems re-show the job page with status 400; a duplicate gives 409 |
| GET `/applicant/applications` | `applicant.applications` | Applicant | My Applications: own applications only |
| GET `/applicant/applications/<id>` | `applicant.application_detail` | Applicant | Own application: status, file name, download link, temporary text preview |
| GET `/resumes/<id>/download` | `resumes.download` | Applicant who owns it, or the recruiter who owns the job | Protected resume download (attachment, `nosniff`) |

Missing, closed or someone else's resources always give 404, never 403.
The job detail page (`applicant.job_detail`) now contains the apply form.

The download route lives in its own small `resumes` blueprint because the `applicant` and
`recruiter` blueprints each allow one role only, and this route serves both.

## Tests

```bash
python -m unittest discover -s tests -t .
```

## Layout

```
run.py, config.py, schema.sql
app/
  __init__.py        application factory, error pages
  db.py              the only place that opens SQLite (foreign keys always on)
  security.py        sessions, CSRF, role guards
  repositories/      the only modules that contain SQL (parameterised)
  services/          business logic (auth, job, application_service, resume_parser)
  utils/             skills parsing, upload validators and Jinja filters
  blueprints/        auth, main, recruiter, applicant, resumes (HTTP only)
  templates/, static/css/custom.css, static/js/apply.js   Bootstrap + SmartHire palette
tests/               schema, auth, access control, CSRF, jobs, skills, uploads, applications
```

## Notes

- Every route in the `recruiter` and `applicant` blueprints is protected by a
  blueprint-level role check, so pages added later are locked down by default.
- Two things were added to the ERD: `applications.processing_status` (whether the AI
  analysis is queued, processing, done or failed) and, in step 3,
  `applications.resume_original_name` (the uploaded file name, for display and download).
- Resumes are text-only: there is no OCR, so a scanned or image-only resume is rejected
  with a request to upload a text-based file. Text is cut at 60,000 characters and PDFs at
  30 pages.
- Never commit `.env` or `instance/`. Both are in `.gitignore`.
## Step 4: the AI core (parse + score a resume, in the background)

When an applicant applies, the application is saved first (as in step 3). Then ONE AI request
reads the resume (name, skills, education, experience, projects) and scores it against the job
(0-100, strengths, missing skills, a plain-language explanation). It runs in a background thread,
so the applicant is redirected at once and the page refreshes itself until the result is ready.
The AI only gives advice: it never changes an application's `status`.

**New routes** (applicant only; someone else's application gives 404)

| Method | Path | What it does |
| --- | --- | --- |
| GET | `/applicant/applications/<id>` | now shows "analysing", "failed + Try again", or the result |
| POST | `/applicant/applications/<id>/reprocess` | "Try again" (CSRF; only when failed, or queued for too long) |

**New `.env` keys** (all optional; see `.env.example`)

`AI_PROVIDER` (`auto` | `gemini` | `groq` | `mock` | `mock_fail`), `GEMINI_API_KEY`, `GROQ_API_KEY`,
`GEMINI_MODEL`, `GROQ_MODEL`, `AI_TIMEOUT_SECONDS`, `AI_MAX_ATTEMPTS`, `AI_RETRY_BASE_SECONDS`,
`AI_TOTAL_BUDGET_SECONDS`, `AI_MAX_RESUME_CHARS`, `AI_MAX_WORKERS`, `AI_QUEUE_STALE_MINUTES`,
`AI_AUTO_START`, `AI_RUN_SYNC`. Keys live only in `.env`. With `auto` and no key the analysis
fails with an "AI is not configured" log line (it never silently uses the mock).

**Check your keys:** `flask --app run test-ai` sends one tiny request to each configured provider
and prints OK / failed with a short reason and the model name (never the key).

**Run without any AI account:** put `AI_PROVIDER=mock` in `.env`. The mock is a deterministic keyword
counter (a resume with the job's required skills scores higher), and the result page says
"Demo analysis, not a real AI". `AI_PROVIDER=mock_fail` always fails, to demo the failed page.

**Limits worth knowing:** the analysis threads live inside the web server process. If the server
stops mid-analysis, the application is marked failed at the next start and the applicant can click
"Try again". Model names and free-tier limits change: if `test-ai` shows HTTP 404, check the
provider's model page and set `GEMINI_MODEL` / `GROQ_MODEL`.

## Step 5: recruiter review (ranked applicants, decisions, full analysis)

A recruiter opens **My Jobs > View applicants** (or clicks the applicant count) to see everyone
who applied, best match first, and decides who to shortlist, hold or reject. The AI only advises:
**only the recruiter's click changes `applications.status`.**

| Method | Path | Endpoint | What it does |
| --- | --- | --- | --- |
| GET | `/recruiter/jobs/<job_id>/applicants` | `recruiter.job_applicants` | Ranked list (open or closed job), filters, pool summary, 25 per page |
| GET | `/recruiter/applications/<id>` | `recruiter.job_application_detail` | Full analysis: score, why, strengths, missing skills, parsed resume, decisions |
| POST | `/recruiter/applications/<id>/status` | `recruiter.job_application_status` | `status` = `shortlisted`, `on_hold`, `rejected` or `pending` (undo); anything else gives 400 |

Filters are GET parameters kept in the URL: `min_score` (0-100), `skill` (text), `min_experience`
(0-50), `status`, `page`. A bad value is ignored and a message says so. Another recruiter's job or
application, and a missing one, give 404. An applicant gets 403.

Ranking: analysed applications by score (highest first), ties by earlier applied date; queued,
processing or failed applications are listed last with no score and no rank.
The "Summary of this pool" is calculated from the data (not an AI call).

**Demo data:** `flask --app run seed-demo` then `flask --app run seed-demo-applications` adds 8
applications (six scored in all three bands, one queued, one failed, mixed decisions, provider
`mock`) with small PDF resumes to the demo recruiter's first open job. Running it again adds nothing.

**Demo flow:** log in as `noman.tariq@example.com` > My Jobs > **View applicants** on "Junior Python
Developer" > try the filters > Shortlist / Hold / Reject (confirm) / Undo > View details > Download resume.
No emails are sent yet (step 7), and the interview questions and resume feedback come in step 6.

## Step 6: AI interview questions (recruiter) and AI resume feedback (applicant)

Both are AI output (teal cards labelled "AI-generated") and are advice only: **the AI never changes
`applications.status` or any score.** Nothing is generated by opening or refreshing a page.

**New routes** (POST only, CSRF token required, missing or foreign resources give 404)

| Method | Path | Endpoint | Who | What it does |
| --- | --- | --- | --- | --- |
| POST | `/recruiter/applications/<id>/interview-questions` | `recruiter.job_interview_questions` | Recruiter who owns the job (an applicant gets 403) | Makes 5 technical + 3 behavioural questions. Only when the application is `shortlisted` and analysed (`done`). If questions already exist it does nothing and shows them (no AI call). Runs inside the request with `AI_INTERACTIVE_BUDGET_SECONDS` |
| POST | `/applicant/applications/<id>/feedback` | `applicant.generate_feedback` | Applicant who owns the application (a recruiter gets 403) | "Generate tips" button: only when the analysis is `done` and no tips exist yet. Does nothing if tips exist |

Existing pages that changed: the recruiter application page (`/recruiter/applications/<id>`) shows the
questions card, and the applicant application page (`/applicant/applications/<id>`) shows
"How to improve your resume" (only when the analysis is done). Recruiters never see the feedback.

**Interview questions.** Saved in `interview_questions` (8 rows, one transaction; the "none yet" check and the
insert share one `BEGIN IMMEDIATE` transaction, so two simultaneous requests store 8 rows, not 16). If the
applicant is moved away from Shortlisted later, the saved questions stay visible, and making new ones stays blocked.

**Resume feedback.** Made automatically in the background worker right after the score is saved. If that fails it is
logged and no row is saved: the application stays `done` with its score, and the applicant sees "Tips are not ready"
with a **Generate tips** button. Stored as JSON text in `resume_feedback.feedback_text`
(`{"summary": "...", "tips": [{"title": "...", "detail": "..."}]}`); unreadable JSON shows "not available", never an error.

**New `.env` keys** (both optional)

| Key | Default | Meaning |
| --- | --- | --- |
| `AI_INTERACTIVE_BUDGET_SECONDS` | `40` | Total time budget for AI work inside a web request (questions, "Generate tips"). The background analysis keeps `AI_TOTAL_BUDGET_SECONDS` (90) |
| `AI_FEEDBACK_AUTO` | `true` | Make the resume feedback in the background after scoring. `false` = only the "Generate tips" button. The test configuration sets it to `false` |

No schema change and no new dependency. Both tasks work with `AI_PROVIDER=mock` (deterministic, depends on the job and
the resume, passes the same validators) and `mock_fail` (always fails, to demo the friendly error).

**Demo flow (no AI account needed, `AI_PROVIDER=mock`)**

1. `flask --app run seed-demo`, then `python run.py`.
2. As `sara.malik@example.com` apply to "Junior Python Developer" with a text PDF/DOCX resume. After a few seconds the
   application page shows the score and **How to improve your resume** (tips appear on their own).
3. As `noman.tariq@example.com` open the applicant (My Jobs > View applicants > View details) and press **Shortlist**.
4. The **Interview questions** card now has **Generate interview questions**. Click it: the Technical and Behavioural tabs appear.
5. Refresh the page: the same questions, no new generation. Press **Hold**: the questions stay visible.

Run the tests: `python -m unittest discover -s tests -t .`

## Step 7: email notifications and the daily summary

Emails are sent only because an applicant applied or a recruiter clicked. The AI never sends or decides anything.

| Email | To | When | Content |
|---|---|---|---|
| `received` | applicant | right after a successful apply | thanks, job title, "we will let you know". No score |
| `shortlisted` | applicant | status CHANGES to Shortlisted | the recruiter shortlisted it, may contact you. No score |
| `rejected` | applicant | status CHANGES to Rejected | polite, short, no reasons, no score, no AI wording |
| `daily_summary` | recruiter | once a day, and only if there were new applications | counts per job, total, top 3 scores (name and score), path to the ranked list |

Moving to On hold or Pending sends nothing. Each type is sent **at most once per application** (an earlier `sent` row in `email_logs` blocks a repeat; a failed attempt does not).

**`.env` keys** (all optional; safe defaults)

| Key | Default | Meaning |
|---|---|---|
| `EMAIL_BACKEND` | `file` | `file` writes each email as `.html` + `.txt` in the outbox (nothing is sent); `smtp` really sends |
| `MAIL_OUTBOX_FOLDER` | `instance/outbox` | where file mode writes (generated names) |
| `MAIL_SERVER`, `MAIL_PORT`, `MAIL_USE_TLS` | `smtp.gmail.com`, `587`, `true` | SMTP with STARTTLS (port 465 uses implicit TLS) |
| `MAIL_USERNAME`, `MAIL_APP_PASSWORD` | empty | the sender account and its **app password** (never your normal password) |
| `MAIL_FROM_NAME`, `MAIL_TIMEOUT_SECONDS` | `SmartHire`, `15` | display name, network timeout |
| `EMAIL_AUTO_SEND` | `true` | `false` = nothing is sent automatically (tests use this) |
| `EMAIL_RUN_SYNC` | `false` | send inside the request instead of a background thread (tests use this) |
| `SCHEDULER_ENABLED`, `DAILY_SUMMARY_HOUR`, `SCHEDULER_TIMEZONE` | `true`, `8`, `Asia/Karachi` | the daily job: hour (0-23) in that IANA time zone |

With `EMAIL_BACKEND=smtp` and no credentials the app does not crash: it logs "email is not configured", writes a `failed` row in `email_logs` and carries on. Every attempt is logged in `email_logs` (type, subject, sent/failed, a short safe `error_message`); message bodies and passwords are never stored.

**Commands**

```bash
flask --app run send-daily-summary [--hours N]   # send the summary now (demo); prints how many recruiters were emailed
flask --app run test-email you@example.com       # one plain test message; prints OK or a short safe reason; no log row
```

**File mode:** open the newest `.html` file in `instance/outbox/` in a browser to see the email; the `.txt` file next to it is the plain-text version.

**Scheduler note:** the daily job runs inside the web server process, so it **only fires while the app is running**. It starts once (not in tests, not when `SCHEDULER_ENABLED=false`, not in the debug reloader's parent process). A run missed while the app was off is not replayed after one hour; use `send-daily-summary` instead. Run one server process only.

**Schema change:** `email_logs.error_message TEXT` (nullable, added to old databases automatically at start). New dependency: APScheduler 3.x.

## Step 8: recruiter dashboard and exports

| Method | Path | Endpoint | What it does |
| --- | --- | --- | --- |
| GET | `/recruiter/dashboard` | `recruiter.dashboard` | 4 key figures and 3 charts for your own jobs |
| GET | `/recruiter/jobs/<job_id>/applicants/export.csv` | `recruiter.job_export_csv` | Ranked list as CSV |
| GET | `/recruiter/jobs/<job_id>/applicants/export.pdf` | `recruiter.job_export_pdf` | Ranked list as PDF |

Exports are owner only (others get 404, applicants 403), work for open and closed jobs, take the same
filters as the ranked page and include all matching rows (cap 5000, noted in the file if reached).
Unanalysed applications come last with no rank and "Not analysed". CSV is UTF-8 with BOM and CRLF;
text starting with = + - @ tab or CR is prefixed with a quote. The PDF uses Helvetica: characters outside
Windows-1252 become a plain letter or "?" (the CSV keeps them), and names or titles over 200 characters
are shortened. New dependency: ReportLab. No schema change.

**Demo flow:** `flask --app run seed-demo`, then `flask --app run seed-demo-applications --dashboard`
(safe to run twice), then `python run.py`, log in as `noman.tariq@example.com`, open Dashboard,
click a bar, apply a filter, Export CSV and Export PDF.
