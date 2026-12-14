"""What a smoke test of a deployment requires (``Repo.deployment("app").smoke(..., requires=...)``), by name. They
combine in a tuple, and a function that returns such a tuple is a requirement as these::

    def my_app() -> Requires:
        return env(MY_CONFIG="{files}/config.json"), files("tests/config.json")
"""

from csorchestrator.domain.smoke import Apt, Assessor, Env, Files, Requirement, Requires
from csorchestrator.domain.system import is_apt_name

__all__ = ["Assessor", "Requirement", "Requires", "apt", "env", "files"]


def env(**values: str) -> Env:
    """Variables of the program's environment; in a value, ``{folder}``, ``{files}`` and ``{out}`` as in the
    arguments."""
    return Env(tuple(values.items()))


def files(*paths: str) -> Files:
    """Files and folders of the project the deployment does not ship, relative to the project: copied, by their names,
    into ``{files}``."""
    return Files(paths)


def apt(*names: str) -> Apt:
    """Packages of Ubuntu: installed on a runner, looked for on a developer's machine. Those of the deployment's
    ``system-requirements.txt`` are always there."""
    wrong = next((name for name in names if not is_apt_name(name)), None)
    if wrong is not None:
        raise ValueError(f"{wrong!r} is not a name of an apt package")
    return Apt(names)
