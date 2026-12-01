"""Market data defaults to the Samco API alone; arya is opt-in per machine (2026-12-01)."""
from __future__ import annotations

from config.config_loader import load_config


def test_committed_default_is_samco_only(monkeypatch):
    monkeypatch.delenv("ARYA_ENABLED", raising=False)
    assert load_config("dev").arya.enabled is False


def test_env_turns_arya_on_for_this_machine(monkeypatch):
    monkeypatch.setenv("ARYA_ENABLED", "1")
    assert load_config("dev").arya.enabled is True


def test_env_can_force_it_off(monkeypatch):
    monkeypatch.setenv("ARYA_ENABLED", "0")
    assert load_config("dev").arya.enabled is False
