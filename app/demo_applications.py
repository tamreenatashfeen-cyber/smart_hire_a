"""flask --app run seed-demo-applications

Adds about 8 demo applications (with parsed resumes, match results and small PDF resume files)
to the demo recruiter's first open job, so the review pages have something to show. Safe to run
twice: an applicant who already has an application for that job is skipped. It only creates new
rows for the demo applicants it makes itself; nothing else is read or changed. No new dependency:
the PDFs are written by hand below."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import click
from flask import current_app
from flask.cli import with_appcontext
from werkzeug.security import generate_password_hash

from app.cli import DEMO_PASSWORD, DEMO_RECRUITER_EMAIL
from app.repositories import applications, review, users


def _skills(*names):
    return list(names)


# name, email, status, processing_status, days ago, score, years, skills, missing, strengths, explanation
# education, experience, projects. Scores cover all three bands (70+, 40-69, below 40).
DEMO_APPLICANTS = [
    dict(name="Hira Siddiqui", email="demo.hira@example.com", status="shortlisted", proc="done",
         days=7, score=91, years=2.0,
         skills=["Python", "Flask", "SQL", "Git", "HTML"], missing=[],
         strengths=["Built and deployed a Flask app with SQL, matching the core stack.",
                    "Two years of internship experience with Git workflows."],
         why="The resume shows every required skill and two years of relevant experience.",
         education=[("BS Computer Science", "NUST", "2020-2024")],
         experience=[("Backend Intern", "Techlogix", "2023-2025", "Built REST endpoints in Flask and wrote SQL reports.")],
         projects=[("Campus Events Portal", "Flask and SQLite app used by 300 students.")]),
    dict(name="Usman Raza", email="demo.usman@example.com", status="pending", proc="done",
         days=6, score=76, years=1.5,
         skills=["Python", "Flask", "Git", "JavaScript"], missing=["SQL"],
         strengths=["Solid Python and Flask project work.", "Uses Git for team projects."],
         why="Most required skills are present. SQL is not shown on the resume.",
         education=[("BS Software Engineering", "FAST", "2019-2023")],
         experience=[("Junior Developer", "Devsinc", "2023-2024", "Maintained Flask services and fixed reported bugs.")],
         projects=[("Inventory Tracker", "Small Flask app with a REST API.")]),
    dict(name="Fatima Noor", email="demo.fatima@example.com", status="on_hold", proc="done",
         days=5, score=63, years=1.0,
         skills=["Python", "SQL", "Excel"], missing=["Flask", "Git"],
         strengths=["Strong SQL and data cleaning experience."],
         why="Python and SQL match, but there is no web framework or Git experience.",
         education=[("BS Data Science", "LUMS", "2020-2024")],
         experience=[("Data Analyst Intern", "Jazz", "2024", "Cleaned data with Python and wrote SQL queries.")],
         projects=[("Sales Dashboard", "Excel and Python reporting for a retail dataset.")]),
    dict(name="Zain Abbas", email="demo.zain@example.com", status="pending", proc="done",
         days=4, score=52, years=0.5,
         skills=["Python", "HTML", "CSS"], missing=["Flask", "SQL", "Git"],
         strengths=["Basic Python and front-end skills."],
         why="Some overlap in Python, but most required skills are not shown.",
         education=[("BS Computer Science", "COMSATS", "2021-2025")],
         experience=[],
         projects=[("Portfolio Site", "Static personal website in HTML and CSS.")]),
    dict(name="Mariam Javed", email="demo.mariam@example.com", status="rejected", proc="done",
         days=3, score=34, years=0.0,
         skills=["Photoshop", "Illustrator"], missing=["Python", "Flask", "SQL", "Git"],
         strengths=[],
         why="The resume is about graphic design and shows none of the required skills.",
         education=[("BA Design", "NCA", "2019-2023")],
         experience=[("Designer", "Studio North", "2023-2025", "Created brand graphics and posters.")],
         projects=[]),
    dict(name="Daniel Foster", email="demo.daniel@example.com", status="pending", proc="done",
         days=2, score=22, years=3.0,
         skills=["Cooking", "Customer service"], missing=["Python", "Flask", "SQL", "Git"],
         strengths=["Three years of customer-facing work."],
         why="Experience is in a different field and no required skills are shown.",
         education=[("Diploma in Culinary Arts", "City College", "2018-2020")],
         experience=[("Line Cook", "Harbour Grill", "2021-2024", "Ran a busy kitchen station.")],
         projects=[]),
    dict(name="Omar Sheikh", email="demo.omar@example.com", status="pending", proc="queued",
         days=1, score=None),
    dict(name="Lena Park", email="demo.lena@example.com", status="pending", proc="failed",
         days=0, score=None),
]


def _tiny_pdf(lines):
    """A one-page text PDF built by hand (no dependency), enough to download and open."""
    ops = [b"BT /F1 12 Tf 14 TL 72 720 Td"]
    for line in lines:
        text = line.encode("latin-1", "replace").replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")
        ops.append(b"(" + text + b") Tj T*")
    ops.append(b"ET")
    content = b"\n".join(ops)
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref_at = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    for offset in offsets:
        out += b"%010d 00000 n \n" % offset
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref_at)
    return bytes(out)


def _resume_lines(person):
    lines = [person["name"], "Demo resume created by flask seed-demo-applications."]
    if person.get("skills"):
        lines.append("Skills: " + ", ".join(person["skills"]))
    for degree, school, years in person.get("education", []):
        lines.append(f"Education: {degree}, {school} ({years})")
    for title, company, period, summary in person.get("experience", []):
        lines.append(f"{title} at {company} ({period}): {summary}")
    return lines


def _write_pdf(folder, person):
    """Write the resume PDF under a random name. 'xb' never overwrites an existing file."""
    name = uuid4().hex + ".pdf"
    with open(Path(folder) / name, "xb") as handle:
        handle.write(_tiny_pdf(_resume_lines(person)))
    return name


def _rows(person, applicant_name):
    if person["proc"] != "done":
        return None, None
    dumps = lambda value: json.dumps(value, ensure_ascii=False)  # noqa: E731
    parsed = {
        "full_name": applicant_name, "contact": person["email"],
        "skills": dumps(person["skills"]),
        "education": dumps([dict(degree=d, institution=i, years=y) for d, i, y in person["education"]]),
        "experience": dumps([dict(title=t, company=c, period=p, summary=s) for t, c, p, s in person["experience"]]),
        "experience_years": person["years"],
        "projects": dumps([dict(name=n, summary=s) for n, s in person["projects"]]),
        "ai_provider": "mock",
    }
    match = {
        "match_score": person["score"], "strengths": dumps(person["strengths"]),
        "missing_skills": dumps(person["missing"]), "explanation": person["why"],
        "ai_provider": "mock",
    }
    return parsed, match


@click.command("seed-demo-applications")
@click.option("--dashboard", is_flag=True,
              help="Also add extra demo jobs (one closed) with applicants, so the dashboard charts have data.")
@with_appcontext
def seed_demo_applications_command(dashboard):
    """Add demo applications to the demo recruiter's first open job."""
    recruiter = users.get_by_email(DEMO_RECRUITER_EMAIL)
    if recruiter is None:
        raise click.ClickException("Demo recruiter not found. Run: flask --app run seed-demo")
    job_id = review.first_open_job_id(recruiter["user_id"])
    if job_id is None:
        raise click.ClickException("The demo recruiter has no open job. Run: flask --app run seed-demo")

    folder = Path(current_app.config["UPLOAD_FOLDER"])
    folder.mkdir(parents=True, exist_ok=True)
    password_hash = generate_password_hash(DEMO_PASSWORD)
    now = datetime.now(timezone.utc)
    added = 0
    for person in DEMO_APPLICANTS:
        user = users.get_by_email(person["email"])
        user_id = user["user_id"] if user else users.create(person["name"], person["email"], password_hash, "Applicant")
        if applications.get_for_applicant_job(job_id, user_id):
            continue  # already seeded (or the account applied for real): leave it alone

        stored_name = _write_pdf(folder, person)
        parsed, match = _rows(person, person["name"])
        try:
            review.create_demo_application(
                job_id, user_id, stored_name, person["name"].replace(" ", "_") + "_CV.pdf",
                "\n".join(_resume_lines(person)), person["status"], person["proc"],
                (now - timedelta(days=person["days"])).strftime("%Y-%m-%d %H:%M:%S"),
                parsed, match,
            )
        except Exception:
            try:
                (folder / stored_name).unlink(missing_ok=True)
            except OSError:
                pass
            raise
        added += 1
    click.echo(f"Added {added} demo application(s) to job #{job_id} for {DEMO_RECRUITER_EMAIL}.")
    click.echo("Open it from My Jobs > View applicants. Running this command again adds nothing.")
    if dashboard:
        _seed_dashboard_demo(recruiter["user_id"], folder, password_hash, now)

