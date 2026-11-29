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
