"""A machine as a user's, for the second run of a smoke test: only the system, the deployment and what it says to
install. The program runs there; csorchestrator and the assessors stay here (nothing of theirs could hide a need).

- Ubuntu: a container of the bare image of this machine's release. The deployment's own ``install-system-packages.sh``
  runs in it, as a user would run it. A screen is another container's: the packages of a virtual X server would bring
  libraries the program may need and not say.
- macOS: the machine itself, sealed and the same on every Mac, what was added to it out of the program's reach
  (``sandbox-exec``): Homebrew and ``/opt``, ``/usr/local``, the project and its workspace. Nothing of it is changed.
- Windows: a container of the bare Windows Server Core as new as this machine, with the libraries of a Windows with a
  desktop it lacks (``DESKTOP``), this machine's; the image with all of them is of many GB. The program is an
  administrator there. No screen is needed: a window is made there too, seen by nobody."""

import contextlib
import json
import os
import platform
import shlex
import shutil
import sys
import time
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath

from csorchestrator.domain.platform import Host
from csorchestrator.foundation.cancel import CancellationToken
from csorchestrator.foundation.process import Exited, run_process
from csorchestrator.foundation.stream import Stream

SCRIPT = "install-system-packages.sh"
"""csCMake's, in a deployment for Linux that needs packages of the system: it installs them."""
DOCKER = "docker"
UBUNTU = "ubuntu"
WINDOWS = "mcr.microsoft.com/windows/servercore"
WINDOWS_RELEASES = ((26100, "ltsc2025"), (20348, "ltsc2022"))
"""The first build of Windows each image runs on, the newest first."""
DESKTOP = ("opengl32.dll", "glu32.dll")
"""Part of every Windows with a desktop, not of the image."""
SYSTEM32 = PureWindowsPath(r"C:\Windows\System32")
"""Of the container."""
SOCKETS = "/tmp/.X11-unix"  # noqa: S108 - where X has its sockets
SCREEN = ":99"
XVFB = ("Xvfb", SCREEN, "-screen", "0", "1280x1024x24", "-nolisten", "tcp", "-ac")
LIFE = "7200"
"""Seconds a container lasts at most, when nothing is left to remove it."""
TRY_LIMIT = 600.0
"""Seconds for one try: apt-get waits for ever on a connection its server closed."""
TRIES, PAUSE = 4, 3.0
"""Of what needs the network, and the seconds between two."""
APT_SETTINGS = 'Acquire::Retries "3";\nAPT::Update::Error-Mode "any";\n'
"""An index that cannot be downloaded is an error: apt-get's own default goes on without it."""
SANDBOX = "/usr/bin/sandbox-exec"
ADDED_TO_MACOS = ("/opt", "/usr/local")

Say = Callable[[str], object]


@dataclass(frozen=True, kw_only=True)
class CleanNeeds:
    """What a clean machine is made for: the deployment in ``folder``, inside ``shared`` (seen there at the same path,
    with the folder the program starts in). ``apt``: the test's own packages; ``hidden``: folders out of reach
    (macOS)."""

    folder: Path
    shared: Path
    apt: tuple[str, ...] = ()
    display: bool = False
    hidden: tuple[Path, ...] = ()


@dataclass(frozen=True)
class CleanMachine:
    """``start``: the command that starts a program there, from its words, its variables and the folder it starts
    in."""

    start: Callable[[Sequence[str], Mapping[str, str], Path], list[str]]


@dataclass(frozen=True)
class NoMachine:
    """There is none here: ``why``."""

    why: str


@dataclass(frozen=True)
class NotReady:
    """The machine is there, and what the deployment needs could not be installed on it, or it did not start."""

    why: str


Made = CleanMachine | NoMachine | NotReady


@contextlib.contextmanager
def clean_machine(host: Host, needs: CleanNeeds, token: CancellationToken, say: Say) -> Iterator[Made]:
    """For the time of one configuration of a test."""
    if host is Host.LINUX:
        with _ubuntu(needs, token, say) as made:
            yield made
    elif host is Host.MACOS:
        yield _macos(needs)
    else:
        with _windows(needs, token, say) as made:
            yield made


# --- Containers


class _NotReadyError(Exception):
    """Why a container is not ready: for ``_container`` alone."""


