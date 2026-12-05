"""Verify an authenticated API response without logging the key or model text."""

import os
import sys
from urllib.error import HTTPError, URLError

from collector.transport import Sarashina, SourceError

if not os.environ.get("SARASHINA_VPN_INTERFACE"):
    sys.exit("Sarashina VPN probe skipped: no verified tunnel")
try:
    Sarashina(os.environ["SARASHINA_API_KEY"]).complete({
        "model": "sarashina3.2-mini-thinking",
        "reasoning_effort": "low",
        "max_completion_tokens": 200,
        "messages": [{"role": "user", "content": "OKとだけ返してください。"}],
    })
except HTTPError as error:
    sys.exit(f"Sarashina VPN probe returned HTTP {error.code}")
except (URLError, TimeoutError, SourceError) as error:
    sys.exit(f"Sarashina VPN probe failed: {type(error).__name__}")
print("Authenticated Sarashina request succeeded over sara0")
