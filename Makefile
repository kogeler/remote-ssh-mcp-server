SHELL := /bin/bash
.SHELLFLAGS := -euo pipefail -c
.DEFAULT_GOAL := help
.NOTPARALLEL:

SYSTEM_PYTHON ?= python3
# Every environment lives under one machine/user namespace so a checkout shared
# across machines never reuses another host's interpreter or native extensions.
VENV_ROOT := $(shell /usr/bin/python3 -I remote_ssh_mcp/machine.py)
ifeq ($(VENV_ROOT),)
$(error Cannot select machine-specific environments; check /etc/machine-id)
endif
RUNTIME_VENV := $(VENV_ROOT)/venv-runtime
DEV_VENV := $(VENV_ROOT)/venv-dev
LINT_VENV := $(VENV_ROOT)/venv-lint
STANDALONE_VENV := $(VENV_ROOT)/venv-standalone
DOCS_VENV := $(VENV_ROOT)/venv-docs
RUNTIME_PYTHON := $(RUNTIME_VENV)/bin/python
DEV_PYTHON := $(DEV_VENV)/bin/python
LINT_PYTHON := $(LINT_VENV)/bin/python
STANDALONE_PYTHON := $(STANDALONE_VENV)/bin/python
DOCS_PYTHON := $(DOCS_VENV)/bin/python
RUFF := $(LINT_VENV)/bin/ruff
MKDOCS := $(DOCS_VENV)/bin/mkdocs
# uv is an ordinary PyPI package: Make installs the hash-pinned release from
# its one owner file into this machine's namespace. uv.lock is the only
# committed Python lock; every environment selects one group from it.
UV_REQUIREMENTS := tools/uv/requirements.txt
UV_VENV := $(VENV_ROOT)/venv-uv
UV := $(UV_VENV)/bin/uv
LOCK := uv.lock
# Environments use exactly SYSTEM_PYTHON; uv neither downloads nor prefers
# its own managed interpreters.
export UV_PYTHON_DOWNLOADS := never
export UV_PYTHON_PREFERENCE := only-system
PROJECT_PYTHON := $(shell '$(SYSTEM_PYTHON)' -c 'import sys; print(sys.executable)')
# --locked refuses a stale lock instead of rewriting it, and --no-build accepts
# only published wheels for third-party packages.
UV_SYNC = $(UV) sync --quiet --locked --no-build --python '$(PROJECT_PYTHON)'
VERSION_ARGS ?=
# A base commit turns the audit into a pull-request gate: only vulnerabilities
# the change itself introduces fail. Empty means the strict release audit.
AUDIT_BASE_REF ?=
ARTIFACTS := .artifacts
COVERAGE_REPORT := coverage-report.md
COVERAGE_TOTAL := coverage-total.txt
RELEASE_NOTES := $(ARTIFACTS)/release-notes.md
NORMALIZATION_EPOCH := 315532800
STANDALONE_ARCH ?=
ANNOTATE := .github/scripts/annotate-diagnostics.sh
SOURCES := remote_ssh_mcp tests tools/container_payload.py \
	tools/audit_docs_site.py tools/build_standalone.py tools/checksums.py \
	tools/smoke_standalone.py \
	tools/standalone_entry.py tools/verify_standalone.py \
	.github/scripts/dependency_audit.py .github/scripts/license_policy.py \
	.github/scripts/pr_body.py \
	.github/scripts/version.py \
	doc/site remote-ssh-mcp.py
SHELL_FILES := remote-ssh-mcp containers/toolbox/entrypoint.sh \
	containers/live-target/entrypoint.sh containers/live-target/install-base.sh \
	$(ANNOTATE)
ACTIONLINT_IMAGE := docker.io/rhysd/actionlint@sha256:b1934ee5f1c509618f2508e6eb47ee0d3520686341fec936f3b79331f9315667

include make/container.mk
include make/live.mk

