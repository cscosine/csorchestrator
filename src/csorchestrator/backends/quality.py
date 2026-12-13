"""What the handlers of a quality step share: the clang-tidy the project pins, the build checked."""

import re
import tomllib
from pathlib import Path

from csorchestrator.ci.quality_work import CLANG_TIDY, QualityCode
from csorchestrator.domain.checkout import Checkout
from csorchestrator.domain.cscmake_build import CsCMakeBuild, FromCheckout, source_step
from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.plan import Plan
from csorchestrator.domain.quality_step import QualityStep
from csorchestrator.domain.result import Result

PYPROJECT = "pyproject.toml"
_PIN = re.compile(rf"\s*{CLANG_TIDY}\s*==\s*([0-9.]+)\s*")


def pinned_clang_tidy(project: Path | None) -> Result[str]:
    """The version in the project's optional dependencies (``clang-tidy==20.1.0``): the same findings everywhere."""
    try:
        data = tomllib.loads((project / PYPROJECT).read_text(encoding="utf-8")) if project is not None else {}
    except (OSError, ValueError):
        data = {}
    for requirements in data.get("project", {}).get("optional-dependencies", {}).values():
        for requirement in requirements:
            found = _PIN.fullmatch(requirement)
            if found:
                return Result.success(found[1])
    message = f"the check tidy is asked, and the project's {PYPROJECT} pins no clang-tidy"
    hint = f'in its development dependencies: "{CLANG_TIDY}==<version>"'
    return Result.failure([Diagnostic.error(QualityCode.CLANG_TIDY, message, hint=hint)])


def build_of(step: QualityStep, plan: Plan) -> tuple[CsCMakeBuild, Checkout | None]:
    """The build the step checks, and the checkout it is of (``None``: the project's own source)."""
    steps = [e.step for e in plan.entries]
    build = next(s for s in steps if s.id == step.build and s.scope == step.scope)
    assert isinstance(build, CsCMakeBuild)  # the project API made both
    checkout = source_step(steps, build.source, build) if isinstance(build.source, FromCheckout) else None
    assert checkout is None or isinstance(checkout, Checkout)  # validated
    return build, checkout
