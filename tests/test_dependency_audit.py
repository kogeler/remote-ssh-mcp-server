# Copyright (c) 2026 kogeler
# SPDX-License-Identifier: MIT

"""Regression tests for the strict and base-relative dependency audit policy."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).parents[1]
AUDIT_SCRIPT = ROOT / ".github" / "scripts" / "dependency_audit.py"


def _run_audit(
    tmp_path: Path,
    *,
    vulnerabilities: list[str],
    exceptions: list[str],
    report_version: str = "1.0.0",
    exception_version: str = "1.0.0",
    base_vulnerabilities: list[str] | None = None,
    base_version: str = "1.0.0",
) -> subprocess.CompletedProcess[str]:
    """Run the helper against deterministic report and config documents."""
    report = tmp_path / "report.json"
    config = tmp_path / "exceptions.json"
    report.write_text(_report(report_version, vulnerabilities), encoding="utf-8")
    config.write_text(
        json.dumps(
            {
                "exceptions": [
                    {
                        "package": "example-package",
                        "version": exception_version,
                        "vulnerabilities": exceptions,
                        "reason": "Test exception",
                    }
                ]
                if exceptions
                else []
            }
        ),
        encoding="utf-8",
    )
    arguments = ["--report", str(report), "--exceptions", str(config)]
    if base_vulnerabilities is not None:
        base = tmp_path / "base-report.json"
        base.write_text(_report(base_version, base_vulnerabilities), encoding="utf-8")
        arguments += ["--base-report", str(base)]
    environment = {**os.environ, "GITHUB_ACTIONS": "false"}
    return subprocess.run(
        [sys.executable, str(AUDIT_SCRIPT), *arguments],
        check=False,
        capture_output=True,
        text=True,
        env=environment,
    )


def _report(version: str, vulnerabilities: list[str]) -> str:
    """Render one pip-audit JSON report for a single package."""
    return json.dumps(
        {
            "dependencies": [
                {
                    "name": "Example_Package",
                    "version": version,
                    "vulns": [{"id": item} for item in vulnerabilities],
                }
            ]
        }
    )


def test_accepts_only_exact_reviewed_findings(tmp_path: Path) -> None:
    """An exact package, version, and advisory set passes."""
    result = _run_audit(
        tmp_path,
        vulnerabilities=["PYSEC-2", "PYSEC-1", "PYSEC-1"],
        exceptions=["PYSEC-1", "PYSEC-2"],
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout == "Dependency audit accepted 2 exact reviewed findings\n"


def test_accepts_an_empty_clean_graph(tmp_path: Path) -> None:
    """A clean report needs no placeholder exception."""
    result = _run_audit(tmp_path, vulnerabilities=[], exceptions=[])

    assert result.returncode == 0, result.stderr
    assert result.stdout == "Dependency audit accepted 0 exact reviewed findings\n"


def test_live_audit_includes_the_complete_locked_graph() -> None:
    """The audit exports every locked group natively and audits it strictly."""
    content = AUDIT_SCRIPT.read_text(encoding="utf-8")

    assert '"--all-groups",\n            "--no-emit-project",' in content
    assert '"pylock.toml",' in content
    assert '"--frozen" if frozen else "--locked",' in content
    assert (
        '"--locked",\n            str(directory),\n            "--strict",' in content
    )
    assert 'BASE_FILES = ("pyproject.toml", "uv.lock")' in content


def test_rejects_unexpected_vulnerability(tmp_path: Path) -> None:
    """A newly reported advisory remains blocking."""
    result = _run_audit(
        tmp_path,
        vulnerabilities=["PYSEC-1", "PYSEC-2"],
        exceptions=["PYSEC-1"],
    )

    assert result.returncode == 1
    assert "unexpected vulnerabilities" in result.stderr
    assert "PYSEC-2" in result.stderr


def test_warns_about_stale_exception_without_blocking(tmp_path: Path) -> None:
    """An update that fixes an excepted advisory is not blocked by cleanup."""
    result = _run_audit(
        tmp_path,
        vulnerabilities=["PYSEC-1"],
        exceptions=["PYSEC-1", "PYSEC-2"],
    )

    assert result.returncode == 0, result.stderr
    assert (
        "warning: stale vulnerability exception: example-package==1.0.0: PYSEC-2"
        in result.stderr
    )
    assert result.stdout == "Dependency audit accepted 1 exact reviewed findings\n"


def test_rejects_exception_for_another_package_version(tmp_path: Path) -> None:
    """An exception cannot float across dependency upgrades."""
    result = _run_audit(
        tmp_path,
        vulnerabilities=["PYSEC-1"],
        exceptions=["PYSEC-1"],
        report_version="2.0.0",
        exception_version="1.0.0",
    )

    assert result.returncode == 1
    assert "unexpected vulnerabilities" in result.stderr
    assert "- example-package==2.0.0: PYSEC-1" in result.stderr


def test_base_relative_audit_reports_inherited_findings_as_warnings(
    tmp_path: Path,
) -> None:
    """A change is not blamed for advisories already present in its base."""
    result = _run_audit(
        tmp_path,
        vulnerabilities=["PYSEC-1"],
        exceptions=[],
        report_version="1.1.0",
        base_vulnerabilities=["PYSEC-1", "PYSEC-2"],
    )

    assert result.returncode == 0, result.stderr
    assert (
        "warning: known vulnerability inherited from the base: "
        "example-package==1.1.0: PYSEC-1" in result.stderr
    )
    assert result.stdout == (
        "Dependency audit accepted 0 exact reviewed findings "
        "and 1 inherited from the base\n"
    )


def test_base_relative_audit_rejects_introduced_vulnerability(
    tmp_path: Path,
) -> None:
    """A change that brings in a new advisory still fails."""
    result = _run_audit(
        tmp_path,
        vulnerabilities=["PYSEC-1", "PYSEC-3"],
        exceptions=[],
        base_vulnerabilities=["PYSEC-1"],
    )

    assert result.returncode == 1
    assert "vulnerabilities introduced by this change" in result.stderr
    assert "- example-package==1.0.0: PYSEC-3" in result.stderr
    assert "PYSEC-1\n" not in result.stderr.split("introduced by this change")[1]


def test_rejects_duplicate_exception(tmp_path: Path) -> None:
    """One advisory cannot be approved twice in the same config."""
    report = tmp_path / "report.json"
    config = tmp_path / "exceptions.json"
    report.write_text('{"dependencies": []}\n', encoding="utf-8")
    config.write_text(
        json.dumps(
            {
                "exceptions": [
                    {
                        "package": "example",
                        "version": "1",
                        "vulnerabilities": ["PYSEC-1", "PYSEC-1"],
                        "reason": "Test exception",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    result = subprocess.run(
        [
            sys.executable,
            str(AUDIT_SCRIPT),
            "--report",
            str(report),
            "--exceptions",
            str(config),
        ],
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 1
    assert "duplicate exception" in result.stderr


def test_rejects_malformed_report_and_config(tmp_path: Path) -> None:
    """Unknown JSON shapes cannot weaken comparison semantics."""
    report = tmp_path / "report.json"
    config = tmp_path / "exceptions.json"
    report.write_text('{"packages": []}\n', encoding="utf-8")
    config.write_text('{"exceptions": [], "unknown": true}\n', encoding="utf-8")

    first = subprocess.run(
        [
            sys.executable,
            str(AUDIT_SCRIPT),
            "--report",
            str(report),
            "--exceptions",
            str(config),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert first.returncode == 1
    assert "dependencies list" in first.stderr

    report.write_text('{"dependencies": []}\n', encoding="utf-8")
    second = subprocess.run(
        [
            sys.executable,
            str(AUDIT_SCRIPT),
            "--report",
            str(report),
            "--exceptions",
            str(config),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    assert second.returncode == 1
    assert "only an exceptions list" in second.stderr