# --- extra demo data for the recruiter dashboard (step 8): flask seed-demo-applications --dashboard --------

def _p(name, email, status, proc, days, score, years, skills):
    """A compact demo applicant; the fields the resume builders need are filled in with plain text."""
    return dict(name=name, email=email, status=status, proc=proc, days=days, score=score, years=years,
                skills=skills, missing=[], strengths=["Relevant skills for this job."] if score else [],
                why="Demo analysis for the dashboard charts.", education=[("BS Computer Science", "Demo University", "2020-2024")],
                experience=[], projects=[])


# title, description, required skills, min experience, status, applicants. Different counts, scores and
# skills per job; "Python" is spelled in two ways on purpose (the skills chart merges them).
DASHBOARD_JOBS = [
    ("Data Analyst Intern", "Clean data, build reports and dashboards for the placement office.",
     "Python, SQL, Excel", 0, "open", [
         _p("Hira Siddiqui", "demo.hira@example.com", "shortlisted", "done", 9, 88, 2.0, ["Python", "SQL", "Excel", "Power BI"]),
         _p("Sana Iqbal", "demo.sana@example.com", "shortlisted", "done", 8, 81, 1.0, ["python", "SQL", "Tableau"]),
         _p("Bilal Ahmed", "demo.bilal@example.com", "pending", "done", 7, 67, 0.5, ["SQL", "Excel"]),
         _p("Ayesha Khan", "demo.ayesha@example.com", "on_hold", "done", 6, 58, 0.0, ["Excel", "Word"]),
         _p("Hamza Ali", "demo.hamza@example.com", "pending", "done", 5, 45, 1.0, ["Excel", "SQL", "Python"]),
         _p("Nida Farooq", "demo.nida@example.com", "rejected", "done", 4, 18, 0.0, ["Typing"]),
         _p("Taha Malik", "demo.taha@example.com", "pending", "queued", 1, None, None, []),
     ]),
    ("Frontend Developer", "Build responsive pages with HTML, CSS and JavaScript.",
     "HTML, CSS, JavaScript, React", 1, "open", [
         _p("Zara Hussain", "demo.zara@example.com", "shortlisted", "done", 6, 94, 3.0, ["HTML", "CSS", "JavaScript", "React"]),
         _p("Ibrahim Qureshi", "demo.ibrahim@example.com", "pending", "done", 5, 73, 1.5, ["HTML", "css", "JavaScript"]),
         _p("Maha Tariq", "demo.maha@example.com", "pending", "done", 3, 39, 0.5, ["HTML", "Figma"]),
         _p("Rayyan Shah", "demo.rayyan@example.com", "pending", "failed", 2, None, None, []),
     ]),
    ("Graphic Designer (Contract)", "Short contract: posters and social media graphics.",
     "Photoshop, Illustrator", 0, "closed", [
         _p("Mariam Javed", "demo.mariam@example.com", "shortlisted", "done", 20, 79, 2.0, ["Photoshop", "Illustrator", "Figma"]),
         _p("Eman Zafar", "demo.eman@example.com", "rejected", "done", 19, 31, 0.0, ["Canva"]),
         _p("Omar Sheikh", "demo.omar@example.com", "pending", "done", 18, 62, 1.0, ["photoshop", "InDesign"]),
     ]),
]


