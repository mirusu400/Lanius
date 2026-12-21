#!/bin/sh
# Lanius installer for macOS and Linux.
#
#   curl -fsSL https://lanius.app/install.sh | sh
#
# Options (after `sh -s --` when piped):
#   --nightly     install the rolling nightly build instead of the stable one
#   --update      update an existing macOS or Linux installation on its current channel
#   --force       reinstall even when the installed version is current or newer
#   --uninstall   remove what this script installed (projects are kept)
#   --help        show this help
#
# Environment:
#   LANIUS_INSTALL_DIR   where to put Lanius.app (macOS) or the AppImage
#                        (Linux) instead of the default location
#   NO_COLOR             disable colored output
#
# It installs the same bundles the in-app updater knows how to replace, in
# places it can write without root, so later updates happen inside Lanius.
# Run it again to update an existing install in place.
#
# Everything runs from `main` on the last line, so a download cut short
# never executes half a script.

set -eu

REPO="mirusu400/Lanius"
ICON_URL="https://lanius.app/app_icon.png"

setup_colors() {
  if [ -t 1 ] && [ -z "${NO_COLOR:-}" ] && [ "${TERM:-}" != "dumb" ]; then
    BOLD=$(printf '\033[1m')
    DIM=$(printf '\033[2m')
    RED=$(printf '\033[31m')
    GREEN=$(printf '\033[32m')
    YELLOW=$(printf '\033[33m')
    CYAN=$(printf '\033[36m')
    RESET=$(printf '\033[0m')
    COLOR=1
  else
    BOLD="" DIM="" RED="" GREEN="" YELLOW="" CYAN="" RESET=""
    COLOR=0
  fi
}

say() { printf '%s\n' "$*"; }
step() { printf '%s==>%s %s\n' "$CYAN$BOLD" "$RESET" "$*"; }
ok() { printf '%s ✓%s %s\n' "$GREEN" "$RESET" "$*"; }
warn() { printf '%s !%s %s\n' "$YELLOW" "$RESET" "$*" >&2; }
die() {
  printf '%s ✗%s %s\n' "$RED" "$RESET" "$*" >&2
  exit 1
}

# The banner: the shrike from the mascot drawn in half blocks, two pixels
# per character cell, beside the wordmark shaded like the sky in the app
# icon. In the pixel rows each letter is a palette entry (R;G;B;xterm-256)
# and "." is transparent. Narrower terminals get the wordmark alone, and
# non-UTF-8 locales a plain title.
LOGO_PALETTE="a=8;4;11;232 b=32;18;29;234 c=62;44;50;236 d=93;80;90;240 e=102;105;135;60 f=116;113;134;243 g=122;124;150;102 h=128;127;128;244 i=129;129;127;244 j=129;129;129;244 k=129;129;137;102 l=130;131;143;102 m=136;136;146;245 n=157;158;182;248 o=210;214;233;253"

banner_art() {
  cat <<'EOF'
......................
.......nnnmnn.........
.....mnmmgggggg.......
...edccabbceeeeeg.....
..bbbbbaaaaadfeee.....
....ccddbaaaaceede....
......nooncaaaeede....
......noooomcddeege...
......noooongeeeeee...
......noonnmggeeeed...
......nmmggmgggfeeef..
.....nnmmggggggggee...
.....nnngggggefgggnm..
....hnmggeeeeefggggn..
....hngggfeeeeeggggn..
....dnggggeeeeegggnnf.
...fhoggggeeeeeeggnnd.
...dfonnmgggeegggnonc.
...ddooongmgfgggnoodc.
...fbmooooonmnnnoogad.
...ncacnooonoooooeab..
...ndaaaccccnnmdbaad..
...ngbabbbabaaaaaaaf..
...nndabbbccabbaabck..
...nombabbbbbabaacd...
...nondbaabcbbbabcf...
...nooncenoeababcdf...
...nooondnnddcbclmc...
....oooomcdmolbdmd....
....nooooccdcccld.....
.....oooiccdcddd......
.....noodcdhdcac......
.....egmegnjccc.......
.....bbbcdncd.........
.....bbbaclc..........
....cbbbaed...........
....bbbbak............
....bbbab.............
...cbbbaf.............
...bbbaco.............
--
██╗      █████╗ ███╗   ██╗██╗██╗   ██╗███████╗
██║     ██╔══██╗████╗  ██║██║██║   ██║██╔════╝
██║     ███████║██╔██╗ ██║██║██║   ██║███████╗
██║     ██╔══██║██║╚██╗██║██║██║   ██║╚════██║
███████╗██║  ██║██║ ╚████║██║╚██████╔╝███████║
╚══════╝╚═╝  ╚═╝╚═╝  ╚═══╝╚═╝ ╚═════╝ ╚══════╝
EOF
}

