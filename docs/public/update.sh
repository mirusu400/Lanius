#!/bin/sh
# Update Lanius on macOS and Linux: curl -fsSL https://lanius.app/update.sh | sh
set -eu

main() {
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM

  curl -fsSL --proto '=https' --tlsv1.2 --retry 3 \
    -o "$tmp/install.sh" https://lanius.app/install.sh

  # The pipe carries the script. Prompts and apt need the terminal as input.
  if ( : </dev/tty ) 2>/dev/null; then
    sh "$tmp/install.sh" --update </dev/tty
  else
    sh "$tmp/install.sh" --update
  fi
}

main
