from flask import (abort, current_app, flash, g, make_response, redirect,
                   render_template, request, url_for)

from app.blueprints.applicant import bp
from app.services import email_service
from app.services import (application_service, feedback_service, job_service,
                          processing_service, resume_parser, screening_service)
from app.utils.validators import UploadError


@bp.route("/jobs")
def jobs():
    open_jobs, q = job_service.search_open_jobs(request.args.get("q"))
    requested_job_id = request.args.get("job_id", type=int)
    selected_job = next(
        (job for job in open_jobs if job["job_id"] == requested_job_id), None
    )
    if selected_job is None and open_jobs:
        selected_job = open_jobs[0]

    application = None
    refreshing = False
    if selected_job is not None:
        application_row = next(
            (
                row for row in application_service.list_for_applicant(g.user["user_id"])
                if row["job_id"] == selected_job["job_id"]
            ),
            None,
        )
        if application_row is not None:
            application = dict(application_row)
            state = processing_service.analysis_state(
                application["processing_status"],
                application["applied_at"],
                current_app.config["AI_QUEUE_STALE_MINUTES"],
            )
            result = None
            feedback = None
            if state == "done":
                result = screening_service.load_result_view(
                    application["application_id"], g.user["user_id"]
                )
                if result is not None:
                    feedback = feedback_service.card_view(application["application_id"])
            application.update(
                analysis_state=state,
                result=result,
                score=result["score"] if result else None,
                matched_skills=result["strengths"] if result else [],
                missing_skills=result["missing_skills"] if result else [],
                resume_feedback=feedback,
            )
            refreshing = state == "working"

    html = render_template(
        "applicant/jobs.html",
        jobs=open_jobs,
        q=q,
        selected_job=selected_job,
        application=application,
        max_mb=current_app.config["MAX_UPLOAD_MB"],
        refreshing=refreshing,
    )
    return _with_refresh(html, refreshing)


def _render_job_page(job, error=None, status=200):
    """The job detail page, with the apply form or the 'already applied'
    notice. Used by the detail route and by failed apply attempts."""
    existing = application_service.find_existing(job["job_id"], g.user["user_id"])
    return render_template(
        "applicant/job_detail.html",
        job=job,
        existing_application=existing,
        apply_error=error,
        max_mb=current_app.config["MAX_UPLOAD_MB"],
    ), status


@bp.route("/jobs/<int:job_id>")
def job_detail(job_id):
    job = job_service.get_open_job(job_id)
    if job is None:  # closed and missing jobs look the same to applicants
        abort(404)
    return _render_job_page(job)


@bp.route("/jobs/<int:job_id>/apply", methods=["POST"])
def apply(job_id):
    job = job_service.get_open_job(job_id)
    if job is None:
        abort(404)

    upload = request.files.get("resume")
    max_bytes = current_app.config["MAX_UPLOAD_MB"] * 1024 * 1024
    try:
        result = application_service.submit_application(
            job_id,
            g.user["user_id"],
            upload.filename if upload else "",
            upload.stream if upload else None,
            current_app.config["UPLOAD_FOLDER"],
            max_bytes,
        )
    except application_service.AlreadyAppliedError:
        # 409: the request is fine but conflicts with an existing application.
        return _render_job_page(job, "You have already applied to this job.", 409)
    except application_service.JobUnavailableError:
        abort(404)  # closed or deleted while the file was uploading
    except (UploadError, resume_parser.ResumeParseError) as exc:
        # Every file problem is a 400 with the message shown on the job page.
        return _render_job_page(job, exc.message, 400)
    except Exception:
        # Logged without the file or its text; the stored file was already removed.
        current_app.logger.exception("Applying to job %s failed", job_id)
        return _render_job_page(
            job, "We couldn't save your application. Please try again in a moment.", 500
        )

    # The application is committed, so the analysis can start now (step 4). It runs in
    # the background and never raises; the applicant is redirected as in step 3.
    processing_service.start(current_app._get_current_object(), result.application_id)
    # Step 7: "received" email. Never raises, never blocks the redirect.
    email_service.notify_application_received(current_app._get_current_object(), result.application_id)

    flash("Application submitted", "success")
    if result.truncated:
        flash("Your resume is very long, so only the first part will be used.", "info")
    return redirect(url_for("applicant.jobs", job_id=job_id))


def _with_refresh(html, refresh):
    """Wrap rendered HTML in a response. While the analysis runs the browser reloads the page
    by itself (a plain Refresh header, no JavaScript)."""
    response = make_response(html)
    if refresh:
        response.headers["Refresh"] = str(processing_service.REFRESH_SECONDS)
    return response


@bp.route("/applications")
def applications():
    rows = application_service.list_for_applicant(g.user["user_id"])
    stale = current_app.config["AI_QUEUE_STALE_MINUTES"]
    refresh = any(
        processing_service.analysis_state(r["processing_status"], r["applied_at"], stale) == "working"
        for r in rows
    )
    html = render_template(
        "applicant/applications.html",
        applications=rows,
        processing_label=application_service.processing_label,
        refreshing=refresh,
    )
    return _with_refresh(html, refresh)


@bp.route("/applications/<int:application_id>")
def application_detail(application_id):
    application = application_service.get_for_applicant(application_id, g.user["user_id"])
    if application is None:  # missing or someone else's: same answer
        abort(404)
    state = processing_service.analysis_state(
        application["processing_status"], application["applied_at"],
        current_app.config["AI_QUEUE_STALE_MINUTES"],
    )
    result = None
    feedback = None
    if state == "done":
        result = screening_service.load_result_view(application_id, g.user["user_id"])
        feedback = feedback_service.card_view(application_id)  # step 6: shown only when done
    html = render_template(
        "applicant/application_detail.html",
        application=application,
        processing_label=application_service.processing_label(application["processing_status"]),
        state=state,
        result=result,
        feedback=feedback,
        refreshing=state == "working",
    )
    return _with_refresh(html, state == "working")


@bp.route("/applications/<int:application_id>/reprocess", methods=["POST"])
def reprocess(application_id):
    """"Try again": allowed for the owner when the analysis failed or has waited too long."""
    outcome = processing_service.request_reprocess(
        current_app._get_current_object(), application_id, g.user["user_id"]
    )
    if outcome is processing_service.ReprocessOutcome.NOT_FOUND:
        abort(404)  # missing or someone else's: same answer
    if outcome is processing_service.ReprocessOutcome.STARTED:
        flash("We're analysing your resume again.", "info")
    else:
        flash("This application can't be analysed again right now.", "info")
    return redirect(url_for("applicant.application_detail", application_id=application_id))


@bp.route("/applications/<int:application_id>/feedback", methods=["POST"])
def generate_feedback(application_id):
    """"Generate tips" (step 6): only when the analysis is done and no tips exist yet. Owner only
    (missing or someone else's gives 404). Runs inside the request with the interactive budget."""
    outcome = feedback_service.generate_for_applicant(
        current_app.config, application_id, g.user["user_id"])
    if outcome.status == "not_found":
        abort(404)
    flash(outcome.message, outcome.category)
    return redirect(url_for("applicant.application_detail", application_id=application_id)
                    + "#resume-tips")
