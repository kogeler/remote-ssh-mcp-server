# Copyright (c) 2026 kogeler
# SPDX-License-Identifier: MIT

"""Tests for dependency locks and active repository workflows."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s\\]+)\s+\\$")
HASH = re.compile(r"^--hash=sha256:([0-9a-f]{64})(?:\s+\\)?$")
DIRECT = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^]]+\])?==([^\s;]+)$")


def _normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).casefold()


def _workflow_document(name: str) -> dict[str, object]:
    document = yaml.load(
        (ROOT / ".github/workflows" / name).read_text(encoding="utf-8"),
        Loader=yaml.BaseLoader,
    )
    assert isinstance(document, dict)
    return document


def _workflow_steps(document: dict[str, object]) -> tuple[dict[str, object], ...]:
    jobs = document.get("jobs")
    assert isinstance(jobs, dict)
    steps: list[dict[str, object]] = []
    for job in jobs.values():
        assert isinstance(job, dict)
        raw_steps = job.get("steps", [])
        assert isinstance(raw_steps, list)
        for step in raw_steps:
            assert isinstance(step, dict)
            steps.append(step)
    return tuple(steps)


def test_uv_owns_one_universal_lock_and_bounded_project_requirements() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    metadata = project["project"]
    assert "dynamic" not in metadata
    assert "optional-dependencies" not in metadata
    assert "dynamic" not in project["tool"]["setuptools"]

    runtime = {
        _normalize(re.split(r"[<>=!~\[;]", item, maxsplit=1)[0]): item
        for item in metadata["dependencies"]
    }
    assert set(runtime) == {"mcp", "pydantic", "ssh-wrapper"}
    # Published metadata is bounded; uv.lock alone holds exact versions.
    assert all(">=" in item and "<" in item for item in runtime.values())
    groups = project["dependency-groups"]
    assert set(groups) == {"dev", "lint", "standalone", "docs"}
    assert all(
        isinstance(item, str) and ">=" in item and "==" not in item
        for items in groups.values()
        for item in items
    )
    assert [_normalize(item.split(">=")[0]) for item in groups["lint"]] == ["ruff"]
    assert project["tool"]["uv"]["default-groups"] == []

    assert (ROOT / "uv.lock").is_file()
    assert not tuple(ROOT.glob("requirements*.in"))
    assert not tuple(ROOT.glob("requirements*.txt"))
    bootstrap = (ROOT / "tools/uv/requirements.txt").read_text(encoding="utf-8")
    pins = [
        line
        for line in bootstrap.splitlines()
        if line and not line.startswith(("#", " "))
    ]
    assert len(pins) == 1 and re.fullmatch(r"uv==\S+ \\", pins[0])
    assert re.search(r"^    --hash=sha256:[0-9a-f]{64}", bootstrap, re.MULTILINE)


def test_python_313_and_314_are_both_enforced_by_metadata_and_ci() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    workflow = _workflow_document("ci.yml")
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    compatibility = (ROOT / "containers/compatibility/Containerfile").read_text(
        encoding="utf-8"
    )
    ruff = (ROOT / "ruff.toml").read_text(encoding="utf-8")

    assert project["project"]["requires-python"] == ">=3.13,<3.15"
    assert project["tool"]["mypy"]["python_version"] == "3.13"
    setup_versions = [
        step["with"]["python-version"]
        for step in _workflow_steps(workflow)
        if isinstance(step.get("uses"), str)
        and str(step["uses"]).startswith("actions/setup-python@")
        and isinstance(step.get("with"), dict)
    ]
    assert setup_versions and set(setup_versions) == {"3.14"}
    assert re.search(r"^ci:\s+check audit$", makefile, re.MULTILINE)
    assert "compatibility-python" in makefile
    assert "python313" in makefile
    assert "python:3.13-slim@sha256:" in compatibility
    assert 'target-version = "py313"' in ruff


def test_make_installs_every_environment_from_the_locked_graph() -> None:
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")

    assert "UV_REQUIREMENTS := tools/uv/requirements.txt" in makefile
    assert "--require-hashes" in makefile
    assert "UV_SYNC = $(UV) sync --quiet --locked --no-build" in makefile
    assert "export UV_PYTHON_DOWNLOADS := never" in makefile
    assert "export UV_PYTHON_PREFERENCE := only-system" in makefile
    for selection in (
        "$(UV_SYNC) --no-default-groups\n",
        "--group dev",
        "--group standalone --no-install-project",
        "--only-group lint",
        "--only-group docs",
    ):
        assert selection in makefile
    assert "pip-compile" not in makefile
    assert "piptools" not in makefile
    assert "requirements-" not in makefile
    assert re.search(
        r"^lock-check: uv-venv\n\t@\$\(UV\) lock --check$", makefile, re.MULTILINE
    )
    check = makefile.split("\ncheck:", maxsplit=1)[1].split("\n\n", maxsplit=1)[0]
    assert re.search(r"\block-check\b", check)
    assert (
        "import importlib.metadata, pathlib, sys, tomllib, remote_ssh_mcp" in makefile
    )
    assert 'importlib.metadata.version("remote-ssh-mcp") == expected' in makefile
    assert "cp -- '$(LOCK)' '$(RUNTIME_VENV)/.uv.lock'" in makefile
    assert re.search(r"^package:\s+dev-venv$", makefile, re.MULTILINE)
    assert "-m build --no-isolation --wheel --sdist" in makefile
    assert 'entry_point="$$install_root/bin/remote-ssh-mcp"' in makefile
    assert "from remote_ssh_mcp.config import runtime_repository_root" in makefile
    assert '"$$entry_point" --connect-timeout 0' in makefile
    assert "connect timeout must be between" in makefile
    assert re.search(r"^ci:\s+check audit$", makefile, re.MULTILINE)
    assert re.search(r"^standalone:\s+standalone-venv$", makefile, re.MULTILINE)
    assert re.search(r"^smoke-standalone:\s+standalone$", makefile, re.MULTILINE)
    assert "tools/verify_standalone.py" in makefile

    build_standalone = (ROOT / "tools/build_standalone.py").read_text(encoding="utf-8")
    assert '"--collect-submodules",\n        "mcp"' not in build_standalone
    assert 'root / "uv.lock"' in build_standalone

    for containerfile in (
        ROOT / "containers/toolbox/Containerfile",
        ROOT / "containers/compatibility/Containerfile",
    ):
        content = containerfile.read_text(encoding="utf-8")
        assert "remote_ssh_mcp/tools/uv/requirements.txt" in content
        assert "--require-hashes" in content
        assert "pip-tools" not in content


def test_active_workflows_are_complete_pinned_and_root_native() -> None:
    workflow_directory = ROOT / ".github/workflows"
    workflows = tuple(sorted(workflow_directory.glob("*.yml")))
    assert workflows
    external_actions: list[str] = []
    for path in workflows:
        document = _workflow_document(path.name)
        assert document.get("permissions") == {"contents": "read"}
        for step in _workflow_steps(document):
            action = step.get("uses")
            if not isinstance(action, str) or action.startswith("./"):
                continue
            external_actions.append(action)
            assert re.fullmatch(r"[^@\s]+@[0-9a-f]{40}", action)
            if action.startswith("actions/checkout@"):
                options = step.get("with")
                assert isinstance(options, dict)
                assert options.get("persist-credentials") == "false"
                assert "repository" not in options
    assert external_actions


def test_ci_distinguishes_published_maintenance_from_unpublished_stasis() -> None:
    workflow = _workflow_document("ci.yml")
    triggers = workflow.get("on")
    jobs = workflow.get("jobs")
    assert isinstance(triggers, dict) and isinstance(jobs, dict)
    workflow_call = triggers.get("workflow_call")
    assert isinstance(workflow_call, dict)
    inputs = workflow_call.get("inputs")
    assert isinstance(inputs, dict)
    base_ref = inputs.get("base_ref")
    assert isinstance(base_ref, dict) and base_ref.get("default") == ""

    version = jobs.get("version")
    assert isinstance(version, dict)
    assert "permissions" not in version
    steps = version.get("steps")
    assert isinstance(steps, list)
    baseline = next(
        step
        for step in steps
        if isinstance(step, dict) and step.get("id") == "baseline"
    )
    baseline_options = baseline.get("with")
    assert isinstance(baseline_options, dict)
    baseline_script = baseline_options.get("script")
    assert isinstance(baseline_script, str)
    assert "github.rest.repos.getReleaseByTag" in baseline_script
    assert (
        "publishedCurrent = currentRelease.data.tag_name === current" in baseline_script
    )
    assert 'core.setOutput("published_current_version"' in baseline_script
    assert 'core.setOutput("unpublished_base_version"' in baseline_script

    comparison = next(
        step.get("run")
        for step in steps
        if isinstance(step, dict) and isinstance(step.get("run"), str)
    )
    assert 'if [[ "$current_version" != "$BASE_VERSION" ]]' in comparison
    assert 'elif [[ "$PUBLISHED_CURRENT_VERSION" != "true" ]]' in comparison
    assert "--unpublished-base-version $UNPUBLISHED_BASE_VERSION" in comparison


def test_ci_reports_one_required_result_and_a_base_relative_audit() -> None:
    workflow = _workflow_document("ci.yml")
    jobs = workflow.get("jobs")
    assert isinstance(jobs, dict)

    result = jobs.get("result")
    assert isinstance(result, dict)
    assert result.get("if") == "always()"
    needs = result.get("needs")
    assert isinstance(needs, list)
    assert set(needs) == set(jobs) - {"result"}
    failure = next(
        step for step in result.get("steps", []) if isinstance(step, dict)
    ).get("if")
    assert isinstance(failure, str)
    assert "contains(needs.*.result, 'failure')" in failure
    assert "contains(needs.*.result, 'cancelled')" in failure
    assert "contains(needs.*.result, 'skipped')" in failure

    audit = jobs.get("audit")
    assert isinstance(audit, dict)
    base = audit.get("env", {}).get("AUDIT_BASE_REF")
    assert isinstance(base, str)
    # Pull requests and pushes compare with their base; a release is strict.
    assert "!inputs.upload_release_artifacts" in base
    assert "github.event.pull_request.base.sha" in base
    assert "github.event.before" in base
    checkout = next(
        step
        for step in audit.get("steps", [])
        if isinstance(step, dict)
        and str(step.get("uses", "")).startswith("actions/checkout@")
    )
    assert checkout.get("with", {}).get("fetch-depth") == "0"
    assert any(
        'AUDIT_BASE_REF="$AUDIT_BASE_REF"' in str(step.get("run", ""))
        for step in audit.get("steps", [])
        if isinstance(step, dict)
    )
    quality_runs = [
        str(step.get("run", ""))
        for step in jobs["quality"].get("steps", [])
        if isinstance(step, dict)
    ]
    assert "make check" in quality_runs

    for path in sorted((ROOT / ".github/workflows").glob("*.yml")):
        for step in _workflow_steps(_workflow_document(path.name)):
            options = step.get("with")
            if isinstance(options, dict):
                assert options.get("cache") != "pip", path.name


def test_pr_body_is_a_same_repository_metadata_write_boundary() -> None:
    workflow_directory = ROOT / ".github/workflows"
    documents = {
        path.name: _workflow_document(path.name)
        for path in sorted(workflow_directory.glob("*.yml"))
    }
    for name, document in documents.items():
        triggers = document.get("on")
        assert isinstance(triggers, dict), name
        assert "pull_request_target" not in triggers, name

    write_boundaries: list[tuple[str, dict[str, object]]] = []
    for name, document in documents.items():
        jobs = document.get("jobs")
        assert isinstance(jobs, dict)
        for job in jobs.values():
            assert isinstance(job, dict)
            permissions = job.get("permissions", {})
            assert isinstance(permissions, dict)
            if permissions.get("pull-requests") == "write":
                write_boundaries.append((name, job))
    assert len(write_boundaries) == 1
    name, job = write_boundaries[0]
    assert name == "pr-body.yml"

    workflow = documents[name]
    triggers = workflow["on"]
    assert isinstance(triggers, dict)
    assert set(triggers) == {"pull_request"}
    assert triggers["pull_request"]["branches"] == ["main"]
    assert triggers["pull_request"]["paths"] == ["CHANGELOG.md"]
    assert workflow["permissions"] == {"contents": "read"}
    assert list(workflow["jobs"].values()) == [job]
    assert job["if"] == (
        "github.event.pull_request.head.repo.full_name == github.repository"
    )
    assert job["permissions"] == {"contents": "read", "pull-requests": "write"}

    checkouts = [
        step.get("with")
        for step in _workflow_steps(workflow)
        if str(step.get("uses", "")).startswith("actions/checkout@")
    ]
    assert checkouts == [
        {
            "ref": "${{ github.event.pull_request.head.sha }}",
            "persist-credentials": "false",
        }
    ]

    text = (workflow_directory / name).read_text(encoding="utf-8")
    assert "python .github/scripts/pr_body.py" in text
    assert "--changelog CHANGELOG.md" in text
    assert text.count("github.rest.pulls.get") == 2
    assert text.count("github.rest.pulls.update") == 1
    assert "currentBody !== previous" in text
    for forbidden in ("contents: write", "pip install", "secrets.", "git fetch"):
        assert forbidden not in text


def test_pages_builds_prs_but_deploys_only_trusted_main() -> None:
    workflow = _workflow_document("pages.yml")
    triggers = workflow["on"]
    permissions = workflow["permissions"]
    jobs = workflow["jobs"]
    assert isinstance(triggers, dict)
    assert isinstance(permissions, dict)
    assert isinstance(jobs, dict)

    assert set(triggers) == {"pull_request", "push", "workflow_dispatch"}
    assert triggers["pull_request"]["branches"] == ["main"]
    assert triggers["push"]["branches"] == ["main"]
    assert permissions == {"contents": "read"}

    build = jobs["build"]
    deploy = jobs["deploy"]
    assert isinstance(build, dict) and isinstance(deploy, dict)
    assert "permissions" not in build
    assert deploy["needs"] == "build"
    assert deploy["permissions"] == {"pages": "write", "id-token": "write"}
    deployment_condition = deploy["if"]
    assert isinstance(deployment_condition, str)
    assert "github.event_name == 'push'" in deployment_condition
    assert "github.ref == 'refs/heads/main'" in deployment_condition

    build_steps = build["steps"]
    deploy_steps = deploy["steps"]
    assert isinstance(build_steps, list) and isinstance(deploy_steps, list)
    build_actions = {step.get("uses", "") for step in build_steps}
    deploy_actions = {step.get("uses", "") for step in deploy_steps}
    assert any(
        action.startswith("actions/upload-pages-artifact@") for action in build_actions
    )
    assert any(action.startswith("actions/deploy-pages@") for action in deploy_actions)


def test_governance_files_are_repository_local() -> None:
    assert (
        (ROOT / ".github/CODEOWNERS")
        .read_text(encoding="utf-8")
        .endswith("* @kogeler\n")
    )
    dependabot = yaml.load(
        (ROOT / ".github/dependabot.yml").read_text(encoding="utf-8"),
        Loader=yaml.BaseLoader,
    )
    assert isinstance(dependabot, dict)
    updates = dependabot.get("updates")
    assert isinstance(updates, list)
    ecosystems = {
        update["package-ecosystem"]: update
        for update in updates
        if isinstance(update, dict) and "package-ecosystem" in update
    }
    assert len(ecosystems) == len(updates)
    assert set(ecosystems) == {"uv", "pip", "github-actions"}
    assert ecosystems["uv"].get("directory") == "/"
    assert ecosystems["pip"].get("directory") == "/tools/uv"
    assert ecosystems["github-actions"].get("directory") == "/"
    for update in ecosystems.values():
        # One open version update per ecosystem never conflicts with another.
        assert update.get("open-pull-requests-limit") == "1"
        assert update.get("rebase-strategy") == "auto"
        assert update.get("cooldown") == {"default-days": "7"}
        assert "ignore" not in update
    python = ecosystems["uv"]
    assert python.get("allow") == [{"dependency-type": "all"}]
    assert python.get("versioning-strategy") == "increase-if-necessary"
    for name in ("uv", "github-actions"):
        groups = ecosystems[name].get("groups")
        assert isinstance(groups, dict) and len(groups) == 2
        kinds = sorted(group.get("applies-to", "") for group in groups.values())
        # Every security fix arrives in one grouped pull request.
        assert kinds == ["", "security-updates"]
        assert all(group.get("patterns") == ["*"] for group in groups.values())
    assert (ROOT / ".github/dependency-audit-exceptions.json").is_file()
    assert (ROOT / ".github/dependency-review-config.yml").is_file()
    ignored = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "/.artifacts/" in ignored
    assert "/.dependencies/" not in ignored


def test_ci_checkouts_never_replace_the_published_dependency() -> None:
    workflow = _workflow_document("ci.yml")
    checkout_steps = [
        step
        for step in _workflow_steps(workflow)
        if isinstance(step.get("uses"), str)
        and str(step["uses"]).startswith("actions/checkout@")
    ]
    assert checkout_steps
    for step in checkout_steps:
        options = step.get("with")
        assert isinstance(options, dict)
        assert "repository" not in options
        assert "path" not in options


def test_release_publishes_only_the_two_gated_executables_and_checksums() -> None:
    """Release reuses CI bytes and verifies a closed standalone inventory."""
    workflow = _workflow_document("release.yml")
    triggers = workflow.get("on")
    assert isinstance(triggers, dict)
    push = triggers.get("push")
    assert isinstance(push, dict)
    assert push.get("branches") == ["main"]
    assert "paths" not in push
    jobs = workflow.get("jobs")
    assert isinstance(jobs, dict)

    release_state = jobs.get("release-state")
    assert isinstance(release_state, dict)
    state_steps = release_state.get("steps")
    assert isinstance(state_steps, list)
    state_check = next(
        step
        for step in state_steps
        if isinstance(step, dict) and step.get("id") == "check"
    )
    state_options = state_check.get("with")
    assert isinstance(state_options, dict)
    state_script = state_options.get("script")
    assert isinstance(state_script, str)
    assert "const readFile = async (path, ref = context.sha)" in state_script
    assert "const published = Boolean(existing && !existing.draft)" in state_script
    assert (
        "const releaseCommit = published ? tag.data.object.sha : context.sha"
        in state_script
    )
    assert 'await readFile(".version", releaseCommit)' in state_script
    assert 'await readFile("CHANGELOG.md", releaseCommit)' in state_script
    assert "existing.target_commitish !== releaseCommit" in state_script
    assert 'core.setOutput("release_required", "false")' in state_script

    reusable_ci = [
        job
        for job in jobs.values()
        if isinstance(job, dict) and job.get("uses") == "./.github/workflows/ci.yml"
    ]
    assert len(reusable_ci) == 1
    assert reusable_ci[0].get("needs") == "release-state"
    assert reusable_ci[0].get("if") == (
        "needs.release-state.outputs.release_required == 'true'"
    )
    inputs = reusable_ci[0].get("with")
    assert isinstance(inputs, dict)
    assert inputs.get("base_ref") == "${{ github.event.before }}"
    assert inputs.get("upload_release_artifacts") == "true"

    publishing_jobs = [
        job
        for job in jobs.values()
        if isinstance(job, dict)
        and isinstance(job.get("permissions"), dict)
        and job["permissions"].get("contents") == "write"
    ]
    assert len(publishing_jobs) == 1
    assert publishing_jobs[0].get("needs") == ["release-state", "ci"]
    assert publishing_jobs[0].get("if") == (
        "needs.release-state.outputs.release_required == 'true'"
    )
    downloads = [
        step
        for step in publishing_jobs[0].get("steps", [])
        if isinstance(step, dict)
        and isinstance(step.get("uses"), str)
        and str(step["uses"]).startswith("actions/download-artifact@")
    ]
    artifact_names = {
        step["with"]["name"]
        for step in downloads
        if isinstance(step.get("with"), dict) and "name" in step["with"]
    }
    assert artifact_names == {"standalone-amd64", "standalone-arm64"}


def test_live_target_uses_one_bounded_low_id_namespace() -> None:
    makefile = (ROOT / "make/container.mk").read_text(encoding="utf-8")
    process = (ROOT / "tests/live_support/process.py").read_text(encoding="utf-8")
    installer = (ROOT / "containers/live-target/install-base.sh").read_text(
        encoding="utf-8"
    )
    target_policy = makefile.split("LIVE_TARGET_CONFINE =", maxsplit=1)[1].split(
        "\n\n", maxsplit=1
    )[0]

    assert target_policy.count("--userns=auto:size=2048") == 1
    assert 'LIVE_USER_NAMESPACE = "--userns=auto:size=2048"' in process
    assert "groupadd --system sshd" in installer
    assert "usermod --gid sshd sshd" in installer
    assert "((sshd_gid < 2048))" in installer


def test_launcher_uses_one_isolated_installed_module_boundary() -> None:
    launcher = (ROOT / "remote-ssh-mcp").read_text(encoding="utf-8")
    module_entry = (ROOT / "remote_ssh_mcp/__main__.py").read_text(encoding="utf-8")
    config = (ROOT / "remote_ssh_mcp/config.py").read_text(encoding="utf-8")

    assert 'exec "${venv_python}" -I -m remote_ssh_mcp "$@"' in launcher
    assert "main()" in module_entry
    assert "Path(__file__)" not in module_entry
    assert "def runtime_repository_root()" in config
    assert 'root / ".version"' in config
    assert "project_version != __version__" in config
    assert "Path(__file__).resolve().parents" not in config
