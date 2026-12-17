"""Change Requests feature descriptor (no nav entry; reached through Documents)."""

from __future__ import annotations

from pathlib import Path

from ...core import Feature
from .migrations import MIGRATIONS
from .router import router

feature = Feature(
    name="change_requests",
    router=router,
    nav=None,
    migrations=MIGRATIONS,
    template_dir=Path(__file__).parent / "templates",
)
