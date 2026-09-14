"""v0.6 beat 0: the launchd templates are parseable, wired, and honest.

The plists are templates (__REPO__/__HOME__ are filled by the installer on
the machine — same doctrine as .env: machine values never live in git), so
the tests parse a substituted copy, exactly like the installer produces.
"""
from __future__ import annotations

import plistlib
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]


def _render(svc: str) -> dict:
    raw = (REPO / "deploy" / f"com.jarvis.{svc}.plist").read_text(encoding="utf-8")
    assert "__REPO__" in raw and "__HOME__" in raw, "template slots must survive in git"
    filled = raw.replace("__REPO__", "/tmp/repo").replace("__HOME__", "/tmp/home")
    return plistlib.loads(filled)


@pytest.mark.parametrize("svc,script,port", [
    ("files", "run_files.sh", 8101),
    ("voice", "run_voice.sh", 8100),
])
def test_plist_parses_and_is_wired(svc, script, port):
    p = _render(svc)
    assert p["Label"] == f"com.jarvis.{svc}"
    assert p["RunAtLoad"] is True and p["KeepAlive"] is True
    assert any(script in arg for arg in p["ProgramArguments"])
    assert p["StandardErrorPath"].endswith(f"jarvis-{svc}.err.log")


def test_files_plist_pins_the_boundary_root():
    """The plist re-states JARVIS_FILES_ROOTS explicitly: the boundary must
    not depend on a default drifting between the tab-run and service-run."""
    p = _render("files")
    assert p["EnvironmentVariables"]["JARVIS_FILES_ROOTS"] == "/tmp/home/Documents/Jarvis"


def test_install_script_bootout_then_bootstrap():
    s = (REPO / "scripts" / "install_launchd.sh").read_text(encoding="utf-8")
    assert "bootout" in s and "bootstrap" in s  # idempotent reinstall
    assert s.index("bootout") < s.index("bootstrap")  # and in that order
