"""Open the local SHP Factory page once the FastAPI server is accepting requests."""

from __future__ import annotations

import time
import urllib.error
import urllib.request
import webbrowser


URL = "http://127.0.0.1:17650"
HEALTH = URL + "/api/settings"


def main() -> None:
    deadline = time.time() + 90.0
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(HEALTH, timeout=1.0) as response:
                if response.status == 200:
                    webbrowser.open(URL)
                    return
        except (OSError, urllib.error.URLError):
            pass
        time.sleep(0.5)


if __name__ == "__main__":
    main()
