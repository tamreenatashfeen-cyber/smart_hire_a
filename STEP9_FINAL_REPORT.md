# SmartHire Step 9 Final Report

## 9A security findings

The requested Final Report `.docx` was not present, so exact FR-01–FR-15 and NFR IDs could
not be extracted. No requirement IDs in this document are invented. Code-based findings:

| Severity | File | Area | Result |
|---|---|---|---|
| PASS | `app/security.py`, `app/blueprints/*/__init__.py` | Authentication and role guards | Salted Werkzeug password hashes, anonymous login redirect, applicant/recruiter blueprint guards |
| PASS | `app/security.py` | Session/CSRF | HttpOnly, SameSite=Lax, inactivity lifetime, session reset and global CSRF checks |
| LOW | `app/__init__.py` | Security headers | Added `nosniff`, `DENY`, Referrer Policy, Permissions Policy, CSP and production HSTS |
| PASS | `app/utils/validators.py`, `app/services/application_service.py` | Upload safety | Extension, signature, DOCX ZIP limits, 5 MB limit, UUID storage and direct-parent download resolution |
| PASS | `app/repositories/*.py` | SQL | Repository SQL uses bound parameters; fixed SQL fragments are not user input |
| PASS | `app/repositories/jobs.py`, `review.py` | LIKE filters | `%`, `_` and `\` wildcard characters are escaped |
| PASS | `app/services/export_service.py`, `pdf_report.py` | Exports | UTF-8 BOM CSV, formula protection, in-memory PDF, XML-safe text |
| PASS | `app/services/screening_service.py`, `ai_tasks.py` | Prompt injection | Delimiter-neutralised user data and strict AI output validation |
| PASS | `app/services/email_service.py` | Email safety | Header sanitisation, Jinja escaping, fixed safe failure reasons, duplicate protection |
| PASS | `app/scheduler.py` | Scheduler | One scheduler guard, test/debug-reloader checks, one-process recommendation |
| PASS | `.gitignore`, `.env.example` | Secrets and Git | Real `.env` ignored and no real key/password present in the example |
| UNVERIFIED | External provider/service | Live Gemini/Groq, SMTP and hosting | Not contacted or deployed |
| UNVERIFIED | Production network/TLS | Reverse proxy/TLS | HSTS and Secure cookies are configured for production, but external TLS was not verified |

No database migration was required. One genuine hardening change was added: global response
security headers, with a regression test.

## Route security map

| Method | URL | Allowed user | Role guard | Ownership check | CSRF |
|---|---|---|---|---|---|
| GET | `/` | Anonymous or any logged-in | None | Redirect by role | N/A |
| GET, POST | `/auth/login` | Anonymous | `_already_logged_in` | None | POST |
| GET, POST | `/auth/register` | Anonymous | `_already_logged_in` | None | POST |
| POST | `/auth/logout` | Logged-in | Session | Session | POST |
| GET | `/recruiter/dashboard` | Recruiter | Blueprint | Recruiter-owned aggregates | N/A |
| GET, POST | `/recruiter/jobs/new` | Recruiter | Blueprint | Current recruiter | POST |
| GET, POST | `/recruiter/jobs/<id>/edit` | Recruiter | Blueprint | `_owned_job_or_404` | POST |
| GET, POST | `/recruiter/jobs/<id>/close` | Recruiter | Blueprint | `_owned_job_or_404` | POST |
| GET, POST | `/recruiter/jobs/<id>/delete` | Recruiter | Blueprint | `_owned_job_or_404` | POST |
| GET | `/recruiter/jobs/<id>/applicants` | Recruiter | Blueprint | `_owned_job_or_404` | N/A |
| GET | `/recruiter/applications/<id>` | Recruiter | Blueprint | Job owner via repository | N/A |
| POST | `/recruiter/applications/<id>/interview-questions` | Recruiter | Blueprint | Job owner | POST |
| POST | `/recruiter/applications/<id>/status` | Recruiter | Blueprint | Job owner in UPDATE | POST |
| GET | `/recruiter/jobs/<id>/applicants/export.csv` | Recruiter | Blueprint | `_owned_job_or_404` | N/A |
| GET | `/recruiter/jobs/<id>/applicants/export.pdf` | Recruiter | Blueprint | `_owned_job_or_404` | N/A |
| GET | `/applicant/jobs` | Applicant | Blueprint | Open jobs | N/A |
| GET | `/applicant/jobs/<id>` | Applicant | Blueprint | Open job or 404 | N/A |
| POST | `/applicant/jobs/<id>/apply` | Applicant | Blueprint | Open job and duplicate check | POST |
| GET | `/applicant/applications` | Applicant | Blueprint | Current applicant | N/A |
| GET | `/applicant/applications/<id>` | Applicant | Blueprint | Application owner | N/A |
| POST | `/applicant/applications/<id>/reprocess` | Applicant | Blueprint | Application owner | POST |
| POST | `/applicant/applications/<id>/feedback` | Applicant | Blueprint | Application owner | POST |
| GET | `/resumes/<id>/download` | Applicant or Recruiter | `login_required` | Applicant owner or recruiter job owner | N/A |

## Security checklist

- [x] Passwords hashed with salt
- [x] Login does not reveal whether an account exists
- [x] Session inactivity expiry
- [x] HttpOnly, SameSite and production Secure cookies
- [x] CSRF for state-changing HTTP requests
- [x] Blueprint role guards
- [x] Foreign resource 404 behavior
- [x] Safe `next` handling
- [x] Upload signature, size and ZIP limits
- [x] Parameterised repository SQL
- [x] LIKE wildcard escaping
- [x] Formula injection protection
- [x] Jinja autoescaping
- [x] AI prompt delimiters and output validation
- [x] Secret-safe email and AI error handling
- [x] Test and reloader scheduler safeguards
- [ ] Live TLS/browser header verification: UNVERIFIED
- [ ] Live provider/quota verification: UNVERIFIED
- [ ] Live SMTP delivery verification: UNVERIFIED

## FR/NFR traceability

Because the `.docx` report is absent, the exact requirement text and IDs could not be
confirmed. The existing code comments reference FR-01–FR-15 and NFRs 02–13, but these
should not be represented as the verified report requirement list.

| Requirement | Status | Evidence | Automated coverage |
|---|---|---|---|
| FR/NFR report unavailable | UNVERIFIED | No `.docx` found in the workspace | Not applicable |
| Authentication and role access | PASS | `app/security.py`, auth and blueprint tests | `test_auth.py` |
| Registration and password safety | PASS | `auth_service.py`, `test_auth.py` | `test_auth.py` |
| Job CRUD and ownership | PASS | `job_service.py`, `review.py`, route tests | `test_jobs.py`, `test_applications.py` |
| Resume upload and text extraction | PASS | `validators.py`, `resume_parser.py`, upload tests | `test_uploads.py`, `test_applications.py` |
| AI screening and failures | PASS | `screening_service.py`, `processing_service.py` | `test_ai.py` |
| Recruiter review and decisions | PASS | `review_service.py`, `review.py` | `test_applications.py`, `test_interview_feedback.py` |
| Interview questions and feedback | PASS | `interview_service.py`, `feedback_service.py` | `test_interview_feedback.py` |
| Email notifications and summary | PARTIAL | Implemented and unit tested; live SMTP not verified | `test_email.py` |
| Dashboard and exports | PASS | `analytics_service.py`, `export_service.py`, `pdf_report.py` | `test_dashboard_reports.py` |
| Database constraints | PASS | `schema.sql`, migration tests | `test_schema.py` |
| Security headers | PASS | Added in `app/__init__.py` | `test_auth.py` |

## Test-case table for Final Report

The manual columns are intentionally blank.

| Test ID | Requirement ID | Test steps | Expected result | Actual result | Pass/Fail |
|---|---|---|---|---|---|
| MT-001 | UNVERIFIED report | Register an applicant and a recruiter with valid data | Accounts created and role home shown |  |  |
| MT-002 | UNVERIFIED report | Log out, log in with wrong and correct passwords | Wrong login denied; correct login succeeds |  |  |
| MT-003 | UNVERIFIED report | Open another role's URL and another user's resource | 403 for wrong role; 404 for foreign/missing resource |  |  |
| MT-004 | UNVERIFIED report | Submit an application using a PDF and DOCX resume | Upload succeeds; application appears |  |  |
| MT-005 | UNVERIFIED report | Submit `.txt`, renamed fake PDF, old `.doc`, and oversized file | Friendly rejection; no application/orphan file |  |  |
| MT-006 | UNVERIFIED report | Apply in `AI_PROVIDER=mock` mode | Score, strengths and feedback appear; status stays pending |  |  |
| MT-007 | UNVERIFIED report | Set `mock_fail`, apply and press Try again | Failed state and retry remain usable |  |  |
| MT-008 | UNVERIFIED report | Recruiter opens ranked applicants and filters | Ranking/filter/pagination work |  |  |
| MT-009 | UNVERIFIED report | Shortlist, hold, reject and undo | Status changes only by recruiter |  |  |
| MT-010 | UNVERIFIED report | Generate interview questions and refresh | Exactly 8 questions, no duplicate generation |  |  |
| MT-011 | UNVERIFIED report | Open Dashboard and export CSV/PDF | Recruiter-only chart and exports display |  |  |
| MT-012 | UNVERIFIED report | Open CSV in Excel | BOM names render; formula-like text is quoted |  |  |
| MT-013 | UNVERIFIED report | Set file email mode, apply and change status | `.txt` and `.html` files appear; no SMTP connection |  |  |
| MT-014 | UNVERIFIED report | Run `send-daily-summary --hours 24` | Recruiter summary reports correct count |  |  |
| MT-015 | UNVERIFIED report | Configure SMTP, run `test-email` | OUTCOME is live-verifiable only with real credentials |  |  |

## Automated coverage map

| Area | Test file | Test class |
|---|---|---|
| Authentication, sessions, roles, CSRF, security headers | `tests/test_auth.py` | `RegistrationTests`, `LoginTests`, `AccessControlTests`, `CsrfTests` |
| Jobs and ownership | `tests/test_jobs.py` | `RecruiterCrudTests`, `OwnershipTests`, `RoleTests`, `CsrfTests`, `DeleteCascadeTests` |
| Resume uploads and downloads | `tests/test_uploads.py`, `tests/test_applications.py` | Upload, apply, download and cleanup classes |
| AI providers, prompts and analysis | `tests/test_ai.py` | `SettingsAndParsingTests`, `MockProviderTests`, `PromptTests`, `ProcessingServiceTests` |
| Recruiter decisions and application pages | `tests/test_applications.py`, `tests/test_interview_feedback.py` | Application/decision and interview access classes |
| Interview questions and feedback | `tests/test_interview_feedback.py` | Interview, feedback, concurrency and validator classes |
| Email, scheduler and migration | `tests/test_email.py` | Applicant, failure, safety, summary, scheduler, CLI and migration classes |
| Dashboard and CSV/PDF exports | `tests/test_dashboard_reports.py` | Dashboard, export, CSV and PDF classes |
| Database constraints and migrations | `tests/test_schema.py` | `SchemaTests` |
| Skills/filter validation | `tests/test_skills.py` | Parse, limit, experience and filter classes |

## Deployment recommendation

**Recommended: local execution with a recorded screen demo.** It is the most reliable option
for this app because SQLite persistence, local uploads and the in-process scheduler are
predictable on one machine. Use a clean environment, file email mode and mock AI for a
fully repeatable demonstration.

PythonAnywhere and Render can host Flask, but deployment must account for this app's
single-process scheduler, SQLite storage and uploaded-resume persistence. Render-style
ephemeral storage and service sleep can interrupt the worker or lose SQLite/outbox files.
Do not assume current provider limits; verify official documentation.

- PythonAnywhere help: https://help.pythonanywhere.com/
- Render docs: https://docs.render.com/
- Render SQLite discussion: https://render.com/docs/disks
- Flask deployment docs: https://flask.palletsprojects.com/en/stable/deploying/

## Submission checklist

Include:

- Source tree: `app/`, `tests/`, `schema.sql`, `config.py`, `run.py`, `requirements.txt`
- `.env.example`, `README.md`, `STEP9_FINAL_REPORT.md`
- Templates, static assets and prompts
- Fake/sample CV files only

Exclude:

- `.env`
- `.venv/` or `venv/`
- `instance/smarthire.db`, SQLite WAL/SHM files
- `instance/uploads/resumes/`
- `instance/outbox/`
- Real resumes, API keys and email passwords
- `__pycache__/` and editor settings

Recommended Git tag: `step9-final` after all final tests and documentation are reviewed.
Do not commit or push until the owner approves.

## 10-minute viva demonstration

1. **0:00–1:00** — Start in mock AI and file email mode; explain architecture.
2. **1:00–2:00** — Log in as applicant `sara.malik@example.com`; browse jobs.
3. **2:00–3:30** — Submit a fake PDF/DOCX resume and show the application page/refresh state.
4. **3:30–5:00** — Log in as recruiter `noman.tariq@example.com`; show ranked list, filters and details.
5. **5:00–6:00** — Make Shortlist/Hold/Reject decisions and explain AI is advisory.
6. **6:00–7:00** — Generate interview questions and show resume feedback.
7. **7:00–8:30** — Open Dashboard and export CSV/PDF.
8. **8:30–9:30** — Show file-email outbox and the test/daily-summary CLI commands.
9. **9:30–10:00** — Summarize SQLite, CSRF, ownership, scheduler and testing fallback.

Fallback: use demo accounts and mock AI; use file email; use a pre-seeded database.
If internet, AI quota or SMTP is unavailable, no live provider result is required.

## Likely viva answers

- **Architecture:** Flask application factory, blueprints, services, repositories and SQLite.
- **Authentication:** Werkzeug salted hashes, role session, inactivity expiry and CSRF.
- **Authorisation:** Blueprint role guards plus repository ownership checks.
- **CSRF:** Global middleware validates a session token on all non-safe requests.
- **Upload safety:** Extension, signature, ZIP/index limits, size, UUID names and direct downloads.
- **Prompt injection:** Delimited user prompts, marker neutralisation and strict output validation.
- **AI fallback:** Retries, timeout/budget limits, providers and mock/offline modes.
- **SQLite:** Simple relational storage with foreign keys and no ORM complexity; suitable for one-process demo.
- **Scheduler:** APScheduler BackgroundScheduler, starts once and only with email/scheduler enabled.
- **Ownership:** Recruiter job checks and applicant application checks return 404 for missing/foreign data.
- **Testing:** unittest, temporary databases/files, fake AI/SMTP and a 592-test baseline before Step 9 header work.
