from __future__ import annotations

import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_expected_source_assets_are_present():
    assert (ROOT / "bin/kindle-postbox").exists()
    assert (ROOT / "bin/ftp-kindle-import").exists()
    assert (ROOT / "bin/install-systemd").exists()
    assert (ROOT / "systemd/kindle-postbox.service").exists()
    assert (ROOT / "systemd/kindle-ftp-import.service").exists()
    assert (ROOT / "config/postbox.env.template").exists()
    assert (ROOT / "config/ftp-kindle.env.template").exists()


def test_python_entrypoints_compile():
    for script in (ROOT / "bin/kindle-postbox", ROOT / "bin/ftp-kindle-import"):
        result = subprocess.run(
            ["python3", "-m", "py_compile", str(script)],
            check=False,
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stderr


def test_live_runtime_payloads_are_not_tracked():
    forbidden_parts = {"devices", "logs", "state", "generated", "__pycache__"}
    result = subprocess.run(
        ["git", "ls-files"],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    paths = [Path(line) for line in result.stdout.splitlines()]

    assert not any(forbidden_parts.intersection(path.parts) for path in paths)


def test_generic_reader_exclusion_and_local_configuration():
    import os
    import runpy
    from unittest.mock import patch

    with patch.dict(os.environ, {"KINDLE_POSTBOX_EXCLUDED_USB_SERIALS": ""}):
        module = runpy.run_path(str(ROOT / "bin/kindle-postbox"))
        excludes = module["is_non_kindle_removable"]
        assert excludes({"model": "USB Card Reader", "serial": "fixture-1"})
        assert not excludes({"model": "Kindle", "serial": "fixture-1"})
    with patch.dict(os.environ, {"KINDLE_POSTBOX_EXCLUDED_USB_SERIALS": "fixture-1"}):
        assert excludes({"model": "USB Card Reader", "serial": "fixture-1"})
        assert not excludes({"model": "USB Card Reader", "serial": "fixture-2"})


def test_document_export_title_and_heading_are_configurable():
    import os
    import runpy
    from unittest.mock import patch

    with patch.dict(os.environ, {
        "KINDLE_POSTBOX_TOMO_TITLE": "Fixture Title",
        "KINDLE_POSTBOX_TOMO_START_HEADING": "## Start",
    }):
        module = runpy.run_path(str(ROOT / "bin/kindle-postbox"))
        result = module["markdown_to_kindle_text"](
            "intro\n## Start\ncontent\n"
        )
        assert result.startswith("Fixture Title")
        assert "content" in result
        assert "intro" not in result
