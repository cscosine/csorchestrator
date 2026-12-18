"""The clean machine of a smoke test: a container of a bare Ubuntu (here a ``docker`` that only
notes what it is asked; the real one: ``slow``), macOS without what was added to it."""

import os
import platform
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from csorchestrator.ci import clean_machine as clean
from csorchestrator.ci.clean_machine import (
    APT_SETTINGS,
    CleanMachine,
    CleanNeeds,
    Made,
    NoMachine,
    NotReady,
    clean_machine,
    sandbox_profile,
    ubuntu_image,
    windows_image,
)
from csorchestrator.domain.platform import Host
from csorchestrator.foundation.cancel import CancellationToken

posix = pytest.mark.skipif(sys.platform == "win32", reason="docker is a shell script here")

DOCKER = """#!/bin/sh
echo "$*" | tr '\\n' ' ' >> "{log}"; echo >> "{log}"
case "$*" in version*) echo {system};; esac
case "$*" in {fails}) echo "Get:1 an index"; echo "E: {why}" >&2; exit 1;; esac
"""


class Docker:
    """A ``docker`` first on ``PATH``."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.tools, self.log = tmp_path / "tools", tmp_path / "docker.log"
        self.system = "linux"
        self.tools.mkdir()
        self.fail("nothing at all", "")
        monkeypatch.setenv("PATH", f"{self.tools}{os.pathsep}{os.environ['PATH']}")
        monkeypatch.setattr(clean, "ubuntu_image", lambda: "ubuntu:24.04")
        monkeypatch.setattr(clean, "PAUSE", 0.0)

    def fail(self, pattern: str, why: str) -> None:
        docker = self.tools / "docker"
        docker.write_text(DOCKER.format(system=self.system, log=self.log, fails=f"*'{pattern}'*", why=why))
        docker.chmod(0o755)

    def asked(self) -> list[str]:
        return [line.strip() for line in self.log.read_text().splitlines()]


@pytest.fixture
def docker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Docker:
    return Docker(tmp_path, monkeypatch)


def _needs(tmp_path: Path, *, script: bool = True, display: bool = False, apt: tuple[str, ...] = ()) -> CleanNeeds:
    folder = tmp_path / "shared/app"
    folder.mkdir(parents=True)
    if script:
        (folder / clean.SCRIPT).write_text("#!/bin/sh\n")
    return CleanNeeds(folder=folder, shared=tmp_path / "shared", display=display, apt=apt)


def _made(needs: CleanNeeds, host: Host = Host.LINUX) -> tuple[Made, list[str]]:
    lines: list[str] = []
    with clean_machine(host, needs, CancellationToken(), lines.append) as made:
        return made, lines


@posix
def test_a_container_of_the_bare_image(tmp_path: Path, docker: Docker) -> None:
    """The deployment's own script in it, as root; the program as this user; the container removed."""
    needs = _needs(tmp_path, apt=("libfoo",))
    made, _ = _made(needs)

    assert isinstance(made, CleanMachine)
    command = made.start(["/p/bin/app", "--smoke"], {"A": "1 2"}, tmp_path / "shared/out")
    asked = docker.asked()
    started = next(line for line in asked if line.startswith("run "))
    assert f"--volume {needs.shared}:{needs.shared} ubuntu:24.04 sleep" in started
    (installed,) = (line for line in asked if clean.SCRIPT in line)
    assert "--user" not in installed
    at = [installed.index(t) for t in (f"again {needs.folder}/{clean.SCRIPT} --yes", "recommends libfoo")]
    assert at == sorted(at)
    assert asked[-1].startswith("rm --force --volumes cs-smoke-")
    assert not any("Xvfb" in line for line in asked)

    name = command[command.index("/p/bin/app") - 1]
    assert name in started and name in asked[-1]
    assert command[:2] == ["docker", "exec"] and command[-2:] == ["/p/bin/app", "--smoke"]
    assert f"--user={clean._user()}" in command and "--env=A=1 2" in command
    assert f"--workdir={tmp_path / 'shared/out'}" in command and "--env=DISPLAY=:99" not in command


