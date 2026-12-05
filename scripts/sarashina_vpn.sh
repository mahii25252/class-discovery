#!/usr/bin/env bash
# GitHub-hosted Linux runner. Only sockets explicitly bound to sara0 use this table.
set -euo pipefail

directory="${RUNNER_TEMP:?}/sarashina-vpn"
stop() {
  if [[ -s "$directory/openvpn.pid" ]]; then
    sudo kill "$(sudo cat "$directory/openvpn.pid")" 2>/dev/null || true
  fi
  sudo ip rule del pref 17600 oif sara0 lookup 176 2>/dev/null || true
  sudo ip route flush table 176 2>/dev/null || true
  sudo rm -f -- "$directory/openvpn.pid" "$directory/auth.txt"
}

if [[ "${1:-}" == stop ]]; then
  stop
  exit 0
fi

umask 077
mkdir -p "$directory"
python3 scripts/vpn_gate_profiles.py "$directory"
shopt -s nullglob
profiles=("$directory"/*.ovpn)
for profile in "${profiles[@]}"; do
  stop
  echo "Trying VPN Gate relay $(basename "$profile" .ovpn)"
  printf 'vpn\nvpn\n' > "$directory/auth.txt"
  if ! sudo openvpn --config "$profile" --auth-user-pass "$directory/auth.txt" --auth-nocache \
    --verify-x509-name opengw.net name --daemon --writepid "$directory/openvpn.pid" --log "$directory/openvpn.log"; then
    continue
  fi
  for _ in {1..18}; do
    if sudo grep -Eq 'Initialization Sequence Completed|AUTH_FAILED|VERIFY ERROR|Exiting due to fatal error' "$directory/openvpn.log"; then
      break
    fi
    sleep 1
  done
  if ! sudo grep -q 'Initialization Sequence Completed' "$directory/openvpn.log"; then
    sudo tail -n 8 "$directory/openvpn.log" || true
    continue
  fi
  sudo ip route add unreachable default metric 32767 table 176
  sudo ip route add default dev sara0 table 176
  sudo ip rule add pref 17600 oif sara0 lookup 176
  status=$(curl --ipv4 --interface 'if!sara0' --noproxy '*' --connect-timeout 5 --max-time 10 \
    --silent --output /dev/null --write-out '%{http_code}' https://api.sarashina.ai/v1/models) || status=000
  echo "Sarashina VPN check HTTP $status"
  if [[ "$status" == 200 || "$status" == 401 ]]; then
    printf 'SARASHINA_VPN_INTERFACE=sara0\n' >> "$GITHUB_ENV"
    exit 0
  fi
  if [[ "$status" == 403 ]]; then
    # A reachable service has declined the connection. Do not rotate relays to retry it.
    break
  fi
done

stop
echo '::warning::Sarashina VPN unavailable. Using the registered official sources.'