# render_banner LOGO TRUECOLOR COLOR
render_banner() {
  banner_art | awk -v logo="$1" -v tc="$2" -v color="$3" -v pal="$LOGO_PALETTE" \
    -v tagline="Local web security testing proxy · https://lanius.app" '
    BEGIN {
      n = split(pal, entries, " ")
      for (i = 1; i <= n; i++) {
        split(entries[i], kv, "=")
        split(kv[2], c, ";")
        code[kv[1]] = tc ? "2;" c[1] ";" c[2] ";" c[3] : "5;" c[4]
      }
      split("117 81 45 39 33 27", shade, " ")
      esc = "\033["
    }
    /^--$/ { inword = 1; next }
    !inword { art[++rows] = $0; next }
    { word[++words] = $0 }
    function wordline(i) {
      if (i >= 1 && i <= words)
        return color ? esc "1;38;5;" shade[i] "m" word[i] esc "0m" : word[i]
      if (i == words + 2)
        return color ? esc "2m" tagline esc "0m" : tagline
      return ""
    }
    END {
      if (!logo) {
        for (i = 1; i <= words + 2; i++) print "  " wordline(i)
        exit
      }
      lines = int((rows + 1) / 2)
      offset = int((lines - words - 2) / 2)
      for (l = 1; l <= lines; l++) {
        top = art[2 * l - 1]
        bottom = art[2 * l]
        out = "  "
        for (x = 1; x <= length(top); x++) {
          t = substr(top, x, 1)
          b = substr(bottom, x, 1)
          if (b == "") b = "."
          if (t == "." && b == ".") out = out " "
          else if (b == ".") out = out esc "38;" code[t] "m▀" esc "0m"
          else if (t == ".") out = out esc "38;" code[b] "m▄" esc "0m"
          else out = out esc "38;" code[t] ";48;" code[b] "m▀" esc "0m"
        }
        text = wordline(l - offset)
        if (text == "") print out
        else print out "   " text
      }
    }'
}

banner() {
  cols=$(tput cols 2>/dev/null || echo 80)
  case "${LC_ALL:-${LC_CTYPE:-${LANG:-}}}" in
    *UTF-8* | *utf-8* | *UTF8* | *utf8*) utf8=1 ;;
    *) utf8=0 ;;
  esac
  case "${COLORTERM:-}" in
    truecolor | 24bit) truecolor=1 ;;
    *) truecolor=0 ;;
  esac
  say ""
  if [ "$utf8" = 1 ] && [ "$COLOR" = 1 ] && [ "$cols" -ge 78 ]; then
    render_banner 1 "$truecolor" 1
  elif [ "$utf8" = 1 ] && [ "$cols" -ge 52 ]; then
    render_banner 0 0 "$COLOR"
  else
    say "  ${BOLD}Lanius${RESET} ${DIM}· local web security testing proxy${RESET}"
  fi
  say ""
}

usage() {
  say "Usage: install.sh [--nightly] [--force] [--update | --uninstall] [--help]"
  say ""
  say "  curl -fsSL https://lanius.app/install.sh | sh"
  say "  curl -fsSL https://lanius.app/install.sh | sh -s -- --nightly"
  say "  curl -fsSL https://lanius.app/update.sh | sh"
  say "  curl -fsSL https://lanius.app/install.sh | sh -s -- --uninstall"
}

