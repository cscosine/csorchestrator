"""csorchestrator's handlers of its own step kinds, one table per backend: every kind of ``domain`` in each backend
(a test checks it). A project's own kinds come as extensions (``api.extension``)."""

from csorchestrator.backends.backend import Handlers
from csorchestrator.backends.github import GitHubContext
from csorchestrator.backends.github_checkout import checkout_fragment
from csorchestrator.backends.github_cscmake import cscmake_fragment
from csorchestrator.backends.local import LocalContext
from csorchestrator.backends.local_checkout import run_checkout
from csorchestrator.backends.local_cscmake import check_cscmake, run_cscmake
from csorchestrator.domain.checkout import Checkout
from csorchestrator.domain.cscmake_build import CsCMakeBuild

LOCAL: Handlers[LocalContext] = Handlers()
LOCAL.handles(Checkout)(run_checkout)
LOCAL.handles(CsCMakeBuild)(run_cscmake)
LOCAL.checks(CsCMakeBuild)(check_cscmake)

GITHUB: Handlers[GitHubContext] = Handlers()
GITHUB.handles(Checkout)(checkout_fragment)
GITHUB.handles(CsCMakeBuild)(cscmake_fragment)