@posix
def test_the_screen_is_another_container(tmp_path: Path, docker: Docker) -> None:
    """Its packages are not the program's."""
    made, _ = _made(_needs(tmp_path, display=True))

    assert isinstance(made, CleanMachine)
    assert "--env=DISPLAY=:99" in made.start(["app"], {}, tmp_path)
    screen, program = (line for line in docker.asked() if line.startswith("run "))
    name = screen.split("--name ")[1].split()[0]
    assert f"--volumes-from {name}" in program and f"--ipc=container:{name}" in program
    (xvfb,) = (line for line in docker.asked() if "recommends xvfb" in line)
    assert f" {name} " in xvfb
    assert docker.asked()[-1].endswith(name)


@posix
def test_a_deployment_that_needs_no_package(tmp_path: Path, docker: Docker) -> None:
    made, _ = _made(_needs(tmp_path, script=False))
    assert isinstance(made, CleanMachine) and not any("apt-get" in line for line in docker.asked())


@posix
def test_what_cannot_be_installed(tmp_path: Path, docker: Docker) -> None:
    """Why, from apt; nothing is left."""
    docker.fail(clean.SCRIPT, "Unable to locate package libfoo")
    made, lines = _made(_needs(tmp_path))
    assert made == NotReady("E: Unable to locate package libfoo")
    assert "Get:1 an index" in lines
    assert docker.asked()[-1].startswith("rm ")


@posix
def test_no_container_here(tmp_path: Path, docker: Docker, monkeypatch: pytest.MonkeyPatch) -> None:
    needs = _needs(tmp_path)
    docker.fail("version", "permission denied")
    made, _ = _made(needs)
    assert isinstance(made, NoMachine) and "E: permission denied" in made.why

    monkeypatch.setattr(shutil, "which", lambda name: None)
    assert _made(needs)[0] == NoMachine("no docker here")
    monkeypatch.setattr(clean, "ubuntu_image", lambda: None)
    made, _ = _made(needs)
    assert isinstance(made, NoMachine) and "not an Ubuntu" in made.why


@posix
def test_a_container_of_windows(tmp_path: Path, docker: Docker, monkeypatch: pytest.MonkeyPatch) -> None:
    """No screen, no user: an administrator of a server. With Docker on containers of Linux, there is none."""
    monkeypatch.setattr(platform, "version", lambda: "10.0.26200")
    monkeypatch.setenv("SYSTEMROOT", str(tmp_path / "Windows"))
    (tmp_path / "Windows/System32").mkdir(parents=True)
    (tmp_path / "Windows/System32/opengl32.dll").touch()
    needs = _needs(tmp_path, script=False, display=True)
    made, _ = _made(needs, Host.WINDOWS)
    assert made == NoMachine("docker runs containers of linux, not of windows")

    docker.system = "windows"
    docker.fail("nothing at all", "")
    made, _ = _made(needs, Host.WINDOWS)
    assert isinstance(made, CleanMachine)
    command = made.start(["app.exe", "x"], {"A": "1"}, tmp_path)
    assert command[:4] == ["docker", "exec", f"--workdir={tmp_path}", "--env=A=1"]
    assert command[-2:] == ["app.exe", "x"]
    created, copied, started = (line for line in docker.asked() if line.startswith(("create ", "cp ", "start ")))
    assert f"--volume {needs.shared}:{needs.shared} {clean.WINDOWS}:ltsc2025 ping" in created
    assert copied.endswith(r":C:\Windows\System32\opengl32.dll") and started.split()[1] in created
    assert docker.asked()[-1].startswith("rm --force --volumes cs-smoke-")


def test_the_image_of_this_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    assert windows_image("10.0.20348") == f"{clean.WINDOWS}:ltsc2022"
    assert windows_image("10.0.26100") == f"{clean.WINDOWS}:ltsc2025"
    monkeypatch.setattr(platform, "version", lambda: "10.0.19045")
    made, _ = _made(CleanNeeds(folder=Path(), shared=Path()), Host.WINDOWS)
    assert isinstance(made, NoMachine) and "older" in made.why


def test_the_image_of_this_release(monkeypatch: pytest.MonkeyPatch) -> None:
    def release(**said: str) -> None:
        monkeypatch.setattr(platform, "freedesktop_os_release", lambda: said)

    release(ID="ubuntu", VERSION_ID="26.04")
    assert ubuntu_image() == "ubuntu:26.04"
    release(ID="debian", VERSION_ID="13")
    assert ubuntu_image() is None