has() { command -v "$1" >/dev/null 2>&1; }

# fetch URL DEST
fetch() {
  if has curl; then
    curl -fsSL --proto '=https' --tlsv1.2 --retry 3 -o "$2" "$1"
  elif has wget; then
    wget -q --https-only -O "$2" "$1"
  else
    die "curl or wget is required"
  fi
}

# fetch_progress URL DEST: the same, with a progress bar on a terminal
fetch_progress() {
  if has curl && [ -t 2 ]; then
    curl -fL --proto '=https' --tlsv1.2 --retry 3 --progress-bar -o "$2" "$1"
  else
    fetch "$1" "$2"
  fi
}

sha256_of() {
  if has sha256sum; then
    sha256sum "$1" | awk '{print $1}'
  elif has shasum; then
    shasum -a 256 "$1" | awk '{print $1}'
  else
    return 1
  fi
}

# platform_url FILE PLATFORM: the url of PLATFORM in a Tauri update manifest
platform_url() {
  tr -d ' \t\r\n' <"$1" |
    sed -n "s/.*\"$2\":{[^}]*\"url\":\"\([^\"]*\)\".*/\1/p"
}

manifest_version() {
  tr -d ' \t\r\n' <"$1" | sed -n 's/^{"version":"\([^"]*\)".*/\1/p'
}

# version_cmp A B: prints lt, eq or gt. Versions are x.y.z with an
# optional -prerelease; a release outranks its prereleases, and nightly
# prereleases carry a timestamp, so they compare as plain strings.
version_cmp() {
  awk -v a="${1#v}" -v b="${2#v}" 'BEGIN {
    if (a == b) { print "eq"; exit }
    split(a, pa, "-"); split(b, pb, "-")
    split(pa[1], ca, "."); split(pb[1], cb, ".")
    for (i = 1; i <= 3; i++) {
      if (ca[i] + 0 < cb[i] + 0) { print "lt"; exit }
      if (ca[i] + 0 > cb[i] + 0) { print "gt"; exit }
    }
    ra = substr(a, length(pa[1]) + 2); rb = substr(b, length(pb[1]) + 2)
    if (ra == "") { print "gt"; exit }
    if (rb == "") { print "lt"; exit }
    print (ra < rb) ? "lt" : "gt"
  }'
}

prompt_update_channel() {
  printf 'Update from which channel? [stable/nightly] '
  read -r channel || die "Choose an update channel in a terminal"
  case "$channel" in
    stable | nightly) ;;
    *) die "Enter stable or nightly" ;;
  esac
}

detect_platform() {
  os=$(uname -s)
  arch=$(uname -m)
  case "$os" in
    Darwin)
      # A shell under Rosetta reports x86_64 on Apple silicon.
      if [ "$(sysctl -n hw.optional.arm64 2>/dev/null || echo 0)" = "1" ]; then
        arch=arm64
      fi
      case "$arch" in
        arm64 | aarch64) PLATFORM=darwin-aarch64 ;;
        x86_64) PLATFORM=darwin-x86_64 ;;
        *) die "Unsupported Mac architecture: $arch" ;;
      esac
      ;;
    Linux)
      case "$arch" in
        x86_64 | amd64) PLATFORM=linux-x86_64 ;;
        *)
          die "Lanius has no Linux build for $arch yet (x86_64 only). See https://github.com/$REPO/releases"
          ;;
      esac
      ;;
    MINGW* | MSYS* | CYGWIN*)
      die "On Windows, run in PowerShell: irm https://lanius.app/install.ps1 | iex"
      ;;
    *)
      die "Unsupported operating system: $os"
      ;;
  esac
}

