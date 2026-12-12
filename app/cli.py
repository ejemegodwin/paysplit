"""Small interactive administration commands. Run migrations before use."""
import getpass
import sys

from sqlalchemy import func, select

from app.core.database import SessionLocal
from app.core.security import hash_password
from app.models import AdminUser


def create_admin() -> None:
    email = input("Admin email: ").strip().lower()
    first_name = input("First name: ").strip()
    last_name = input("Last name: ").strip()
    password = getpass.getpass("Password (12+ characters): ")
    confirmation = getpass.getpass("Confirm password: ")
    if not email or not first_name or not last_name:
        raise SystemExit("Email and names are required")
    if len(password) < 12 or password != confirmation:
        raise SystemExit("Passwords must match and contain at least 12 characters")
    with SessionLocal() as db:
        if db.scalar(select(AdminUser.id).where(func.lower(AdminUser.email) == email)):
            raise SystemExit("An admin account already uses that email")
        db.add(AdminUser(email=email, first_name=first_name, last_name=last_name, hashed_password=hash_password(password)))
        db.commit()
    print("Admin account created.")


if __name__ == "__main__":
    if sys.argv[1:] != ["create-admin"]:
        raise SystemExit("Usage: python -m app.cli create-admin")
    create_admin()
