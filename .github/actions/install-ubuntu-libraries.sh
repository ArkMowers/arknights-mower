#!/usr/bin/env bash
set -euo pipefail

# These libraries come from Ubuntu. Ignore unrelated feeds on hosted runners.
sources=/etc/apt/sources.list.d/ubuntu.sources
if [[ ! -s "$sources" ]]; then
  sources=/etc/apt/sources.list
fi
apt_options=(-o "Dir::Etc::sourcelist=$sources" -o Dir::Etc::sourceparts=-)
sudo apt-get "${apt_options[@]}" update
sudo apt-get "${apt_options[@]}" install -y "$@"