# verify FILE NAME SUMS_URL
verify() {
  # v0.8.0 predates SHA256SUMS. Use its published GitHub asset digests.
  case "$3" in
    "https://github.com/$REPO/releases/download/v0.8.0/SHA256SUMS")
      case "$2" in
        Lanius-macos-arm64.app.tar.gz) expected=40e2bcac903c20ebc3cfb276ecaaf3d80fb35ae1c088f5d9930ccebb8c1c0dd4 ;;
        Lanius-macos-x86_64.app.tar.gz) expected=adc12810317ca82c64b5de5f85055248a925ce7df194fc8e7b06c6dc56c6fbfd ;;
        Lanius_0.8.0_amd64.AppImage) expected=aa155205775177a9b7de56ac89f8fdae418a93976dd0dacdbb0b7c6fdef1b607 ;;
        *) die "Unknown v0.8.0 asset: $2" ;;
      esac
      ;;
    *)
      fetch "$3" "$TMP/SHA256SUMS" || die "Could not download SHA256SUMS"
      expected=$(published_checksum "$2")
      ;;
  esac
  verify_checksum "$1" "$expected"
}

published_checksum() {
  checksum=$(awk -v f="$1" '$2 == f || $2 == "*" f { print $1; exit }' "$TMP/SHA256SUMS")
  [ -n "$checksum" ] || die "SHA256SUMS does not list $1"
  printf '%s\n' "$checksum"
}

verify_checksum() {
  actual=$(sha256_of "$1") || die "sha256sum or shasum is required"
  if [ "$actual" != "$2" ]; then
    die "Checksum mismatch for ${1##*/} (expected $2, got $actual)"
  fi
  ok "Checksum verified"
}

# --- macOS -----------------------------------------------------------------

# An existing install is updated where it is, so a user who keeps Lanius
# in ~/Applications does not end up with a second copy.
mac_install_dir() {
  if [ -n "${LANIUS_INSTALL_DIR:-}" ]; then
    printf '%s\n' "$LANIUS_INSTALL_DIR"
  elif [ -d /Applications/Lanius.app ]; then
    printf '%s\n' /Applications
  elif [ -d "$HOME/Applications/Lanius.app" ]; then
    printf '%s\n' "$HOME/Applications"
  elif [ -w /Applications ]; then
    printf '%s\n' /Applications
  else
    printf '%s\n' "$HOME/Applications"
  fi
}

# Prints nothing when Lanius is not installed.
mac_installed_version() {
  info="$mac_dir/Lanius.app/Contents/Info"
  [ -f "$info.plist" ] || return 0
  defaults read "$info" CFBundleShortVersionString 2>/dev/null || echo unknown
}

mac_running() { pgrep -ix lanius >/dev/null 2>&1; }

mac_update_target() {
  [ -n "$installed" ] || die "Lanius.app was not found in $mac_dir"
  if mac_running; then
    die "Quit Lanius before updating it"
  fi
  [ "$channel" != nightly ] || return 0
  case "$installed" in
    *-nightly*) channel=nightly ;;
    [0-9]*.[0-9]*.[0-9]*) channel=stable ;;
    *) prompt_update_channel ;;
  esac
}

install_mac() {
  archive="$1"
  mkdir -p "$TMP/unpacked"
  tar -xzf "$archive" -C "$TMP/unpacked"
  [ -f "$TMP/unpacked/Lanius.app/Contents/Info.plist" ] || die "The archive does not contain Lanius.app"

  target="$mac_dir/Lanius.app"
  if [ "$action" = update ] && mac_running; then
    die "Quit Lanius before updating it"
  fi

  # Stage on the destination volume and keep the old app until the new one
  # is in place. The cleanup handler restores it if the second move fails.
  if [ -d "$target" ]; then
    mv "$target" "$TMP/previous.app"
  fi
  mv "$TMP/unpacked/Lanius.app" "$target"
  # curl adds no quarantine flag, but a copy made another way might.
  xattr -dr com.apple.quarantine "$target" 2>/dev/null || true
  ok "Installed to $target"
  INSTALLED_HINT="open \"$target\""
}

