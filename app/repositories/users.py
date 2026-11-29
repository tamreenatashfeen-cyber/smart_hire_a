import sqlite3

from app.db import get_db


def create(full_name, email, password_hash, role):
    """Insert a user and return the new user_id.
    Raises sqlite3.IntegrityError if the email is already registered."""
    db = get_db()
    cur = db.execute(
        "INSERT INTO users (full_name, email, password_hash, role) VALUES (?, ?, ?, ?)",
        (full_name, email, password_hash, role),
    )
    db.commit()
    return cur.lastrowid


def get_by_id(user_id):
    return get_db().execute(
        "SELECT * FROM users WHERE user_id = ?", (user_id,)
    ).fetchone()


def get_by_email(email):
    return get_db().execute(
        "SELECT * FROM users WHERE email = ?", (email,)
    ).fetchone()


EmailTaken = sqlite3.IntegrityError
