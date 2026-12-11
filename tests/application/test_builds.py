"""A build as it is on disk: configured per configuration, installed or not."""

from pathlib import Path, PurePosixPath

from csorchestrator.application.builds import build_states
from csorchestrator.domain.checkout import Checkout
from csorchestrator.domain.cscmake_build import CACHE, BuildSetting, FromCheckout, name_sources
from csorchestrator.domain.platform import Architecture, Compiler, Generator, Host, OsVersion
from csorchestrator.toolbox import cscmake
from csorchestrator.toolbox.cscmake import DEBUG, RELEASE

NINJA = cscmake.variant(Host.LINUX, OsVersion.UBUNTU_24_04, Architecture.X64, Compiler.GCC, Generator.NINJA)
FMT = Checkout(id="fmt", url="file:///fmt", ref="main", folder=PurePosixPath("src/fmt"))
CSCMAKE = Checkout(id="csCMake", url="file:///csCMake", ref="main", folder=PurePosixPath("src/csCMake"))
BUILD = cscmake.build(
    id="build/fmt", source=FromCheckout("fmt"), variant=NINJA, configurations=(DEBUG, RELEASE), cscmake="csCMake"
)


def test_a_build_on_disk(tmp_path: Path) -> None:
    steps = name_sources((CSCMAKE, FMT, BUILD), "myproject")
    (state,) = build_states(steps, tmp_path)
    assert [c.configured for c in state.configured] == [False, False] and not state.installed
    assert state.lines()[-1] == "on disk: not configured"
    assert {line.split(":")[0] for line in state.lines()[:-1]} == set(BuildSetting)

    debug = state.step.build_folder(DEBUG)
    install = state.step.install_folder
    assert debug is not None and install is not None
    (tmp_path / debug).mkdir(parents=True)
    (tmp_path / debug / CACHE).write_text("", encoding="utf-8")
    (tmp_path / install).mkdir(parents=True)
    (state,) = build_states(steps, tmp_path)
    assert state.lines()[-1] == "on disk: configured debug"  # an empty install folder: nothing installed
    (tmp_path / install / "lib").mkdir()
    (state,) = build_states(steps, tmp_path)
    assert [(c.configuration, c.configured) for c in state.configured] == [(DEBUG, True), (RELEASE, False)]
    assert state.lines()[-1] == "on disk: configured debug, installed"