def _seed_dashboard_demo(recruiter_id, folder, password_hash, now):
    """Create the extra demo jobs (found by title, so a second run reuses them) and add each demo
    applicant that has no application yet. Only rows for the demo recruiter and demo.* accounts."""
    from app.repositories import demo_jobs

    added = 0
    for title, description, required, min_experience, status, people in DASHBOARD_JOBS:
        job_id = demo_jobs.find_job_id(recruiter_id, title)
        if job_id is None:
            created = (now - timedelta(days=30)).strftime("%Y-%m-%d %H:%M:%S")
            closed = (now - timedelta(days=10)).strftime("%Y-%m-%d %H:%M:%S") if status == "closed" else None
            job_id = demo_jobs.create_job(recruiter_id, title, description, required, min_experience,
                                          status, created, closed)
        for person in people:
            user = users.get_by_email(person["email"])
            user_id = user["user_id"] if user else users.create(person["name"], person["email"], password_hash, "Applicant")
            if applications.get_for_applicant_job(job_id, user_id):
                continue
            stored_name = _write_pdf(folder, person)
            parsed, match = _rows(person, person["name"])
            try:
                review.create_demo_application(
                    job_id, user_id, stored_name, person["name"].replace(" ", "_") + "_CV.pdf",
                    "\n".join(_resume_lines(person)), person["status"], person["proc"],
                    (now - timedelta(days=person["days"])).strftime("%Y-%m-%d %H:%M:%S"), parsed, match)
            except Exception:
                try:
                    (folder / stored_name).unlink(missing_ok=True)
                except OSError:
                    pass
                raise
            added += 1
    click.echo(f"Dashboard demo: added {added} application(s) across {len(DASHBOARD_JOBS)} extra jobs "
               f"(one closed). Open Dashboard to see the charts. Running it again adds nothing.")