cleanup_install() {
  if [ -n "$mac_lock" ]; then
    if { [ -d "$TMP/previous.app" ] || [ -L "$TMP/previous.app" ]; } && [ ! -e "$mac_dir/Lanius.app" ]; then
      if ! mv "$TMP/previous.app" "$mac_dir/Lanius.app"; then
        warn "Could not restore Lanius. The previous app is at $TMP/previous.app"
        rmdir "$mac_lock" || true
        return
      fi
    fi
    rmdir "$mac_lock" || true
  fi
  rm -rf "$TMP"
}

uninstall_mac() {
  removed=0
  # An explicit location means only that one, never the shared defaults.
  if [ -n "${LANIUS_INSTALL_DIR:-}" ]; then
    set -- "$LANIUS_INSTALL_DIR"
  else
    set -- /Applications "$HOME/Applications"
  fi
  for dir in "$@"; do
    if [ -d "$dir/Lanius.app" ]; then
      rm -rf "$dir/Lanius.app" || die "Could not remove $dir/Lanius.app"
      ok "Removed $dir/Lanius.app"
      removed=1
    fi
  done
  [ "$removed" = 1 ] || warn "Lanius.app was not found"
}

# --- Linux -----------------------------------------------------------------

linux_paths() {
  data="${XDG_DATA_HOME:-$HOME/.local/share}"
  app_dir="${LANIUS_INSTALL_DIR:-$data/lanius}"
  appimage="$app_dir/Lanius.AppImage"
  icon="$app_dir/lanius.png"
  version_file="$app_dir/VERSION"
  bin_dir="$HOME/.local/bin"
  link="$bin_dir/lanius"
  desktop="$data/applications/lanius.desktop"
}

# An AppImage carries no version this script can read, so the installer
# records the one it put there. Prints nothing when Lanius is not installed.
linux_installed_version() {
  linux_paths
  [ -e "$appimage" ] || return 0
  if [ -s "$version_file" ]; then
    head -n 1 "$version_file"
  else
    echo unknown
  fi
}

linux_running() {
  linux_paths
  pgrep -f "$appimage" >/dev/null 2>&1
}

# Check the AppImage runtime marker without launching the application.
is_appimage() {
  [ -f "$1" ] && [ "$(od -An -tx1 -j 8 -N 3 -- "$1" 2>/dev/null | tr -d ' \n')" = 414902 ]
}

linux_update_target() {
  linux_paths
  deb_version=""
  if has dpkg-query; then
    deb_version=$(dpkg-query -W -f='${Status} ${Version}\n' lanius 2>/dev/null |
      awk '$2 == "ok" && $3 == "installed" { print $4 }')
  fi

  update_kind=appimage
  update_path=""
  if is_appimage "$appimage"; then
    update_path=$appimage
  elif [ -L "$link" ] && is_appimage "$link"; then
    update_path=$link
  fi

  if [ -n "$deb_version" ] && [ -n "$update_path" ]; then
    say "Both the Debian package and an AppImage are installed."
    printf 'Update which one? [deb/appimage] '
    read -r update_kind || die "Choose an installation in a terminal"
    case "$update_kind" in
      deb | appimage) ;;
      *) die "Enter deb or appimage" ;;
    esac
  elif [ -n "$deb_version" ]; then
    update_kind=deb
  fi

  if [ "$update_kind" = deb ]; then
    has apt || die "apt is required to update the Debian package"
    update_path=""
    installed=$deb_version
  else
    if [ -z "$update_path" ]; then
      printf 'Path to your Lanius AppImage: '
      IFS= read -r update_path || die "Enter the path to your AppImage in a terminal"
      case "$update_path" in \~/*) update_path="$HOME/${update_path#\~/}" ;; esac
    fi
    is_appimage "$update_path" || die "AppImage not found: $update_path"
    update_path=$(realpath -e -- "$update_path") || die "Cannot resolve the AppImage path"
    managed_path=$(realpath -e -- "$appimage" 2>/dev/null || true)
    installed=""
    if [ "$update_path" = "$managed_path" ] && [ -s "$version_file" ]; then
      installed=$(head -n 1 "$version_file")
    fi
  fi

  [ "$channel" != nightly ] || return 0
  case "$installed:${update_path##*/}" in
    *-nightly*:*) channel=nightly ;;
    [0-9]*:*) channel=stable ;;
    *:Lanius-nightly-*.AppImage) channel=nightly ;;
    *:Lanius_*_amd64.AppImage) channel=stable ;;
    *) prompt_update_channel ;;
  esac
}

