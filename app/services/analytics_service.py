"""Dashboard figures (step 8). Shapes the SQL aggregates from app/repositories/analytics.py
into plain numbers and labels for the template. No Flask request object in here, no markup:
the template escapes every label."""
import json
from collections import Counter
from decimal import ROUND_HALF_UP, Decimal

from app.repositories import analytics

TOP_JOBS = 10
TOP_SKILLS = 8
HIGH_MIN = 70      # 70-100 high
MEDIUM_MIN = 40    # 40-69 medium, 0-39 low

BANDS = {
    "high": {"label": "High", "range": "70-100", "icon": "\u25b2"},
    "medium": {"label": "Medium", "range": "40-69", "icon": "\u25c6"},
    "low": {"label": "Low", "range": "0-39", "icon": "\u25bc"},
}


def band_for(score):
    """The score band as a dict: key, label (text), range and a decorative icon. Used by the
    dashboard chart and by the PDF export so both name the bands the same way."""
    key = "high" if score >= HIGH_MIN else "medium" if score >= MEDIUM_MIN else "low"
    return {"key": key, **BANDS[key]}


def _percent(value, biggest):
    """Bar length 0-100. A non-zero value always gets a visible sliver; no division by zero."""
    if not value or not biggest:
        return 0
    return round(max(value / biggest * 100, 2.0), 1)


