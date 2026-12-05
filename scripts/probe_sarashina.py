"""Verify an authenticated API response without logging the key or model text."""

import os
import sys
from urllib.error import HTTPError, URLError

from collector.transport import Sarashina

if not os.environ.get("SARASHINA_VPN_INTERFACE"):
    sys.exit("Sarashina VPN probe skipped: no verified tunnel")
try:
    result = Sarashina(os.environ["SARASHINA_API_KEY"]).complete({
        "model": "sarashina3.2-mini-thinking",
        "reasoning_effort": "low",
        "max_completion_tokens": 200,
        "response_format": {"type": "json_object"},
        "messages": [{"role": "user", "content": 'JSONオブジェクト {"ok": true} だけを返してください。'}],
    })
except HTTPError as error:
    sys.exit(f"Sarashina VPN probe returned HTTP {error.code}")
except (URLError, TimeoutError, ValueError) as error:
    sys.exit(f"Sarashina VPN probe failed: {type(error).__name__}")
if result != {"ok": True}:
    sys.exit("Sarashina VPN probe returned an unexpected result")
print("Authenticated Sarashina request succeeded over sara0")
