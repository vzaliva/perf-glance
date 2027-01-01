"""CPU core kind collector — platform dispatcher."""

import sys

if sys.platform == "darwin":
    from perf_glance.collectors.darwin.topology import *  # noqa: F401,F403
    from perf_glance.collectors.linux.topology import CoreKind  # noqa: F401
else:
    from perf_glance.collectors.linux.topology import *  # noqa: F401,F403
