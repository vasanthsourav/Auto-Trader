#!/usr/bin/env python3
"""Fail if anything that looks like a real secret is in the tree.

Run before every commit and in CI:  python3 ops/scan_secrets.py [paths...]

Why it exists: an open-source audit of this project found, by hand, a committed
database password and session/encryption keys in a config file, and a broker
streaming session hardcoded in the frontend. Nothing caught them automatically.

It reports file:line and a MASKED preview — never the secret itself.
Allow a deliberate placeholder with an inline marker:  # scan-secrets: ignore
"""
from __future__ import annotations

import os
import re
import sys

SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "dist", "__pycache__", ".pytest_cache",
             "logs", "data"}
SKIP_FILES = {"package-lock.json", "Cargo.lock", "01-schema.sql", "test_scan_secrets.py"}
TEXT_EXT = {".py", ".ts", ".tsx", ".js", ".mjs", ".json", ".yaml", ".yml", ".env", ".sh", ".md",
            ".toml", ".ini", ".cfg", ".conf", ".txt", ".html", ".sql", ".example", ""}

RULES: list[tuple[str, re.Pattern[str]]] = [
    ("private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("Anthropic key", re.compile(r"sk-ant-[A-Za-z0-9_\-]{20,}")),
    ("OpenAI key", re.compile(r"sk-(?:proj-)?[A-Za-z0-9]{32,}")),
    ("AWS access key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("GitHub token", re.compile(r"gh[pousr]_[A-Za-z0-9]{30,}")),
    ("Telegram bot token", re.compile(r"\b\d{8,10}:[A-Za-z0-9_\-]{35}\b")),
    ("JWT", re.compile(r"eyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}")),
    ("URL with password", re.compile(r"\b[a-z][a-z0-9+.\-]*://[^\s:/@'\"]+:([^\s@/'\"$<{]{4,})@")),
    # key/secret/password/token assigned a literal (YAML, JSON, env, code)
    ("credential assignment", re.compile(
        r"""(?ix)\b([a-z0-9_\-]*(?:password|passwd|secret|api[_-]?key|apikey|token|session(?:_?id)?|appid|encryption[_-]?key))\b
            ["']?\s*[:=]\s*["']([^"'\s$<{}][^"'\s]{7,})["']""")),
    ("credential env line", re.compile(
        r"""(?im)^\s*(?:export\s+)?([A-Z0-9_]*(?:PASSWORD|PWD|SECRET|_KEY|TOKEN))\s*=\s*([^\s#"'$]{8,})""")),
]
PLACEHOLDER = re.compile(r"(?i)(example|placeholder|changeme|your[-_]|xxx+|\*{3,}|<[^>]+>|dummy|test|sample|redact|devtoken|none|null|true|false|^\.{3}|^pass(word)?$|^pwd$|^secret$|replace)")
ENV_LIKE_EXT = {".env", ".sh", ".example", ".ini", ".cfg", ".conf", ""}
CODE_VALUE = re.compile(r"^[A-Za-z_][\w.]*\(|^os\.|^str\(|^\w+\[")


def _mask(s: str) -> str:
    return s[:3] + "…" + f"({len(s)} chars)"


def scan_file(path: str) -> list[str]:
    hits = []
    base = os.path.basename(path)
    env_like = os.path.splitext(path)[1] in ENV_LIKE_EXT or base.startswith(".env") or base.endswith(".env")
    try:
        with open(path, encoding="utf-8", errors="ignore") as fh:
            for no, line in enumerate(fh, 1):
                if "scan-secrets: ignore" in line:
                    continue
                for name, rx in RULES:
                    if name == "credential env line" and not env_like:
                        continue
                    for m in rx.finditer(line):
                        val = m.group(m.lastindex or 0)
                        if PLACEHOLDER.search(val) or CODE_VALUE.search(val):
                            continue
                        hits.append(f"{path}:{no}: {name}: {_mask(val)}")
    except OSError:
        pass
    return hits


def walk(roots: list[str]):
    for root in roots:
        if os.path.isfile(root):
            if os.path.basename(root) not in SKIP_FILES:
                yield root
            continue
        for d, dirs, files in os.walk(root):
            dirs[:] = [x for x in dirs if x not in SKIP_DIRS]
            for f in files:
                if f in SKIP_FILES:
                    continue
                if os.path.splitext(f)[1] in TEXT_EXT or f.startswith(".env"):
                    yield os.path.join(d, f)


def main(argv: list[str]) -> int:
    hits = [h for p in walk(argv or ["."]) for h in scan_file(p)]
    for h in hits:
        print(h)
    print(f"scan-secrets: {len(hits)} finding(s)")
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
