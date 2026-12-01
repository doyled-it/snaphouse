#!/bin/bash
# Install the Mac feed job: write the private config, copy the job next to it, install the
# launchd agent and load it.
#
# Run it yourself in a terminal on the Mac, logged in at the screen. The secret and token are
# typed hidden into the Python helper (macfeed.py install-config); they never pass through
# this script, argv or the environment. Safe to run again: it offers to keep the config,
# updates the installed copy of the job and reloads the agent.
set -eu

here=$(cd "$(dirname "$0")" && pwd)
checkout=$(cd "$here/../.." && pwd)
source_script="$here/macfeed.py"
template="$here/snaphouse-mac-feed.plist.template"
label="local.snaphouse.mac-feed"
agents="$HOME/Library/LaunchAgents"
plist="$agents/$label.plist"
appdir="$HOME/Library/Application Support/snaphouse-mac-feed"
installed="$appdir/macfeed.py"

if [ "$(uname -s)" != "Darwin" ]; then
  echo "This installs a launchd agent and only works on macOS." >&2
  exit 1
fi
if [ -z "${HOME:-}" ] || [ ! -f "$source_script" ] || [ ! -f "$template" ]; then
  echo "Run this from a checkout of the repo (tools/mac-feed)." >&2
  exit 1
fi
if ! launchctl print "gui/$(id -u)" >/dev/null 2>&1; then
  echo "There is no login session for launchd here (ssh, or nobody logged in)." >&2
  echo "Log in at the Mac and run this in a Terminal there." >&2
  exit 1
fi

# A python the job can rely on: not inside this checkout or a venv, 3.9 or newer.
usable_python() {
  [ -x "$1" ] && "$1" "$source_script" check-python "$1" "$checkout" >/dev/null 2>&1
}
py=""
if usable_python /usr/bin/python3; then
  py=/usr/bin/python3
else
  old_ifs=$IFS
  IFS=:
  for dir in $PATH; do
    if [ -n "$dir" ] && usable_python "$dir/python3"; then
      py="$dir/python3"
      break
    fi
  done
  IFS=$old_ifs
fi
if [ -z "$py" ]; then
  echo "No usable python3 (3.9 or newer, outside this checkout and any venv). Install the Xcode command line tools or Homebrew python and try again." >&2
  exit 1
fi

"$py" "$source_script" install-config

# The job runs from a private copy, so removing or switching this checkout never changes
# what runs every 2 minutes. Run this script again to update it.
copy_tmp=$(mktemp "$appdir/.macfeed.XXXXXX")
plist_tmp=""
trap 'rm -f "$copy_tmp" "$plist_tmp"' EXIT
cp "$source_script" "$copy_tmp"
chmod 700 "$copy_tmp"
mv "$copy_tmp" "$installed"

mkdir -p "$agents"
plist_tmp=$(mktemp "$agents/.mac-feed.XXXXXX")
"$py" "$installed" render-plist "$py" "$installed" "$template" >"$plist_tmp"
if command -v plutil >/dev/null 2>&1; then
  plutil -lint "$plist_tmp" >/dev/null
fi
chmod 644 "$plist_tmp"
mv "$plist_tmp" "$plist"

# Reload: a bootout of an agent that is not loaded is not an error here. A bootstrap right
# after a bootout can fail once while launchd settles, so it is tried twice.
launchctl bootout "gui/$(id -u)/$label" >/dev/null 2>&1 || true
if ! launchctl bootstrap "gui/$(id -u)" "$plist" 2>/dev/null; then
  sleep 2
  if ! launchctl bootstrap "gui/$(id -u)" "$plist"; then
    echo "launchd would not load the agent. The files are in place; log in at the Mac and run this again." >&2
    exit 1
  fi
fi

echo "Installed the Mac feed: it runs every 2 minutes from the copy in the app folder. Log: ~/Library/Logs/snaphouse-mac-feed.log"
