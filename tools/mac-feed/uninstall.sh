#!/bin/bash
# Remove the Mac feed job: unload the launchd agent, delete the plist, the installed copy, config and log.
# Asks first. Safe to run again when nothing is installed.
set -eu

label="local.snaphouse.mac-feed"
plist="$HOME/Library/LaunchAgents/$label.plist"
config_dir="$HOME/Library/Application Support/snaphouse-mac-feed"
log_file="$HOME/Library/Logs/snaphouse-mac-feed.log"

if [ -z "${HOME:-}" ]; then
  echo "HOME is not set." >&2
  exit 1
fi

printf 'Remove the Mac feed job and its saved config? [y/N] '
read -r answer || answer=""
case "$answer" in
  y | Y | yes | YES) ;;
  *)
    echo "Nothing changed."
    exit 0
    ;;
esac

launchctl bootout "gui/$(id -u)/$label" >/dev/null 2>&1 || true
rm -f "$plist" "$log_file"
rm -rf "$config_dir"
echo "Removed the Mac feed."
