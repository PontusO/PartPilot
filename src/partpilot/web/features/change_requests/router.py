"""Change Requests routes (added in later tasks); writes are gated to Admin + Purchasing."""

from __future__ import annotations

from fastapi import APIRouter

from ...auth import PURCHASE_ROLES

router = APIRouter(prefix="/change-requests")

WRITE_ROLES = PURCHASE_ROLES
