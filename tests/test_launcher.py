"""The Windows entry point.

The packaged .exe cannot be built or run on this machine, so the logic that
would break a player's install — where data is written, which port is used, what
happens when things are already running — is pinned here instead.
"""

from __future__ import annotations

import socket
import sys
from pathlib import Path

from spiritvale import launcher


def test_data_lives_next_to_the_source_when_not_frozen():
    root = launcher._bundled_root()
    assert (root / "pyproject.toml").exists()


def test_data_lives_next_to_the_exe_when_frozen(monkeypatch, tmp_path):
    """PyInstaller wipes its unpack dir on exit — the database must not live there.

    Getting this wrong loses every gear record the player entered, silently,
    every time they close the window.
    """
    fake_exe = tmp_path / "SpiritValeSubstat.exe"
    fake_exe.write_bytes(b"")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(fake_exe))

    assert launcher._bundled_root() == tmp_path


def test_prepare_environment_creates_the_data_dir_and_points_the_db_at_it(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(launcher, "_bundled_root", lambda: tmp_path)
    for key in ("SVSUB_DATABASE_URL", "SVSUB_CLASS_WEIGHTS_PATH"):
        monkeypatch.delenv(key, raising=False)

    launcher._prepare_environment()

    assert (tmp_path / "data").is_dir()
    import os

    assert str(tmp_path / "data" / "spiritvale.db") in os.environ["SVSUB_DATABASE_URL"]


def test_prepare_environment_does_not_clobber_an_existing_weight_file(
    monkeypatch, tmp_path
):
    """A player who tuned their weights must keep them across upgrades."""
    monkeypatch.setattr(launcher, "_bundled_root", lambda: tmp_path)
    monkeypatch.delenv("SVSUB_CLASS_WEIGHTS_PATH", raising=False)
    data = tmp_path / "data"
    data.mkdir()
    tuned = data / "class_weights.yaml"
    tuned.write_text("version: 99  # my edits\n", encoding="utf-8")

    launcher._prepare_environment()

    assert "my edits" in tuned.read_text(encoding="utf-8")


def test_pick_port_returns_the_preferred_port_when_free():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        free = probe.getsockname()[1]
    assert launcher._pick_port(free) == free


def test_pick_port_steps_past_a_port_already_in_use():
    """Two copies open at once must not fight over 8770."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as taken:
        taken.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        taken.bind(("127.0.0.1", 0))
        taken.listen(1)
        busy = taken.getsockname()[1]

        chosen = launcher._pick_port(busy)
        assert chosen != busy
        assert busy < chosen <= busy + 20


def test_launcher_reports_failures_instead_of_vanishing(monkeypatch, capsys):
    """A black window that flashes and closes tells the player nothing."""
    monkeypatch.setattr(
        launcher, "_prepare_environment", lambda: (_ for _ in ()).throw(RuntimeError("boom"))
    )
    monkeypatch.setattr("builtins.input", lambda *_: "")

    assert launcher.main() == 1
    out = capsys.readouterr().out
    assert "啟動失敗" in out
    assert "boom" in out


def test_web_ui_file_is_present_for_packaging():
    """The spec copies this into the bundle; if it moves, the exe serves a 404."""
    index = Path(launcher.__file__).resolve().parent / "web" / "index.html"
    assert index.exists()
    assert "SpiritVale" in index.read_text(encoding="utf-8")
