#!/bin/sh
# One-time setup for Docker on a Mac or Linux:  ./setup.sh     (Windows: setup.ps1)
# Makes .env and work/in, and copies this computer's fonts into fonts/system, where the container
# can read them. The copies stay on this computer: git and the Docker image both leave them out.
# Run it again after installing new fonts.
set -eu
cd "$(dirname "$0")"
[ -f .env ] || cp .env.example .env
mkdir -p work/in fonts/system

case "$(uname -s)" in
  Darwin) set -- /System/Library/Fonts /Library/Fonts "$HOME/Library/Fonts" ;;
  *)      set -- /usr/share/fonts /usr/local/share/fonts "$HOME/.local/share/fonts" /mnt/c/Windows/Fonts ;;
esac
for d in "$@"; do
  [ -d "$d" ] || continue
  # files over 30 MB are emoji and large East Asian fonts
  find -L "$d" -type f \( -iname '*.ttf' -o -iname '*.otf' -o -iname '*.ttc' \) -size -30000k \
    -exec cp -f {} fonts/system/ \; || echo "Some fonts in $d could not be copied."
done

n=$(find fonts/system -type f | wc -l | tr -d ' ')
echo "Copied $n font files into fonts/system."
if ! find fonts/system -type f | grep -qi '/arial'; then
  echo "Arial was not among them. PDFs that name it without containing it will not pass veraPDF"
  echo "until you install it and run this again."
fi
echo "Next: set your model endpoint in .env, then run: docker compose build"
