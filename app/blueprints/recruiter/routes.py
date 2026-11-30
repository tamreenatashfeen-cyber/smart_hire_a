from flask import abort, current_app, flash, g, make_response, redirect, render_template, request, url_for

from app.blueprints.recruiter import bp
from app.services import analytics_service, email_service, export_service, interview_service, job_service, review_service


@bp.route("/dashboard")
def dashboard():
    # Step 8: every number comes from SQL aggregates for the logged-in recruiter's own jobs.
    view = analytics_service.dashboard_data(g.user["user_id"])
    return render_template("recruiter/dashboard.html", view=view)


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


@bp.route("/applicants")
def all_applicants():
    recruiter_id = g.user["user_id"]
    jobs = job_service.list_recruiter_jobs(recruiter_id)
    raw_job_id = (request.args.get("job_id") or "").strip()
    job_id = request.args.get("job_id", type=int)
    if raw_job_id and (
        job_id is None or not any(job["job_id"] == job_id for job in jobs)
    ):
        abort(404)

    view = review_service.all_applicants(recruiter_id, request.args, job_id)
    return render_template("recruiter/all_applicants.html", jobs=jobs, view=view)


def _report_job_or_404(recruiter_id):
    raw_job_id = (request.args.get("job_id") or "").strip()
    if not raw_job_id:
        return None
    try:
        job_id = int(raw_job_id)
    except ValueError:
        abort(404)
    job = job_service.get_owned_job(job_id, recruiter_id)
    if job is None:
        abort(404)
    return job


@bp.route("/reports")
def reports():
    recruiter_id = g.user["user_id"]
    job = _report_job_or_404(recruiter_id)
    report = export_service.build_recruiter_report(
        recruiter_id,
        job,
        request.args,
        row_limit=export_service.REPORT_PREVIEW_LIMIT,
    )
    return render_template(
        "recruiter/reports.html",
        jobs=job_service.list_recruiter_jobs(recruiter_id),
        report=report,
    )


@bp.route("/reports/export.csv")
def reports_export_csv():
    recruiter_id = g.user["user_id"]
    job = _report_job_or_404(recruiter_id)
    report = export_service.build_recruiter_report(recruiter_id, job, request.args)
    return _download(
        export_service.make_csv(report),
        "text/csv; charset=utf-8",
        export_service.download_filename(report, "csv"),
    )


@bp.route("/reports/export.pdf")
def reports_export_pdf():
    recruiter_id = g.user["user_id"]
    job = _report_job_or_404(recruiter_id)
    try:
        from app.services import pdf_report
    except ImportError:
        flash(
            "PDF export is not available on this server (ReportLab is not installed). "
            "The CSV export still works.",
            "warning",
        )
        return redirect(url_for(
            "recruiter.reports",
            job_id=request.args.get("job_id"),
            min_score=request.args.get("min_score"),
            status=request.args.get("status"),
        ))
    report = export_service.build_recruiter_report(recruiter_id, job, request.args)
    return _download(
        pdf_report.build_pdf(report),
        "application/pdf",
        export_service.download_filename(report, "pdf"),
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


# --- reviewing applicants (step 5) ------------------------------------------------------------
# The endpoint names below start with "job_" on purpose: the navbar marks "My Jobs" active for
# every endpoint that starts with "recruiter.job", so it stays active on these pages too.
# A missing application and one on another recruiter's job both give 404.

def _here():
    """This page's own relative URL, sent back in the hidden "next" field of decision forms."""
    return request.full_path.rstrip("?")


@bp.route("/jobs/<int:job_id>/applicants")
def job_applicants(job_id):
    job = _owned_job_or_404(job_id)  # open or closed
    view = review_service.ranked_list(job_id, request.args)
    return render_template("recruiter/job_applicants.html", job=job, view=view, here=_here())


@bp.route("/applications/<int:application_id>")
def job_application_detail(application_id):
    detail = review_service.get_detail(application_id, g.user["user_id"])
    if detail is None:
        abort(404)
    # Step 6: existing interview questions are always shown; a page view never generates any.
    interview = interview_service.card_view(
        application_id, detail["application"]["status"], detail["application"]["processing_status"])
    return render_template("recruiter/application_detail.html", here=_here(), interview=interview, **detail)


@bp.route("/applications/<int:application_id>/interview-questions", methods=["POST"])
def job_interview_questions(application_id):
    """Generate the interview questions (step 6). POST only: a page view or a refresh never calls
    the AI. Owner only (404 otherwise); the service refuses unless the application is shortlisted
    and analysed, and does nothing when questions already exist."""
    outcome = interview_service.generate(current_app.config, application_id, g.user["user_id"])
    if outcome.status == "not_found":
        abort(404)
    flash(outcome.message, outcome.category)
    return redirect(url_for("recruiter.job_application_detail", application_id=application_id)
                    + "#interview-questions")


@bp.route("/applications/<int:application_id>/status", methods=["POST"])
def job_application_status(application_id):
    """The ONLY place an application's status changes (never the AI)."""
    new_status = request.form.get("status", "")
    if new_status not in review_service.DECISIONS:
        abort(400, description="Choose Shortlist, Hold, Reject or Undo.")
    old_status = email_service.status_of(application_id)  # step 7: to tell whether the status changed
    decision = review_service.set_decision(application_id, g.user["user_id"], new_status)
    if decision is None:
        abort(404)

    # Step 7: email the applicant only when the status really changed to shortlisted or rejected
    # (at most once per type). Never raises, so the decision above is always kept.
    email_service.notify_status_changed(
        current_app._get_current_object(), application_id, old_status, decision.status)

    flash(decision.message, "success" if decision.status == "shortlisted" else "info")
    fallback = url_for("recruiter.job_applicants", job_id=decision.job_id)
    return redirect(review_service.safe_return_url(request.form.get("next"), fallback))


# --- exports of the ranked list (step 8) ------------------------------------------------------
# Same owner rule as the page: a missing job and another recruiter's job both give 404, open or
# closed. The same filter parameters as the page; invalid values are ignored the same way.

def _download(body, content_type, filename):
    """A file download with safe headers. `filename` is an ASCII slug made by export_service."""
    response = make_response(body)
    response.headers["Content-Type"] = content_type
    response.headers["Content-Disposition"] = f'attachment; filename="{filename}"'
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


@bp.route("/jobs/<int:job_id>/applicants/export.csv")
def job_export_csv(job_id):
    job = _owned_job_or_404(job_id)
    report = export_service.build_report(job, request.args)
    return _download(export_service.make_csv(report), "text/csv; charset=utf-8",
                     export_service.download_filename(report, "csv"))


@bp.route("/jobs/<int:job_id>/applicants/export.pdf")
def job_export_pdf(job_id):
    job = _owned_job_or_404(job_id)
    try:
        from app.services import pdf_report  # needs ReportLab; the rest of the app does not
    except ImportError:
        flash("PDF export is not available on this server (ReportLab is not installed). "
              "The CSV export still works.", "warning")
        return redirect(url_for("recruiter.job_applicants", job_id=job_id))
    report = export_service.build_report(job, request.args)
    return _download(pdf_report.build_pdf(report), "application/pdf",
                     export_service.download_filename(report, "pdf"))