@contextlib.contextmanager
def _container(
    system: Host, token: CancellationToken, say: Say, make: Callable[["_Docker", str], CleanMachine]
) -> Iterator[Made]:
    """What ``make`` makes with Docker and a name, when Docker runs containers of ``system``; then removed, with the
    one of its screen."""
    if shutil.which(DOCKER) is None:
        yield NoMachine(f"no {DOCKER} here")
        return
    docker = _Docker(token, say)
    if docker.run("version", "--format", "{{.Server.Os}}", aloud=False) != 0:
        yield NoMachine(f"{DOCKER} does not answer: {docker.why() or 'no reason given'}")
        return
    if docker.said[-1:] != [system.value]:
        yield NoMachine(
            f"{DOCKER} runs containers of {' '.join(docker.said) or 'another system'}, not of {system.value}"
        )
        return
    name = f"cs-smoke-{uuid.uuid4().hex[:12]}"
    try:
        try:
            made: Made = make(docker, name)
        except _NotReadyError as e:
            made = NotReady(str(e))
        yield made
    finally:
        # not with the run's token: a run stopped leaves no container either
        _Docker(CancellationToken(), say).run("rm", "--force", "--volumes", name, _screen_of(name), aloud=False)


def _screen_of(name: str) -> str:
    return f"{name}-screen"


def _pulled(docker: "_Docker", image: str) -> None:
    if docker.run("image", "inspect", image, aloud=False) != 0:
        docker.do("pull", "--quiet", image, tries=TRIES)


def _exec(name: str, program: Sequence[str], variables: Mapping[str, str], out: Path, *options: str) -> list[str]:
    said = [f"--env={key}={value}" for key, value in variables.items()]
    return [DOCKER, "exec", *options, f"--workdir={out}", *said, name, *program]


# --- Ubuntu


def ubuntu_image() -> str | None:
    """The bare image of this machine's release; ``None``: not an Ubuntu."""
    try:
        release = platform.freedesktop_os_release()
    except OSError:
        return None
    return f"{UBUNTU}:{release['VERSION_ID']}" if release.get("ID") == UBUNTU and "VERSION_ID" in release else None


@contextlib.contextmanager
def _ubuntu(needs: CleanNeeds, token: CancellationToken, say: Say) -> Iterator[Made]:
    image = ubuntu_image()
    if image is None:
        yield NoMachine("this machine is not an Ubuntu: no container of its release")
        return
    with _container(Host.LINUX, token, say, lambda docker, name: _ubuntu_made(docker, image, name, needs)) as made:
        yield made


def _ubuntu_made(docker: "_Docker", image: str, name: str, needs: CleanNeeds) -> CleanMachine:
    screen = _screen_of(name)
    _pulled(docker, image)
    options = ["--volume", f"{needs.shared}:{needs.shared}"]
    if needs.display:
        docker.do(
            "run", "--detach", "--rm", "--name", screen, "--ipc=shareable", "--volume", SOCKETS, image, "sleep", LIFE
        )
        _root(docker, screen, _prepared("apt-get update", "apt-get install --yes --no-install-recommends xvfb"))
        docker.do("exec", "--detach", screen, *XVFB)
        # its socket; and its memory, for the images the program gives it
        options += [f"--ipc=container:{screen}", "--volumes-from", screen]
        socket = f"{SOCKETS}/X{SCREEN.removeprefix(':')}"
        docker.do(
            "exec", screen, "sh", "-c", f"for i in $(seq 50); do test -S {socket} && exit 0; sleep 0.2; done; exit 1"
        )
    docker.do("run", "--detach", "--rm", "--name", name, *options, image, "sleep", LIFE)
    script = needs.folder / SCRIPT
    installs = [f"{shlex.quote(str(script))} --yes"] if script.is_file() else []  # it updates the indexes itself
    if needs.apt:
        installs += [] if installs else ["apt-get update"]
        installs.append(f"apt-get install --yes --no-install-recommends {shlex.join(needs.apt)}")
    if installs:
        _root(docker, name, _prepared(*installs))

    def start(program: Sequence[str], environment: Mapping[str, str], out: Path) -> list[str]:
        variables = {"LANG": "C.UTF-8", **({"DISPLAY": SCREEN} if needs.display else {}), **environment}
        return _exec(name, program, variables, out, f"--user={_user()}")

    return CleanMachine(start)


def _user() -> str:
    """This one, so that what the program writes is removed as any file of ours."""
    if sys.platform == "win32":
        raise NotImplementedError("the container of an Ubuntu is made on an Ubuntu")
    return f"{os.getuid()}:{os.getgid()}"


