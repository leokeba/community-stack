"""Password checks for the login form and for re-confirming a password while signed in.

Each check counts the attempt before hashing, so a burst of concurrent requests cannot
get past the limit while earlier hashes are still running, and only a few hashes run at
once, so a flood of requests cannot take every core.
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import HTTPException
from starlette.concurrency import run_in_threadpool

from community_stack.admin.common import ANY_USERNAME, LOGIN_IP_LIMIT
from community_stack.admin.store import LOGIN_LIMIT

MAX_CONCURRENT_PASSWORD_CHECKS = 4
# Re-confirming a password is limited per account, wherever the session is used from.
REAUTH_CLIENT = "\0reauth"
REAUTH_LIMIT = LOGIN_LIMIT


class PasswordChecks:
    def __init__(self, auth_store: Any, max_concurrent: int = MAX_CONCURRENT_PASSWORD_CHECKS):
        self.auth_store = auth_store
        self._slots = asyncio.Semaphore(max_concurrent)

    async def _check(
        self, limits: list[tuple[str, str, int]], username: str, password: str
    ) -> list[int] | None:
        """The reserved attempts if the password matched, else None. Raises 429 or 503."""
        # No await between these steps: a free slot is taken before another request runs.
        if self._slots.locked():
            raise HTTPException(status_code=503, detail="The server is busy. Try again shortly.")
        reserved = self.auth_store.reserve_attempts(limits)
        if reserved is None:
            raise HTTPException(status_code=429, detail="Too many attempts. Try again later.")
        async with self._slots:
            matched = await run_in_threadpool(self.auth_store.verify_password, username, password)
        return reserved if matched else None

    async def login(self, client_host: str, username: str, password: str) -> bool:
        limits = [(client_host, username, LOGIN_LIMIT), (client_host, ANY_USERNAME, LOGIN_IP_LIMIT)]
        reserved = await self._check(limits, username, password)
        if reserved is None:
            return False
        self.auth_store.clear_failed_attempts(client_host, username)
        self.auth_store.release_attempts(reserved)
        return True

    async def reauth(self, username: str, password: str) -> bool:
        """Re-confirm the signed-in account's password; raises 429 after too many failures."""
        reserved = await self._check([(REAUTH_CLIENT, username, REAUTH_LIMIT)], username, password)
        if reserved is None:
            return False
        self.auth_store.clear_failed_attempts(REAUTH_CLIENT, username)
        return True
