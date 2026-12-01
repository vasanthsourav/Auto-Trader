"""The secret scanner must catch the kinds of leaks this project actually had.
All values below are made up; they only have the right shape."""
from __future__ import annotations

import importlib.util
import os

_spec = importlib.util.spec_from_file_location(
    "scan_secrets", os.path.join(os.path.dirname(__file__), "..", "scan_secrets.py"))
S = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(S)

FAKE_HEX = "0123456789abcdef" * 2          # 32 hex chars, obviously synthetic


def _scan(tmp_path, name, text):
    p = tmp_path / name
    p.write_text(text)
    return S.scan_file(str(p))


def test_catches_a_yaml_database_password_and_keys(tmp_path):
    hits = _scan(tmp_path, "beta.yaml",
                 f'database:\n  password: "Qw7rT9yU2i"\nauth:\n  session_secret: "{FAKE_HEX}"\n')
    assert len(hits) == 2 and all("Qw7rT9yU2i" not in h for h in hits)   # output is masked


def test_catches_a_hardcoded_streaming_session(tmp_path):
    hits = _scan(tmp_path, "streaming.ts", f"const req = {{ session: '{FAKE_HEX}', appID: '{FAKE_HEX[::-1]}' }}\n")
    assert len(hits) == 2


def test_catches_a_db_url_with_password_and_an_api_key(tmp_path):
    assert _scan(tmp_path, "run.sh", "DSN=mysql://reader:Zx9Vb7Nm@10.0.0.5:3306/q\n")
    assert _scan(tmp_path, "x.py", 'k = "sk-proj-' + "Q" * 40 + '"\n')


def test_env_file_literal_is_caught_but_code_is_not(tmp_path):
    assert _scan(tmp_path, "settings.env", "LLM_GATEWAY_KEY=Ab12Cd34Ef56Gh78\n")
    assert not _scan(tmp_path, "cfg.py", 'TOKEN = os.getenv("ITB_SERVICE_TOKEN")\n')


def test_placeholders_and_ignore_marker_pass(tmp_path):
    assert not _scan(tmp_path, "settings.example.env", "LLM_GATEWAY_KEY=\nDB_PASSWORD=changeme123\n")
    assert not _scan(tmp_path, "a.yaml", 'password: ""  # set DB_PASSWORD\n')
    assert not _scan(tmp_path, "b.md", "mysql://user:password@host/db\n")
    assert not _scan(tmp_path, "c.py", 'x = "Pq8Wr4Lk2Js6"  # scan-secrets: ignore\n')
