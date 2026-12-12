# Copyright (c) 2026 kogeler
# SPDX-License-Identifier: MIT

"""Audit the locked dependency graph against exact vulnerability exceptions.

Without a base the audit is strict: every advisory that affects a locked
package must have an exact reviewed exception. With a base commit only the
advisories a change introduces fail; advisories already present in the base
graph are reported as warnings, because the change neither caused them nor
can be expected to fix them. Stale exceptions are warnings in both modes, so
an update that removes a vulnerable package is never blocked by a file only a
human can edit.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

DEFAULT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_EXCEPTIONS = DEFAULT_ROOT / ".github" / "dependency-audit-exceptions.json"
ZERO_COMMIT = re.compile(r"^0+$")
BASE_FILES = ("pyproject.toml", "uv.lock")
Finding = tuple[str, str, str]


class AuditError(ValueError):
    """Raised when audit data or its exception contract is invalid."""


def _normalize_package(name: str) -> str:
    """Normalize a package name according to Python comparison rules."""
    return re.sub(r"[-_.]+", "-", name).casefold()


def _load_json(path: Path, *, source: str) -> object:
    """Load JSON with a concise source-specific error."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as err:
        raise AuditError(f"cannot read {source}: {err}") from err


def _audit_findings(report: object) -> frozenset[Finding]:
    """Extract unique package, version, and advisory findings."""
    if not isinstance(report, dict) or not isinstance(
        dependencies := report.get("dependencies"), list
    ):
        raise AuditError("pip-audit report must contain a dependencies list")

    findings: set[Finding] = set()
    for dependency in dependencies:
        if not isinstance(dependency, dict):
            raise AuditError("pip-audit dependency entry must be an object")
        name = dependency.get("name")
        version = dependency.get("version")
        vulnerabilities = dependency.get("vulns")
        if (
            not isinstance(name, str)
            or not isinstance(version, str)
            or not isinstance(vulnerabilities, list)
        ):
            raise AuditError("pip-audit dependency entry has an invalid shape")
        for vulnerability in vulnerabilities:
            if not isinstance(vulnerability, dict) or not isinstance(
                vulnerability_id := vulnerability.get("id"), str
            ):
                raise AuditError("pip-audit vulnerability entry has an invalid shape")
            findings.add((_normalize_package(name), version, vulnerability_id))
    return frozenset(findings)


def _format_finding(finding: Finding) -> str:
    """Format a finding for deterministic diagnostics."""
    package, version, vulnerability_id = finding
    return f"{package}=={version}: {vulnerability_id}"


def _allowed_findings(config: object) -> frozenset[Finding]:
    """Expand the exact reviewed exception configuration."""
    if (
        not isinstance(config, dict)
        or set(config) != {"exceptions"}
        or not isinstance(exceptions := config.get("exceptions"), list)
    ):
        raise AuditError("exception config must contain only an exceptions list")

    allowed: set[Finding] = set()
    for exception in exceptions:
        if not isinstance(exception, dict) or set(exception) != {
            "package",
            "version",
            "vulnerabilities",
            "reason",
        }:
            raise AuditError("exception entry has an invalid shape")
        package = exception.get("package")
        version = exception.get("version")
        vulnerabilities = exception.get("vulnerabilities")
        reason = exception.get("reason")
        if (
            not isinstance(package, str)
            or not package
            or not isinstance(version, str)
            or not version
            or not isinstance(vulnerabilities, list)
            or not vulnerabilities
            or not isinstance(reason, str)
            or not reason.strip()
        ):
            raise AuditError("exception entry has an invalid shape")
        for vulnerability_id in vulnerabilities:
            if not isinstance(vulnerability_id, str) or not vulnerability_id:
                raise AuditError(
                    "exception vulnerability ID must be a non-empty string"
                )
            finding = (_normalize_package(package), version, vulnerability_id)
            if finding in allowed:
                raise AuditError(f"duplicate exception for {_format_finding(finding)}")
            allowed.add(finding)
    return frozenset(allowed)


