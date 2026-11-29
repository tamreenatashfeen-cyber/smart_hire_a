from flask import abort, current_app, g, send_from_directory

from app.blueprints.resumes import bp
from app.security import login_required
from app.services import application_service


@bp.route("/<int:application_id>/download")
@login_required
def download(application_id):
    # 404 for a missing application and for someone else's: ids cannot be probed.
    row = application_service.get_downloadable(application_id, g.user)
    if row is None:
        abort(404)

    upload_folder = current_app.config["UPLOAD_FOLDER"]
    path = application_service.resolve_resume_file(upload_folder, row["resume_path"])
    if path is None:  # hostile stored value, or the file is gone from disk
        abort(404)

    response = send_from_directory(
        upload_folder,
        path.name,
        as_attachment=True,
        download_name=application_service.download_name(row),
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Cache-Control"] = "private, no-store"  # personal data
    return response
