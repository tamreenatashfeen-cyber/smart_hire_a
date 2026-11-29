"""Jinja filters shared by the job pages."""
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


def init_app(app):
    app.jinja_env.filters["skill_list"] = split_skills
    app.jinja_env.filters["experience_label"] = experience_label
    app.jinja_env.filters["date_short"] = date_short