update_linux() {
  step "Looking up the latest $channel $update_kind release"
  case "$update_kind" in
    deb) extension=deb ;;
    appimage) extension=AppImage ;;
  esac
  fetch "$release/SHA256SUMS" "$TMP/SHA256SUMS" || die "Could not download SHA256SUMS"
  if [ "$channel" = nightly ]; then
    name="Lanius-nightly-$PLATFORM.$extension"
  else
    name=$(awk -v ext="$extension" '
      $2 ~ ("^\\*?Lanius_[0-9]+\\.[0-9]+\\.[0-9]+_amd64\\." ext "$") {
        sub(/^\*/, "", $2); print $2; exit
      }
    ' "$TMP/SHA256SUMS")
    [ -n "$name" ] || die "The stable release has no $update_kind package"
    version=${name#Lanius_}
    version=${version%_amd64.*}
    release="https://github.com/$REPO/releases/download/v$version"
    if [ "$force" = 0 ] && [ "$update_kind" = appimage ] && [ -n "$installed" ] &&
      [ "$(version_cmp "$installed" "$version")" = gt ]; then
      ok "Lanius $installed is already up to date"
      return
    fi
  fi
  expected=$(published_checksum "$name") || exit 1
  if [ "$force" = 0 ] && [ "$update_kind" = appimage ] &&
    [ "$(sha256_of "$update_path")" = "$expected" ]; then
    ok "Lanius is already up to date"
    return
  fi

  step "Downloading $name"
  fetch_progress "$release/$name" "$TMP/$name" || die "Could not download $name"
  verify_checksum "$TMP/$name" "$expected"
  if [ "$update_kind" = deb ]; then
    version=$(dpkg-deb -f "$TMP/$name" Version)
    if [ "$force" = 0 ] && ! dpkg --compare-versions "$version" gt "$installed"; then
      ok "Lanius $installed is already up to date"
      return
    fi
    # Let apt's sandbox read the archive before it requests confirmation.
    chmod a+x "$TMP"
    chmod a+r "$TMP/$name"
    set -- install
    [ "$force" = 0 ] || set -- "$@" --reinstall
    sudo apt "$@" "$TMP/$name"
  else
    if [ "$channel" = nightly ]; then
      version=unknown-nightly
    fi
    chmod +x -- "$TMP/$name"
    mv -fT -- "$TMP/$name" "$update_path"
    if [ "$update_path" = "$managed_path" ]; then
      printf '%s\n' "$version" >"$version_file"
    fi
    ok "Updated $update_path"
  fi
}

has_libfuse2() {
  for ldconfig in ldconfig /sbin/ldconfig /usr/sbin/ldconfig; do
    if has "$ldconfig" || [ -x "$ldconfig" ]; then
      "$ldconfig" -p 2>/dev/null | grep -q 'libfuse\.so\.2' && return 0
      break
    fi
  done
  for lib in /lib/*/libfuse.so.2 /usr/lib/*/libfuse.so.2 /lib64/libfuse.so.2 \
    /usr/lib64/libfuse.so.2 /usr/lib/libfuse.so.2 /lib/libfuse.so.2; do
    [ -e "$lib" ] && return 0
  done
  return 1
}

fuse_hint() {
  distro="" like=""
  if [ -r /etc/os-release ]; then
    distro=$(sed -n 's/^ID=//p' /etc/os-release | tr -d '"')
    like=$(sed -n 's/^ID_LIKE=//p' /etc/os-release | tr -d '"')
  fi
  case " $distro $like " in
    *" debian "* | *" ubuntu "*)
      if has apt-cache && apt-cache show libfuse2t64 >/dev/null 2>&1; then
        say "sudo apt install libfuse2t64"
      else
        say "sudo apt install libfuse2"
      fi
      ;;
    *" fedora "* | *" rhel "* | *" centos "*) say "sudo dnf install fuse-libs" ;;
    *" arch "*) say "sudo pacman -S fuse2" ;;
    *" suse "* | *" opensuse "*) say "sudo zypper install libfuse2" ;;
    *) say "install libfuse2 with your package manager" ;;
  esac
}

