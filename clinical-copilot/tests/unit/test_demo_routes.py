"""Unit coverage for synthetic demo route gating."""

from __future__ import annotations

from fastapi import HTTPException
from pytest import MonkeyPatch

from app.config import Settings
from app.main import _require_demo_enabled


def test_demo_routes_disabled_by_default() -> None:
    try:
        _require_demo_enabled()
    except HTTPException as exc:
        assert exc.status_code == 404
        assert exc.detail == "not found"
    else:
        raise AssertionError("demo routes should be disabled by default")


def test_demo_routes_allow_explicit_opt_in(monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.main.get_settings",
        lambda: Settings(enable_demo=True),
    )

    _require_demo_enabled()
