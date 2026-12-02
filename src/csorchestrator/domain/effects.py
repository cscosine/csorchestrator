"""What running an action does beyond its own folders (B3): the policy and the pre-flight decide from these."""

from enum import Enum


class Effect(Enum):
    SYSTEM_MODIFY = "system-modify"  # installs or changes something on the host (packages, settings)
    PRIVILEGED = "privileged"  # needs administrator rights
    NETWORK = "network"  # downloads or talks to a server
    INTERACTIVE = "interactive"  # needs a person (a prompt, a window)
    DESTRUCTIVE = "destructive"  # deletes or overwrites work: confirmed first (B15)