def _export_lock(uv: str, project: Path, output: Path, *, frozen: bool) -> None:
    """Export every locked group of one project without running package code."""
    result = subprocess.run(
        [
            uv,
            "export",
            "--quiet",
            "--project",
            str(project),
            "--frozen" if frozen else "--locked",
            "--all-groups",
            "--no-emit-project",
            "--format",
            "pylock.toml",
            "--output-file",
            str(output / "pylock.toml"),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        detail = result.stderr.strip() or "no diagnostic output"
        raise AuditError(f"uv export failed: {detail}")


def _run_pip_audit(directory: Path) -> object:
    """Strictly audit one exported lock."""
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pip_audit",
            "--locked",
            str(directory),
            "--strict",
            "--progress-spinner",
            "off",
            "--format",
            "json",
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode not in (0, 1):
        detail = result.stderr.strip() or "no diagnostic output"
        raise AuditError(f"pip-audit failed: {detail}")
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as err:
        raise AuditError(f"pip-audit returned invalid JSON: {err}") from err


def _base_file(root: Path, ref: str, name: str) -> bytes | None:
    """Read one committed file from the base, or None when it is absent."""
    result = subprocess.run(
        ["git", "-C", str(root), "show", f"{ref}:{name}"],
        check=False,
        capture_output=True,
    )
    return result.stdout if result.returncode == 0 else None


def _live_reports(
    root: Path, uv: str, base_ref: str | None
) -> tuple[object, object | None]:
    """Audit the proposed lock and, when available, its base lock."""
    with tempfile.TemporaryDirectory(prefix="dependency-audit-") as temporary:
        workspace = Path(temporary)
        proposed = workspace / "proposed"
        proposed.mkdir()
        _export_lock(uv, root, proposed, frozen=False)
        report = _run_pip_audit(proposed)
        if base_ref is None:
            return report, None

        commit = subprocess.run(
            ["git", "-C", str(root), "cat-file", "-e", f"{base_ref}^{{commit}}"],
            check=False,
            capture_output=True,
        )
        if commit.returncode != 0:
            raise AuditError(f"base commit {base_ref} is not available in this clone")
        base = workspace / "base"
        base.mkdir()
        for name in BASE_FILES:
            data = _base_file(root, base_ref, name)
            if data is None:
                # A base that predates the uv lock has no comparable graph.
                print(
                    f"Base {base_ref} has no {name}; auditing strictly", file=sys.stderr
                )
                return report, None
            (base / name).write_bytes(data)
        exported = base / "export"
        exported.mkdir()
        _export_lock(uv, base, exported, frozen=True)
        return report, _run_pip_audit(exported)


def _warn(message: str) -> None:
    """Report a non-blocking finding, as an annotation inside GitHub Actions."""
    if os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"::warning title=Dependency audit::{message}")
    else:
        print(f"warning: {message}", file=sys.stderr)


def _build_parser() -> argparse.ArgumentParser:
    """Build the command-line parser."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exceptions", type=Path, default=DEFAULT_EXCEPTIONS)
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    parser.add_argument("--uv", default="uv", help="uv executable for lock export")
    parser.add_argument(
        "--base-ref",
        help="fail only on vulnerabilities absent from this commit's lock",
    )
    parser.add_argument(
        "--report",
        type=Path,
        help="read existing pip-audit JSON for deterministic tests",
    )
    parser.add_argument(
        "--base-report",
        type=Path,
        help="read existing base pip-audit JSON for deterministic tests",
    )
    return parser


def _run(args: argparse.Namespace) -> None:
    """Compare actual findings with reviewed exceptions and the base graph."""
    base_ref = args.base_ref or None
    if base_ref is not None and ZERO_COMMIT.fullmatch(base_ref):
        base_ref = None
    if args.report is not None:
        report = _load_json(args.report, source="pip-audit report")
        base_report = (
            _load_json(args.base_report, source="base pip-audit report")
            if args.base_report is not None
            else None
        )
    else:
        report, base_report = _live_reports(args.root, args.uv, base_ref)

    actual = _audit_findings(report)
    allowed = _allowed_findings(_load_json(args.exceptions, source="exception config"))
    unexpected = actual - allowed
    inherited: frozenset[Finding] = frozenset()
    if base_report is not None:
        # An advisory already affecting the same package in the base is not
        # caused by this change, even when the change moves to another
        # still-affected version.
        known = {(package, item) for package, _, item in _audit_findings(base_report)}
        inherited = frozenset(
            finding for finding in unexpected if (finding[0], finding[2]) in known
        )
    introduced = sorted(unexpected - inherited)

    for finding in sorted(inherited):
        _warn(
            f"known vulnerability inherited from the base: {_format_finding(finding)}"
        )
    for finding in sorted(allowed - actual):
        _warn(f"stale vulnerability exception: {_format_finding(finding)}")
    if introduced:
        details = "\n".join(f"- {_format_finding(item)}" for item in introduced)
        label = (
            "vulnerabilities introduced by this change"
            if base_report is not None
            else "unexpected vulnerabilities"
        )
        raise AuditError(f"{label}:\n{details}")
    accepted = len(actual & allowed)
    summary = f"Dependency audit accepted {accepted} exact reviewed findings"
    if base_report is not None:
        summary += f" and {len(inherited)} inherited from the base"
    print(summary)


def main() -> int:
    """Run the audit helper and return its process status."""
    try:
        _run(_build_parser().parse_args())
    except AuditError as err:
        print(f"dependency audit error: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
