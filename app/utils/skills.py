"""Helpers for the comma-separated skills list stored on a job.

Later steps reuse these for ranking filters, so they are plain functions
with no Flask or database dependency.
"""
import re

MAX_SKILLS = 30
MAX_SKILL_LENGTH = 40

# Commas, semicolons and line breaks all separate skills.
_SEPARATORS = re.compile(r"[,;\r\n]+")


def parse_skills(text):
    """Turn free text into a clean list of skills.

    Trims, collapses inner spaces, drops empty entries and removes
    duplicates ignoring case (the first spelling wins). Limits on the number
    and length of skills are checked by the caller, not here.
    """
    skills = []
    seen = set()
    for part in _SEPARATORS.split(text or ""):
        skill = " ".join(part.split())
        if not skill:
            continue
        key = skill.casefold()
        if key in seen:
            continue
        seen.add(key)
        skills.append(skill)
    return skills


def split_skills(stored):
    """Turn the stored value ("Python, Flask, SQL") back into a list."""
    return [part.strip() for part in (stored or "").split(",") if part.strip()]


def join_skills(skills):
    """Inverse of split_skills, used when saving."""
    return ", ".join(skills)
