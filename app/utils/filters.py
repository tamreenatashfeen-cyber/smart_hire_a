"""Jinja filters shared by the job and application pages."""
from datetime import datetime

from app.utils.skills import split_skills

_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun",
           "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def experience_label(years):
    """0 -> 'No experience required', 1 -> 'Min 1 yr', 1.5 -> 'Min 1.5 yrs'."""
    try:
        value = float(years or 0)
    except (TypeError, ValueError):
        value = 0.0
    if value <= 0:
        return "No experience required"
    number = f"{value:g}"  # drops a trailing .0
    return f"Min {number} {'yr' if value == 1 else 'yrs'}"


def date_short(value):
    """'2026-11-29 07:02:11' -> '29 Nov 2026'. Empty string for None.

    Built by hand instead of strftime so the output does not depend on the
    server locale or on platform-specific format codes such as %-d.
    """
    if not value:
        return ""
    try:
        parsed = datetime.strptime(str(value)[:10], "%Y-%m-%d")
    except ValueError:
        return ""
    return f"{parsed.day} {_MONTHS[parsed.month - 1]} {parsed.year}"


STRONG_FROM = 70   # 70-100 strong match
PARTIAL_FROM = 40  # 40-69 partial match, below 40 weak

_BAND_LABELS = {"strong": "Strong match", "partial": "Partial match", "weak": "Weak match"}


def score_band(score):
    """Turn a match score into (key, label): 70+ -> ('strong', 'Strong match'),
    40-69 -> ('partial', 'Partial match'), below 40 -> ('weak', 'Weak match').
    An unreadable score counts as weak. Step 5 (the ranked list) reuses this."""
    try:
        value = float(score)
    except (TypeError, ValueError):
        value = 0.0
    if value != value:  # NaN
        value = 0.0
    key = "strong" if value >= STRONG_FROM else "partial" if value >= PARTIAL_FROM else "weak"
    return key, _BAND_LABELS[key]


def init_app(app):
    app.jinja_env.filters["skill_list"] = split_skills
    app.jinja_env.filters["experience_label"] = experience_label
    app.jinja_env.filters["date_short"] = date_short
    app.jinja_env.filters["score_band"] = score_band