.PHONY: help uv-venv runtime-venv dev-venv lint-venv standalone-venv docs-venv \
	lock lock-check refresh-dependencies format format-check lint type-check \
	bandit test host-tests package standalone smoke-standalone checksums \
	docs-build docs-audit docs-serve \
	test-network-block confinement-test coverage-report syntax \
	shellcheck version-check version-sync release-notes \
	compatibility-python audit audit-raw licenses outdated \
	validator-image-actionlint validate-actions check ci clean

help:
	@printf '%s\n' \
		'make runtime-venv  Install the explicit runtime environment' \
		'make lock          Update uv.lock after editing pyproject.toml' \
		'make lock-check    Verify uv.lock without rewriting it' \
		'make refresh-dependencies  Upgrade the complete locked graph' \
		'make format        Apply Ruff fixes and formatting' \
		'make test          Run the ordinary parallel test suite' \
		'make package       Build and install-test wheel and source archive' \
		'make standalone    Build and validate this host architecture binary' \
		'make smoke-standalone  Exercise the native binary outside the source tree' \
		'make docs-audit    Render and audit the documentation site' \
		'make docs-serve    Serve the documentation site locally' \
		'make host-tests    Run explicitly marked host tests' \
		'make audit         Enforce reviewed vulnerability policy' \
		'                  (AUDIT_BASE_REF=<commit>: only new findings fail)' \
		'make licenses      Enforce license policy across all environments' \
		'make outdated      List direct dependencies with newer releases' \
		'make version-check Verify exact release metadata' \
		'make version-sync  Mirror .version into metadata and uv.lock' \
		'make release-notes Render notes for the current version' \
		'make images        Build the project development and live images' \
		'make live-test     Run the automatic ephemeral-key MCP live matrix' \
		'make live-fido-test PUBLIC_KEY=... IDENTITY_FILE=...' \
		'                  Run the operator-controlled hardware-key matrix' \
		'make check         Run tests, linters, packaging, policy, and compatibility' \
		'make ci            Run make check plus the vulnerability audit'

uv-venv:
	@if [[ ! -x '$(UV)' ]] || \
		[[ ! -f '$(UV_VENV)/.requirements.txt' ]] || \
		! cmp -s '$(UV_REQUIREMENTS)' '$(UV_VENV)/.requirements.txt'; then \
		if [[ -e '$(UV_VENV)' ]]; then find '$(UV_VENV)' -depth -delete; fi; \
		'$(SYSTEM_PYTHON)' -m venv '$(UV_VENV)'; \
		'$(UV_VENV)/bin/python' -m pip install --quiet --require-hashes \
			--only-binary=:all: --no-deps --requirement '$(UV_REQUIREMENTS)'; \
		cp -- '$(UV_REQUIREMENTS)' '$(UV_VENV)/.requirements.txt'; \
	fi

# The prepared runtime is bound to the exact lock and .version it was synced
# from; the launcher refuses to start when either differs.
runtime-venv: uv-venv
	@rm -f -- '$(RUNTIME_VENV)/.uv.lock' '$(RUNTIME_VENV)/.version'
	@UV_PROJECT_ENVIRONMENT='$(RUNTIME_VENV)' $(UV_SYNC) --no-default-groups
	@'$(RUNTIME_PYTHON)' -I -c 'import importlib.metadata, pathlib, sys, tomllib, remote_ssh_mcp, ssh_wrapper; expected = pathlib.Path(sys.argv[1]).read_text(encoding="utf-8").strip(); locked = {package["name"]: package.get("version") for package in tomllib.loads(pathlib.Path(sys.argv[2]).read_text(encoding="utf-8"))["package"]}; assert remote_ssh_mcp.__version__ == expected; assert importlib.metadata.version("remote-ssh-mcp") == expected; assert importlib.metadata.version("ssh-wrapper") == locked["ssh-wrapper"]' .version '$(LOCK)'
	@cp -- '$(LOCK)' '$(RUNTIME_VENV)/.uv.lock'
	@cp -- .version '$(RUNTIME_VENV)/.version'

dev-venv: uv-venv
	@UV_PROJECT_ENVIRONMENT='$(DEV_VENV)' $(UV_SYNC) --no-default-groups \
		--group dev

