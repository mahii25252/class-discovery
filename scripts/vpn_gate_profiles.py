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
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener

CSV_URL = "https://www.vpngate.net/api/iphone/"


RELAY_NAME = "public-vpn-102"
RELAY_HOST = RELAY_NAME + ".opengw.net"
PUBLIC_NAME = re.compile(r"public-vpn-[0-9]+")
PUBLIC_OPERATOR = "Daiyuu Nobori"


def profile(row):
    name = row["HostName"]
    if row["CountryShort"] != "JP" or not PUBLIC_NAME.fullmatch(name):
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


def make_cached_profile(directory):
    cached = os.environ.get("VPN_GATE_PROFILE")
    if not cached:
        return
    try:
        addresses = socket.gethostbyname_ex(RELAY_HOST)[2]
    except OSError:
        return
    for endpoint in addresses:
        try:
            options = profile({
                "HostName": RELAY_NAME,
                "CountryShort": "JP",
                "IP": endpoint,
                "OpenVPN_ConfigData_Base64": cached.strip(),
            })
        except (ValueError, binascii.Error):
            continue
        (directory / f"00-{RELAY_NAME}.ovpn").write_text(options, encoding="ascii")
        return RELAY_NAME


def main(directory):
    cached_name = make_cached_profile(directory)
    try:
        with build_opener(ProxyHandler({})).open(CSV_URL, timeout=12) as response:
            body = response.read(12_000_001)
    except (OSError, URLError):
        return
    if len(body) > 12_000_000:
        return
    lines = body.decode("utf-8-sig", errors="replace").splitlines()
    header = next((line[1:] for line in lines if line.startswith("#HostName,")), None)
    if not header:
        return
    rows = csv.DictReader([header, *(line for line in lines if line and line[0] not in "#*")])
    candidates = []
    for row in rows:
        name = row.get("HostName")
        if name == cached_name or not str(row.get("Operator", "")).startswith(PUBLIC_OPERATOR):
            continue
        try:
            options = profile(row)
            candidates.append((name == RELAY_NAME, int(row["Uptime"]), int(row["Score"]), name, options))
        except (KeyError, ValueError, binascii.Error, TypeError):
            continue
    for index, (_, _, _, name, options) in enumerate(sorted(candidates, reverse=True)[:3], 1):
        try:
            addresses = socket.gethostbyname_ex(name + ".opengw.net")[2]
        except OSError:
            continue
        remote = re.search(r"(?m)^remote (\S+) 443$", options)
        if not remote or remote[1] not in addresses:
            continue
        (directory / f"{index:02}-{name}.ovpn").write_text(options, encoding="ascii")



if __name__ == "__main__":
    main(Path(sys.argv[1]))
