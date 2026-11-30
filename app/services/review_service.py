"""Reviewing applicants (step 5): the ranked list with filters, the pool summary, one
application's full analysis, and the recruiter's decision. No Flask request object in here.

Only set_decision() ever changes applications.status. The AI never does."""
import math
import re
from collections import Counter
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

from app.repositories import applications as applications_repo
from app.repositories import review
from app.security import safe_next_url
from app.services import application_service, screening_service
from app.services.job_service import EXPERIENCE_MAX, parse_experience
from app.utils.skills import MAX_SKILL_LENGTH

PAGE_SIZE = 25
TOP_N_FOR_SKILLS = 5

STATUSES = ("pending", "shortlisted", "on_hold", "rejected")
DECISIONS = ("shortlisted", "on_hold", "rejected", "pending")  # pending = undo
STATUS_LABELS = {"pending": "Pending", "shortlisted": "Shortlisted",
                 "on_hold": "On Hold", "rejected": "Rejected"}
DECISION_MESSAGES = {
    "shortlisted": "{name} was shortlisted.",
    "on_hold": "{name} was put on hold.",
    "rejected": "{name} was rejected.",
    "pending": "{name} was moved back to Pending.",
}

_WHOLE_NUMBER = re.compile(r"^[0-9]{1,3}$")
_PAGE_NUMBER = re.compile(r"^[0-9]{1,6}$")


# --- filters ------------------------------------------------------------------------------------

def parse_filters(args):
    """Validate the GET parameters. Returns (filters, notes): `filters` holds only the valid,
    active ones; `notes` has one visible sentence for every value that was ignored.
    A bad value never raises. A minimum of 0 means "no minimum", so it is not a filter."""
    filters, notes = {}, []

    raw = (args.get("min_score") or "").strip()
    if raw:
        if _WHOLE_NUMBER.match(raw) and int(raw) <= 100:
            if int(raw) > 0:
                filters["min_score"] = int(raw)
        else:
            notes.append("Minimum score must be a whole number from 0 to 100, so it was ignored.")

    skill = " ".join((args.get("skill") or "").split())
    if skill:
        if len(skill) > MAX_SKILL_LENGTH:
            notes.append(f"The skill filter can be at most {MAX_SKILL_LENGTH} characters, so it was ignored.")
        else:
            filters["skill"] = skill

    raw = (args.get("min_experience") or "").strip()
    if raw:
        years, error = parse_experience(raw)
        if error:
            notes.append(f"Minimum experience must be a number of years from 0 to {EXPERIENCE_MAX}, "
                         "so it was ignored.")
        elif years > 0:
            filters["min_experience"] = years

    raw = (args.get("status") or "").strip()
    if raw:
        if raw in STATUSES:
            filters["status"] = raw
        else:
            notes.append("That status is not one of Pending, Shortlisted, On Hold or Rejected, "
                         "so it was ignored.")
    return filters, notes


def _url_args(filters):
    """The filters as URL parameters (used for the pagination links and the form values)."""
    args = {}
    if "min_score" in filters:
        args["min_score"] = str(filters["min_score"])
    if "skill" in filters:
        args["skill"] = filters["skill"]
    if "min_experience" in filters:
        args["min_experience"] = f"{filters['min_experience']:g}"
    if "status" in filters:
        args["status"] = filters["status"]
    return args


def _page_number(args):
    raw = (args.get("page") or "").strip()
    return int(raw) if _PAGE_NUMBER.match(raw) and int(raw) >= 1 else 1


# --- the ranked list ----------------------------------------------------------------------------

def _display_name(parsed_name, account_name):
    return (parsed_name or "").strip() or account_name


def ranked_list(job_id, args):
    """Everything the ranked-list page shows. The caller has already checked that the job
    belongs to the recruiter. Three queries in total, whatever the page size: counts, one page
    of rows, and the skills of the top applicants."""
    filters, notes = parse_filters(args)
    counts = review.counts_for_job(job_id, filters)
    matching = counts["matching"]
    pages = max(1, math.ceil(matching / PAGE_SIZE))
    page = min(_page_number(args), pages)
    offset = (page - 1) * PAGE_SIZE

    rows = []
    for index, row in enumerate(review.list_for_job(job_id, filters, PAGE_SIZE, offset)):
        analysed = bool(row["analysed"])
        years = row["experience_years"]
        rows.append({
            "application_id": row["application_id"],
            "name": _display_name(row["parsed_name"], row["account_name"]),
            "analysed": analysed,
            # Analysed rows come first, so their position in the whole list is their rank.
            "rank": offset + index + 1 if analysed else None,
            "score": row["match_score"] if analysed else None,
            "years": years if isinstance(years, (int, float)) else None,
            "status": row["status"],
            "processing_status": row["processing_status"],
            "processing_label": application_service.processing_label(row["processing_status"]),
            "applied_at": row["applied_at"],
        })

    skill_rows = review.top_skills_for_job(job_id, TOP_N_FOR_SKILLS) if counts["total"] else []
    url_args = _url_args(filters)
    return {
        "rows": rows,
        "total": counts["total"],
        "matching": matching,
        "page": page,
        "pages": pages,
        "filters": filters,
        "filter_args": url_args,
        "form": {"min_score": url_args.get("min_score", ""), "skill": url_args.get("skill", ""),
                 "min_experience": url_args.get("min_experience", ""), "status": url_args.get("status", "")},
        "has_filters": bool(filters) or bool(notes),
        "notes": notes,
        "status_labels": STATUS_LABELS,
        "summary": build_summary(counts, skill_rows),
    }


