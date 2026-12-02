from pathlib import PurePosixPath as P

from csorchestrator.domain.claims import Claim, ClaimCode, ClaimTable, File, Folder
from csorchestrator.domain.key import StepKey

CORE = "git https://github.com/cscosine/csCore@main"
LIE = "git https://github.com/cscosine/csLie@main"


def test_overlap() -> None:
    folder = Folder(P("src/a"))
    assert folder.overlaps(Folder(P("src/a"))) and folder.overlaps(Folder(P("src/a/sub")))
    assert Folder(P("src/a/sub")).overlaps(folder)
    assert folder.overlaps(File(P("src/a/x.txt"))) and File(P("src/a/x.txt")).overlaps(folder)
    assert not folder.overlaps(Folder(P("src/ab"))) and not folder.overlaps(File(P("b")))
    assert File(P("a")).overlaps(File(P("a"))) and not File(P("a")).overlaps(File(P("b")))
    assert Folder(P("src")).overlaps(folder)  # a parent folder covers it
    assert Folder(P("x")).overlaps(File(P("x"))) and Claim(Folder(P("x")), "c") != Claim(File(P("x")), "c")
    assert (Folder(P("x")).describe(), File(P("x/y")).describe()) == ("folder x", "file x/y")


def test_same_place_different_content_is_a_conflict() -> None:
    table = ClaimTable()
    assert table.add(StepKey("checkout/a"), Claim(Folder(P("src/a")), CORE)) == ()
    conflicts = table.add(StepKey("checkout/b"), Claim(Folder(P("src/a")), LIE))
    assert [(d.code, d.step) for d in conflicts] == [(ClaimCode.CONFLICT, StepKey("checkout/b"))]
    assert "both write folder src/a" in conflicts[0].message and "'checkout/a'" in conflicts[0].message


def test_nested_places_are_a_conflict() -> None:
    table = ClaimTable()
    table.add(StepKey("a"), Claim(Folder(P("src")), CORE))
    (conflict,) = table.add(StepKey("b"), Claim(Folder(P("src/b")), LIE))
    assert "one inside the other" in conflict.message


def test_same_content_and_same_step_are_no_conflict() -> None:
    table = ClaimTable()
    table.add(StepKey("a"), Claim(Folder(P("src/a")), CORE))
    assert table.add(StepKey("b"), Claim(Folder(P("src/a")), CORE)) == ()  # the same work: done once (make_plan)
    own = ClaimTable()
    own.add(StepKey("a"), Claim(Folder(P("src/a")), CORE))
    assert own.add(StepKey("a"), Claim(File(P("src/a/stamp")), "x")) == ()  # a step's own claims never conflict
