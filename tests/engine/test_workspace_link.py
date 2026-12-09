"""The workspace placed by the developer: ``<project>/_csw`` a link to the folder their file names (B14)."""

import os
from collections.abc import Iterable
from pathlib import Path

from csorchestrator.domain.diagnostic import Diagnostic, Level
from csorchestrator.engine.profiles import LOCAL_FILE, ProfilesCode, parse_local
from csorchestrator.engine.workspace_link import LinkCode, is_link, link_workspace, remove_link


def _folders(tmp_path: Path) -> tuple[Path, Path]:
    project = tmp_path / "project"
    project.mkdir()
    return project, tmp_path / "big" / "project"


def _codes(diagnostics: Iterable[Diagnostic]) -> list[str]:
    return [d.code for d in diagnostics]


def test_the_link_is_made_once(tmp_path: Path) -> None:
    project, target = _folders(tmp_path)
    linked = link_workspace(project, target)
    assert linked.value == project / "_csw" and is_link(linked.value) and target.is_dir()  # the target created
    assert _codes(linked.diagnostics) == [LinkCode.MADE]
    (project / "_csw" / "build").mkdir()
    assert (target / "build").is_dir()  # written through the link
    again = link_workspace(project, target)
    assert again.value == project / "_csw" and not again.diagnostics  # nothing to do, nothing said


def test_the_link_moves_and_leaves_the_old_folder(tmp_path: Path) -> None:
    project, target = _folders(tmp_path)
    link_workspace(project, target)
    (target / "kept").mkdir()
    other = tmp_path / "other"
    moved = link_workspace(project, other)
    assert _codes(moved.diagnostics) == [LinkCode.MOVED]
    assert Path(os.path.realpath(project / "_csw")) == other.resolve()
    assert (target / "kept").is_dir()  # the old workspace left as it is


def test_a_real_folder_in_the_way(tmp_path: Path) -> None:
    project, target = _folders(tmp_path)
    (project / "_csw").mkdir()
    assert link_workspace(project, target).value is not None  # empty: replaced by the link
    remove_link(project / "_csw")
    (project / "_csw" / "build").mkdir(parents=True)
    refused = link_workspace(project, target)
    assert refused.value is None and _codes(refused.diagnostics) == [LinkCode.IN_THE_WAY]
    assert (project / "_csw" / "build").is_dir() and not is_link(project / "_csw")  # nothing moved


def test_a_target_in_or_around_the_project_is_refused(tmp_path: Path) -> None:
    project, _ = _folders(tmp_path)
    for target in (project, project / "inside", tmp_path):
        refused = link_workspace(project, target)
        assert refused.value is None and _codes(refused.diagnostics) == [LinkCode.TARGET_INVALID]


def test_the_key_in_the_developers_file(tmp_path: Path) -> None:
    path = tmp_path / "project" / LOCAL_FILE
    local = parse_local('workspace = "../big"\n[repos]\n', path)
    assert local.value is not None and local.value.workspace == (tmp_path / "big").resolve()
    home = parse_local('workspace = "~/big"\n', path)
    assert home.value is not None and home.value.workspace == (Path.home() / "big").resolve()
    bad = parse_local("workspace = 3\n", path)
    assert bad.value is None and [d.code for d in bad.diagnostics] == [ProfilesCode.VALUE_INVALID]
    assert all(d.level is Level.ERROR for d in bad.diagnostics)
