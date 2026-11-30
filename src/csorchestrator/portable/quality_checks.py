"""The quality checks of a csCMake build (csCMake 1.3.0 and later): ``tidy``, ``coverage``, ``sanitize``.

A csCMake build writes ``cscmake-checks.json`` in its top build folder at configure time: the checks the build has (the
``tidy`` target, the configurations ``Coverage`` and ``Sanitize`` of the project) and the configuration of each::

    {"version": 1, "checks": {"tidy": {"configuration": "Paranoid"}, "coverage": {...}, "sanitize": {...}}}

Each check is the csCMake workflow preset ``workflow-<variant>-<check>`` (the quality presets of csCMake, Linux Clang
variants). A check the build does not list is reported as not enabled; a build without the file (no csCMake, or an
older one) has no checks. The summaries (``<build>/tidy/summary.md``, ``<build>/coverage/summary.md``) go in the
summary file (in GitHub, the job summary); the HTML report of the coverage is copied to ``reports_dir``.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from collections.abc import Callable
from pathlib import Path

CHECKS_FILE = "cscmake-checks.json"
QUALITY_CHECKS = ("tidy", "coverage", "sanitize")
# clang-tidy when the project does not pin one (pyproject.toml, the dev dependencies of the project template)
CLANG_TIDY_DEFAULT_VERSION = "20.1.0"

Log = Callable[[str], object]


def build_dir_of_configure_output(output: str) -> Path | None:
    """The build folder CMake reports at the end of a configure (``Build files have been written to: <dir>``)."""
    found = re.findall(r"Build files have been written to: (.+)", output)
    return Path(found[-1].strip()) if found else None


def read_checks(build_dir: Path) -> dict[str, str] | None:
    """The checks of the build (name: configuration), None when the build has no ``cscmake-checks.json``."""
    checks_file = build_dir / CHECKS_FILE
    if not checks_file.is_file():
        return None
    data = json.loads(checks_file.read_text(encoding="utf-8"))
    return {name: str(check["configuration"]) for name, check in data.get("checks", {}).items()}


def clang_tidy_version(project_dir: Path) -> str:
    """The clang-tidy pinned in the dev dependencies of the project (``clang-tidy==X`` in pyproject.toml), else the
    default of csorchestrator."""
    pyproject = project_dir / "pyproject.toml"
    if pyproject.is_file():
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        for requirements in data.get("project", {}).get("optional-dependencies", {}).values():
            for requirement in requirements:
                match = re.fullmatch(r"\s*clang-tidy\s*==\s*([0-9.]+)\s*", requirement)
                if match:
                    return match.group(1)
    return CLANG_TIDY_DEFAULT_VERSION


def _scripts_dir(venv: Path) -> Path:
    return venv / ("Scripts" if sys.platform == "win32" else "bin")


def ensure_clang_tidy(project_dir: Path, tools_dir: Path, log: Log) -> tuple[dict[str, str], str | None]:
    """The environment of the checks: clang-tidy on PATH (csCMake takes it from PATH when the top source folder of the
    build has no ``.venv``). One already on PATH is kept; else the version of the project is installed in a venv in
    ``tools_dir``. Returns the environment and an error."""
    environment = dict(os.environ)
    if shutil.which("clang-tidy") is not None:
        return environment, None
    version = clang_tidy_version(project_dir)
    venv = tools_dir / f"clang-tidy-{version}"
    scripts = _scripts_dir(venv)
    if shutil.which("clang-tidy", path=str(scripts)) is None:
        log(f"installing clang-tidy {version} in {venv}")
        for command in (
            [sys.executable, "-m", "venv", str(venv)],
            [str(scripts / "python"), "-m", "pip", "install", "--quiet", f"clang-tidy=={version}"],
        ):
            result = subprocess.run(command, check=False)
            if result.returncode != 0:
                return environment, f"installing clang-tidy {version} failed: {' '.join(command)}"
    environment["PATH"] = str(scripts) + os.pathsep + environment.get("PATH", "")
    return environment, None


def _configure(source_dir: Path, variant: str, environment: dict[str, str], log: Log) -> tuple[Path | None, str | None]:
    """Configure the build of the variant again (already configured by its build: fast), return its folder."""
    result = subprocess.run(
        ["cmake", "--preset", variant],
        cwd=source_dir,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        log(result.stdout + result.stderr)
        return None, f"{source_dir}: cmake --preset {variant} failed"
    build_dir = build_dir_of_configure_output(result.stdout)
    if build_dir is None:
        return None, f"{source_dir}: no build folder in the output of cmake --preset {variant}"
    return build_dir, None


def _summary_of(build_dir: Path, check: str, passed: bool) -> str:
    summary_file = build_dir / check / "summary.md"
    if summary_file.is_file():
        text = summary_file.read_text(encoding="utf-8").strip()
    else:
        text = "passed" if passed else "failed"
    mark = "✅" if passed else "❌"
    return f"{mark} {check}: {text}"


def run_quality_checks(
    source_dir: Path,
    name: str,
    variant: str,
    project_dir: Path,
    tools_dir: Path,
    reports_dir: Path,
    summary_file: Path | None,
    log: Log = print,
) -> list[str]:
    """Run the checks of the build of ``source_dir`` (repository ``name``) in ``variant``: every check of its
    ``cscmake-checks.json``, each even when another failed. Append a section to ``summary_file`` (Markdown) and copy the
    coverage report to ``reports_dir/<name>-coverage``. Returns the errors (a failed check is one)."""
    environment, error = ensure_clang_tidy(project_dir, tools_dir, log)
    if error is not None:
        return [error]
    build_dir, error = _configure(source_dir, variant, environment, log)
    if error is not None or build_dir is None:
        return [error or f"{source_dir}: no build folder"]

    checks = read_checks(build_dir)
    lines = [f"### {name} ({variant})", ""]
    errors: list[str] = []
    if checks is None:
        log(f"{name}: no {CHECKS_FILE} in {build_dir} (not csCMake 1.3.0 or later): no quality checks")
        lines.append(f"no quality checks (no `{CHECKS_FILE}`: not built with csCMake 1.3.0 or later)")
    else:
        for check in QUALITY_CHECKS:
            if check not in checks:
                lines.append(f"➖ {check}: not enabled")
                continue
            preset = f"workflow-{variant}-{check}"
            log(f"{name}: {check} ({checks[check]}): cmake --workflow --preset {preset}")
            result = subprocess.run(
                ["cmake", "--workflow", "--preset", preset], cwd=source_dir, env=environment, check=False
            )
            passed = result.returncode == 0
            if not passed:
                errors.append(f"{name}: {check} failed (cmake --workflow --preset {preset})")
            lines.append(_summary_of(build_dir, check, passed))
        html = build_dir / "coverage" / "html"
        if "coverage" in checks and html.is_dir():
            destination = reports_dir / f"{name}-coverage"
            shutil.rmtree(destination, ignore_errors=True)
            shutil.copytree(html, destination)
    lines.append("")
    text = "\n".join(lines) + "\n"
    log(text)
    if summary_file is not None:
        with summary_file.open("a", encoding="utf-8") as summary:
            summary.write(text)
    return errors
