#!/usr/bin/env bash
# Native Kubo node on a VPS, as a systemd service. Run there as the user that will own the repo:
#   bash kubo-vps.sh                       # downloads and verifies Kubo from dist.ipfs.tech
#   KUBO_BIN=~/ipfs bash kubo-vps.sh       # or install a binary you already have
# The RPC (5001) and gateway stay on 127.0.0.1; only the swarm port 4001 (tcp+udp) should be public.
set -euo pipefail

DEFAULT_VERSION=v0.43.1
DEFAULT_SHA512=ff53b2428794fc8cca39505d28c15b4cceaef4b90a09284f291f611fcdc8c06399690575fc89cbd4d85ef71f3652581296c6f2e710386f887c8edf36b6e89d71
VERSION=${KUBO_VERSION:-$DEFAULT_VERSION}
if [[ -n ${KUBO_SHA512:-} ]]; then
  SHA512=$KUBO_SHA512
elif [[ $VERSION == "$DEFAULT_VERSION" ]]; then
  SHA512=$DEFAULT_SHA512
else
  echo "KUBO_SHA512 must be set when overriding KUBO_VERSION ($VERSION)" >&2
  exit 1
fi
GATEWAY_PORT=${GATEWAY_PORT:-8080}
export IPFS_PATH=${IPFS_PATH:-$HOME/.ipfs}

if [[ -z ${KUBO_BIN:-} ]]; then
  tmp=$(mktemp -d)
  tarball=kubo_${VERSION}_linux-amd64.tar.gz
  curl -fL --retry 3 -o "$tmp/$tarball" "https://dist.ipfs.tech/kubo/$VERSION/$tarball"
  printf '%s  %s\n' "$SHA512" "$tarball" > "$tmp/$tarball.sha512"
  (cd "$tmp" && sha512sum -c "$tarball.sha512")
  tar -xzf "$tmp/$tarball" -C "$tmp"
  KUBO_BIN=$tmp/kubo/ipfs
fi
sudo install -m 755 "$KUBO_BIN" /usr/local/bin/ipfs

[[ -f $IPFS_PATH/config ]] || ipfs init --profile server >/dev/null
ipfs config Addresses.API /ip4/127.0.0.1/tcp/5001
ipfs config Addresses.Gateway "/ip4/127.0.0.1/tcp/$GATEWAY_PORT"

# QUIC wants larger UDP buffers than most distributions allow
printf 'net.core.rmem_max=7500000\nnet.core.wmem_max=7500000\n' | sudo tee /etc/sysctl.d/99-ipfs-quic.conf >/dev/null
sudo sysctl -q --system

sudo tee /etc/systemd/system/ipfs.service >/dev/null <<EOF
[Unit]
Description=IPFS Kubo node
After=network-online.target
Wants=network-online.target

[Service]
User=$(id -un)
Environment=IPFS_PATH=$IPFS_PATH
ExecStart=/usr/local/bin/ipfs daemon --migrate=true
Restart=on-failure
LimitNOFILE=65536

[Install]
WantedBy=multi-user.target
EOF
sudo systemctl daemon-reload
sudo systemctl enable ipfs
sudo systemctl restart ipfs

# wait for the daemon's API (not just the CLI) before using it
for ((i = 0; i < 60; i++)); do
  [[ -f $IPFS_PATH/api ]] && ipfs id >/dev/null 2>&1 && break
  sleep 1
done
if ((i == 60)); then
  echo "the ipfs service didn't answer within 60 tries (are ports 4001, 5001 and $GATEWAY_PORT free?):" >&2
  sudo journalctl -u ipfs -n 20 --no-pager >&2
  exit 1
fi
ipfs id -f '<id>\n'