# install_linux FILE VERSION
install_linux() {
  file="$1"
  linux_paths
  mkdir -p "$app_dir" "$bin_dir" "$(dirname "$desktop")"

  chmod +x "$file"
  mv -f "$file" "$appimage"
  printf '%s\n' "$2" >"$version_file"
  ok "Installed to $appimage"

  if [ -e "$link" ] && [ ! -L "$link" ]; then
    warn "$link exists and is not a link; leaving it alone"
  else
    ln -sf "$appimage" "$link"
    ok "Linked $link"
  fi

  if fetch "$ICON_URL" "$TMP/lanius.png" 2>/dev/null; then
    mv -f "$TMP/lanius.png" "$icon"
  else
    warn "Could not download the icon; the launcher entry will use a generic one"
  fi

  cat >"$desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Lanius
Comment=Local web security testing proxy
Exec="$appimage" %U
Icon=$icon
Terminal=false
Categories=Development;Network;Security;
StartupWMClass=Lanius
EOF
  has update-desktop-database &&
    update-desktop-database "$(dirname "$desktop")" >/dev/null 2>&1 || true
  ok "Added a launcher entry"

  case ":${PATH}:" in
    *":$bin_dir:"*) INSTALLED_HINT="lanius" ;;
    *)
      warn "$bin_dir is not on your PATH. Add this to your shell profile:"
      say "     export PATH=\"\$HOME/.local/bin:\$PATH\""
      INSTALLED_HINT="$link"
      ;;
  esac

  if ! has_libfuse2; then
    warn "AppImages need libfuse2, which was not found. Install it with:"
    say "     $(fuse_hint)"
  fi
}

uninstall_linux() {
  linux_paths
  if [ -L "$link" ] && [ "$(readlink "$link")" = "$appimage" ]; then
    rm -f "$link"
    ok "Removed $link"
  fi
  for path in "$appimage" "$icon" "$version_file" "$desktop"; do
    if [ -e "$path" ]; then
      rm -f "$path"
      ok "Removed $path"
    fi
  done
  rmdir "$app_dir" 2>/dev/null || true
}

# --- main ------------------------------------------------------------------

