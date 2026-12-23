#!/usr/bin/env bash
set -e

# locate Home Assistant config directory
paths=(
  "$PWD"
  "$PWD/config"
  "/config"
  "/homeassistant"
  "$HOME/.homeassistant"
  "/usr/share/hassio/homeassistant"
)
haPath=""
for path in "${paths[@]}"; do
  if [ -f "$path/.HA_VERSION" ]; then
    haPath="$path"
    break
  fi
done
if [ -z "$haPath" ]; then
  echo "Could not find the directory for Home Assistant" >&2
  exit 1
fi
cd "$haPath"

# clone project from gitee
TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT
git clone -b dev https://gitee.com/shaonianzhentan/ha_file_explorer --depth=1 "$TMP_DIR/ha_file_explorer"
# remove exist files
rm -rf custom_components/ha_file_explorer
# create custom_components dir if not exist
mkdir -p custom_components
# copy folder to custom_components dir
cp -r "$TMP_DIR/ha_file_explorer/custom_components/ha_file_explorer" custom_components/ha_file_explorer
