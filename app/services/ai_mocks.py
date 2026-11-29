"""Offline demo output for the two step 6 tasks (interview questions, resume feedback).

Used by ai_client when AI_PROVIDER=mock and the task asks for it (ai_client._call_mock). Like the
step 4 mock this is deterministic and depends on the job and the resume: it is a template
filler, not an AI, and the pages are not told otherwise by the questions themselves.
Both functions return data that passes the same validators as a real reply.
No Flask imports. Imported by ai_client only when needed (this module imports ai_client)."""
import re
import zlib

from app.services.ai_client import _YEARS, _as_skill_list, _has_word

TASKS = ("interview_questions", "resume_feedback")

_BEHAVIORAL_POOL = (
    "Tell us about a time you had to deliver work under a tight deadline. How did you plan it, "
    "and what did you do when something slipped?",
    "Describe a disagreement with a teammate about how to do a task. How did you work it out?",
    "Tell us about a mistake you made in your work or a project. How did you find it, and what "
    "did you change afterwards?",
    "Describe a time you received critical feedback on your work. How did you respond?",
    "Tell us about a time you had to learn something new quickly to finish a task. How did you "
    "go about it?",
    "Describe a time you helped a teammate or a customer who was stuck. What did you do?",
)


def _short(text, limit):
    return " ".join(str(text or "").split())[:limit]


def _unique(items):
    seen, out = set(), []
    for item in items:
        if item.casefold() not in seen:
            seen.add(item.casefold())
            out.append(item)
    return out


def mock_interview_questions(ctx):
    title = _short(ctx.get("job_title"), 80) or "this role"
    required = _unique(_as_skill_list(ctx.get("required_skills")))
    missing = _unique(_as_skill_list(ctx.get("missing_skills")))
    missing_keys = {m.casefold() for m in missing}
    shown = _unique(_as_skill_list(ctx.get("skills")))
    required_keys = {r.casefold() for r in required}
    # Skills the resume claims, the ones the job asks for first.
    shown = ([s for s in shown if s.casefold() in required_keys]
             + [s for s in shown if s.casefold() not in required_keys])
    if not shown:
        shown = [r for r in required if r.casefold() not in missing_keys]
    shown = [_short(s, 40) for s in shown]
    missing = [_short(s, 40) for s in missing]

    resume = ctx.get("resume") if isinstance(ctx.get("resume"), str) else ""
    years_found = [float(m) for m in _YEARS.findall(resume)]
    years = max(years_found) if years_found else None

    generic = [
        f"Walk us through how you would approach your first real task as a {title}. "
        "What would you check before you start?",
        f"How do you make sure your work as a {title} is correct before you hand it over?",
        f"Which part of a {title} role do you expect to be the hardest, and how would you prepare for it?",
        f"Describe the tools and habits you use to keep your work as a {title} organised.",
        f"What would you want to learn in your first month as a {title}, and how would you go about it?",
    ]
    slots = [
        f"Tell us about a project where you used {shown[0]}. What did you build, and what was the "
        "hardest decision?" if len(shown) > 0 else None,
        f"How do you test or debug work that uses {shown[1]}? Give a real example."
        if len(shown) > 1 else (f"What mistakes do beginners often make with {shown[0]}, and how do you avoid them?"
                                if shown else None),
        f"The job asks for {missing[0]}, which your resume does not show. Have you used it, or how "
        "would you learn it?" if len(missing) > 0 else None,
        f"How would you get productive with {missing[1]} in your first weeks?" if len(missing) > 1 else None,
        (f"Your resume mentions about {years:g} years of experience. Which piece of that work are you "
         "proudest of, and why?") if years else None,
    ]
    technical = []
    for index, text in enumerate(slots):
        technical.append(text or generic[index])
    technical = _unique(technical)
    for text in generic:  # only needed if two slots produced the same text
        if len(technical) >= 5:
            break
        if text.casefold() not in {t.casefold() for t in technical}:
            technical.append(text)

    start = zlib.crc32(title.casefold().encode("utf-8")) % len(_BEHAVIORAL_POOL)
    behavioral = [_BEHAVIORAL_POOL[(start + step) % len(_BEHAVIORAL_POOL)] for step in range(3)]
    return {"technical": technical[:5], "behavioral": behavioral}


_SKILLS_LINE = re.compile(r"^\s*skills?\s*:", re.IGNORECASE | re.MULTILINE)
_EVIDENCE = ("project", "built", "developed", "designed", "implemented", "internship", "intern",
             "deployed", "tested", "github")


def mock_resume_feedback(ctx):
    resume = ctx.get("resume") if isinstance(ctx.get("resume"), str) else ""
    required = _unique(_as_skill_list(ctx.get("required_skills")))
    if "missing_skills" in ctx:
        missing = _unique(_as_skill_list(ctx.get("missing_skills")))
    else:
        missing = [s for s in required if not _has_word(resume, s)]
    missing_keys = {m.casefold() for m in missing}
    shown_count = len([s for s in required if s.casefold() not in missing_keys])

    tips = []
    for skill in missing[:3]:
        skill = _short(skill, 40)
        tips.append({
            "title": f"Show {skill} if you have used it",
            "detail": (f"The job asks for {skill}, and your resume does not mention it. If you have really "
                       f"used {skill}, add a line about where, for example in a project. If you have not, "
                       "a small practice project is a good way to start learning it."),
        })
    if not re.search(r"\d", resume):
        tips.append({
            "title": "Add results you can measure",
            "detail": ("Where you can, say how much, how many or how fast, for example the size of a project "
                       "or the number of users. Only use numbers you can back up."),
        })
    if not _SKILLS_LINE.search(resume):
        tips.append({
            "title": "Add a short skills section",
            "detail": ("A short list of the tools you really use makes your resume easier to scan. "
                       "Only list tools you could talk about in an interview."),
        })
    if sum(1 for word in _EVIDENCE if _has_word(resume, word)) < 3:
        tips.append({
            "title": "Describe real work, not only a list",
            "detail": ("Add one or two sentences about a project, internship or course task: what you built, "
                       "which tools you used and what you learned."),
        })
    fallbacks = [
        {"title": "Keep it easy to read",
         "detail": "Use short bullet points and the same layout for every job or project, so a reader finds the key facts quickly."},
        {"title": "Check spelling and layout",
         "detail": "Read the resume once more out loud and fix any typo. Save it as a text-based PDF so it is easy to read."},
        {"title": "Put your strongest work first",
         "detail": "Start each section with the project or job that fits this job best, so it is the first thing a reader sees."},
    ]
    tips = _unique_titles(tips + fallbacks)[:6]

    if required:
        summary = (f"Your resume shows {shown_count} of the {len(required)} skills this job asks for. "
                   "A few small changes can make your real experience easier to see.")
    else:
        summary = ("This job lists no required skills, so the tips below are about how clearly your resume "
                   "shows your real work.")
    return {"summary": summary, "tips": tips}


def _unique_titles(tips):
    seen, out = set(), []
    for tip in tips:
        if tip["title"].casefold() not in seen:
            seen.add(tip["title"].casefold())
            out.append(tip)
    return out


def mock_task(task, ctx):
    """The data for one of TASKS. Raises KeyError for an unknown task (the caller checks)."""
    return {"interview_questions": mock_interview_questions,
            "resume_feedback": mock_resume_feedback}[task](ctx)
