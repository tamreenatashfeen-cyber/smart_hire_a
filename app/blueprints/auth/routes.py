from flask import flash, g, redirect, render_template, request, url_for

from app import security
from app.blueprints.auth import bp
from app.services import auth_service


def _already_logged_in():
    if g.user is not None:
        return redirect(security.home_url(g.user))
    return None


@bp.route("/login", methods=["GET", "POST"])
def login():
    if (resp := _already_logged_in()):
        return resp

    next_url = security.safe_next_url(request.values.get("next"))
    error = None
    email = ""
    if request.method == "POST":
        email = request.form.get("email", "")
        user = auth_service.authenticate(email, request.form.get("password", ""))
        if user:
            security.login_user(user)
            return redirect(next_url or security.home_url(user))
        error = "Invalid email or password."
    return render_template(
        "auth/auth.html",
        mode="login",
        form={"email": email},
        errors={},
        login_error=error,
        next_url=next_url,
    ), (401 if error else 200)


@bp.route("/register", methods=["GET", "POST"])
def register():
    if (resp := _already_logged_in()):
        return resp

    if request.method == "POST":
        role = request.form.get("role", "")
    else:  # /register?role=Recruiter pre-selects the role card
        role = request.args.get("role", "")
        role = role if role in auth_service.ROLES else "Applicant"
    form = {
        "full_name": request.form.get("full_name", ""),
        "email": request.form.get("email", ""),
        "role": role,
    }
    errors = {}
    if request.method == "POST":
        user, errors = auth_service.register(
            form["full_name"],
            form["email"],
            request.form.get("password", ""),
            request.form.get("confirm", ""),
            form["role"],
        )
        if user:
            security.login_user(user)
            flash(f"Welcome to SmartHire, {user['full_name']}.", "success")
            return redirect(security.home_url(user))
    return render_template(
        "auth/auth.html", mode="register", form=form, errors=errors, login_error=None, next_url=None
    ), (400 if errors else 200)


@bp.route("/logout", methods=["POST"])
def logout():
    security.logout_user()
    flash("You have been logged out.", "info")
    return redirect(url_for("auth.login"))
