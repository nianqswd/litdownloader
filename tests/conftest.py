"""Every test runs against a throw-away data home, never the real one."""
import os
import tempfile

_HOME = tempfile.mkdtemp(prefix="litdl-test-")
os.environ["LITDL_HOME"] = _HOME
os.environ.pop("CLOAKBROWSER_CACHE_DIR", None)
