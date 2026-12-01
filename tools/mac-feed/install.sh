#!/bin/bash
# Install the Mac feed job: write the private config, install the launchd agent, load it.
#
# Run it yourself in a terminal. The secret and token are typed hidden into the Python
# helper (macfeed.py install-config); they never pass through this script, argv or the
# environment. Safe to run again: it reloads the agent and offers to keep the config.
set -eu

here=$(cd "$(dirname "$0")" && pwd)
script="$here/macfeed.py"
template="$here/snaphouse-mac-feed.plist.template"
label="local.snaphouse.mac-feed"
agents="$HOME/Library/LaunchAgents"
plist="$agents/$label.plist"

if [ "$(uname -s)" != "Darwin" ]; then
  echo "This installs a launchd agent and only works on macOS." >&2
  exit 1
fi
if [ -z "${HOME:-}" ] || [ ! -f "$script" ] || [ ! -f "$template" ]; then
  echo "Run this from a checkout of the repo (tools/mac-feed)." >&2
  exit 1
fi
py=$(command -v python3 || true)
if [ -z "$py" ] || ! "$py" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)'; then
  echo "Python 3.9 or newer is needed (python3 on the path)." >&2
  exit 1
fi

"$py" "$script" install-config

mkdir -p "$agents"
tmp=$(mktemp "$agents/.mac-feed.XXXXXX")
trap 'rm -f "$tmp"' EXIT
"$py" "$script" render-plist "$py" "$script" "$template" >"$tmp"
if command -v plutil >/dev/null 2>&1; then
  plutil -lint "$tmp" >/dev/null
fi
chmod 644 "$tmp"
mv "$tmp" "$plist"
trap - EXIT

# Reload: a bootout of an agent that is not loaded is not an error here.
launchctl bootout "gui/$(id -u)/$label" >/dev/null 2>&1 || true
launchctl bootstrap "gui/$(id -u)" "$plist"

echo "Installed the Mac feed: it runs every 2 minutes. Log: ~/Library/Logs/snaphouse-mac-feed.log"
