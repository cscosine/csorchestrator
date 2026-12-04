"""csorchestrator's handlers of its own step kinds, one table per backend: every kind of ``domain`` in each backend
(a test checks it). A project's own kinds come as extensions (``api.extension``)."""

from csorchestrator.backends.backend import Handlers
from csorchestrator.backends.github import GitHubContext
from csorchestrator.backends.github_checkout import checkout_fragment
from csorchestrator.backends.local import LocalContext
from csorchestrator.backends.local_checkout import run_checkout
from csorchestrator.domain.checkout import Checkout

LOCAL: Handlers[LocalContext] = Handlers()
LOCAL.handles(Checkout)(run_checkout)

GITHUB: Handlers[GitHubContext] = Handlers()
GITHUB.handles(Checkout)(checkout_fragment)
