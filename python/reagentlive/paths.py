"""Where ReAgentLive v2 keeps its files: `REAGENTLIVE_HOME`, else `%USERPROFILE%\\.reagentlive\\`.

    <home>/logs/client-v2.jsonl      the per-call log (REAGENTLIVE_LOG overrides it)
    <home>/fixtures/*.capture        the ue tests' captured images (REAGENTLIVE_UE_IMAGE names one)
    <home>/snapshots/*.img, *.json   image snapshots, shared by every client (client/snapshot.py)
    <home>/bin/reagentlive-code-*.exe  the code helper's hash-named copies (code/helper.py)
    <home>/reports/                  reports of scripted runs

Not `%LOCALAPPDATA%`: a packaged app (the Microsoft Store Python, a desktop app) has its writes there
redirected into its own `...\\Packages\\<app>\\LocalCache\\Local\\`, which no other process sees, so a fixture
saved by one tool would be missing for the next. The user's profile folder is not redirected.
"""
from __future__ import annotations

import os


def home() -> str:
    """The data folder (not created here)."""
    return os.environ.get('REAGENTLIVE_HOME') or os.path.join(os.path.expanduser('~'), '.reagentlive')


def under(*parts: str) -> str:
    return os.path.join(home(), *parts)


__all__ = ['home', 'under']
