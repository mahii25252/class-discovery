"""Construct the approved OpenVPN profile from the public VPN Gate list."""

import base64
import binascii
import csv
import ipaddress
import os
from pathlib import Path
import re
import sys
import socket
from urllib.request import ProxyHandler, build_opener

CSV_URL = "https://www.vpngate.net/api/iphone/"


RELAY_NAME = "public-vpn-102"
RELAY_HOST = RELAY_NAME + ".opengw.net"


def profile(row):
    name = row["HostName"]
    if row["CountryShort"] != "JP" or name != RELAY_NAME:
        raise ValueError("relay is outside the selected pool")
    host = ipaddress.IPv4Address(row["IP"])
    if not host.is_global:
        raise ValueError("relay address is not public")
    raw = base64.b64decode(row["OpenVPN_ConfigData_Base64"], validate=True).decode("ascii", errors="ignore")
    endpoint = re.search(r"(?m)^remote\s+(\S+)\s+(\d+)\s*$", raw)
    if not endpoint or endpoint[1] != str(host) or endpoint[2] != "443":
        raise ValueError("expected the advertised TCP endpoint")
    if not re.search(r"(?m)^proto[ \t]+tcp(?:-client)?[ \t]*\r?$", raw):
        raise ValueError("expected TCP")
    # Rebuild the profile instead of allowing relay-supplied OpenVPN directives.
    authentication = []
    for tag in ("ca", "cert", "key"):
        matches = re.findall(
            rf"(?m)^<{tag}>\s*\r?\n((?:-----BEGIN [A-Z ]+-----\r?\n"
            r"[A-Za-z0-9+/=\r\n]+-----END [A-Z ]+-----\s*\r?\n)+)"
            rf"^</{tag}>[ \t]*\r?$",
            raw,
        )
        if len(matches) != 1:
            raise ValueError(f"invalid {tag} block")
        authentication.append(f"<{tag}>\n{matches[0].strip()}\n</{tag}>\n")
    options = f"""client
dev sara0
dev-type tun
proto tcp-client
remote {host} 443
nobind
route-nopull
script-security 1
remote-cert-tls server
data-ciphers AES-128-CBC
auth SHA1
connect-timeout 9
connect-retry 1 2
connect-retry-max 1
tls-exit
verb 3
"""
    return options + "".join(authentication)


def main(directory):
    cached = os.environ.get("VPN_GATE_PROFILE")
    if cached:
        # The cache came from the official list. Require the exact relay's current
        # DNS address to agree with the cached endpoint before starting OpenVPN.
        for endpoint in socket.gethostbyname_ex(RELAY_HOST)[2]:
            try:
                options = profile({
                    "HostName": RELAY_NAME,
                    "CountryShort": "JP",
                    "IP": endpoint,
                    "OpenVPN_ConfigData_Base64": cached.strip(),
                })
            except (ValueError, binascii.Error):
                continue
            (directory / f"{RELAY_NAME}.ovpn").write_text(options, encoding="ascii")
            return
    with build_opener(ProxyHandler({})).open(CSV_URL, timeout=15) as response:
        body = response.read(12_000_001)
    if len(body) > 12_000_000:
        raise ValueError("relay list is too large")
    lines = body.decode("utf-8-sig", errors="replace").splitlines()
    header = next(line[1:] for line in lines if line.startswith("#HostName,"))
    rows = csv.DictReader([header, *(line for line in lines if line and line[0] not in "#*")])
    for row in rows:
        if row.get("HostName") != RELAY_NAME:
            continue
        try:
            options = profile(row)
        except (KeyError, ValueError, binascii.Error):
            continue
        (directory / f"{RELAY_NAME}.ovpn").write_text(options, encoding="ascii")
        return
    print(f"Approved VPN Gate relay {RELAY_NAME}.opengw.net is unavailable in the public list.")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
