#!/bin/sh
#
# Double-click this in Finder. It asks for one or more songs and writes a
# copy of each on one steady tempo: the beats are followed on the drum
# track, and the whole song is stretched and squeezed, a little at a time,
# so the drummer's drift is gone. "Keep the feel" leaves each beat's own
# push and pull; "Every beat straight" takes that out too.
#
# The originals are not touched. The copies are FLAC files in
# ~/Music/LoudnessLab/Warped, with the song's tags but not its Serato cues
# and beatgrid (the timing has moved under them). The report is printed
# here and saved in scans/, which git ignores. See "Beat warping" in
# CLAUDE.md.
set -eu
set -o pipefail
cd "$(dirname "$0")"

fail() {
    echo
    echo "$1"
    echo
    printf "Press return to close. "; read -r _ ; exit 1
}

. ./update-from-github.sh
sync_with_github \
    || fail "Could not update, so this would run old code. The lines just above say why -- copy them and send them on."
if command -v git >/dev/null 2>&1 && git rev-parse --git-dir >/dev/null 2>&1; then
    VERSION="$(git log -1 --format='%h, %cd' --date=short)"
fi

[ -x .venv/bin/python ] || fail "Loudness Lab is not set up on this Mac yet: setup.sh has not been run here."
command -v ffmpeg >/dev/null 2>&1 || fail "ffmpeg is not installed: brew install ffmpeg"
# The stretcher (Signalsmith Stretch) is built from native/ on first use.
command -v clang++ >/dev/null 2>&1 \
    || fail "The stretcher needs Apple's command line tools to build: run  xcode-select --install  once, then try again."
if ! .venv/bin/python -c "import demucs, torch" 2>/dev/null; then
    echo "Installing Demucs and PyTorch, this once."
    .venv/bin/python -m pip install --quiet demucs \
        || fail "The install failed. The errors above are the whole story -- copy them and send them on."
fi

SONGS="$(osascript \
    -e 'set picked to choose file with prompt "Which songs should be put on a steady tempo? Records with a live drummer are the point." with multiple selections allowed' \
    -e 'set out to ""' \
    -e 'repeat with f in picked' \
    -e 'set out to out & POSIX path of f & linefeed' \
    -e 'end repeat' \
    -e 'return out' 2>/dev/null)" \
    || fail "No song chosen."
[ -n "$SONGS" ] || fail "No song chosen."

MODE="$(osascript -e 'button returned of (display dialog "Keep the drummer'"'"'s feel (each beat'"'"'s own push and pull), or put every beat dead straight?" buttons {"Every beat straight", "Keep the feel"} default button "Keep the feel")' 2>/dev/null)" \
    || fail "Nothing chosen."
case "$MODE" in
    "Every beat straight") MODE=beats ;;
    *) MODE=feel ;;
esac

set --
while IFS= read -r line; do
    [ -n "$line" ] && set -- "$@" "$line"
done <<END_OF_SONGS
$SONGS
END_OF_SONGS

mkdir -p scans
REPORT="scans/warp-$(date +%Y-%m-%d-%H%M%S).txt"
echo "Loudness Lab version ${VERSION:-unknown}" | tee "$REPORT"
echo "A song is separated the first time, which takes a minute or two; the stretch takes about as long again."
echo

.venv/bin/python -u -W ignore tools/warp_beats.py --mode "$MODE" "$@" 2>&1 | tee -a "$REPORT" \
    || fail "It stopped. The errors above are the whole story -- copy them and send them on."

open "$HOME/Music/LoudnessLab/Warped" 2>/dev/null || true
echo
echo "Saved to loudness-lab/$REPORT"
printf "Press return to close. "; read -r _