standalone-venv: uv-venv
	@UV_PROJECT_ENVIRONMENT='$(STANDALONE_VENV)' $(UV_SYNC) \
		--no-default-groups --group standalone --no-install-project

lint-venv: uv-venv
	@UV_PROJECT_ENVIRONMENT='$(LINT_VENV)' $(UV_SYNC) --only-group lint

docs-venv: uv-venv
	@UV_PROJECT_ENVIRONMENT='$(DOCS_VENV)' $(UV_SYNC) --only-group docs

lock: uv-venv
	@$(UV) lock

lock-check: uv-venv
	@$(UV) lock --check

refresh-dependencies: uv-venv
	@$(UV) lock --upgrade

docs-build: docs-venv
	@$(MKDOCS) build --strict --clean

docs-audit: docs-build
	@$(SYSTEM_PYTHON) tools/audit_docs_site.py \
		--site-dir site \
		--site-url 'https://kogeler.github.io/remote-ssh-mcp-server/'

docs-serve: docs-venv
	@$(MKDOCS) serve --strict

format: lint-venv
	@$(RUFF) check --fix $(SOURCES)
	@$(RUFF) format $(SOURCES)

format-check: lint-venv
	@$(RUFF) format --check $(SOURCES)

lint: lint-venv
	@$(RUFF) check $(SOURCES)

type-check: dev-venv
	@set -o pipefail; $(DEV_PYTHON) -m mypy | bash $(ANNOTATE) mypy

bandit: dev-venv
	@$(DEV_PYTHON) -m bandit -q -c pyproject.toml -r \
		remote_ssh_mcp remote-ssh-mcp.py tools/audit_docs_site.py \
		doc/site/hooks.py .github/scripts/pr_body.py

test: dev-venv
	@mkdir -p $(ARTIFACTS)
	@$(DEV_PYTHON) -m pytest
	@$(DEV_PYTHON) -m coverage report --format=markdown \
		> $(ARTIFACTS)/$(COVERAGE_REPORT)
	@$(DEV_PYTHON) -m coverage report --format=total \
		> $(ARTIFACTS)/$(COVERAGE_TOTAL)
	@cp -- coverage.xml $(ARTIFACTS)/coverage.xml

host-tests: dev-venv
	@$(DEV_PYTHON) -m pytest -m host --no-cov

