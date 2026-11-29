from flask import abort, current_app, flash, g, redirect, render_template, request, url_for

from app.blueprints.recruiter import bp
from app.services import job_service


@bp.route("/dashboard")
def dashboard():
    job_count = job_service.count_recruiter_jobs(g.user["user_id"])
    return render_template("recruiter/dashboard.html", job_count=job_count)


# --- job management (FR-02) -------------------------------------------------
# A job that is missing or belongs to another recruiter gives 404, never 403,
# so the existence of other recruiters' jobs is not revealed.

def _owned_job_or_404(job_id):
    job = job_service.get_owned_job(job_id, g.user["user_id"])
    if job is None:
        abort(404)
    return job


def _form_values():
    return {
        "title": request.form.get("title", ""),
        "description": request.form.get("description", ""),
        "required_skills": request.form.get("required_skills", ""),
        "min_experience": request.form.get("min_experience", ""),
    }


@bp.route("/jobs")
def jobs():
    return render_template(
        "recruiter/jobs.html", jobs=job_service.list_recruiter_jobs(g.user["user_id"])
    )


@bp.route("/jobs/new", methods=["GET", "POST"])
def job_new():
    form = {"title": "", "description": "", "required_skills": "", "min_experience": "0"}
    errors = {}
    if request.method == "POST":
        form = _form_values()
        clean, errors = job_service.validate_job_form(form)
        if not errors:
            job_service.create_job(g.user["user_id"], clean)
            flash("Job posted.", "success")
            return redirect(url_for("recruiter.jobs"))
    return render_template(
        "recruiter/job_form.html", mode="new", job=None, form=form, errors=errors
    ), (400 if errors else 200)


@bp.route("/jobs/<int:job_id>/edit", methods=["GET", "POST"])
def job_edit(job_id):
    job = _owned_job_or_404(job_id)
    if job["status"] != "open":
        flash("Closed jobs can't be edited.", "warning")
        return redirect(url_for("recruiter.jobs"))

    form = {
        "title": job["title"],
        "description": job["description"],
        "required_skills": job["required_skills"],
        "min_experience": f"{job['min_experience']:g}",
    }
    errors = {}
    if request.method == "POST":
        form = _form_values()
        clean, errors = job_service.validate_job_form(form)
        if not errors:
            if job_service.update_job(job_id, g.user["user_id"], clean):
                flash("Changes saved.", "success")
            else:  # closed by another tab between the check above and the save
                flash("Closed jobs can't be edited.", "warning")
            return redirect(url_for("recruiter.jobs"))
    return render_template(
        "recruiter/job_form.html", mode="edit", job=job, form=form, errors=errors
    ), (400 if errors else 200)


@bp.route("/jobs/<int:job_id>/close", methods=["GET", "POST"])
def job_close(job_id):
    job = _owned_job_or_404(job_id)
    if job["status"] != "open":
        flash("This job is already closed.", "info")
        return redirect(url_for("recruiter.jobs"))
    if request.method == "POST":
        if job_service.close_job(job_id, g.user["user_id"]):
            flash("Job closed.", "success")
        else:
            flash("This job is already closed.", "info")
        return redirect(url_for("recruiter.jobs"))
    return render_template("recruiter/job_close.html", job=job)


@bp.route("/jobs/<int:job_id>/delete", methods=["GET", "POST"])
def job_delete(job_id):
    job = _owned_job_or_404(job_id)
    if request.method == "POST":
        job_service.delete_job(job_id, g.user["user_id"], current_app.config["UPLOAD_FOLDER"])
        flash("Job deleted.", "success")
        return redirect(url_for("recruiter.jobs"))
    return render_template(
        "recruiter/job_delete.html", job=job, application_count=job_service.application_count(job_id)
    )