def format_average(value):
    """One decimal, rounded half up (72.25 -> '72.3'); '-' when there is nothing to average."""
    if value is None:
        return "-"
    return str(Decimal(str(value)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


# --- skills -------------------------------------------------------------------------------------

def skill_list(raw):
    """The skills in stored JSON text as trimmed non-empty strings. Missing, empty, corrupt
    or wrongly-shaped JSON gives []. Never raises."""
    if not isinstance(raw, str) or not raw.strip():
        return []
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return []
    if not isinstance(data, list):
        return []
    skills = []
    for item in data:
        if isinstance(item, str):
            text = " ".join(item.split())
            if text:
                skills.append(text)
    return skills


def count_skills(rows, top=TOP_SKILLS):
    """Most common skills: [(label, count), ...]. Each skill counts once per applicant (even
    across several applications or repeated in one list). 'Python', ' python ' and 'PYTHON'
    are one skill; the label is its most common original spelling (ties: alphabetical)."""
    per_applicant = {}
    for row in rows:
        seen = per_applicant.setdefault(row["applicant_id"], {})
        for text in skill_list(row["skills"]):
            seen.setdefault(text.lower(), set()).add(text)
    counts, spellings = Counter(), {}
    for seen in per_applicant.values():
        for key, texts in seen.items():
            counts[key] += 1
            spellings.setdefault(key, Counter()).update(texts)
    ordered = sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:top]
    result = []
    for key, count in ordered:
        label = sorted(spellings[key].items(), key=lambda item: (-item[1], item[0]))[0][0]
        result.append((label, count))
    return result


# --- the dashboard ------------------------------------------------------------------------------

def dashboard_data(recruiter_id):
    totals = analytics.totals(recruiter_id)
    job_rows = analytics.applications_per_job(recruiter_id, TOP_JOBS)
    skills = count_skills(analytics.skill_rows(recruiter_id))
    buckets = {row["bucket"]: row["n"] for row in analytics.score_buckets(recruiter_id)}
    distribution_counts = {
        row["bucket"]: row["n"] for row in analytics.score_distribution(recruiter_id)
    }
    status_counts = {
        row["status"]: row["n"] for row in analytics.application_status_counts(recruiter_id)
    }

    biggest = max((row["applications"] for row in job_rows), default=0)
    jobs_chart = {
        "rows": [{"job_id": row["job_id"], "title": row["title"], "closed": row["status"] != "open",
                  "count": row["applications"], "pct": _percent(row["applications"], biggest)}
                 for row in job_rows],
        "shown": len(job_rows),
        "total_jobs": totals["total_jobs"],
        "has_data": totals["applications"] > 0,
    }

    top_count = skills[0][1] if skills else 0
    skills_chart = {
        "rows": [{"label": label, "count": count, "pct": _percent(count, top_count)}
                 for label, count in skills],
        "has_data": bool(skills),
    }

    biggest_bucket = max(buckets.values(), default=0)
    score_rows = []
    for index in range(10):
        low = index * 10
        high = 100 if index == 9 else low + 9
        count = buckets.get(index, 0)
        score_rows.append({"label": f"{low}-{high}", "count": count,
                           "pct": _percent(count, biggest_bucket), "band": band_for(low)})
    distribution_ranges = (
        ("0-20", 0), ("21-40", 1), ("41-60", 2), ("61-80", 3), ("81-100", 4)
    )
    biggest_distribution_bucket = max(distribution_counts.values(), default=0)
    distribution_rows = [
        {
            "label": label,
            "count": distribution_counts.get(bucket, 0),
            "pct": _percent(distribution_counts.get(bucket, 0), biggest_distribution_bucket),
            "peak": bool(distribution_counts.get(bucket, 0))
            and distribution_counts.get(bucket, 0) == biggest_distribution_bucket,
        }
        for label, bucket in distribution_ranges
    ]
    scores_chart = {"rows": score_rows, "has_data": totals["analysed"] > 0,
                    "analysed": totals["analysed"], "bands": [band_for(s) for s in (70, 40, 0)],
                    "distribution": distribution_rows}

    status_definitions = (
        ("pending", "Applied", "#1B74B0"),
        ("shortlisted", "Shortlisted", "#1A7F46"),
        ("on_hold", "On Hold", "#D9A404"),
        ("rejected", "Rejected", "#C62A47"),
    )
    status_rows = []
    stops = []
    status_total = int(totals["applications"])
    current_stop = 0.0
    for db_status, label, color in status_definitions:
        count = int(status_counts.get(db_status, 0))
        key = "applied" if db_status == "pending" else db_status
        status_rows.append({"key": key, "label": label, "count": count})
        if status_total and count:
            next_stop = current_stop + count * 100 / status_total
            stops.append(f"{color} {current_stop:.2f}% {next_stop:.2f}%")
            current_stop = next_stop
    status_chart = {
        "total": status_total,
        "rows": status_rows,
        "gradient": (
            f"conic-gradient({', '.join(stops)})"
            if stops else "conic-gradient(#D9E2E2 0% 100%)"
        ),
    }
    shortlisted_pct = round(totals["shortlisted"] * 100 / status_total) if status_total else 0
    recent_rows = []
    for row in analytics.recent_applications(recruiter_id):
        key = "applied" if row["status"] == "pending" else row["status"]
        recent_rows.append({
            "application_id": row["application_id"],
            "applicant_name": row["applicant_name"],
            "job_title": row["job_title"],
            "match_score": row["match_score"],
            "key": key,
            "label": dict((db_status, label) for db_status, label, _ in status_definitions)[row["status"]],
        })

    return {
        "has_jobs": totals["total_jobs"] > 0,
        "has_applications": totals["applications"] > 0,
        "kpis": [
            {"key": "open_jobs", "label": "Active jobs", "value": str(totals["open_jobs"]),
             "hint": f"{totals['total_jobs']} in total"},
            {"key": "applications", "label": "Applications", "value": str(totals["applications"]),
             "hint": "Across all your jobs"},
            {"key": "average_score", "label": "Average match score",
             "value": format_average(totals["average_score"]),
             "hint": "AI generated"},
            {"key": "shortlisted", "label": "Shortlisted", "value": str(totals["shortlisted"]),
             "hint": f"{shortlisted_pct}% of applications"},
        ],
        "jobs_chart": jobs_chart,
        "skills_chart": skills_chart,
        "scores_chart": scores_chart,
        "status_chart": status_chart,
        "recent_applications": recent_rows,
    }
