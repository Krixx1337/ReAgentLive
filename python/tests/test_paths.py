"""The data folder: REAGENTLIVE_HOME, else ~/.reagentlive (never LOCALAPPDATA, which packaged apps redirect)."""
import os

from reagentlive import log, paths
from reagentlive.client import capture


def test_the_data_folder_and_what_lives_under_it(monkeypatch, tmp_path):
    monkeypatch.delenv('REAGENTLIVE_HOME', raising=False)
    monkeypatch.delenv('REAGENTLIVE_LOG', raising=False)
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'redirected'))
    assert paths.home() == os.path.join(os.path.expanduser('~'), '.reagentlive')
    monkeypatch.setenv('REAGENTLIVE_HOME', str(tmp_path / 'home'))
    assert log.default_path() == str(tmp_path / 'home' / 'logs' / 'client-v2.jsonl')
    assert capture.default_root() == str(tmp_path / 'home')
    monkeypatch.setenv('REAGENTLIVE_LOG', '')
    assert log.default_path() is None
