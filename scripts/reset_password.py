#!/usr/bin/env python3
"""Reset a local account password without SMTP.

Usage (native):
    python scripts/reset_password.py you@example.com

Usage (Docker):
    docker exec -it rolemule python scripts/reset_password.py you@example.com
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import sys
from datetime import datetime, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import bcrypt
from sqlalchemy import delete, select

from models.database import LoginLockout, User
from utils.database import get_session


def _hash_password(password: str, rounds: int = 12) -> str:
    """Hash with bcrypt directly; truncate to the 72-byte bcrypt limit."""
    return bcrypt.hashpw(password.encode("utf-8")[:72], bcrypt.gensalt(rounds=rounds)).decode()


async def _reset(email: str, password: str) -> bool:
    async with get_session() as session:
        result = await session.execute(select(User).where(User.email == email.lower()))
        user = result.scalar_one_or_none()
        if user is None:
            return False
        user.password_hash = _hash_password(password)
        # Durable JWT invalidation (schema v5): writing the DB column from
        # this separate process kills every JWT issued before now, across
        # restarts (the LocalKV marker cannot be reached from here).
        user.tokens_valid_after = datetime.now(timezone.utc)
        # Clear any live login lockout for this email (schema v6).
        await session.execute(
            delete(LoginLockout).where(LoginLockout.email == user.email.lower())
        )
        await session.commit()

        # A password reset must also kill long-lived PATs.
        from utils.personal_access_tokens import revoke_all_user_pats

        await revoke_all_user_pats(session, user.id)
        return True


def main() -> None:
    parser = argparse.ArgumentParser(description="Reset a RoleMule account password.")
    parser.add_argument("email", help="Account email address")
    args = parser.parse_args()

    password = getpass.getpass("New password: ")
    if len(password) < 8:
        raise SystemExit("Password must be at least 8 characters.")
    if password != getpass.getpass("Confirm password: "):
        raise SystemExit("Passwords do not match.")

    if not asyncio.run(_reset(args.email, password)):
        raise SystemExit(f"No account found for {args.email}")
    print(f"Password updated for {args.email}")


if __name__ == "__main__":
    main()
