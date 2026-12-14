"""Exercise control surface installation in disposable directories only."""

from pathlib import Path

import pytest

from MCP_Server import remote_script_install as installer


@pytest.fixture(autouse=True)
def isolated_program_data(monkeypatch, tmp_path):
    monkeypatch.setenv("PROGRAMDATA", str(tmp_path))
    monkeypatch.delenv("ABLETON_MCP_SKIP_SCRIPT_INSTALL", raising=False)


def make_live(tmp_path, edition="Live 9 Suite"):
    live = tmp_path / "Ableton" / edition
    (live / "Program").mkdir(parents=True)
    (live / "Program" / f"Ableton {edition}.exe").touch()
    scripts = live / "Resources" / "MIDI Remote Scripts"
    (scripts / "_Framework").mkdir(parents=True)
    (scripts / "_Framework" / "ControlSurface.pyc").touch()
    return scripts


def test_live9_command_selects_application_not_preferences(tmp_path, capsys):
    scripts = make_live(tmp_path)
    make_live(tmp_path, "Live 12 Suite")
    (tmp_path / "Ableton" / "Live 9.7.7" / "Preferences" / "User Remote Scripts").mkdir(parents=True)
    assert installer.main(["--live9", "--list-targets"]) == 0
    assert capsys.readouterr().out.strip() == str(scripts)
    dest = scripts / "AbletonMCP" / "__init__.py"
    assert not dest.exists()
    assert installer.main(["--live9"]) == 0
    canonical = Path(__file__).resolve().parents[1] / "AbletonMCP_Remote_Script" / "__init__.py"
    assert dest.read_bytes() == canonical.read_bytes()
    assert list(tmp_path.rglob("AbletonMCP")) == [dest.parent]
    [result] = installer.install_remote_script()
    assert result["status"] == "unchanged" and result["backup"] is None


def test_missing_or_ambiguous_live9_requires_explicit_target(tmp_path):
    first = make_live(tmp_path)
    marker = first / "_Framework" / "ControlSurface.pyc"
    marker.unlink()
    assert installer.main([]) == 1
    marker.touch()
    second = make_live(tmp_path, "Live 9 Intro")
    assert installer.main(["--live9"]) == 1
    assert not list(tmp_path.rglob("AbletonMCP"))
    assert installer.main(["--target", str(second)]) == 0
    assert (second / "AbletonMCP" / "__init__.py").exists()
    assert not (first / "AbletonMCP").exists()


def test_backups_are_unique_and_preserve_old_bytecode(tmp_path):
    scripts = make_live(tmp_path)
    folder = scripts / "AbletonMCP"
    folder.mkdir()
    custom = folder / "other.py"
    custom.write_bytes(b"user data")
    dest = folder / "__init__.py"
    dest.write_bytes(b"old version")
    cache = dest.with_suffix(".pyc")
    cache.write_bytes(b"old bytecode")
    [first] = installer.install_remote_script()
    assert first["status"] == "updated"
    assert not cache.exists()
    dest.write_bytes(b"second version")
    [second] = installer.install_remote_script()
    assert first["backup"] != second["backup"]
    assert (Path(first["backup"]) / dest.name).read_bytes() == b"old version"
    assert (Path(first["backup"]) / cache.name).read_bytes() == b"old bytecode"
    assert (Path(second["backup"]) / dest.name).read_bytes() == b"second version"
    assert dest.read_bytes() == installer.bundled_remote_script_init().read_bytes()
    assert custom.read_bytes() == b"user data"


def test_failed_replace_leaves_original_files(tmp_path, monkeypatch):
    scripts = make_live(tmp_path)
    folder = scripts / "AbletonMCP"
    folder.mkdir()
    dest = folder / "__init__.py"
    dest.write_bytes(b"original")
    cache = dest.with_suffix(".pyo")
    cache.write_bytes(b"compiled")
    replace = Path.replace

    def reject_swap(self, target):
        if target == dest:
            raise PermissionError("locked")
        return replace(self, target)

    monkeypatch.setattr(Path, "replace", reject_swap)
    [result] = installer.install_remote_script()
    assert result["status"] == "error"
    assert "locked" in result["detail"]
    assert dest.read_bytes() == b"original"
    assert cache.read_bytes() == b"compiled"
    assert {p for p in folder.iterdir() if p.is_file()} == {dest, cache}


@pytest.mark.parametrize("invalid_root", ["User Remote Scripts", "AbletonMCP"])
def test_reject_incorrect_target(tmp_path, invalid_root):
    target = tmp_path / invalid_root
    assert installer.main(["--target", str(target)]) == 1
    assert not target.exists()
