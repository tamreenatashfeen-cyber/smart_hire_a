"""Command-line helpers:
    flask --app run init-db
    flask --app run seed-demo   (demo accounts and jobs)
    flask --app run test-ai     (one tiny request to each configured AI provider)
"""
import click
from flask import current_app
from flask.cli import with_appcontext
from werkzeug.security import generate_password_hash

from app import db
from app.repositories import jobs, users
from app.services import ai_client, email_service
from app.utils.skills import join_skills, parse_skills

DEMO_PASSWORD = "SmartHire#2026"
DEMO_USERS = [
    ("Noman Tariq", "noman.tariq@example.com", "Recruiter"),
    ("Ayesha Khan", "ayesha.khan@example.com", "Applicant"),
    ("Bilal Ahmed", "bilal.ahmed@example.com", "Applicant"),
    ("Sara Malik", "sara.malik@example.com", "Applicant"),
    ("Hamza Ali", "hamza.ali@example.com", "Applicant"),
]

DEMO_RECRUITER_EMAIL = "noman.tariq@example.com"

# (title, skills, min years, description, closed?)
DEMO_JOBS = [
    (
        "Junior Python Developer",
        "Python, Flask, SQL, Git", 1,
        "We are looking for a junior developer to join our small web team. "
        "You will build and maintain Flask features, write SQL queries and fix bugs "
        "reported by our users. You will work with senior developers who review "
        "your code and help you grow. Experience with Git and a personal or "
        "university project is enough to apply.",
        False,
    ),
    (
        "Data Analyst Intern",
        "Python, SQL, Excel", 0,
        "Our placement office needs an intern to help turn student and employer "
        "data into clear weekly reports. You will clean data with Python, query it "
        "with SQL and present results in Excel. No prior work experience is needed. "
        "Curiosity and care with numbers matter more.",
        False,
    ),
    (
        "Web Developer Part-time",
        "HTML, CSS, JavaScript", 0,
        "The student society is rebuilding its event website and needs a part-time "
        "web developer. You will turn designs into responsive pages and add small "
        "interactive features. Around 15 hours a week, flexible around classes. "
        "A portfolio of two or three small sites is a great start.",
        False,
    ),
    (
        "QA Intern",
        "Manual Testing, Test Cases, SQL", 0,
        "Join our quality team to test new releases before they reach customers. "
        "You will write clear test cases, run them by hand and report bugs with "
        "steps to reproduce. You will also check data in the database with simple "
        "SQL queries. This role suits someone detail-oriented who enjoys finding "
        "what others miss.",
        False,
    ),
    (
        "Python Developer",
        "Python, Django, REST, Git", 3,
        "We need an experienced Python developer to design and build REST APIs "
        "for our customer platform. You will own features from design to release, "
        "write tests and review teammates' code. At least three years of "
        "professional Django experience is required. You should be comfortable "
        "working with Git in a team.",
        False,
    ),
    (
        "Content Writer",
        "Copywriting, SEO, Editing", 1,
        "This position has been filled. We were looking for a content writer to "
        "produce blog posts and product guides for our website. The role involved "
        "researching topics, writing in a clear and friendly voice and optimising "
        "articles for search. Applications are now closed.",
        True,
    ),
]


@click.command("init-db")
@with_appcontext
def init_db_command():
    """Create missing tables (existing data is kept)."""
    db.init_db()
    click.echo("Database is ready.")


@click.command("seed-demo")
@with_appcontext
def seed_demo_command():
    """Add demo accounts and jobs for local development."""
    pw_hash = generate_password_hash(DEMO_PASSWORD)
    created = 0
    for name, email, role in DEMO_USERS:
        if users.get_by_email(email):
            continue
        users.create(name, email, pw_hash, role)
        created += 1
    click.echo(f"Added {created} demo account(s). Password for all: {DEMO_PASSWORD}")
    for name, email, role in DEMO_USERS:
        click.echo(f"  {role:<9} {email}")

    recruiter = users.get_by_email(DEMO_RECRUITER_EMAIL)
    jobs_created = 0
    for title, skills, years, description, closed in DEMO_JOBS:
        if jobs.title_exists(recruiter["user_id"], title):
            continue
        job_id = jobs.create(
            recruiter["user_id"], title, description,
            join_skills(parse_skills(skills)), years,
        )
        if closed:
            jobs.close(job_id, recruiter["user_id"])
        jobs_created += 1
    click.echo(f"Added {jobs_created} demo job(s) for {DEMO_RECRUITER_EMAIL}.")


@click.command("test-ai")
@with_appcontext
def test_ai_command():
    """Send one tiny prompt to each configured AI provider and report OK or failed.
    Prints model names and short reasons, never a key."""
    settings = ai_client.AISettings.from_config(current_app.config)
    click.echo(f"AI_PROVIDER = {settings.provider}")
    if settings.provider in ai_client.MOCK_PROVIDERS:
        click.echo("The mock provider works offline, so there is nothing to test.")
        return
    if settings.provider == "auto":
        names = list(ai_client.REAL_PROVIDERS)
    elif settings.provider in ai_client.REAL_PROVIDERS:
        names = [settings.provider]
    else:
        raise click.ClickException("AI_PROVIDER must be auto, gemini, groq, mock or mock_fail.")

    any_ok = False
    for name in names:
        result = ai_client.ping(settings, name)
        status = "OK" if result.ok else "failed"
        detail = f"{result.seconds:.1f}s" if result.ok else result.reason
        click.echo(f"  {name:<7} model={result.model:<28} {status} ({detail})")
        any_ok = any_ok or result.ok
    if not any_ok:
        raise click.ClickException("No provider answered. Check the keys in .env and the model names.")


@click.command("send-daily-summary")
@click.option("--hours", default=24, show_default=True, type=click.IntRange(1, 720),
              help="Look back this many hours for new applications.")
@with_appcontext
def send_daily_summary_command(hours):
    """Send the daily summary now (manual trigger for a demo). Ignores EMAIL_AUTO_SEND."""
    result = email_service.send_daily_summaries(since_hours=hours)
    message = f"{result.sent} recruiter(s) emailed (last {hours} hours; {result.recruiters} had new applications)."
    if result.failed:
        message += f" {result.failed} failed: see the email_logs table."
    click.echo(message)
    if current_app.config.get("EMAIL_BACKEND") == "file":
        click.echo(f"EMAIL_BACKEND=file: the emails are files in {current_app.config['MAIL_OUTBOX_FOLDER']}")


@click.command("test-email")
@click.argument("recipient")
@with_appcontext
def test_email_command(recipient):
    """Send one plain test message through the configured backend. Writes no email_logs row."""
    ok, reason = email_service.send_test_email(recipient)
    if not ok:
        raise click.ClickException(reason)
    click.echo(f"OK (EMAIL_BACKEND={current_app.config.get('EMAIL_BACKEND')})")


def init_app(app):
    from app.demo_applications import seed_demo_applications_command  # imports this module, so import late

    app.cli.add_command(seed_demo_applications_command)
    app.cli.add_command(init_db_command)
    app.cli.add_command(seed_demo_command)
    app.cli.add_command(test_ai_command)
    app.cli.add_command(send_daily_summary_command)
    app.cli.add_command(test_email_command)
