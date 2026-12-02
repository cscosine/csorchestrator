"""The two output streams of a command."""

from enum import Enum


class Stream(Enum):
    STDOUT = "stdout"
    STDERR = "stderr"
