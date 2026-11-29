from flask import g, redirect, url_for

from app import security
from app.blueprints.main import bp


@bp.route("/")
def index():
    if g.user is not None:
        return redirect(security.home_url(g.user))
    return redirect(url_for("auth.login"))