main() {
  setup_colors
  channel=stable
  action=install
  force=0
  for arg in "$@"; do
    case "$arg" in
      --nightly) channel=nightly ;;
      --force) force=1 ;;
      --update) action=update ;;
      --uninstall) action=uninstall ;;
      -h | --help)
        usage
        return 0
        ;;
      *)
        usage >&2
        die "Unknown option: $arg"
        ;;
    esac
  done

  detect_platform
  banner

  if [ "$action" = uninstall ]; then
    step "Uninstalling Lanius"
    case "$PLATFORM" in
      darwin-*) uninstall_mac ;;
      linux-*) uninstall_linux ;;
    esac
    say "${DIM}   Projects and settings were left in place.${RESET}"
    return 0
  fi

  mac_dir=""
  mac_lock=""
  update_path=""
  case "$PLATFORM" in
    darwin-*)
      mac_dir=$(mac_install_dir)
      if [ "$action" = update ] && [ ! -f "$mac_dir/Lanius.app/Contents/Info.plist" ]; then
        die "Lanius.app was not found in $mac_dir. Set LANIUS_INSTALL_DIR to the directory containing it."
      fi
      mkdir -p -- "$mac_dir"
      mac_dir=$(cd -- "$mac_dir" && pwd -P)
      ;;
    linux-*)
      if [ "$action" = update ]; then
        linux_update_target
      fi
      ;;
  esac

  if [ -n "$mac_dir" ]; then
    TMP=$(mktemp -d "$mac_dir/.lanius-install.XXXXXX")
  elif [ -n "$update_path" ]; then
    TMP=$(mktemp -d -- "${update_path%/*}/.lanius-update.XXXXXX")
  else
    TMP=$(mktemp -d 2>/dev/null || mktemp -d -t lanius)
  fi
  trap 'cleanup_install' EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM

  if [ -n "$mac_dir" ]; then
    lock="$mac_dir/.lanius-install.lock"
    mkdir "$lock" || die "Could not lock $mac_dir. If no Lanius installer is running, remove $lock and try again."
    mac_lock=$lock
    installed=$(mac_installed_version)
    if [ "$action" = update ]; then
      mac_update_target
    fi
  fi

  if [ "$channel" = nightly ]; then
    release="https://github.com/$REPO/releases/download/nightly"
  else
    release="https://github.com/$REPO/releases/latest/download"
  fi

  say "  ${DIM}$PLATFORM · $channel channel${RESET}"
  say ""

  if [ "$action" = update ] && [ "$PLATFORM" = linux-x86_64 ]; then
    update_linux
    return
  fi

  if [ "$PLATFORM" = linux-x86_64 ]; then
    installed=$(linux_installed_version)
  fi

  step "Looking up the latest $channel release"
  fetch "$release/latest.json" "$TMP/latest.json" ||
    die "Could not read $release/latest.json"
  version=$(manifest_version "$TMP/latest.json")
  url=$(platform_url "$TMP/latest.json" "$PLATFORM")
  [ -n "$url" ] || die "The $channel release has no build for $PLATFORM"
  name=${url##*/}
  ok "Lanius ${version:-?} ($name)"

  verb=Installing
  if [ -n "$installed" ]; then
    verb=Updating
    if [ "${installed#unknown}" != "$installed" ] || [ -z "$version" ]; then
      say "${DIM}   Replacing the existing install${RESET}"
    else
      case "$(version_cmp "$installed" "$version")" in
        eq)
          if [ "$force" = 0 ]; then
            ok "Lanius $installed is already up to date"
            say "${DIM}   To reinstall it, run this again with --force${RESET}"
            say ""
            return 0
          fi
          verb=Reinstalling
          ;;
        gt)
          if [ "$force" = 0 ]; then
            warn "The installed Lanius $installed is newer than the $channel release $version"
            if [ "$channel" = stable ]; then
              say "     Update the nightly with --nightly, or switch to stable with --force"
            else
              say "     Replace it anyway with --force"
            fi
            say ""
            return 0
          fi
          verb=Downgrading
          ;;
      esac
      say "   ${BOLD}$installed${RESET} ${CYAN}→${RESET} ${BOLD}$version${RESET}"
    fi
  fi

  step "Downloading"
  fetch_progress "$url" "$TMP/$name" || die "Download failed: $url"
  verify "$TMP/$name" "$name" "${url%/*}/SHA256SUMS"

  INSTALLED_HINT=""
  running=0
  step "$verb"
  case "$PLATFORM" in
    darwin-*)
      mac_running && running=1
      install_mac "$TMP/$name"
      ;;
    linux-*)
      linux_running && running=1
      install_linux "$TMP/$name" "$version"
      ;;
  esac

  say ""
  if [ "$verb" = Installing ]; then
    say "  ${GREEN}${BOLD}Lanius ${version} is ready.${RESET} Start it with: ${BOLD}${INSTALLED_HINT}${RESET}"
  else
    say "  ${GREEN}${BOLD}Lanius is now ${version}.${RESET}"
  fi
  if [ "$running" = 1 ]; then
    warn "Lanius is still running the old version; quit and reopen it to finish"
  fi
  say "  ${DIM}Later updates install from inside the app, or run this again.${RESET}"
  say ""
}

main "$@"
