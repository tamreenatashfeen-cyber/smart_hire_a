"""Applicant report data and exports for one job or all of a recruiter's jobs.
No Flask request object in here. Per-job filter parsing and queries are shared with the ranked
applicant list; recruiter-wide reports use the same validated status and score filters."""
import csv
import io
import re
import unicodedata
from datetime import datetime, timezone

from app.repositories import applications as applications_repo
from app.repositories import review
from app.services import application_service, review_service
from app.services.analytics_service import band_for, format_average

EXPORT_ROW_CAP = 5000          # most rows a single export contains
REPORT_PREVIEW_LIMIT = 25
NOT_ANALYSED = "Not analysed"
CSV_HEADER = ("Rank", "Name", "Email", "Match score", "Experience (years)", "Status", "Applied date")
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")
_DATE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}")
_SLUG_MAX = 40


def describe_filters(filters):
    """The active filters as short sentences (an empty list when there are none)."""
    parts = []
    if "min_score" in filters:
        parts.append(f"Minimum score: {filters['min_score']}")
    if "skill" in filters:
        parts.append(f"Skill contains: {filters['skill']}")
    if "min_experience" in filters:
        years = filters["min_experience"]
        parts.append(f"Minimum experience: {years:g} year{'s' if years != 1 else ''}")
    if "status" in filters:
        parts.append(f"Status: {review_service.STATUS_LABELS[filters['status']]}")
    return parts


def build_report(job, args, today=None):
    """Everything an export contains. `args` are the request's query parameters, parsed by
    the ranked page's own parse_filters, so an invalid value is ignored exactly as there.
    Order is the page's: analysed by score (best first), then the unanalysed ones."""
    filters, _notes = review_service.parse_filters(args)
    job_id = job["job_id"]
    found = review.list_for_job(job_id, filters, EXPORT_ROW_CAP + 1, 0)
    truncated = len(found) > EXPORT_ROW_CAP
    found = found[:EXPORT_ROW_CAP]
    matching = review.counts_for_job(job_id, filters)["matching"] if truncated else len(found)

    rows, rank = [], 0
    for row in found:
        analysed = bool(row["analysed"])
        if analysed:
            rank += 1  # analysed rows come first, so the running count is the rank
        years = row["experience_years"]
        applied = row["applied_at"]
        rows.append({
            "rank": rank if analysed else None,
            "name": review_service._display_name(row["parsed_name"], row["account_name"]),
            "email": row["account_email"],
            "score": row["match_score"] if analysed else None,
            "years": years if isinstance(years, (int, float)) else None,
            "status": review_service.STATUS_LABELS.get(row["status"], row["status"]),
            "applied": applied[:10] if isinstance(applied, str) and _DATE.match(applied) else "",
        })
    return {
        "job_title": job["title"],
        "generated": today or datetime.now(timezone.utc).date(),
        "filters": describe_filters(filters),
        "rows": rows,
        "truncated": truncated,
        "matching": matching,
        "cap": EXPORT_ROW_CAP,
    }