@posix
def test_the_network_comes_late(tmp_path: Path) -> None:
    """The commands given to the container, with an ``apt-get`` whose first update fails."""
    tools, log = tmp_path / "tools", tmp_path / "log"
    tools.mkdir()
    apt = tools / "apt-get"
    apt.write_text(f'#!/bin/sh\necho "$*" >> {log}\n[ "$(grep -c update {log})" -ge 2 ]\n')
    apt.chmod(0o755)
    commands = clean._prepared("apt-get update", "echo installed").replace(
        "/etc/apt/apt.conf.d/80-csorchestrator", str(tmp_path / "conf")
    )
    commands = commands.replace(f"sleep {clean.PAUSE:g}", "sleep 0")
    environment = {"PATH": f"{tools}:/usr/bin:/bin"}

    done = subprocess.run(["sh", "-c", commands], capture_output=True, text=True, env=environment, check=False)

    assert done.returncode == 0 and done.stdout == "installed\n", done.stderr
    assert log.read_text().splitlines() == ["update", "update"]
    assert (tmp_path / "conf").read_text() == APT_SETTINGS

    apt.write_text("#!/bin/sh\nexit 100\n")
    assert subprocess.run(["sh", "-c", commands], env=environment, check=False).returncode == 1


@posix
def test_macos_without_what_was_added(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sandbox = tmp_path / "sandbox-exec"
    needs = CleanNeeds(folder=tmp_path, shared=tmp_path, hidden=(tmp_path / 'a "b"',))
    monkeypatch.setattr(clean, "SANDBOX", str(sandbox))
    assert isinstance(_made(needs, Host.MACOS)[0], NoMachine)
    sandbox.touch()
    made, _ = _made(needs, Host.MACOS)
    assert isinstance(made, CleanMachine)
    command = made.start(["bin/app", "x"], {}, tmp_path)
    assert command[0] == str(sandbox) and command[-2:] == ["bin/app", "x"]
    assert '(deny file-read* (subpath "/opt") (subpath "/usr/local")' in command[2]
    assert '/a \\"b\\"")' in command[2]


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS's sandbox")
def test_the_sandbox_of_macos(tmp_path: Path) -> None:
    for name in ("hidden", "seen"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "file").write_text("text")
    profile = sandbox_profile([tmp_path / "hidden"])
    for name, expected in (("hidden", False), ("seen", True)):
        command = [clean.SANDBOX, "-p", profile, "/bin/cat", str(tmp_path / name / "file")]
        assert (subprocess.run(command, capture_output=True, check=False).returncode == 0) is expected


@pytest.mark.slow
@pytest.mark.requires("docker")
@pytest.mark.skipif(sys.platform != "linux" or ubuntu_image() is None, reason="a container of this Ubuntu")
def test_a_real_container(tmp_path: Path) -> None:
    """A program that needs a package its deployment installs, then one it does not say."""
    needs = _needs(tmp_path, script=False)
    script = needs.folder / clean.SCRIPT
    script.write_text('#!/bin/sh\nset -e\napt-get update\napt-get install --no-install-recommends "$@" file\n')
    script.chmod(0o755)
    out = needs.shared / "out"
    out.mkdir()
    with clean_machine(Host.LINUX, needs, CancellationToken(), print) as made:
        assert isinstance(made, CleanMachine), made
        program = ["sh", "-c", "file --version > written; id -u >> written; command -v python3 git"]
        done = subprocess.run(made.start(program, {}, out), capture_output=True, text=True, check=False)
        assert done.returncode != 0 and done.stdout == ""  # neither python3 nor git is there
        written = (out / "written").read_text()
        assert written.startswith("file-") and written.splitlines()[-1] == clean._user().split(":")[0]
        name = made.start(["true"], {}, out)[-2]
    assert name not in subprocess.run(["docker", "ps", "-a"], capture_output=True, text=True, check=False).stdout


@pytest.mark.skipif(sys.platform != "linux", reason="the shell of an Ubuntu container")
def test_an_install_that_hangs_is_stopped_and_tried_again(tmp_path: Path) -> None:
    hangs_once = f"test -e {tmp_path}/tried || {{ touch {tmp_path}/tried; exec sleep 60; }}"
    script = f"{clean._again(limit=0.5, pause=0)}\nagain sh -c {shlex.quote(hangs_once)}\necho done"
    ran = subprocess.run(["sh", "-c", script], capture_output=True, text=True, timeout=30, check=False)
    assert (ran.returncode, ran.stdout) == (0, "done\n")
