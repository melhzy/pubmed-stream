"""Registry edits must preserve existing vaults and refuse unsafe writes."""

import json
import subprocess

import pytest

from pubmed_stream import cli, obsidian


@pytest.fixture
def setup_vault(tmp_path, monkeypatch):
    vault = tmp_path / "kg_test with spaces & β"
    vault.mkdir()
    (vault / "PubMed Stream.md").write_text("# Study\n", encoding="utf-8")
    config = tmp_path / "obsidian.json"
    original = {"vaults": {"existing": {"path": str(tmp_path / "other"), "ts": 1, "open": True}},
                "other-setting": {"keep": True}}
    config.write_text(json.dumps(original), encoding="utf-8")
    monkeypatch.setattr(obsidian, "_require_obsidian_closed", lambda: None)
    monkeypatch.setattr(obsidian, "config_path", lambda: config)
    return vault, config, original


def test_registration_preserves_registry_and_is_idempotent(setup_vault):
    vault, config, original = setup_vault
    before = config.read_bytes()
    backup = obsidian.register_vault(vault, config)
    assert backup.read_bytes() == before
    after = json.loads(config.read_text(encoding="utf-8"))
    assert after["other-setting"] == original["other-setting"]
    assert after["vaults"]["existing"] == original["vaults"]["existing"]
    additions = set(after["vaults"] ) - {"existing"}
    assert len(additions) == 1
    key = additions.pop()
    assert len(key) == 16 and int(key, 16) >= 0
    assert after["vaults"][key]["path"] == str(vault.resolve())
    assert after["vaults"][key]["ts"] > 0
    assert obsidian.register_vault(vault / ".." / vault.name, config) is None
    assert len(list(config.parent.glob("*.bak"))) == 1


@pytest.mark.parametrize("contents", ['bad json', '[]', '{}', '{"vaults": []}',
                                      '{"vaults": {"a": {"path": 42}}}'])
def test_invalid_registry_is_not_overwritten(setup_vault, contents):
    vault, config, _ = setup_vault
    config.write_text(contents)
    with pytest.raises(ValueError, match="registry"):
        obsidian.register_vault(vault, config)
    assert config.read_text() == contents
    assert not list(config.parent.glob("*.bak"))


def test_missing_registry_and_wrong_folder(setup_vault):
    vault, config, _ = setup_vault
    with pytest.raises(ValueError, match="Start Obsidian once"):
        obsidian.register_vault(vault, config.parent / "missing.json")
    (vault / "PubMed Stream.md").unlink()
    with pytest.raises(ValueError, match="no PubMed Stream.md"):
        obsidian.register_vault(vault, config)


@pytest.mark.parametrize("message", ["Quit Obsidian", "Could not check whether Obsidian is closed"])
def test_refused_process_check_does_not_touch_registry(setup_vault, monkeypatch, message):
    vault, config, _ = setup_vault
    before = config.read_bytes()

    def refuse():
        raise ValueError(message)

    monkeypatch.setattr(obsidian, "_require_obsidian_closed", refuse)
    opened, result = obsidian.open_vault(vault, config, register=True)
    assert not opened and message in result
    assert config.read_bytes() == before
    assert not list(config.parent.glob("*.bak"))


def test_concurrent_registry_change_is_preserved(setup_vault, monkeypatch):
    vault, config, _ = setup_vault
    calls = []

    def check():
        calls.append(True)
        if len(calls) == 2:
            config.write_text('{"vaults": {}, "new-setting": true}', encoding="utf-8")

    monkeypatch.setattr(obsidian, "_require_obsidian_closed", check)
    with pytest.raises(ValueError, match="changed during registration"):
        obsidian.register_vault(vault, config)
    assert json.loads(config.read_text(encoding="utf-8"))["new-setting"] is True
    assert not list(config.parent.glob(".pubmed-stream-*"))


def test_failed_replace_keeps_original_and_backup(setup_vault, monkeypatch):
    vault, config, _ = setup_vault
    before = config.read_bytes()

    def refuse(*args):
        raise PermissionError("registry is read-only")

    monkeypatch.setattr(obsidian.os, "replace", refuse)
    opened, message = obsidian.open_vault(vault, config, register=True)
    assert not opened and "read-only" in message
    assert config.read_bytes() == before
    assert next(config.parent.glob("*.bak")).read_bytes() == before
    assert not list(config.parent.glob(".pubmed-stream-*"))


def test_launch_false_never_registers(setup_vault):
    vault, config, _ = setup_vault
    before = config.read_bytes()
    opened, _ = obsidian.open_vault(vault, config, launch=False, register=True)
    assert not opened and config.read_bytes() == before
    assert not list(config.parent.glob("*.bak"))


def test_cli_registers_then_launches_and_handles_launcher_failure(setup_vault, monkeypatch, capsys):
    vault, config, _ = setup_vault
    commands = []

    def launch(command, **kwargs):
        assert vault.resolve() in obsidian.known_vaults(config)
        commands.append(command)

    monkeypatch.setattr(obsidian.sys, "platform", "darwin")
    monkeypatch.setattr(obsidian.subprocess, "run", launch)
    monkeypatch.chdir(vault.parent)
    monkeypatch.setattr("sys.argv", ["pubmed-stream", "open", "--register"])
    assert cli.main() == 0
    assert "Registry backup:" in capsys.readouterr().out
    assert commands == [["open", obsidian.open_uri(vault)]]
    assert "%26" in commands[0][1] and "%CE%B2" in commands[0][1]

    def fail(command, **kwargs):
        raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(obsidian.subprocess, "run", fail)
    assert cli.main() == 1
    assert "Could not start Obsidian" in capsys.readouterr().err


@pytest.mark.parametrize("platform,returncode,stdout,expected", [
    ("darwin", 0, "123\n", "Quit Obsidian"),
    ("linux", 1, "", None),
    ("linux", 2, "", "Could not check"),
    ("win32", 0, '"Obsidian.exe","123"', "Quit Obsidian"),
    ("win32", 0, "No tasks are running", None),
    ("win32", 1, "", "Could not check"),
])
def test_process_check(platform, returncode, stdout, expected, monkeypatch):
    monkeypatch.setattr(obsidian.sys, "platform", platform)
    monkeypatch.setattr(obsidian.subprocess, "run", lambda *a, **k:
                        subprocess.CompletedProcess(a[0], returncode, stdout, ""))
    if expected:
        with pytest.raises(ValueError, match=expected):
            obsidian._require_obsidian_closed()
    else:
        obsidian._require_obsidian_closed()


def test_unavailable_process_checker(monkeypatch):
    def unavailable(*args, **kwargs):
        raise FileNotFoundError("pgrep")

    monkeypatch.setattr(obsidian.subprocess, "run", unavailable)
    with pytest.raises(ValueError, match="Could not check"):
        obsidian._require_obsidian_closed()
