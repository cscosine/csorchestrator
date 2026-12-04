from pathlib import Path

from csorchestrator.domain.checkout import CheckoutChoice, CheckoutMode
from csorchestrator.domain.key import StepKey
from csorchestrator.domain.profile import (
    AllSteps,
    GroupTarget,
    KeyTarget,
    NamedActions,
    OnlyVariants,
    Profile,
    Selection,
    StepTarget,
    TagTarget,
    Target,
)
from csorchestrator.domain.scope import PerVariant, Variant
from csorchestrator.engine.profiles import LOCAL_FILE, load_local
from csorchestrator.engine.save_profile import SaveCode, profile_text, save_profile

EVERY_KIND = Profile(
    name="mine",
    description='the "debug" builds',
    selections=(
        Selection(target=StepTarget("build/csCore"), actions=NamedActions(("configure", "install"))),
        Selection(target=KeyTarget(StepKey("build/csLie", PerVariant(Variant("debug"))))),
        Selection(target=TagTarget("libs"), variants=OnlyVariants(frozenset({Variant("release"), Variant("debug")}))),
        Selection(target=GroupTarget("checkout"), actions=NamedActions(("status",))),
        Selection(target=AllSteps()),
    ),
    checkouts=(
        ("core", CheckoutChoice(mode=CheckoutMode.KEEP, depth=0)),
        ("build/csLie", CheckoutChoice(ref="feature/x", local_path=Path(Path.cwd().anchor, "me", "csLie"))),
    ),
)


def test_every_kind_of_selection_and_choice_reads_back_the_same(tmp_path: Path) -> None:
    text = profile_text(EVERY_KIND).value
    assert text is not None
    assert text.splitlines()[:3] == ["[profiles.mine]", 'description = "the \\"debug\\" builds"', "select = ["]
    assert '    { step = "build/csLie", variants = ["debug"] },' in text
    assert '[profiles.mine.repos."build/csLie"]' in text
    path = save_profile(tmp_path, EVERY_KIND, taken={"all"}, comment="saved by a test").value
    assert path == tmp_path / LOCAL_FILE
    (loaded,) = (load_local(tmp_path).value or ()).profiles  # type: ignore[union-attr]
    assert loaded.checkouts == EVERY_KIND.checkouts
    assert loaded.selections[0] == EVERY_KIND.selections[0]
    assert loaded.selections[1] == Selection(  # a step in one variant: the step, in that variant
        target=StepTarget("build/csLie"), variants=OnlyVariants(frozenset({Variant("debug")}))
    )
    assert loaded.selections[2:] == EVERY_KIND.selections[2:]


def test_the_text_already_there_is_kept_as_it_is(tmp_path: Path) -> None:
    before = '# my notes\n[repos.core]\npath = "../csCore"   # my clone'  # no newline at the end
    (tmp_path / LOCAL_FILE).write_text(before, encoding="utf-8")
    plain = Profile(name="p2", selections=(Selection(target=AllSteps()),))
    assert save_profile(tmp_path, plain, taken=(), comment="saved on a day").ok
    text = (tmp_path / LOCAL_FILE).read_text(encoding="utf-8")
    assert text.startswith(before + "\n\n# saved on a day\n[profiles.p2]\nselect = [\n    { all = true },\n]\n")


def test_a_name_taken_or_wrong_and_a_file_that_would_not_load_save_nothing(tmp_path: Path) -> None:
    plain = Profile(name="all", selections=(Selection(target=AllSteps()),))
    assert [d.code for d in save_profile(tmp_path, plain, taken={"all"}, comment="c").errors] == [SaveCode.TAKEN]
    wrong = Profile(name="my profile", selections=plain.selections)
    assert [d.code for d in save_profile(tmp_path, wrong, taken=(), comment="c").errors] == [SaveCode.NAME]
    (tmp_path / LOCAL_FILE).write_text("[nonsense]\n", encoding="utf-8")
    fine = Profile(name="p", selections=plain.selections)
    assert not save_profile(tmp_path, fine, taken=(), comment="c").ok
    assert (tmp_path / LOCAL_FILE).read_text(encoding="utf-8") == "[nonsense]\n"  # unchanged


def test_a_target_the_file_cannot_say(tmp_path: Path) -> None:
    class Odd(Target):
        def matches(self, step: object) -> bool:
            return True

        def describe(self) -> str:
            return "odd"

    odd = Profile(name="odd", selections=(Selection(target=Odd()),))
    assert [d.code for d in profile_text(odd).errors] == [SaveCode.NOT_SAVABLE]
    assert not (tmp_path / LOCAL_FILE).exists()
