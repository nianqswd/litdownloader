"""Launch the download browser headless with each proxy setting and show where connections go.

    python tools\\proxy_check.py <folder that holds the browser component (chromium-*)>

Playwright's response.server_addr() is the proxy's address when the browser used a proxy, the
site's address when it connected directly. (chrome://net-internals no longer shows proxy settings.)
A dead custom proxy (127.0.0.1:9) must fail with ERR_PROXY_CONNECTION_FAILED.
"""
import json
import os
import shutil
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
HOME = REPO.parent / "_dev" / "proxy-home"
BROWSER = Path(sys.argv[1]).resolve()
shutil.rmtree(HOME, ignore_errors=True)
HOME.mkdir(parents=True)
os.environ["LITDL_HOME"] = str(HOME)
os.environ["LITDL_NO_IMPORT"] = "1"

from litdownloader import common  # noqa: E402

modes = [{"mode": "system"}, {"mode": "direct"}, {"mode": "custom", "server": "127.0.0.1:9"}]
for index, mode in enumerate(modes):
    common.save_settings({"proxy": mode, "browser_dir": str(BROWSER), "setup_done": True})
    common.isolate_environment()
    from litdownloader import broker
    import cloakbrowser

    label = broker.apply_proxy_to_browser()
    context = cloakbrowser.launch_persistent_context(str(HOME / f"profile-{index}"), headless=True)
    try:
        page = context.new_page()
        for url in ("https://www.example.com/", "https://api.crossref.org/works?rows=0"):
            try:
                response = page.goto(url, timeout=30000)
                print(f"{label:<28} {url:<42} status {response.status}, connected to {response.server_addr()}")
            except Exception as exc:
                print(f"{label:<28} {url:<42} failed: {str(exc).splitlines()[0][:100]}")
    finally:
        context.close()
shutil.rmtree(HOME, ignore_errors=True)
print(json.dumps({"note": "system/custom should show the proxy's address, direct the site's"}))