def build_recruiter_report(recruiter_id, job, args, today=None, row_limit=EXPORT_ROW_CAP):
    """Build a recruiter-scoped report for one job or all of the recruiter's jobs."""
    parsed_filters, notes = review_service.parse_filters(args)
    filters = {
        key: parsed_filters[key]
        for key in ("min_score", "status")
        if key in parsed_filters
    }
    job_id = job["job_id"] if job is not None else None
    stats = applications_repo.recruiter_report_summary(
        recruiter_id,
        job_id,
        filters.get("status"),
        filters.get("min_score"),
    )
    found = applications_repo.list_for_recruiter(
        recruiter_id,
        job_id=job_id,
        status=filters.get("status"),
        sort="score_desc",
        limit=row_limit + 1,
        min_score=filters.get("min_score"),
    )
    matching = stats["applicants"]
    truncated = matching > row_limit
    rows, rank = [], 0
    for row in found[:row_limit]:
        score = row["match_score"] if row["processing_status"] == "done" else None
        if score is not None:
            rank += 1
        applied = row["applied_at"]
        years = row["experience_years"]
        rows.append({
            "rank": rank if score is not None else None,
            "application_id": row["application_id"],
            "job_id": row["job_id"],
            "name": review_service._display_name(row["parsed_name"], row["account_name"]),
            "job_title": row["job_title"],
            "email": row["account_email"],
            "score": score,
            "years": years if isinstance(years, (int, float)) else None,
            "status": review_service.STATUS_LABELS.get(row["status"], row["status"]),
            "status_key": row["status"],
            "processing_status": row["processing_status"],
            "processing_label": application_service.processing_label(row["processing_status"]),
            "applied": applied[:10] if isinstance(applied, str) and _DATE.match(applied) else "",
        })

    descriptions = describe_filters(filters)
    if job is not None:
        descriptions.insert(0, f"Job: {job['title']}")
    filter_args = {}
    if job_id is not None:
        filter_args["job_id"] = str(job_id)
    if "min_score" in filters:
        filter_args["min_score"] = str(filters["min_score"])
    if "status" in filters:
        filter_args["status"] = filters["status"]
    return {
        "job_title": job["title"] if job is not None else "All recruiter jobs",
        "generated": today or datetime.now(timezone.utc).date(),
        "filters": descriptions,
        "filter_notes": notes,
        "rows": rows,
        "truncated": truncated,
        "matching": matching,
        "cap": row_limit,
        "export_cap": EXPORT_ROW_CAP,
        "include_job": job is None,
        "summary": {
            "applicants": matching,
            "analysed": stats["analysed"],
            "average_score": format_average(stats["average_score"]),
            "shortlisted": stats["shortlisted"],
        },
        "job_id": job_id,
        "min_score": filters.get("min_score", ""),
        "status": filters.get("status", ""),
        "status_labels": review_service.STATUS_LABELS,
        "filter_args": filter_args,
    }


def cap_note(report):
    return (f"Note: only the first {report['cap']} of {report['matching']} matching applicants "
            "are included.")


# --- CSV ----------------------------------------------------------------------------------------

def csv_safe(value):
    """Formula-injection guard: a text cell starting with = + - @ tab or CR gets a leading
    single quote so Excel shows it as text. Only text goes through here, never real numbers."""
    text = "" if value is None else str(value)
    return "'" + text if text.startswith(_FORMULA_START) else text


def make_csv(report):
    """UTF-8 with a BOM (so Excel on Windows reads non-ASCII names), CRLF line ends. The csv
    module quotes any comma, quote or line break, so a name stays one cell."""
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\r\n")
    header = list(CSV_HEADER)
    if report.get("include_job"):
        header.insert(2, "Job title")
    writer.writerow(header)
    for row in report["rows"]:
        values = [
            "" if row["rank"] is None else row["rank"],
            csv_safe(row["name"]),
            csv_safe(row["email"]),
            NOT_ANALYSED if row["score"] is None else row["score"],  # real number, not quoted
            "" if row["years"] is None else f"{row['years']:g}",
            csv_safe(row["status"]),
            csv_safe(row["applied"]),
        ]
        if report.get("include_job"):
            values.insert(2, csv_safe(row["job_title"]))
        writer.writerow(values)
    if report["truncated"]:
        writer.writerow([cap_note(report)])
    return buffer.getvalue().encode("utf-8-sig")


# --- file name ----------------------------------------------------------------------------------

def slugify(text):
    """ASCII letters, digits and single hyphens only; at most 40 characters; never empty."""
    ascii_text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_text.lower()).strip("-")[:_SLUG_MAX].strip("-")
    return slug or "job"


def download_filename(report, extension):
    return f"ranked-applicants-{slugify(report['job_title'])}-{report['generated'].isoformat()}.{extension}"
