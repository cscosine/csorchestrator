"""Profiles: named selections of steps and actions (B15). ``all`` is the standard workflow."""

import re
from dataclasses import dataclass

from csorchestrator.domain.diagnostic import Diagnostic
from csorchestrator.domain.result import Result

TAG_PREFIX = "tag:"
_NAME = r"[A-Za-z0-9][A-Za-z0-9_.\-/]*"
_ACTION = r"[a-z][a-z0-9\-]*"
_SELECTION = re.compile(rf"^(?P<target>(?:{TAG_PREFIX})?{_NAME})(?::(?P<actions>{_ACTION}(?:\+{_ACTION})*))?$")


@dataclass(frozen=True, kw_only=True)
class Selection:
    """A step id or ``tag:<tag>``, with the actions to run (none: the default action of each step)."""

    target: str
    actions: tuple[str, ...] = ()

    @property
    def tag(self) -> str | None:
        return self.target.removeprefix(TAG_PREFIX) if self.target.startswith(TAG_PREFIX) else None

    @classmethod
    def parse(cls, text: str) -> Result["Selection"]:
        """``"<step id>"``, ``"<step id>:<action>+<action>"``, ``"tag:<tag>"``, ``"tag:<tag>:<action>"``."""
        match = _SELECTION.match(text.strip())
        if match is None:
            return Result.failure(
                [
                    Diagnostic.error(
                        "profile.selection.invalid",
                        f"invalid step selection {text!r}",
                        hint='expected "<step id>[:<action>+<action>]" or "tag:<tag>[:<action>]"',
                    )
                ]
            )
        actions = match.group("actions")
        return Result.success(cls(target=match.group("target"), actions=tuple(actions.split("+")) if actions else ()))


@dataclass(frozen=True, kw_only=True)
class Profile:
    """Which steps run and with which actions; the steps not selected are skipped. No selection: every step."""

    name: str
    description: str = ""
    selections: tuple[Selection, ...] = ()


ALL = Profile(name="all", description="every step, its default action: the standard workflow")