def _prepared(*installs: str) -> str:
    """The shell commands ``installs``, each tried again when it fails: the names of the network may not be resolved for
    a moment."""
    settings = f"printf %s {shlex.quote(APT_SETTINGS)} > /etc/apt/apt.conf.d/80-csorchestrator"
    return "\n".join(("set -e", settings, _again(), *(f"again {command}" for command in installs)))


def _again(limit: float = TRY_LIMIT, pause: float = PAUSE) -> str:
    """The shell function ``again``: a command, tried ``TRIES`` times, each one stopped after ``limit`` seconds."""
    one = f'timeout --kill-after=10 {limit:g} "$@"'
    return f"again() {{ n=1; until {one}; do [ $n -lt {TRIES} ] || exit 1; n=$((n + 1)); sleep {pause:g}; done; }}"


def _root(docker: "_Docker", name: str, commands: str) -> None:
    docker.do("exec", "--env=DEBIAN_FRONTEND=noninteractive", name, "sh", "-c", commands)


class _Docker:
    """Its commands, what they say kept: shown when one fails."""

    def __init__(self, token: CancellationToken, say: Say) -> None:
        self._token, self._say = token, say
        self.said: list[str] = []
        self.wrong: list[str] = []
        """Of ``said``, what came on the error stream."""

    def run(self, *words: str, aloud: bool = True) -> int | None:
        """The exit code; ``None``: stopped, or not started."""
        self.said, self.wrong = [], []
        if aloud:
            self._say(f"$ {shlex.join((DOCKER, *words))}")

        def on_line(line: str, stream: Stream) -> None:
            self.said.append(line)
            if stream is Stream.STDERR:
                self.wrong.append(line)

        try:
            outcome = run_process([DOCKER, *words], on_line, self._token)
        except OSError as e:
            self.wrong.append(str(e))
            return None
        return outcome.code if isinstance(outcome, Exited) else None

    def why(self) -> str:
        """Of the last one, failed: apt's errors, each once, or the last line."""
        errors = dict.fromkeys(line for line in self.said if line.startswith("E: "))
        return "; ".join(errors) or next(iter((*self.wrong[-1:], *self.said[-1:])), "")

    def do(self, *words: str, tries: int = 1) -> None:
        for left in reversed(range(tries)):
            if self.run(*words) == 0:
                return
            if left and not self._token.cancelled:
                time.sleep(PAUSE)
        for line in self.said:
            self._say(line)
        raise _NotReadyError(self.why() or f"{shlex.join((DOCKER, *words[:2]))} failed")


# --- Windows


def windows_image(version: str | None = None) -> str | None:
    """The bare image for this Windows (``10.0.20348``); ``None``: older than every image."""
    build = int((version or platform.version()).split(".")[2])
    return next((f"{WINDOWS}:{tag}" for first, tag in WINDOWS_RELEASES if build >= first), None)


@contextlib.contextmanager
def _windows(needs: CleanNeeds, token: CancellationToken, say: Say) -> Iterator[Made]:
    image = windows_image()
    if image is None:
        yield NoMachine("this Windows is older than the containers of Windows Server 2022")
        return

    def make(docker: _Docker, name: str) -> CleanMachine:
        _pulled(docker, image)
        wait = ("ping", "-n", LIFE, "127.0.0.1")  # a second each
        docker.do("create", "--rm", "--name", name, "--volume", f"{needs.shared}:{needs.shared}", image, *wait)
        here = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32"
        for library in (here / name for name in DESKTOP):
            if library.is_file():
                docker.do("cp", str(library), f"{name}:{SYSTEM32 / library.name}")
        docker.do("start", name)
        return CleanMachine(lambda program, variables, out: _exec(name, program, variables, out))

    with _container(Host.WINDOWS, token, say, make) as made:
        yield made


# --- macOS


def _macos(needs: CleanNeeds) -> Made:
    if not Path(SANDBOX).is_file():
        return NoMachine(f"no {SANDBOX} here")
    profile = sandbox_profile((*(Path(p) for p in ADDED_TO_MACOS), *needs.hidden))
    return CleanMachine(lambda program, environment, out: [SANDBOX, "-p", profile, *program])


def sandbox_profile(hidden: Sequence[Path]) -> str:
    """Everything allowed but reading the folders ``hidden``, by their real paths."""
    folders = " ".join(f"(subpath {json.dumps(str(p.resolve()), ensure_ascii=False)})" for p in hidden)
    return f"(version 1)(allow default)(deny file-read* {folders})"