package: dev-venv
	@if [[ -e '$(ARTIFACTS)/dist' ]]; then \
		find '$(ARTIFACTS)/dist' -depth -delete; \
	fi
	@if [[ -e '$(ARTIFACTS)/package-install' ]]; then \
		find '$(ARTIFACTS)/package-install' -depth -delete; \
	fi
	@mkdir -p '$(ARTIFACTS)/dist' '$(ARTIFACTS)/package-install'
	@$(DEV_PYTHON) -m build --no-isolation --wheel --sdist \
		--outdir '$(ARTIFACTS)/dist' .
	@mapfile -t wheels < <(find '$(ARTIFACTS)/dist' -maxdepth 1 \
		-type f -name '*.whl' -print); \
		mapfile -t sdists < <(find '$(ARTIFACTS)/dist' -maxdepth 1 \
		-type f -name '*.tar.gz' -print); \
		[[ $${#wheels[@]} -eq 1 && $${#sdists[@]} -eq 1 ]] || { \
			printf 'expected exactly one wheel and one sdist\n' >&2; exit 1; \
		}; \
		'$(DEV_PYTHON)' -m pip install --quiet --no-deps \
			--target '$(ARTIFACTS)/package-install' "$${wheels[0]}"; \
		install_root=$$(realpath '$(ARTIFACTS)/package-install'); \
		entry_point="$$install_root/bin/remote-ssh-mcp"; \
		test -x "$$entry_point"; \
		cd /tmp; \
		PYTHONPATH="$$install_root" '$(CURDIR)/$(DEV_PYTHON)' -c \
			'import pathlib, remote_ssh_mcp; assert pathlib.Path(remote_ssh_mcp.__file__).is_relative_to(pathlib.Path("'"$$install_root"'"))'; \
		EXPECTED_ROOT='$(CURDIR)' PYTHONPATH="$$install_root" \
			'$(CURDIR)/$(DEV_PYTHON)' -c \
			'import os, pathlib; from remote_ssh_mcp.config import runtime_repository_root; assert runtime_repository_root() == pathlib.Path(os.environ["EXPECTED_ROOT"]).resolve()'; \
		PYTHONPATH="$$install_root" "$$entry_point" --help >/dev/null; \
		if PYTHONPATH="$$install_root" "$$entry_point" --connect-timeout 0 \
			>"$$install_root/operational.stdout" \
			2>"$$install_root/operational.stderr"; then \
			printf 'invalid operational probe unexpectedly passed\n' >&2; exit 1; \
		fi; \
		grep -F 'connect timeout must be between' \
			"$$install_root/operational.stderr" >/dev/null; \
		cd '$(CURDIR)'; \
		for path in build remote_ssh_mcp.egg-info; do \
			if [[ -e "$$path" ]]; then find "$$path" -depth -delete; fi; \
		done

standalone: standalone-venv
	@arch=$$($(STANDALONE_PYTHON) -c \
		'from tools.build_standalone import standalone_architecture; print(standalone_architecture())'); \
	requested='$(STANDALONE_ARCH)'; \
	if [[ -n "$$requested" && "$$requested" != "$$arch" ]]; then \
		printf 'Native architecture %s does not match STANDALONE_ARCH=%s\n' \
			"$$arch" "$$requested" >&2; exit 1; \
	fi; \
	$(STANDALONE_PYTHON) tools/build_standalone.py \
		--python '$(STANDALONE_PYTHON)' --output dist \
		--epoch '$(NORMALIZATION_EPOCH)' --expected-architecture "$$arch"; \
	$(SYSTEM_PYTHON) tools/verify_standalone.py \
		"dist/remote-ssh-mcp-linux-$$arch" \
		--provenance "$(ARTIFACTS)/standalone-provenance-$$arch.json" \
		--architecture "$$arch" --epoch '$(NORMALIZATION_EPOCH)'

smoke-standalone: standalone
	@arch=$$($(STANDALONE_PYTHON) -c \
		'from tools.build_standalone import standalone_architecture; print(standalone_architecture())'); \
	$(SYSTEM_PYTHON) tools/smoke_standalone.py \
		"dist/remote-ssh-mcp-linux-$$arch"

checksums:
	@$(SYSTEM_PYTHON) tools/checksums.py --directory dist

test-network-block: toolbox-image
	$(BOX_RUN) python -c 'import socket; sock = socket.socket(); \
		sock.settimeout(0.2); raise SystemExit(sock.connect_ex(("1.1.1.1", 443)) == 0)'

confinement-test: toolbox-image
	$(BOX_RUN) sh -ceu 'test "$$(id -u)" -ne 0; \
		grep -Eq "^CapEff:[[:space:]]+0+$$" /proc/self/status; \
		grep -Eq "^NoNewPrivs:[[:space:]]+1$$" /proc/self/status; \
		grep -Eq "^Seccomp:[[:space:]]+2$$" /proc/self/status; \
		test ! -e .git; test ! -S /run/podman/podman.sock; \
		test ! -S /var/run/docker.sock; \
		test -z "$${SSH_AUTH_SOCK:-}"; test -z "$${GITHUB_TOKEN:-}"; \
		test -z "$${GH_TOKEN:-}"; test -z "$${CONTAINER_HOST:-}"; \
		test -z "$${DOCKER_HOST:-}"; \
		! touch /etc/remote-ssh-mcp-toolbox-write 2>/dev/null; \
		touch /tmp/toolbox-write /work/toolbox-write; \
		touch remote_ssh_mcp/.container-mutation'
	@test ! -e remote_ssh_mcp/.container-mutation

coverage-report:
	@if [[ ! -f $(ARTIFACTS)/$(COVERAGE_TOTAL) ]]; then \
		printf '%s\n' 'No coverage data; run make test first.' >&2; exit 1; \
	fi
	@total=$$(cat -- $(ARTIFACTS)/$(COVERAGE_TOTAL)); \
		threshold=$$($(SYSTEM_PYTHON) -c \
			'import pathlib,tomllib; print(tomllib.loads(pathlib.Path("pyproject.toml").read_text())["tool"]["coverage"]["report"]["fail_under"])'); \
		printf '### Coverage: %s%% (threshold %s%%)\n\n' \
			"$$total" "$$threshold"; \
		cat -- $(ARTIFACTS)/$(COVERAGE_REPORT)

syntax:
	@$(SYSTEM_PYTHON) -m compileall -q $(SOURCES)
	@bash -n $(SHELL_FILES)

shellcheck: toolbox-image
	$(BOX_RUN) shellcheck $(SHELL_FILES)

version-check:
	@$(SYSTEM_PYTHON) .github/scripts/version.py check $(VERSION_ARGS)

version-sync: uv-venv
	@$(SYSTEM_PYTHON) .github/scripts/version.py sync
	@$(UV) lock

release-notes:
	@mkdir -p $(ARTIFACTS)
	@$(SYSTEM_PYTHON) .github/scripts/version.py notes --output $(RELEASE_NOTES)

# The universal lock already covers the declared minimum Python, so the
# compatibility run installs the same locked graph instead of resolving anew.
compatibility-python: compatibility-image
	@$(BOX_ARCHIVE) | $(PODMAN) run $(COMPATIBILITY_ONLINE) \
		$(COMPATIBILITY_TAG) sh -ceu \
		'UV_PYTHON_DOWNLOADS=never UV_PROJECT_ENVIRONMENT=/tmp/python313-tests \
			uv sync --quiet --locked --no-build \
			--python /usr/local/bin/python3.13 --no-default-groups --group dev; \
		/tmp/python313-tests/bin/python -m pytest'

audit: dev-venv
	@$(DEV_PYTHON) .github/scripts/dependency_audit.py --uv '$(UV)' \
		$(if $(AUDIT_BASE_REF),--base-ref '$(AUDIT_BASE_REF)')

audit-raw: dev-venv
	@$(DEV_PYTHON) -m pip_audit --local --strict

licenses: runtime-venv dev-venv lint-venv standalone-venv docs-venv
	@$(DEV_PYTHON) .github/scripts/license_policy.py --venv-root '$(VENV_ROOT)'

outdated: uv-venv
	@$(UV) tree --outdated --depth=1 --all-groups

validator-image-actionlint:
	@$(PODMAN) image exists '$(ACTIONLINT_TAG)' || { \
		printf 'building %s\n' '$(ACTIONLINT_TAG)' >&2; \
		$(BOX_ARCHIVE) | $(PODMAN) build --quiet --pull=missing \
			--build-arg ACTIONLINT_IMAGE='$(ACTIONLINT_IMAGE)' \
			--tag '$(ACTIONLINT_TAG)' \
			--file containers/actionlint/Containerfile - >/dev/null; \
	}

validate-actions: validator-image-actionlint
	@$(BOX_ARCHIVE) | $(PODMAN) run $(BOX_CONFINE) $(ACTIONLINT_TAG) \
		actionlint -no-color -config-file .github/actionlint.yaml \
		.github/workflows/*.yml

check: lint format-check type-check bandit test package docs-audit test-network-block \
	confinement-test syntax shellcheck lock-check version-check \
	compatibility-python licenses validate-actions

ci: check audit

clean:
	@find remote_ssh_mcp tests tools doc/site .github/scripts -type f \
		-path '*/__pycache__/*' -delete
	@find remote_ssh_mcp tests tools doc/site .github/scripts -depth -type d \
		-name __pycache__ -empty -delete
	@for path in '$(RUNTIME_VENV)' '$(DEV_VENV)' '$(LINT_VENV)' \
		'$(STANDALONE_VENV)' '$(DOCS_VENV)' '$(UV_VENV)' \
		.pytest_cache .ruff_cache .mypy_cache .coverage coverage.xml .artifacts \
		__pycache__ build dist site remote_ssh_mcp.egg-info; do \
		if [[ -e "$$path" ]]; then find "$$path" -depth -delete; fi; \
	done
