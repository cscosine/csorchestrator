"""What a smoke test of a deployment requires and what is expected of it, by name
(``Repo.deployment("app").smoke(..., requires=..., assessor=...)``).

Requirements combine in a tuple, and a function that returns such a tuple is a requirement as these::

    def my_app() -> Requires:
        return qt_gui(), env(MY_CONFIG="{files}/config.json"), files("tests/config.json")

Assessors, one or several, all asked: the project's own, ``Assessor("tests/assess.py", "solved")``, and the common
``output_has``, ``file_written``, ``opengl``, which need no file. The project's own is a function given the run
(``csorchestrator.api.SmokeRun``) that returns what is wrong, a line each.
"""

from csorchestrator.domain.smoke import (
    AnyAssessor,
    Apt,
    Assessor,
    Display,
    Env,
    Files,
    FileWritten,
    OpenGL,
    OutputHas,
    Requirement,
    Requires,
    SoftwareOpenGL,
)
from csorchestrator.domain.system import is_apt_name

__all__ = [
    "AnyAssessor",
    "Assessor",
    "Requirement",
    "Requires",
    "apt",
    "display",
    "env",
    "file_written",
    "files",
    "opengl",
    "output_has",
    "qt_gui",
    "runner_env",
    "software_opengl",
]
QT_SOFTWARE_OPENGL = "opengl32sw.dll"
"""The library Qt loads with ``QT_OPENGL=software``."""


def env(**values: str) -> Env:
    """Variables of the program's environment; in a value, ``{folder}``, ``{files}`` and ``{out}`` as in the
    arguments."""
    return Env(tuple(values.items()))


def runner_env(**values: str) -> Env:
    """As ``env``, on GitHub only."""
    return Env(tuple(values.items()), on_runner=True)


def files(*paths: str) -> Files:
    """Files and folders of the project the deployment does not ship, relative to the project: copied, by their names,
    into ``{files}``."""
    return Files(paths)


def apt(*names: str) -> Apt:
    """Packages of Ubuntu: installed on a runner, looked for on a developer's machine. Those of the
    deployment's ``install-system-packages.sh`` are always there."""
    wrong = next((name for name in names if not is_apt_name(name)), None)
    if wrong is not None:
        raise ValueError(f"{wrong!r} is not a name of an apt package")
    return Apt(names)


def display() -> Display:
    """A screen. On a developer's machine the session's; on a Linux runner, or without a session, a virtual X server
    (``xvfb-run``: installed on a runner)."""
    return Display()


def software_opengl(library: str = "opengl32.dll") -> SoftwareOpenGL:
    """OpenGL without a GPU, on a Windows runner: Mesa's, next to the program under the name it loads. Elsewhere
    nothing is added: a Linux runner has Mesa, a developer's machine its own."""
    return SoftwareOpenGL(library)


def qt_gui() -> Requires:
    """A program with windows of Qt, OpenGL included: a screen, Qt's messages in the output and, on GitHub, the software
    OpenGL."""
    return (
        display(),
        software_opengl(QT_SOFTWARE_OPENGL),
        env(QT_FORCE_STDERR_LOGGING="1"),  # a GUI program of Windows has no console
        runner_env(QT_OPENGL="software", GALLIUM_DRIVER="llvmpipe"),
    )


def output_has(text: str) -> OutputHas:
    """``text`` is in the output of the program."""
    return OutputHas(text)


def file_written(name: str) -> FileWritten:
    """The program wrote the file ``name``, not empty, in ``{out}``."""
    return FileWritten(name)


def opengl(major: int, minor: int) -> OpenGL:
    """The program says the version of its OpenGL context (``OpenGL 4.5`` in its output): this one or a later one."""
    return OpenGL(major, minor)