def all_applicants(recruiter_id, args, job_id=None):
    """Paginated recruiter-wide applicant list, scoped to the recruiter's jobs."""
    search = " ".join((args.get("q") or "").split())[:100]
    raw_status = (args.get("status") or "").strip()
    status = raw_status if raw_status in STATUSES else None
    raw_sort = (args.get("sort") or "newest").strip()
    sort = raw_sort if raw_sort in ("newest", "oldest", "score_desc", "score_asc") else "newest"

    total = applications_repo.count_for_recruiter(recruiter_id, job_id, status, search)
    pages = max(1, math.ceil(total / PAGE_SIZE))
    page = min(_page_number(args), pages)
    offset = (page - 1) * PAGE_SIZE

    rows = []
    for row in applications_repo.list_for_recruiter(
        recruiter_id, job_id, status, search, sort, PAGE_SIZE, offset
    ):
        score = row["match_score"] if row["processing_status"] == "done" else None
        rows.append({
            "application_id": row["application_id"],
            "job_id": row["job_id"],
            "job_title": row["job_title"],
            "name": _display_name(row["parsed_name"], row["account_name"]),
            "score": score,
            "status": row["status"],
            "processing_status": row["processing_status"],
            "processing_label": application_service.processing_label(row["processing_status"]),
            "applied_at": row["applied_at"],
        })

    filter_args = {"sort": sort}
    if job_id is not None:
        filter_args["job_id"] = str(job_id)
    if search:
        filter_args["q"] = search
    if status:
        filter_args["status"] = status
    return {
        "rows": rows,
        "total": total,
        "page": page,
        "pages": pages,
        "filters": {"job_id": job_id, "q": search, "status": status, "sort": sort},
        "filter_args": filter_args,
        "status_labels": STATUS_LABELS,
    }


def common_skills(skill_rows, show=4):
    """Skills (case-insensitive) that appear in at least two of the given applicants, most
    common first. Needs two or more applicants, otherwise there is nothing to compare."""
    if len(skill_rows) < 2:
        return []
    seen_in, spelling = Counter(), {}
    for row in skill_rows:
        names = {}
        for name in screening_service.stored_strings(row["skills"]):
            names.setdefault(name.casefold(), name)
        for key, name in names.items():
            seen_in[key] += 1
            spelling.setdefault(key, name)
    shared = [(key, n) for key, n in seen_in.items() if n >= 2]
    shared.sort(key=lambda item: (-item[1], item[0]))
    return [spelling[key] for key, _ in shared[:show]]


def build_summary(counts, skill_rows):
    """2-3 plain sentences CALCULATED from the data. No AI is involved. None when the job
    has no applicants (the page shows an empty state instead)."""
    total, analysed = counts["total"], counts["analysed"]
    if not total:
        return None
    first = f"{total} applicant{'s' if total != 1 else ''} so far, {analysed} analysed."
    if analysed:
        first += f" The average match score is {int(counts['average_score'] + 0.5)} out of 100."
    else:
        first += " There is no average score yet."
    parts = [first]
    shared = common_skills(skill_rows)
    if shared:
        parts.append(f"Skills shared by several of the top {len(skill_rows)} applicants: {', '.join(shared)}.")
    shortlisted = counts["shortlisted"]
    parts.append(f"{shortlisted} shortlisted so far." if shortlisted else "No one is shortlisted yet.")
    return " ".join(parts)


# --- one application ----------------------------------------------------------------------------

def get_detail(application_id, recruiter_id):
    """The full analysis page data, or None when the application is missing or its job is
    someone else's (the route answers 404 for both)."""
    row = review.get_detail(application_id, recruiter_id)
    if row is None:
        return None
    # Defensive parsing is shared with the applicant page: corrupt stored JSON shows as empty.
    result = screening_service.result_view_from_row(row) if row["processing_status"] == "done" else None
    return {
        "application": {
            "application_id": row["application_id"],
            "job_id": row["job_id"],
            "job_title": row["job_title"],
            "job_status": row["job_status"],
            "status": row["status"],
            "processing_status": row["processing_status"],
            "applied_at": row["applied_at"],
            "name": _display_name(result["full_name"] if result else "", row["account_name"]),
            "contact": (result["contact"] if result else "") or row["account_email"],
            "download_name": application_service.download_name(row),
        },
        "processing_label": application_service.processing_label(row["processing_status"]),
        "result": result,
        "status_labels": STATUS_LABELS,
    }


# --- the decision -------------------------------------------------------------------------------

@dataclass(frozen=True)
class Decision:
    job_id: int
    name: str
    status: str
    message: str


def set_decision(application_id, recruiter_id, new_status):
    """Apply a recruiter's decision. The caller has checked `new_status` is in DECISIONS.
    Returns a Decision, or None when the application is missing or not theirs.
    Nothing but applications.status changes."""
    if review.update_status(application_id, recruiter_id, new_status) != 1:
        return None
    who = review.identity(application_id, recruiter_id)
    name = who["name"] if who else "The applicant"
    return Decision(
        job_id=who["job_id"] if who else 0,
        name=name,
        status=new_status,
        message=DECISION_MESSAGES[new_status].format(name=name),
    )


def safe_return_url(target, fallback):
    """Where to go after a decision. Only a relative URL under /recruiter/ is accepted: no
    scheme or host, no '//', no backslash, no control characters or spaces, no '..' segments
    (also when percent-encoded). Anything else gives `fallback`."""
    if not isinstance(target, str) or not target:
        return fallback
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in target):
        return fallback
    if safe_next_url(target) is None:
        return fallback
    path = urlsplit(target).path
    if not path.startswith("/recruiter/") or ".." in unquote(path).split("/"):
        return fallback
    return target
