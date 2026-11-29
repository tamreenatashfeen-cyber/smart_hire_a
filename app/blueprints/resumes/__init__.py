from flask import Blueprint

# Resume downloads are shared by applicants (their own file) and recruiters
# (files for their own jobs), so they cannot live in the role-locked
# `applicant` or `recruiter` blueprints. This one has no blanket role guard;
# the route requires a login and checks ownership itself.
bp = Blueprint("resumes", __name__, url_prefix="/resumes")

from app.blueprints.resumes import routes  # noqa: E402,F401
