"""The data folder: REAGENTLIVE_HOME, else ~/.reagentlive (never LOCALAPPDATA, which packaged apps redirect)."""
import os

import pytest

from reagentlive import log, paths
from reagentlive.client import capture
from reagentlive.client.connection import CallFailed
from reagentlive.code import helper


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


def test_helper_uses_the_checkout_bundle_or_explicit_path(monkeypatch, tmp_path):
    monkeypatch.delenv('REAGENTLIVE_CODE', raising=False)
    checkout = tmp_path / 'public'
    bundled = checkout / 'bin' / helper.EXE
    bundled.parent.mkdir(parents=True)
    bundled.touch()
    monkeypatch.setattr(helper, 'source_checkout', lambda: checkout)
    assert helper.find_helper() == str(bundled)

    monkeypatch.setattr(helper, 'source_checkout', lambda: None)
    monkeypatch.chdir(checkout)
    with pytest.raises(CallFailed, match='REAGENTLIVE_CODE'):
        helper.find_helper()
    monkeypatch.setenv('REAGENTLIVE_CODE', str(bundled))
    assert helper.find_helper() == str(bundled)
    monkeypatch.setenv('REAGENTLIVE_CODE', str(bundled.with_suffix('.missing')))
    with pytest.raises(CallFailed, match='is not a file'):
        helper.find_helper()


def test_helper_prefers_the_private_development_build(monkeypatch, tmp_path):
    monkeypatch.delenv('REAGENTLIVE_CODE', raising=False)
    private = tmp_path / 'reagentlive'
    checkout = private / 'public'
    build_path = 'src/reagentlive/helper'
    native = private / build_path / 'CMakeLists.txt'
    bundled = checkout / 'bin' / helper.EXE
    own = private / 'out/build/release' / build_path / helper.EXE
    host = tmp_path / 'out/build/default' / private.name / build_path / helper.EXE
    unrelated = tmp_path / 'out/build/other' / build_path / helper.EXE
    for path in (native, bundled, own, host, unrelated):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    for path, stamp in ((own, 10), (host, 20), (unrelated, 30)):
        os.utime(path, (stamp, stamp))
    monkeypatch.setattr(helper, 'source_checkout', lambda: checkout)
    assert helper.find_helper() == str(host)
    host.unlink()
    assert helper.find_helper() == str(own)


def test_pyproject_lists_every_python_package():
    import tomllib
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    config = tomllib.loads((root / 'pyproject.toml').read_text(encoding='utf-8'))
    listed = set(config['tool']['setuptools']['packages'])
    actual = {'reagentlive.lua'} | {
        '.'.join(init.parent.relative_to(root / 'python').parts)
        for init in (root / 'python' / 'reagentlive').rglob('__init__.py')
    }
    assert listed == actual
