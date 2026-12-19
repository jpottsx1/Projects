# loudness-lab

Normalising and repairing a DJ library. Two implementations of the same
measurements: Python (`loudnesslab/`, the command line) and Swift
(`macapp/`, the Mac app). **The Python is the reference.** Where they
disagree, the Python is right until proven otherwise -- but proving
otherwise has happened, so take a disagreement seriously rather than
tuning it away.

## Standing rules

- **Originals are never written to.** Processing writes copies. The only
  exceptions are an explicit `--in-place`, which logs what it did so it can
  be undone, and `subbass --replace-originals --yes` (the app's "Replace
  originals when done", confirmed each run, never remembered), which MOVES
  each original into `~/Music/LoudnessLab/Replaced originals/<stamp>/`
  under its full path, logs every swap in `replaced.jsonl`, and is undone
  by `loudness-lab restore <batch>` / `Restore Originals.command`. It only
  swaps a finished track (`--no-compare`) in the original's own format.
  Jeff asked for it 2026-09-28; `tests/test_replace.py` holds it.
- **Serato metadata must survive byte for byte.** Cue points and beatgrids
  live in GEOB frames. The MP3 gain path changes `global_gain` inside audio
  frames and nothing else; `testTheID3RegionIsNeverTouched` and
  `testOnlyAudioFrameBytesChange` are what keep that true.
- **A measurement without a test is an opinion.** Most constants here were
  chosen by measuring a corpus. If you change one, say what you measured.
- **Do not loosen a tolerance to make a test pass** until you know why it
  fails. Twice now a failing golden test was the port being right.

## Who this is for

Jeff is a DJ, not a developer. He does not want to run terminal commands,
and should not have to: the Mac app is the product. If something can only
be done from a shell, that is a gap in the app, not a thing to instruct
him through. Build it, run it, read the errors and fix them yourself --
that is what running locally is for.

The app opens in Xcode from `macapp/Package.swift` (Cmd-R runs, Cmd-U
tests), or by double-clicking `macapp/Build and Run LoudnessLab.command`,
which pulls, builds and launches.

## Running things

```sh
python3 -m unittest discover -s tests -t .   # ~250 tests, ~3 min
swift test --package-path macapp             # 42 golden tests, ~2 min
python3 tools/check_golden.py                # vectors vs the Swift structs
python3 tools/check_manifest.py              # manifest vs the Swift structs
python3 tools/check_help.py                  # every setting has help text
python3 tools/check_profiles.py              # the two profile lists agree
python3 tools/build_help.py --check          # the help document is current
find macapp -name '*.swift' | xargs python3 tools/check_braces.py
```

Needs `ffmpeg` and `ffprobe` on PATH, plus numpy/scipy for the Python.

## The app

Three panes. Left: folders, settings, Process. Middle: the tracks found,
in the order they will be worked through -- thinnest low end first, with
ticks deciding what runs. Right: two tabs, **Survey** and **Results**,
then the A/B player and the log.

Survey answers what a folder IS: how much of it arrived clipped, what
levelling to each target would cost, and how far each folder's low end
sits under a named reference. That last number is where a profile's cap
comes from. Measure reads the files and writes nothing.

Both buttons run the command line tool and drive the bar from the JSON it
writes. Nothing heavy happens on the main actor, which is what keeps the
window alive and Stop clickable.

## The golden vectors

`tools/make_golden.py` runs the Python and writes
`macapp/Tests/LoudnessKitTests/Golden/golden.json`, `FilterBank.swift` and
`library.db`. The Swift tests assert against those numbers, which is what
makes the port a port and not a rewrite. Regenerate after changing any
Python measurement, and commit the result.

It is deterministic: regenerating without a behaviour change should produce
no diff. A diff you did not expect is a finding.

Five checks run without a Swift toolchain, so they work anywhere. Each one
exists because the mistake it catches cost a round trip to a Mac:

```sh
python3 tools/check_golden.py    # will golden.json decode into the Swift structs?
python3 tools/check_manifest.py  # will the manifest the Python writes?
python3 tools/check_help.py      # does every setting have help text?
python3 tools/check_profiles.py  # do the two profile lists agree?
python3 tools/check_braces.py macapp/Sources/**/*.swift   # do the braces balance?
```

`check_manifest.py` runs the real command over a real file and walks the
result against the struct declarations in `Manifest.swift` and
`Profile.swift`. It was written, run, and found to pass everything --
`Manifest` had been handed its nested `Track`'s CodingKeys and so had no
fields to check. A checker that cannot fail is worse than none, so it is
now kept honest against five real breakages: a missing required key, a
wrong type, a null in a non-optional, and `Profile` with and without its
hand-written decoder.

`make_golden.py` runs `check_golden.py` itself and warns if it wrote a
fixture that `.gitignore` would swallow -- `library.db` was invisible to
every machine but the one that made it for a while.

## The help document

Two halves, because they answer different questions.

`docs/help/guide.md` is written by hand: what the app is for, what order
to do things in, how to read the survey, what the stages do and in what
order, and what to do when something goes wrong. Nobody reading a
per-control tooltip learns any of that.

The settings reference is GENERATED from `Help.swift`, so it cannot drift:
add a control, write its help, rebuild. `tools/build_help.py` joins the
two and writes both halves into the app's own resources --

```
macapp/Sources/LoudnessLabUI/Resources/Help/loudness-lab.md    the window renders this
macapp/Sources/LoudnessLabUI/Resources/Help/loudness-lab.html  the menu opens this
```

-- both committed, so a fresh checkout builds without running anything,
and `build_help.py --check` fails if they are stale.

`HelpDocument.swift` renders the markdown. It knows a small subset --
headings, paragraphs, bullets, numbered lists, tables, indented blocks,
and inline `code`, **bold** and *dim* -- and nothing about this app.
SwiftUI's own markdown support does inline styling inside one `Text` and
stops there, which leaves out headings, lists and tables, and those are
most of a help document.

**Nothing here is specific to Loudness Lab.** The Swift path, the guide
and the output stem are all arguments, so another app with a `HelpEntry`
of the same shape uses the tool unchanged:

```sh
python3 tools/build_help.py --swift path/to/Help.swift \
    --guide docs/help/its-guide.md --out path/to/Resources/Help/its-name
```

Copy `HelpDocument.swift` beside it and that app has the same window.

`--check` does two things, and the second is the one worth having. The
first is staleness. The second runs the Swift renderer's grammar --
mirrored in Python, because the Swift cannot be run here -- over the real
document and compares the blocks it finds against the tags in the HTML,
which a different converter produced. Two implementations agreeing is the
only evidence either is right. It found a block the app would have
dropped, and then, under mutation, an infinite loop in the generator: the
heading regex and the paragraph loop's stopping rule could disagree, and
when they did the paragraph loop consumed nothing forever. Both parsers
now always advance.

## Things that have bitten

- **`sosfilt` vs `sosfiltfilt`.** Zero-phase and causal are different code
  paths with different answers. Check which one a stage wants.
- **The Python works in float32** where it writes audio (`subbass.enhance`
  returns float32; numpy's `rfft` on float32 gives complex64). The Swift is
  double. Below about -140 dB the Python's numbers are its own rounding
  noise, so comparisons there are meaningless in both directions.
- **`-inf` has no SQLite representation.** A silent track's loudness is
  stored NULL, not as a number reports would average in.
- **ffmpeg `-ac 2` attenuates mono by 1/sqrt(2).** A mixdown convention,
  wrong here; `decode()` upmixes at unity instead. Schema v5 marks mono
  rows stale so they re-measure.
- **Python `round()` is banker's rounding** -- Swift needs
  `.rounded(.toNearestOrEven)` to match.
- **Anything heavy on `@MainActor` freezes the window.** The whole chain
  ran on the main thread once, so the progress bar could not move and Stop
  could not be clicked. It is a separate process now, which settles it.
- **A property's default does NOT make its Codable key optional.** The
  synthesised `init(from:)` requires every key. `Profile` has a
  hand-written one, because the manifest the command writes leaves
  `description` out -- and one missing key fails the whole document, so
  the symptom would have been a run that processed a folder correctly and
  then showed no results at all.
- **Two tracks can have the same file name.** Everything lands in one
  output folder and a library of compilations is full of "01 Track.mp3".
  Writing both to one path lost one and reported both as written;
  `_unique_stem` adds the folder, then a counter.
- **A test that passes is not a test that works.** Seven deliberate
  breakages were fed to `test_expand.py`; four passed. The lag test
  measured the slew rate instead of the lag, the silence test read a gain
  off digital zeros where no gain can be read, the timing test had a
  second and a half of slack inside an eight-second window, and the stereo
  test probed a property the mutation did not change. Each is now written
  against the failure it is for, and each has been seen to fail.
- **`max_lift_db` is the wrong statistic for a transient stage.** The
  start of any file is an onset, so the maximum is reached whatever the
  detector can hear -- a steady tone reads the full amount.
  `lifted_fraction` is the one that distinguishes shaping from gaining:
  0.006 for that tone, and it is what the tests assert on.
- **`$VAR…` in a shell script breaks on macOS.** The shell there reads the
  first byte of a non-ASCII character like `…` as part of the variable
  name, so `"Building $CONFIG…"` looked up `CONFIG?` and `set -u` stopped
  the build with `CONFIG?: unbound variable`. Linux does not, so nothing
  here catches it: write `${CONFIG}…`.
- **A report from a stale checkout reads as current.** The 2026-09-26
  kick reports came from code two merges old -- no machine check, Maniac's
  sub still at 63 Hz -- and nothing in them said so. `Measure Kick
  Detection.command` now pulls first, stops if it cannot, and writes the
  version at the top of the report.
- **Serato's tempo is not always in TBPM.** New Romantics Disc 4 has a
  BPM on every track in Serato and read none here: Serato writes TBPM only
  with a setting on, but always writes its "Serato Autotags" GEOB frame
  (two version bytes, then the BPM as ASCII). `decode.probe` reads TBPM
  first, leniently ("122,5", "122 BPM"), then that frame. **And Disc 4
  still read none** (6fa6318): the frame was not there either. So Serato's
  library, `~/Music/_Serato_/database V2` (or `<drive>/_Serato_` for a
  file on an external drive), is read too -- a run of name/length/value
  fields, one `otrk` per track with its path (`pfil`) and BPM (`tbpm`) in
  UTF-16BE, paths compared NFC and case-folded. Whether that is where
  Disc 4's tempos are is not confirmed: a track with no tempo now prints
  `no tempo:` with every place looked (the frames in the file, each
  library and how many tracks it lists), so if this misses too, the next
  report says why. The ID3 walk also takes v2.4 sizes written as plain
  integers, unsynchronisation and data-length indicators. Jeff asked
  about a "Tempo" field: ffprobe names a TXXX:TEMPO (or FLAC's TEMPO)
  `TEMPO`, which was not read either; `decode.BPM_TAGS` now lists it and
  MixMeister's `fBPM`, checked against real ffprobe. Schema v8 marks
  rows with no tempo stale once more (v6 for the frame, v7 the library).
  **Third Disc 4 report (95ca4e2) settled where it is not:** 11 ID3
  frames, no Serato frame of any kind -- Serato has never written to those
  files -- and a library of 1059 tracks with a BPM, none at that path. So
  the BPMs Jeff sees belong to another copy of the songs. The library is
  now also searched by FILE NAME (`serato_library_match`): one BPM for
  every track of that name, anywhere, is taken; a name with two BPMs is
  two songs and gives none. The report says where a tempo that is not a
  tag came from ("tempo from Serato's library, the same file name at
  ..."), and a missing one now lists the file's frames (free-text ones by
  name). If Disc 4 is still empty, the copy Serato analysed has a
  different name, or the BPMs are in another program's library.
  From here, a new place to look is `decode.TEMPO_READER`, recorded in
  the database's meta table: bumping it re-measures rows with no tempo
  once, without a schema change (and so without touching the Swift).
- **`git pull --ff-only` stops for good once the Mac has a commit GitHub
  lacks.** A report ran at f48b3bf, a version GitHub never had, and no
  update would ever have arrived. Both Finder commands now source
  `update-from-github.sh`: edits are stashed, local commits kept on a
  `local-<date>` branch, and main set to GitHub's. Rehearsed against a
  local stand-in: behind, a local commit, edits, untracked music, another
  branch, already current.
- **Folder grouping uses `Library.folderLabels`,** not the parent's name:
  two compilations each with a CD1 otherwise merge into one corpus, and a
  corpus silently averaged with another is a wrong number that looks
  exactly like a right one.

- **Regenerating the golden vectors is not bit-reproducible across
  machines.** On 2026-10-04, `make_golden.py` with no change to behaviour
  rewrote `FilterBank.swift` (last-digit differences in the 17th place),
  `library.db`, and ~120 lines of `golden.json` (measurements moving by
  about 1e-6 dB): a different scipy/numpy than the one the committed files
  came from. That is noise, not a finding about the Python or the Swift, and
  committing it is churn. When you add a case, add only that case: load
  `golden.json`, append, dump with `indent=1, sort_keys=True` (it
  round-trips byte for byte) and leave the rest.
- **`folderLabels` and a base of "/".** Python's `relpath` strips the common
  base; the Swift port tested `hasPrefix(base + "/")`, which is `"//"` when
  the base is the root, so `/m/a.mp3` labelled `/m` and not `m`. It was
  failing in `GoldenTests` for a while. Cases with nothing in common but the
  root are in the golden vectors now.

## Layout

```
loudnesslab/     the Python: bs1770, spectrum, subbass, declip, expand,
                 air, mp3gain, decode, db, report, render, write, cli,
                 stems (Demucs: a drum stem for kicks, a guide for air),
                 machine (drum machine? the kick's own sound; measured only),
                 bassline (a sub tone under the bass notes),
                 warp (a drummer's drift stretched out: Signalsmith
                 Stretch by default, Rubber Band as the reference; a time
                 map from the beats found on the drum part)
                 steady (`subbass --steady`: the warp as the first stage of
                 a run, on tracks whose measured drift calls for it)
                 retime (a warped MP3's cues moved and its grids made
                 steady: Mixed In Key and Serato frames)
                 intro (intro edits: a cold-start track given an intro
                 made from its own instrumental; Session = `intro --serve`)
                 stemmix (the Stem Mix tab's layers: four stems, the sub
                 and the air, prepared by `subbass --stem-preview`, played
                 live by the app, written by `subbass --stem-mix`)
tests/           its tests
tools/           make_golden.py, build_help.py, the five checkers, measure_stem_kicks.py,
                 measure_drift.py, warp_beats.py
docs/help/       guide.md, the hand-written half of the help
macapp/
  Sources/LoudnessKit/    the port: DSP, Loudness, Process, IO, Library
  Sources/LoudnessLabUI/   the interface, as a LIBRARY: Engine, ABPlayer, Views,
                          and the Intro tab (IntroPanel/IntroEngine/IntroSession).
                          DiscoTags embeds it as its Loudness tab, so this
                          is shared code, not this app's alone.
  Sources/LoudnessLabApp/  just the window and the menu bar
  Tests/                  the golden tests and their fixtures
```

## The decision: the app drives the CLI

The Swift port of the DSP was the wrong call and is being set aside.

It existed so the app would need no Python and no ffmpeg. That bought
nothing -- this machine has both, and `setup.sh` installs them. What it
cost was a day of chasing performance the Python had already solved:
float32 against Double, numpy's rfft in C against a hand-written radix-2
loop, and a multiprocessing width someone had already tuned and written
the reasoning for.

So: **the Python measures and processes, the Swift presents.** Not a
rewrite -- the pieces already fit. Both sides read the same SQLite
database and there is a passing test proving the Swift opens one the
Python wrote.

What stays: every view, `Queue`, `Survey`, `Library`, `ABPlayer`,
`Manifest`, and all of the Python.

What is set aside: `Analyzer`, `Processor`, and in time the DSP under
`LoudnessKit` -- `BS1770`, `Spectrum`, `Declip`, `SubBass`, `Resampler`,
`FFT`, `MP3Gain`. Leave the files and their golden tests in the
repository. They are validated work, they cost nothing sitting there, and
they are the fallback if bundling Python ever becomes the better answer.

### How

- `./loudness-lab analyze <folders> --db <db> --porcelain` writes one JSON
  object per line on stdout: `{"event":"progress","done":N,"total":M,
  "name":...,"status":...}`, then `{"event":"done",...counts}`. Drive the
  progress bar from that. Tested in `TestPorcelainProgress`.
- Then read the database as now -- `Survey.of` and `Library` are unchanged
  and already work.
- **Both halves are wired.** `Engine.measurePass` runs `analyze`;
  `Engine.run` runs `subbass` and reads back the `manifest.json` it wrote.
  `CLI.swift` finds the tool by walking up from the app, reassembles lines
  from the pipe, and terminates the process on Stop.
- `subbass --porcelain` emits a `phase` on every progress line, because a
  processing run measures first and then processes: two halves, one bar.
  It finishes with a `done` naming the manifest it wrote, so the app opens
  the file this run produced rather than guessing at a path and showing the
  previous run's results.
- Every setting is passed to the command explicitly rather than by naming
  a profile. A `--profile` would be read from the repository's
  `profiles.json`, which the app does not edit -- so a slider moved in the
  window would have changed nothing, silently.
- The ticked list goes in a file (`--select`), not on the command line: a
  batch is hundreds of paths and argv has a limit.
- Finding the CLI: it lives at the repository root next to `macapp/`, and
  re-executes itself into `.venv`, so there is nothing to activate. The
  app needs a path to it and a clear message when it is missing, pointing
  at `setup.sh`.

Speed to expect: five short fixtures measured in 1.7 seconds through the
Python. Processing runs several tracks at a time through a spawn pool --
measured on four cores over four two-and-a-half minute tracks, 62.5 s at
one worker against 36.1 s at four. On six ten-second fixtures it goes the
other way (6.1 s against 7.7 s): spawning a worker re-imports numpy and
scipy, and on a short enough track that is the whole job.

## The stem mix

The one place stems are HEARD rather than used to find things. `subbass
--stem-preview DIR` (one `--select` track) separates, runs the chain up to
the sub (`render._front`), and writes float32 WAV layers plus `mix.json`:
the four stems, a residual (the pre-sub track minus the stems, so 0 dB on
every fader is that track exactly), the sub as `sub_tone`/`sub_kick`
(`subbass.sub_layers`, built from the same `_sub_plan` as `enhance`), and
air's harmonics (`air._air_plan`, shared with `excite`). Every control in
the app is a gain on one layer (`ABPlayer.setMix`); Bass and Air gains are
the stages' own quadratic from sums in mix.json (`gain_from_stats`, mirrored
by `StemMix.quadraticGain`). Commit runs `subbass --stem-mix choice.json`,
which builds the track from the same layers at the same gains and then
levels and writes as usual. Save As runs the same commit with no A/B pair into a
scratch `--out` and moves the finished file to the name chosen, leaving the
Results alone (`Engine.ResultsMode.keep`).

In the app it is a right-pane tab, not a sheet: the window owns the
`StemMixSession`, the tab follows the track last picked (list highlight or
Results row), and the list's and the Results' context menus open it. A
Commit is merged into the Results already showing (`Engine.merging`,
`ResultsMode.merge`): it replaces that track's row, keeps the others, and
carries the run's own processed file as a third A/B side
(`Variant.earlierKind`). The manifest's `stem_mix` (`stemmix.record`) holds
the levels for the Results row and the choice file, which Save Finished
passes back with `--stem-mix` -- an ordinary re-run there would silently
put the settings' mix back. So a committed mix's layer folder is kept while
a Results row points at it; `StemMixSession.sweep` removes the rest when
the next mix is split.

`subbass --keep-stems` (the app's Process, never a one-track run) keeps
the four stems of each track it separates whole, as 24-bit FLAC under
`stem-cache/full/<audio key>/` (`stems.keep_full`), and removes those of
tracks not in this run; `stemmix.prepare` loads them (`load_full`) instead
of separating. A track already separated by an earlier run is not
separated again just to keep its stems. 24 bits is enough because the
residual is taken against the loaded stems, so 0 dB everywhere still sums
back exactly. Clear in the app removes `stem-cache/full` too. `tests/test_stemmix.py` holds commit == preview
(to the FLAC's quantisation) and fails on a neighbouring setting;
`StemMixTests.swift` holds the app's gains to the Python's. Kicks from
(drum track / full mix) and "follows the bass line" are live too: preview
always lays out both kick sets and the bass line (`sub_kick`, `sub_tone`,
`sub_mix_kick`); bass line off is the tone's gain at zero, which IS a run
without `--bass-sub` (the kicks are sized to the full amount either way).
Punch is `subbass.punch_layers` -- shape_attacks is linear in two layers
(band, band x attack envelope) with a closed-form renormalising trim
(`punch_gains`) -- but on the DRUM STEM only and scaled by the drum fader,
unlike a run's whole-mix 2-6 kHz. The sub's safety trim is not part of it. The `_sub_plan`/`_air_plan` split was
checked bit-identical against the previous `enhance`/`excite` -- keep it
so: `subbass.gain_from_stats` must return numpy's float64, not a Python
float -- under NumPy 2 a Python float leaves `sub * gain` in float32 where
it has always been float64, and the output moves in the last bits.

## Putting dynamics back

"Over-compressed" is three injuries, not one, and the word "expander"
conflates them. `expand.py` has the argument in full; the short version:

| injury | over | measured by | repaired by |
|---|---|---|---|
| peak truncation | samples | `clip_runs` | `declip` |
| micro-dynamics | milliseconds | crest (peak minus loudness) | `restore_transients` |
| macro-dynamics | bars | LRA | `restore_range` |

**Only de-clipping recovers anything.** The other two reshape what
survived: a compressor that took 8 dB off a chorus did not record what it
removed. Worth doing, worth saying.

**Separating the timescales is what stops it pumping.** One gain trying to
serve both has to be fast enough for a snare and slow enough for a chorus,
and the compromise is audible as breathing. That is what a plain broadband
expander is, and why it is not what this does.

`restore_range` declines when a track is already within 0.5 LU of the
target, matching the sub's rule. CD2 above needed it: at 6.49 against a
target of 7.0 the stretch is 0.079, half a decibel at the quietest point
of the record, which is arithmetic rather than a restoration.

`restore_range` only ever attenuates. A loudness-war master has no
headroom -- that is what made it one -- so the loudest 5% is anchored and
everything below is pulled away. The levelling at the end of the chain
gives the average back, so the drop ends up louder than it started. Hits
its target to within about 0.06 LU.

`restore_transients` acts only where the signal is rising, so it cannot
turn a quiet passage down and therefore cannot breathe. About **0.5 dB of
crest per dB asked for**, measured; the setting is a ceiling on the gain
at an onset, not a promise about the statistic. Note the contrast with
`subbass.shape_attacks`, which is band-limited and deliberately does NOT
move crest.

**The DJ caution, which is the part worth arguing about.** Restoring macro
range makes a track duck in a mix: eight LU down in a breakdown and the
record disappears under the next one. Club masters are flat partly because
of the loudness war and partly because flat works. What "the drops hit
harder" actually wants is mostly the transient stage plus a modest range
target -- so both are off by default, and the survey's "wants" column is
there to be read before either is turned on.

Chain order: declip, range, transient, sub, air, level. Each stage wants
the signal the one before it produced. The sub is late because it adds
something that was never there; air is later still because it generates
from what is there, and by then what is there is finished.

## Where this got to

**The premise is confirmed by ear.** Processed with `eighties`, sized per
track against a modern reference, the result matches the reference's
bottom end and impact. Subtle, which is the right answer: a deficit of 6
to 11 dB in one octave, sized per track and gated where there is no
bassline, should not announce itself. A dramatic result would have meant
the stage was doing more than the measurement justified.

That closes the chain the project was built on: measure a corpus, size
each track against it, and the thing you hear is what the numbers said
would happen.

**The A/B switch is confirmed too.** Shift-Space mid-track lands on the
same sample, with no tick and no flam -- which is what makes the
comparison above worth anything. A switch that clicked, or that jumped a
few milliseconds, would have been audible as a difference between the two
versions and indistinguishable from the processing. Scheduling both
versions together on one host clock, rather than starting one and seeking
the other, is what does it.

What was measured on this library, all of it against
`Gathered/New Music 2026-08-14`:

| | low end vs modern | clipped | LRA |
|---|---|---|---|
| 100 Hits New Romantics (2011), 5 discs | -6.18 to -10.92 | 0% on four, 10% on one | ~4.5 |
| DISCOinferno GOLD (2003), 2 discs | -4.91, -7.35 | 53%, 76% | ~4.1 |
| Disco Delight | -4.80 | 18% | 3.71 |
| Now Yearbook 99 (2026), 4 CDs | -2.49 to -3.64 | 29% to 60% | 5.40 |

### Air, and why the top-end table now goes to 20 kHz

`topShapeBands` stopped at 16 kHz while its own comment said the range was
"where an MP3's low-pass usually shows itself". That is wrong for the
bitrates this library actually holds: 128 kbps cuts near 16k, but 320
cuts near 20k and never touches the 16k band at all. The measurement
could not see the thing it was named for.

The 20 kHz band was being measured and stored the whole time -- the
spectrum runs to 20k -- and simply was not shown. It is now, with the
16k-to-20k drop beside it as `cliff`.

That is the number that answers whether air is an option, because a shelf
can only lift what is there. Recorded music rolls off a few dB across that
step; a codec falls off a wall.

### The exciter

Built, because a shelf is the wrong tool and asking for one on this
material would have done nothing. `air.py` high-passes the track, runs
the result through an asymmetric soft-clip, and mixes the harmonics back:
5 kHz of material becomes 10 and 15 and 20 kHz of new content. On a
fixture with everything above 16 kHz removed, a 3 dB shelf moved the
16-22 kHz band by 3 dB -- which is 3 dB more of nothing -- and 3 dB of
air moved it by 16.

**It invents, and that is stated rather than implied.** Every other stage
restores something a measurement says was taken away. These harmonics
were never in the recording. So it is off by default, and the report says
what the band actually did rather than what was asked for.

Four things it has to get right, each measured:

- **Aliasing.** A non-linearity makes harmonics without end and every one
  above Nyquist folds back down as an inharmonic product -- grit, landing
  in the region being polished. On a 7 kHz tone the 4th and 5th fold to
  20 kHz and 13 kHz at -29.6 and -38.8 dB. Run the curve at 4x and filter
  on the way back: -91.1 and -97.7. Sixty decibels, for one resampling
  either side.
- **The linear term.** `tanh` is very nearly linear near the origin, so
  the harmonic path carries a scaled copy of the source, adds coherently
  and overshoots -- +1 dB asked for came back as +3.13. Subtracting the
  curve's small-signal gain leaves only what is non-linear. Without it
  the stage is a high shelf with grit on it and the whole argument for it
  is false.
- **The cross term.** The second harmonic of 4-8 kHz lands at 8-16 kHz,
  where the source already is, so dry and wet are correlated. Assuming
  they were not undershot by 18% at drive 3. The gain is solved as a
  quadratic instead and the amount is then exact to 0.02 dB.
- **What it costs.** Loudness barely moves (+0.04 dB at 2 dB of air),
  which is the famous property. Peak moves a great deal, because the
  harmonics land on the source's own peaks -- and it is real sample peak,
  not intersample overshoot. The levelling takes it back out, which is
  why this is a small control.

`drive` is 0.5 and was measured, not chosen. Because the band energy is
normalised, drive does not change how much air comes out; it changes what
it costs in peak, and that cost is a U:

    drive   0.25   0.50   0.75   1.00   1.50   2.00   3.00
    peak +  2.50   2.11   2.47   2.79   3.34   3.77   4.33

with the 16-22 kHz content flat throughout. Half is the floor.

Top end runs above the reference in fifteen of sixteen folders, +1.47 to
+7.48, so there is nothing to add up there. The exception is `Disco
Music` at -1.13, and that is the cliff rather than the mastering.
Levelling to -16 needs no track turned up.

**The 1999 corpus is the one the dynamics stages were built for**, and it
is the first here whose problem is not a missing low end. By 1999 the
bottom end was being put there: 2.5 to 3.6 dB short, against 6.2-10.9 for
the eighties. What is wrong with it is the loudness war itself --

    median LUFS-I  -9.48      median true peak  +0.86 dBTP
    median s_p95   -7.71      median LRA         5.40
    median crest              10.01 dB
    arrived clipped           36 of 82 (43.9%), CD4 at 60%
    worst offender            9652 clipped runs

-- crest at 10.0 sitting in the hard-limited band (8-11) and LRA at 5.4 in
the loudness-war band (4-6). Hence the `nineties` profile: a sub capped at
4, de-clipping on, `target_lra` 7.0 and `transient` 3.0.

Per disc:

| disc | LRA | crest | clipped |
|---|---|---|---|
| CD2 | 6.49 | 9.88 | 29% |
| CD3 | 5.45 | 9.95 | 38% |
| CD4 | 5.66 | 10.47 | 60% |
| CD1 | 4.44 | 10.73 | 50% |

**LRA and crest run in opposite directions here** -- r = -0.80, on four
folder medians, so suggestive rather than settled. CD2 has the most range
left and the least punch; CD1 the reverse. A single "how squashed is it"
number would call CD2 the healthiest disc and CD1 the worst, when they are
damaged in different ways and want different stages. That is the two-stage
design being right about real music rather than about a fixture, which is
the only evidence for it that counts.

One prediction was checked and was slightly wrong: crest estimated from
the medians (median peak minus median loudness) read 10.34 against a
measured 10.01. Close, as it was said to be, and not the same number.

**A second one was wrong and is withdrawn.** On those four discs crest and
clipped correlated at +0.82, and the reasoning offered for it -- that a
clipped master has its peak pinned at full scale -- sounded good enough to
write down. Across eleven folders it is **-0.05**. There is no relationship;
the +0.82 was four points of noise. The standing rule about not deciding
anything from a library average applies just as well to a library of four.

## What the whole library says about dynamics

Sixteen folders, measured together. `cliff` is the 16k-to-20k drop:

| folder | LRA | crest | clipped | cliff |
|---|---|---|---|---|
| DISCOinferno GOLD, Disc 01 | 4.10 | 12.92 | 53% | 10.7 |
| DISCOinferno GOLD, Disc 02 | 3.91 | 12.23 | 76% | 10.6 |
| 1988 - Dance Music | 3.35 | 12.15 | 0% | 11.8 |
| 1977 - Dance Music | 4.23 | 12.11 | 7% | 7.7 |
| 1980 - Dance Music | 4.26 | 12.10 | 0% | 8.9 |
| Acid House & Rave Peak-Time | 5.93 | 11.95 | 0% | 10.3 |
| 1983 - Dance Music | 4.18 | 11.91 | 0% | 9.3 |
| 1974 - Dance Music | 5.06 | 11.87 | 0% | 9.6 |
| 1986 - Dance Music | 4.15 | 11.82 | 0% | 10.4 |
| 1990 - Dance Music | 4.38 | 11.78 | 0% | 12.9 |
| Now Yearbook 99, CD1 | 4.44 | 10.73 | 50% | 6.9 |
| Now Yearbook 99, CD4 | 5.66 | 10.47 | 60% | 6.7 |
| **Gathered/New Music 2026-08-14** | **5.45** | **10.21** | 0% | 12.2 |
| Now Yearbook 99, CD3 | 5.45 | 9.95 | 38% | 10.0 |
| Now Yearbook 99, CD2 | 6.49 | 9.88 | 29% | 8.8 |
| **Disco Music** | 2.97 | 9.63 | 0% | **27.0** |

Four things follow.

**The reference corpus is itself compressed.** It sits at crest 10.21 and
LRA 5.45, in the same band as the 1999 pop and below every pre-1990 folder
in the library. For low end it is the thing to aim at; for dynamics there
is nothing here to aim at, which the sub stage's design note predicted and
this measures. `target_lra` and `min_crest` are absolute figures for that
reason, and have to stay absolute.

**The `min_crest` gate is 11, and the 12 it started at was wrong.** On
eleven folders 12 looked vindicated: unlimited-era material read 11.87 to
12.11, 1999 pop 9.88 to 10.73, nothing in between, and that was written
down here as "the threshold was lucky, and is now evidence". Five more
folders filled the gap in. Sixteen read

    9.63 9.88 9.95 10.21 10.47 10.73 | 11.78 11.82 11.87 11.91 11.95
    12.10 12.11 12.15 12.23 12.92

and the largest gap is 10.73 to 11.78, midpoint 11.25 -- wider than any
other gap in the set, and nowhere near 12, which cuts the upper cluster
five and five. The gate is now 11. It changes nothing for the 1999
material, which passes either; it changes what happens to everything
else.

That is twice now that a clean-looking result on this library has
dissolved when more of the library arrived. Both times the tell was the
same: a claim resting on there being nothing in a gap.

**Sixteen folders, and one of them is not a mastering problem at all.**
`Disco Music`, 51 tracks, measures a 16k-to-20k cliff of **27.0 dB**
against 6.7 to 12.9 for every other folder in the library -- a wall, not a
roll-off, and the signature of a low-bitrate encode. It is also the only
folder whose top end sits BELOW the reference (-1.13), and entirely
because of that cliff: its 8k, 10k and 12.5k bands are ordinary.

So the one folder that looks like it needs air is the one where air
cannot help, because the content is not missing from the mastering, it
was thrown away by an encoder. No stage here can put that back. It wants
re-ripping, and the table now marks it with a `!`.

**LRA and crest run opposite, r = -0.85 over eleven folders.** The
anti-correlation first seen on four discs held on a larger sample. The
old material has the punch and none of the range; the new material has
what range there is and no punch. No single "how squashed is it" number
orders this library correctly, which is the whole case for two stages.

### Levelling and dynamics cannot interact

Asked directly, and worth writing down because the intuition goes the
other way: a lower target does not "leave room for" dynamics and a higher
one does not cost them.

Levelling multiplies the whole file by one number. LRA and crest are both
DIFFERENCES of loudnesses -- P95 minus P10, peak minus integrated -- and a
constant offset cancels out of a difference. Measured: LRA holds to about
1e-9 under gains from -16 to +4 dB, and crest to about 1e-6, the residue
being in the true peak's 4x oversampling rather than in any loudness.
`TestLevellingAndDynamicsAreIndependent` keeps it that way.

So the target is chosen for headroom and consistency, not for range. On
this library, -16 is where every track can be hit exactly: 0% need a
boost, against 20.8% at -10 and 55.1% of that same set breaching the peak
ceiling. A target that cannot be reached is not a target -- those tracks
land wherever the ceiling stops them, which is the opposite of levelling.
Moving to -11 would buy nothing for range and cost the headroom the
transient stage spends.

Only a `--no-compare` run is levelled. A/B pairs are both brought DOWN to
the quieter of the two, so a pair reads anywhere (-22, -18.5 on Jeff's
first look, 2026-09-28) and is not a level to judge by. `Check
Levels.command` (`tools/check_levels.py`) reads a folder back and says
per file: levelled, held by the peak ceiling, A/B pair, or not levelled.

### Low LRA is not always damage

The survey used to mark every disco compilation as wanting the range
stage, on LRA alone -- on records whose crest was the highest measured
anywhere in the library. A groove that holds one level for seven minutes
is the arrangement, not a compressor, and expanding it invents dynamics
the record never had.

So `wants` now needs BOTH to be low: **low LRA with crest intact is the
arrangement; low LRA with crest gone is the mastering.** The disco discs
now read `declip`, which is what is actually wrong with them.

## Stems: finding kicks on the drums

The sub stage finds kicks in 30-100 Hz of the full mix, which is where the
bassline is too. `stems.py` separates a drum part and `detect_kicks(...,
drums=)` reads that instead. **Only the detection moves**: the sub is
still added to the untouched original, so a separation artifact can shift
a kick marker and nothing else. `TestTheStemNeverReachesTheAudio` hands
`enhance` a stem full of hiss and checks none of it arrives.

`tools/measure_stem_kicks.py` scores it on synthetic tracks with known kick
times. With the TRUE drum part (a perfect separator) against the mix:

| scenario | mix recall / precision | true drums |
|---|---|---|
| groove (the existing fixture) | 0.94 / 0.91 | 1.00 / 1.00 |
| disco octave bass on the eighths | 1.00 / **0.44** | 1.00 / 1.00 |
| quiet kick under a loud sustained bass | **0.14** / 1.00 | 1.00 / 1.00 |
| plucked bass on the sixteenths | 1.00 / **0.30** | 1.00 / 1.00 |

The octave line is the one that matters for this library: on the mix,
every off-beat bass pluck reads as a kick, 117 onsets for 51 kicks, and
the sub stage lays a burst under each of them.

**A real separator has not been measured properly yet.** Demucs is the
intended one, and its weights could not be downloaded where this was
written. Spleeter could, and on these synthetic tracks it failed: it put
80% of the plucked bassline in its DRUM stem and the buried kick in its
bass stem. But changing only how fast the bass's upper harmonics die away
moved its octave precision from 0.44 to 0.85 -- so the synthetic tracks
say what a stem can do and not what a separator will do on a record.

Hence `--files`: on four-on-the-floor, the tempo implied by the median gap
between detected kicks should equal the BPM tag, and a detector firing on
an octave bass reads double. The next step is that, with Demucs, over a
disco folder and the 1999 discs. `Measure Kick Detection.command` does it
from Finder: it installs Demucs into `.venv` on first use (PyTorch too;
the model is about 80 MB), asks for a folder, and saves the report in `scans/`. By
hand:

```sh
.venv/bin/pip install demucs
.venv/bin/python tools/measure_stem_kicks.py --files <folder> --backend demucs
```

**Measured on a real disc: 100 Hits - The New Romantics, Disc 1.** Twenty
tracks, every one with a Serato BPM tag, Demucs on an Apple Silicon Mac.
Implied tempo against the tag, within 5%:

| | full mix | Demucs drum stem |
|---|---|---|
| matches the tag | 1 of 20 | 11 of 20 |
| exactly double the tag | 9 of 20 | 1 of 20 |
| anything else | 10 | 8 |

The mix detector fires on the off-beat as well as the beat -- nine tracks
at 1.91-2.06x, the eighth-note synth basslines this era is built on -- so
the sub stage has been laying half its bursts under bass notes on this
material. On the eleven the stem gets right it finds 0.85-1.02 kicks per
tagged beat: nearly every kick, almost nothing else.

Where the stem misses, the record is mostly why: Ghosts, 19, Vienna and
Love Missile F1-11 have no steady kick at all. Fascist Groove Thang reads
2x on both (a busy kick pattern, probably). Is It A Dream (1.45x), Karma
Chameleon (1.87x), Imagination (1.65x) and Turn Back The Clock (0.72x) are
unexplained and want listening to, not a theory.

**And on disco, fifteen tagged tracks** (ABBA, Bee Gees, Cerrone, Donna
Summer, Chic-era soul and funk): the stem matches the tag on 9, the mix
on 2. Kicks per tagged beat is the plainer number -- the mix finds 1.26 to
1.85 on EVERY track, including the two whose median tempo came out right,
so it has been adding bursts to the whole disco library, not some of it.
I Feel Love, the octave-bass record, is 1.33 on the mix and 1.00 on the
stem. The stem reads 0.97-1.10 on the nine it gets right.

Its misses: The Name of the Game reads 77.9 against a tag of 154 -- a
slow song, so the tag is probably the doubled one, unverified. How Deep Is
Your Love has no kick on every beat. Boogie Nights, Brick House, Best of
My Love and Hot Line read 1.7-2x on both detectors: funk, with kick
patterns busier than one per beat. Over both discs: stem 20 of 35, mix 3.

That suggests the shape of the real stage: detect on the stem, and use the
BPM tag as a gate -- where the kicks found do not agree with the tag, skip
the sub for that track and say so. The misses above then become tracks
left alone rather than tracks processed wrongly.

**One separation per song, for both tools.** The report and processing
keep what they separated in the same files: `stems.SHARED_CACHE`,
`~/Music/LoudnessLab/stem-cache`, which is where the app's database puts
processing's. Each file holds processing's kick source (2 kHz) and air
guide, and the report's drum part (8 kHz) and bass part (2 kHz -- it reads
bass only below 120 Hz), the report's in float16: measured, never heard.
8.1 MB for five minutes of noisy synthetic parts, the worst case for the
compression, against 2.5 for processing's alone and up to about 19 for the
report's old copies. Whichever runs first separates; the other reads.
Storing merges into what is there, so the report adding its parts to a
file processing wrote keeps the air guide. What the report kept before
(`scans/stems/`, drum and bass at 8 kHz float32) is moved over the first
time a song is needed, not separated again. Other separators (Spleeter)
still keep their parts there, as processing never reads them.

Before that, **the report kept its separations** (`scans/stems/`), so a
folder checked before ran in seconds a track instead of a Demucs pass
each. Read back, the report is
the same word for word and every number within 1% -- on the synthetic
backbeat one figure moved, 1.40 ms to 1.41. 8 kHz because the machine
check reads to 2 kHz; a test holds a 1.5 kHz tone through the copy (2 kHz
fails it). The Finder command also takes several folders at once.

### Built: `subbass --stem-kicks`, "Find kicks on the drum track" in the app

Off by default, in every profile, because it needs Demucs and is slow the
first time. What it does:

- **Separates in the parent, once, before the pool.** `cli._separate_for_kicks`
  runs Demucs one track at a time -- a model per pool worker would multiply
  a gigabyte of memory by the worker count -- and emits `phase: "separate"`
  progress, which the app shows as "Separated n of m".
- **Keeps only what detection reads**: the drum stem's mono sum at 2 kHz,
  at most 2.2 MB for five minutes, in `stem-cache/` beside the database.
  Read back, it finds the same kicks as the stem, within 0.42 ms. Filed under a
  hash of the DECODED audio, not the file, because Serato rewrites a file
  every time a cue point moves and a file hash would throw the separation
  away with it. A second run separates nothing.
- **Filters the hits, never the track** (`subbass.select_kicks`, below).
  It began as a whole-track gate -- kicks implying 1x or 0.5x the tag, or
  no sub at all -- and that turned whole records away for a few wrong
  hits. The gate is gone; a track goes without only when too few kicks
  survive, which `enhance` already says.
- **A track that fails to separate** is not a failed run: the reason rides
  on the job and the worker skips only the sub, saying so.

**The first real run skipped four tracks** -- Tell It to My Heart, Push It,
Domino Dancing, Straight Up, at 1.8-2.5x their tags. Not the bassline this
time: on the drum STEM, a LinnDrum snare, an 808 clap, floor toms and
scratching all have an attack the detector's band hears. So
`subbass.select_kicks` now filters each hit:

- **Weight**, not shape. A kick is among the heaviest hits in 30-90 Hz;
  on synthetic drums every kick sat within 1.3 dB of the loudest, a snare
  or scratch alone about 25 dB under. The first version asked instead
  whether the hit was ONLY a kick (30-90 Hz against 140-600 Hz) and threw
  away every kick with a snare on top of it -- 20 of 51 on one fixture,
  the whole of 2 and 4 on disco. `MIN_KICK_LEVEL_DB` is -10, halfway.
- **The beat.** With a tag, hits more than 12% of a beat off the grid go:
  fill notes, scratches, and syncopated kicks with them (one fewer burst,
  never a wrong one). The grid is found locally, from the kicks eight
  beats either side, so a live drummer's drift is followed -- tested at
  up to 3% tempo wander.
- **A grid that does not fit is not used.** Four-on-the-floor tagged at
  HALF its tempo would be thinned to every other kick. How firmly the kicks
  agree on where the beat is tells: 0.01 in that case, 0.42 or more in
  every correctly tagged one. Under `MIN_GRID_COHERENCE` (0.25) the grid at
  DOUBLE the tag is tried, which fits that case exactly; if neither fits,
  the weight filter works alone, as with no tag. Nothing is refused.

On the backbeat fixture built from those four tracks' ingredients:
precision 0.40 -> 0.88. Recall 0.79, the syncopated
kicks. The one wrong hit let through is the lowest floor tom where a fill
ends on the beat -- a kick's weight, on the grid. All the earlier
scenarios keep every kick. Every constant here is from synthetic drums;
`measure_stem_kicks.py --files` now prints a `+filter` column, what each
filter dropped and the grid agreement, which is how they get checked
against a real kit.

Demucs is still not in `requirements.txt`; `Measure Kick Detection.command`
installs it, and the command refuses `--stem-kicks` with that instruction
when it is missing. Not yet confirmed on the Mac: the Swift has not been
compiled with these changes, and no processing run has used the stem yet.
The first one wants an A/B by ear against the same tracks from the mix.

### 808s: a question the report now asks

After the filters, Pet Shop Boys (an 808 record) processed but by ear got
little drum depth, and "caught a little of the bass line". Two suspects,
not yet told apart:

1. Demucs puts an 808's boom in the BASS stem -- it is a tuned, slowly
   decaying sine, which to a separator looks like a bass note -- leaving
   the drum stem only the click.
2. The kicks are found, but the burst is wrong for them: 45 Hz and 0.12 s
   under a kick tuned to 50-60 Hz that rings for half a second, and an
   `auto` amount sized small because the 808 already fills the band.

**Measured, and it was suspect 2.** Twelve 1988 dance records (Pet Shop
Boys, Salt-N-Pepa, Rick Astley, Yazz, M/A/R/R/S...), through Demucs:

- Bass-stem share of the kick's low end: 1-18% on eleven, 49% on one
  (Straight Up). Demucs keeps these kicks in the drum stem. Suspect 1 out.
- Kick pitch 58-84 Hz, most 61-74. Tail to -20 dB 74-252 ms, most
  100-130. The burst was 45 Hz ringing to -20 dB at about 280 ms: a
  second, lower note under every kick, outlasting it. Suspect 2.
- After the filters the tempo matched the tag on 10 of 12 (mix: 0).

So with `--stem-kicks` the burst is now TUNED per track
(`subbass.kick_voice`, `tuned_burst`): the kick's pitch and tail measured
on the drum stem at the kept kicks (a sample of 64), then the burst an
octave under the kick -- or at the kick's own pitch when an octave down
falls under 31.5 Hz, which keeps 45 Hz disco kicks at 45 -- decaying to
fall 20 dB when the kick does (decay 30-200 ms). Measured on synthetic
kicks at 55-84 Hz: pitch within 0.5 Hz, tail within 15 ms. Without the
stem the fixed 45 Hz, 0.12 s burst is unchanged.

The grid is the other finding: Domino Dancing, Buffalo Stance and Push It
lost 224-420 hits each as off-beat, most likely real syncopated kicks.
`--files` printed how firmly the kicks sit on quarters, eighths and
sixteenths, and each record has a grid it plainly follows: straight ones
quarters (0.95-1.00), Bananarama and Kylie eighths (1.00, against 0.87
and 0.79 on quarters), Buffalo Stance sixteenths (0.96, against 0.37).

So the grid is now picked per track: the tag's quarters, eighths or
sixteenths, whichever the kicks sit on most firmly, the coarser of two
within 0.05. A tag at half the tempo is simply the eighth grid, so the
"try double the tag" step is gone. And a grid is used only at a fit of
0.5 or better -- good fits read 0.79 and up, poor ones 0.11-0.37, and
Domino Dancing's 0.32 had been dropping most of its kicks -- otherwise the
weight filter works alone. On the synthetic backbeat that takes recall
from 0.79 to 1.00 (the syncopated kicks) and precision from 0.88 to
0.76-0.91: low floor toms in fills sit on a sixteenth grid too.

`--files` now prints, per track, the share of the kick-band energy at the
kept kicks that sits in the bass stem, and the pitch and tail of the
kick's low end measured on drums and bass together (the tail up to the
next kick at most, marked ">" when still ringing). Checked on a synthetic
808: 100% vs 0% by which stem holds the boom, 55 Hz exactly, tail 784 ms
against a true 806.

### 1983: the tuned sub was too short, and quiet passages lost their kicks

Jeff on the 1983 folder: Maniac "rough on the bottom, missing all sorts,
awkward pumping"; Flashdance "three weird bottom outs mid-song where it
goes flabby"; Blue Monday "could be deeper"; She Blinded Me With Science
"the bass line is the kick drum and we are missing it". The report on ten
of those records:

- **Detection was not the problem on Maniac**: 146 kicks a minute at 159
  BPM, 0.93 on quarters, 4 dropped as light.
- **The sub was a thump.** Drum-machine kicks here fade in 38-82 ms, so
  "fade when the kick does" put EIGHT of ten tracks on the 30 ms decay
  floor -- about one cycle of a 32-43 Hz tone. And the amount asked for
  (up to +11 dB) had to come from bursts that short, so each was very
  loud: rough, and pumping. `TUNED_MIN_CYCLES` = 4 now keeps every burst
  ringing at least four cycles of its own pitch to -20 dB (127 ms for
  Maniac's 31.5 Hz). Four is a judgement, not a measurement.
- **A quiet passage lost every kick.** Weight was judged against the
  loudest hits in the whole track, so a verse or a build 15 dB under the
  chorus dropped all its kicks as "too light" -- no sub there, beside
  passages given the full amount. It is now judged against the loudest
  hits within 2 s before and 2 s after, separately, taking the quieter
  side (an 8 s window, and then a 2 s one spanning the edge, still lost
  half of a 6 s quiet passage), and never lower than 12 dB under the
  track's loudest, so a breakdown of snare and hats does not promote its
  snares. Quiet passages down to 15 dB keep every kick. The cost: in a
  breakdown with no kick, a tom fill's higher toms now pass too.
  Below about 16 dB `detect_kicks` itself does not see an onset (its gate
  is 15% of the 95th-percentile envelope), which is a separate limit.
- **The report now lists every stretch over two bars with no kick
  kept**, with times and why the hits in it were dropped, to hold against
  where a bottom-out was heard.

The bassline: on She Blinded Me With Science and Blue Monday the low end
is carried by the bass, and a sub laid only under kicks cannot follow it.
See "A sub that follows the bassline", below.

### Every kick the same burst, and more or less than the reference

After the fixes above, by ear: Maniac's sub "drops out and comes roaring
back in, and fades out and back in over the song, although the rhythm
section never changes"; Flashdance got "four overdrive bass beats" mid-
song; Blue Monday "still a little light, more like +3 dB".

The first two were one flaw. Each burst was scaled by how hard its hit
was on the drum stem, against the hardest hit in the track. That followed
the separation, not the drummer: a drum machine that never changes read
as drifting, and a few hard hits (a fill, most likely, and one the local
weighting now lets through when no kick is near) set the scale, got full
bursts, and left the rest a fraction. Every kept kick now gets the same
burst. The cost is that a softer passage no longer gets a softer sub; the
report prints how much the kept kicks vary on the stem, 10th to 90th
percentile, since that is what this decision rests on.

A rerun of the report after the 1983 fixes showed Flashdance's only
stretch without kicks is its drumless intro (0:00-0:47), so its mid-song
"overdrive" was the burst scaling above and not a gap. It also showed the
octave rule's edge: Maniac's kick read 63 Hz one run and 62 the next, and
"an octave down only if that reaches 31.5 Hz" turned that into a sub of
31.5 one time and 62 the other. The octave down is now taken whenever it
is at least 28 Hz (`SUB_FLOOR_HZ`), raised to 31.5 if under -- so the edge
sits at 56 Hz, below where these kicks cluster (61-66), and disco's 45 Hz
kicks still keep the sub on their own pitch.

Blue Monday is `sub_offset` ("More or less than the reference", -6 to +6
dB): added to each track's measured shortfall before the cap, so +3 is 3
dB more than matching the reference, and a track at the cap needs the cap
raised too.

### Low kicks: a fifth under, not the kick's own note (2026-10-14)

Jeff, A/B on one 1980s run (same settings, reference MODERN DANCE): Party
All the Time and The Rain gained a plainly heavier four-on-the-floor;
Rapture and Sex Shooter hardly did -- though Rapture was given MORE sub
(+7.1 dB) than Party All the Time (+4.6). The report on all six
(`measure_stem_kicks.py --files`, the run's own stems):

- **Not the kicks.** Rapture fits quarters at 0.99, 103-107 kicks a
  minute at its 108 tag (a ten-minute mix, so its 1068 kept hits are one
  a beat); Sex Shooter quarters at 0.94. Selection was fine.
- **The pitch.** Kicks on the drum stem: Party All the Time 59 Hz (sub
  32), The Rain 87 (sub 43), Rapture 50 (sub 50), Sex Shooter 47 (sub
  47). Under 56 Hz the octave falls below `SUB_FLOOR_HZ`, so the sub sat
  ON the kick: the same note louder, not a deeper one, and the
  level-matched A/B takes much of a louder note back. And four cycles at
  50 Hz is 36 ms against 55 at 32.

So `tuned_burst` now goes a fifth down (two thirds) where the octave does
not fit: 42-56 Hz kicks get 31.5-37 Hz, Rapture 33, Sex Shooter 31.5 (52
ms). Under 42 Hz even that is below the floor and the kick's own pitch
stays. Kicks from 56 Hz up are unchanged. A judgement from one listen,
not a measurement: it wants the same A/B on those two tracks. The edge
at 56 Hz now moves the sub 31.5 -> 37 Hz for a hertz of measurement --
not the doubling Maniac showed, but an edge.

### Drum machines: two numbers to tell them from drummers

Synth-pop -- New Order, Pet Shop Boys, Yazoo, Erasure, Depeche Mode -- is
played by machines, and a machine plays ONE kick recording, exactly on its
grid. If that shows plainly on real records, those tracks can be handled
better than by guessing hit by hit: find the kick by matching its sound
(a snare or tom is a different sound however loud; a quiet kick is the
same sound), trust the sequencer's repeating pattern, and build the sub
from the kick itself. Before building any of that, `machine.py` measures,
and the report prints per track:

- **How closely the kicks match their own average**, after lining them
  up to the sample (`kick_template`): the median and the 10th percentile.
- **How far they land from the grid** (`grid_jitter_ms`), using those
  aligned onsets, the grid placed locally so a tag a fraction off the real
  tempo is followed and does not read as timing.

On synthetic drums: a machine 0.993 / 0.992 and 0.03 ms; a drummer with
5-20 ms timing 0.963-0.965 median, 0.875-0.885 at the 10th percentile,
and 2.4-8.8 ms (about 0.67 of the timing's standard deviation, as a
normal distribution's median absolute value should be). Grid distance
separates them by about eighty times; the median similarity barely does
-- my synthetic drummer varies only a little -- and real records add
bleed over the kicks that will pull a machine's similarity down. Which
number holds up is for the 1983, 1988 and a disco folder to say.

**Measured on 48 records (1977, 1983, 1988, 1990): timing tells a machine
from a drummer only up to the mid-80s, and similarity never does.**

- 1983 and 1977 split cleanly: every drum machine 0.48-1.32 ms from the
  grid (Holiday, Sweet Dreams, Blue Monday, Flashdance, Safety Dance),
  every drummer 3.0 ms or more. Stayin' Alive, a tape loop of one bar,
  1.88. I Feel Love 3.55 -- its sequencer is a machine, its kick was
  overdubbed by hand, and the measure heard that.
- 1988-90 fill the gap in: Rick Astley 1.75, INXS 2.08, Technotronic
  2.40, Opposites Attract 2.70, Vogue 3.18 -- all machines -- beside
  Black Box and Deee-Lite at 4.3-4.6 on sampled loops. Samplers under
  sequencers slop by milliseconds and a sampled break keeps its drummer's
  timing. The third time here that a clean gap dissolved when more of the
  library arrived; no machine/drummer switch was built on it.
- Kicks matching their average: machines 0.95-0.99, and so were the Bee
  Gees (0.985) and I Feel Love (0.991). No use for machine vs drummer.

**What the match DID pick out is the tracks that go wrong.** Clean tracks:
0.97-0.99, kept kicks varying 1-3 dB. Troubled ones: Domino Dancing 0.69
and 12.2 dB, Tell It to My Heart 0.75 and 14.2, Push It 0.70, Pump Up the
Volume 0.74 and 13.2, What Time Is Love 0.47 and 18.1, Unbelievable 0.67
and 11.0, Maniac 0.89 with a 10th percentile of 0.23 and 12.3 dB. What
passes the weight filter there is kicks plus other heavy drums --
percussion, toms, stabs -- and the grid is fitted to that mixture, which
is why none fits Domino Dancing or Tell It to My Heart.

### The kick's own sound: `select_kicks(by_sound=True)`

`machine.sounds_like_the_kick` keeps a hit only if it sounds like the
track's kick, and runs between the weight filter and the grid, so the grid
is fitted to kicks. Machine or drummer does not matter.

- **Compared in 30-120 Hz only**, at 2 kHz, over 60 ms, lined up within
  12 ms (see below). On the synthetic kit: a kick again 1.00, a kick
  with a LinnDrum snare on top 0.91-1.00 even with the snare half as loud
  again as the kick; at 12 ms of alignment, toms 0.19-0.50, a clap 0.43,
  a snare 0.35, a scratch 0.67 (at 3 ms they read lower). Across
  30-2000 Hz that loud snare takes the kick to 0.53 -- the mistake the
  first weight filter made, and a test holds it.
- **The kick is the most common sound, not the heaviest.** The hit that
  sounds like the most others (0.8 or better, `MIN_SOUND_MATCH`) is the
  kick; the ones like it make the template. A first version learned from
  the heaviest half, and a low tom that rang longer than the kick, half
  as often, became the template.
- Synthetic results: the backbeat's precision 0.77 -> 1.00 with recall
  still 1.00, and its grid from sixteenths to eighths, which is what its
  kicks are on; every other scenario keeps every kick. (At 3 ms of
  alignment each lost its first kick, at 0.000 s, whose onset the
  detector places 10 ms late -- the same failure as below, in miniature.)

**First real run (1988, 1990): it halved clean records.** Vogue 89 -> 58
kicks a minute, Push It 110 -> 57, Pump Up the Volume 98 -> 52, Step By
Step 97 -> 50, Unbelievable 142 -> 71; Kylie, Bananarama, Adamski and
Buffalo Stance lost almost nothing, and Domino Dancing still fitted no
grid (0.365). Exactly half, on four-on-the-floor, meant kicks on 2 and 4
were one group and kicks on 1 and 3 another. Not the snare's sound: a
synthetic sampled snare with a 110 Hz body at twice the kick's level
left the kick under it matching at 0.95. The clue was the negative
matches in the machine check (Robyn -0.19): a kick lined up half a
cycle out of its own copy. A snare on top moves where the detector puts
a kick's start, and a kick 8 ms off matched itself at -0.34 with the 3
ms of alignment allowed. Now 12 ms (half a cycle at 40 Hz) and a match
of 0.8: kicks 8 or 12 ms off read 1.00, the non-kicks 0.19-0.50, a
scratch 0.67. Every synthetic scenario now keeps every kick, the first
one in the file included. The report also says how many of the dropped
hits land on a beat. Domino Dancing's kicks do sound alike (0.956) but
sit on no 110 BPM grid at all, even sixteenths: its tag is suspect.

**Second real run, 12 ms alignment (1988, 1990, version 8246086).** The
clean tracks lose nothing: Kylie and Rick Astley drop 0, Bananarama,
Adamski and Buffalo Stance 1-2 kicks a minute. Domino Dancing now fits a
sixteenth grid at 110 BPM (0.518) at 0.30 ms -- a machine, and its tag
was right after all; the "suspect tag" above was the other drums. The
halved records mostly came back: Vogue 81 of 89, Black Box 100 of 108,
INXS 98 of 105. Still dropping hits ON a beat: Vogue 45 of 45, INXS 21 of
21, Black Box 32 of 34, Pump Up the Volume 158 of 205, Push It 49 of 213.
Tell It to My Heart is unchanged (dropped 7, fit 0.474): its hits all
sound alike, so its trouble is not other drums.

On-beat hits on four-on-the-floor are probably kicks, so the report now
says where they are (`dropped_spans`): bunched in one stretch with no kept
kick inside it -- a section with a kick sound of its own, which the
filter's one template per track cannot hold -- or spread between kept
kicks, something on some beats. Both cases are tested; a synthetic clap
at three times the kick's level on 2 and 4 could not make the filter
drop a kick, so the second is tested on hit times alone. "On a beat" also
no longer skips hits with no kept kick within eight beats: those are
exactly the hits in a section with another kick, and were being counted
as off the beat.

**Third run, with `where:` (version 4b33ac5).** The dropped on-beat hits
on Vogue, Black Box, INXS, Push It and Pump Up the Volume are scattered
between kept kicks, not bunched: e.g. Vogue 2:15.1-2:17.7, 4 dropped with
2 kept among them, and 35 more elsewhere. So not a section with its own
kick -- something on certain beats. The clean records lose 5-9% (Vogue
81 of 89, Black Box 99 of 108, INXS 100 of 105); Pump Up the Volume and
Push It about a third, and they are sample collages whose "kick" may be
several drums. Next question, now in the report: do those hits nearly
match (just under 0.8) or not at all, and how many ran out of alignment
at 12 ms.

**Fourth run (be49ea3, 1988, 1990 and 1980): what the dropped on-beat
hits are.** Vogue's 45 match the kick at 0.46-0.51, INXS's 17 at
0.38-0.46, Celebration's 73 at 0.43-0.51 -- tight, one recurring sound,
half like the kick, and hardly any at the alignment limit: a kick with
something sampled on it, every time. Pump Up the Volume's are 0.05-0.42,
median 0.11: other sounds from the collage, rightly dropped. The saved
separations were confirmed too: the 1988 section came out identical,
number for number, to the run that separated it.

So a hit ON the fitted grid that does not sound like the kick is kept
anyway when the whole kick is in it (`MIN_KICK_CONTENT` 0.85: the kick's
component of the hit against the kept kicks nearest it). Loosening the
match would not do: a snare alone reads 0.35 and a layered kick 0.5. On a
synthetic kit reproducing Vogue's 0.5, the layered kick holds 1.27 of a
kick and the layer alone 0.67. Tested: the layered kicks kept, the layer
alone not, the whole kick between the beats not, and nothing put back
without a tag; four breakages each caught. The report counts them ("kept
back as a kick under another sound") and gives the kick in what is
still dropped.

**Fifth run (b6b707f, 35 records): in processing only where no grid fits.**
Putting back on-grid hits with the whole kick in them fixed INXS (13 put
back, 104 of 105 kicks a minute) and Straight Up (10). It did nothing for
Vogue or Celebration: their dropped hits hold only 0.3-0.5 of a kick, so
they are not kicks with a layer but another low sound at kick level (or,
on Celebration's live kit, kicks played very differently). The reports
cannot settle which. Where a grid fits on weight alone the sound filter
mostly takes kicks away (Vogue 8 a minute, Celebration 26, Another One
Bites the Dust 17); where none fits it is what makes one fit (Domino
Dancing 0.315 -> 0.609, What Time Is Love 0.349 -> 0.624).

So processing uses `subbass.choose_kicks`: weight and grid as before, and
the sound filter only when no grid fits without it AND one fits with it;
otherwise weight alone, as before (Tell It to My Heart). The log names the
hits set aside by sound; the report says "processing uses the sound
filter here". Tested on a synthetic tresillo (three kicks a bar on the
sixteenths among heavy percussion landing anywhere): no grid on weight
(0.42), sixteenths at 0.987 by sound, precision 1.00 and every tom gone.
Five breakages caught. The first thing from the stems work that changes
what is heard; it wants an A/B by ear on Domino Dancing.

**Report speed.** 13 minutes for 35 already-separated tracks, about 22 s
a track. Profiled on a four-minute synthetic track (17 s): nearly all of
it is `sosfiltfilt` over full-rate audio -- 21 passes, because the report
computes every variant side by side -- and all of it on one core.

**Both runs are now pipelined** (`render.pipeline`): the serial part
(decoding for the cache key, and Demucs -- one model, on the GPU) runs in
the parent one track at a time, and each track goes to a pool of workers
the moment it is ready, so the GPU and the CPU cores work at once instead
of in turn. Results are reported in order whatever the width, and no more
than two per worker are in flight, since each can be a whole decoded
track.

- Processing: `cli._separator` is the per-track step. Before, every track
  was separated (or, if kept, decoded just to check) before the first
  worker started. Separation progress events carry a count only until
  the first track comes back processed; after that the app's one bar is
  processing's.
- The report: its analysis moved into a worker (`_analyse`), handed the
  decoded audio, so no worker needs ffmpeg or Demucs. Measured on four
  cores, six four-minute tracks already separated: 115 s at one worker,
  51 s at two, 31 s at four. Half the cores by default, as processing.
  The report is word for word the same at one worker and three.

**Processing speed, second look (34 songs an hour on Jeff's Mac).** One
four-minute track with de-clip, stem kicks, the bassline sub and air, here
on four cores: 52 s, and the exciter was half of it -- and 2 GB of memory
at its peak, from running the 4x-oversampled curve over the whole track at
once. It now runs in 20 s blocks with 0.25 s either side for the
resamplers (`air.BLOCK_S`): 384 MB, output identical to 153 dB under the
peak, the track 42 s. A whole track still peaks around 1.8 GB (bassline
and air the most), so `render.default_jobs` is now also held to what
fits in memory: `WORKER_GB` 2.5 each after `RESERVE_GB` 5 for the system
and Demucs. Whether separating or processing was his slow half is not
known from here, so a processing run now ends with a timing note (in the
app's log as a `note` event): seconds a track separating and on which
chip, seconds a track processing and how many at a time, which one set
the pace, the peak memory a track against the machine's, and whether
that will have swapped. A Demucs run whose graphics chip fails once goes
to the processor for the rest of the run instead of failing first on
every track (`stems.gpu_failure`). A claim made here and
withdrawn: that scipy's `sosfiltfilt` was 3.1 s on a four-minute stereo
band filter against 0.25 s for one `sosfilt` pass. That was one cold
run, the cost of touching fresh memory; best of three it is 0.71 s, two
passes and their copies, and there is nothing in it to win.

**The timing note's first real run (Jeff's Mac, 16 GB, 45 new tracks,
58d654e):** 33.8 min, 45 s a track overall (against about 106 before
#29). Separating 38 s a track on the graphics chip, one at a time, set the
pace. Processing 96 s a track, four at a time, up to 3.7 GB a track --
swapping, where the same work takes about 42 s here. So `WORKER_GB` is
now 4.0 (two at a time on 16 GB, which still outpaces separating), and
the exciter lets its whole-track arrays go as soon as it is done with
them and works out the band's "after" from the three sums already in
hand: 1318 MB -> 879 MB at its peak, 18 s -> 13 s, output unchanged.
Separating is the one-time cost per song; a second run over the same
songs goes at processing speed.

**Third timed run (afc10da, reference by path):** 50 tracks, 45 already
separated: 33.7 min, 40 s a track. Processing 80 s a track two at a time,
up to 2.8 GB a track, no swapping -- processing the slow half now.
`WORKER_GB` 3.0: three at a time on 16 GB. And the finished track was
measured twice -- by air for its report and by the chain for levelling --
so `render.one` hands air a measure that remembers each array: a
four-minute track 42 s -> 37.7 s here (52 s before #29).

**Separating is the limit on new songs (fourth timed run, 75aad5f):** 37
new tracks, 49 s a track; separating 36 s a track set the pace, processing
88 s a track three at a time (29 s a track of the run), 3.1 GB, no swap.
Demucs hands the graphics chip one 7.8 s piece at a time, with a random
shift of up to half a second (its `shifts=1`: one pass, so no averaging,
just a different result each run). `stems.separate_in_batches` is its
split-and-blend with several pieces per call -- `apply_model(shifts=0)`
exactly, to 4e-8, tested against `apply_model` itself with a random-weight
HTDemucs (the real weights cannot be downloaded here; PyTorch and Demucs
can, from PyPI). Whether it is faster is a graphics-chip question, so
`Test Separation Speed.command` (`tools/separation_speed.py`) separates
three of Jeff's songs seven ways -- now, no shift, 2/4/8 at once, less
overlap, half precision -- times each and compares the kicks found with
the no-shift reference. A way is recommended if it agrees on as many
kicks as Demucs's own random shift does, and never under 95%.
`stems.DEMUCS` keeps Demucs's defaults until that report says otherwise.

**Answered (2026-09-29, a030896, 3 songs, 9.0 min of music):** 16 s a
song on the graphics chip. No shift 46.7 s against 48.6 now, every kick
the same (Demucs's own shift moved 2.4%); 2 or 4 pieces at once no
faster; 8 at once 786 s (swapping); less overlap 196 s, half precision
142 s. The chip is already saturated, so `DEMUCS` is now no shift --
for repeatability more than the 4%. What is left for new songs is
separating ahead of time or Core ML. The 36 s a track of the timed runs
against 16 here: longer tracks, and three processing workers sharing
the machine.

**demucs-mlx (Jeff asked, 2026-09-29).** The same htdemucs rewritten for
Apple's MLX, claiming 2.6x PyTorch on the graphics chip with the same
stems. `stems.separate(..., "demucs-mlx")` (`_demucs_mlx`) normalises as
`_demucs` does -- its `separate_tensor` does not -- and the speed test
now runs: now (PyTorch, no shift, the reference), random shift (the
yardstick, never recommended), and MLX. (It first ran MLX at 2 pieces
as well, its own default, and 1; the 2 was dropped 2026-10-04 -- it
swapped the Mac for 13 minutes on one song, as it had for 12 on three,
and the one-piece way is already the answer. `MLX` now means one at a
time, and a test keeps it from creeping back.)
Processing stays on PyTorch until that report recommends MLX. Not run
here: its spectrogram (mlx-spectro) needs Metal, and on Linux it imports
and then fails on the first STFT; `TestSeparatingWithMLX` (MLX against
PyTorch on one random-weight model, via the package's own converter)
skips without Metal. mlx-audio-io does not build on Linux either; we
never use it (we hand it arrays), so it installs with `--no-deps` here.
The first MLX run converts the official weights, which needs demucs and
torch -- already installed for PyTorch. Moving to no shift broke one
test that faked Demucs's `apply_model`, which no shift no longer calls;
it now names `shifts=1`, the path it fakes.

**MLX measured (2026-09-29, 2186ea9):** the same kicks as PyTorch (1.000,
102 dB) but slower -- 104 s at 1 piece, 300 s at 2, against 47 s. Two
pieces taking 3x one is running out of memory, not being slow, and MLX
ran after PyTorch in one process, which keeps its model and MPS cache.
The published 2.6x is an M4 Max with 128 GB; Jeff has 16. So each way
now runs in a fresh process (`one_way`, `--one`), reporting its peak
memory and how much the Mac swapped during it. If MLX alone is still
slower, it is slower on this Mac, and PyTorch stays.

Core ML (Neural Engine), estimated not built: htdemucs's STFT and
complex-number steps do not convert, so the spectrogram would be done
outside (Accelerate) and only the network body converted; coremltools
can convert on Linux but only a Mac can run or time the result, and the
weights cannot be fetched here -- so every step is a script for Jeff to
run. Several round trips, days of elapsed time, a gain of perhaps 2-4x
over the graphics chip that is not assured (operations the Neural Engine
lacks fall back to the GPU; 16-bit may move kicks). Worth it only if the
speed test's best is still well short of what is wanted.

**"September gets lots of bass, Night Fever none; both about +8"
(2026-09-28).** Three things, none of them a fault in the stage:
- The picture is not the numbers. The waveform's red band is everything
  under 200 Hz and its blue band everything over 2 kHz (round numbers,
  `WaveformEnvelope`); the sub works only in 31.5-63 Hz and air only in
  8-20 kHz. Night Fever's bass lives around 80-200 Hz and fills the red
  whatever is added under it; September's line goes down to ~41 Hz and
  the bassline tone follows it, so there the addition shows.
- "+8 dB" is a ratio: 8 dB more than that octave already held (x6.3 its
  energy), not a fixed amount of bass.
- Air with `auto` is the track's 8-20 kHz shortfall against the reference,
  averaged over those bands. Disco's hi-hats at 8-10 kHz can make that
  average read "bright enough" while 16-20 kHz is missing; and with air
  following the stems, hi-hat-carried top end gets less. One modern
  reference folder is the wrong target for 1977 disco anyway.

**Both fixes built (2026-09-28).** Air is now measured and sized in the
top octave, 16-20 kHz (`air.BAND_LOW_HZ`, `report.AIR_SHAPE_BANDS`;
`TOP_SHAPE_BANDS` stays the survey's top end). Measured first: on a
tape-rolled-off fixture, +1 dB "of 8-20 kHz" had lifted 16-20 kHz by 27
dB and 8-12 kHz by 0.3 -- the stage was already a top-octave stage, only
its number and its sizing were not. Per +12 dB of top octave: rolled off,
peak -0.04 and hats +0.01; codec-cut, -0.16 and +0.02; a full bright top,
+10.6 dB of peak and +2.7 of hats. Sized per track that spends it where
it is cheap, so the slider is 0-24 dB (it was 0-6 of a different unit;
the same setting is now gentler). A Night-Fever-like fixture -- hats
brighter than the reference, top rolled off at 15 kHz -- read "already
within" on 8-20 kHz and gets the full ceiling now; tested end to end.
The waveform keeps its three colors and gains two lanes under it, "Sub
31.5-63 Hz" and "Air 16-20 kHz", filtered with the processing's own
bands (`FilterBank.subBand`, and `airBand`, generated for the picture),
each on its own scale with the change in dB as heard (level-matched in a
comparison, so it differs from the Results column by the matching gain).
Not compiled here; the golden test's filter table lists `airBand`.

**Phase rotation: measured before built (2026-09-28).** Jeff asked about
BBE Sonic Sweet. Of its four tools, Harmonic Maximizer is what air
already is, Mach3Bass (bass harmonics for small speakers) is the opposite
of what a club rig wants, Loudness Maximizer is a limiter, and the Sonic
Maximizer's "phase alignment" compensates speaker drivers a club system
already aligns. The idea worth taking is the broadcast phase rotator:
all-pass filters, level-flat at every frequency, that even out lopsided
bass waveforms so the same sound peaks lower -- worth it only if the -1
dBTP ceiling actually holds processed tracks under the -16 target (the
sub and air both raise peaks). `Measure Headroom.command`
(`tools/headroom.py`) reads a folder of processed tracks and reports,
per track, what the levelling wants, what the ceiling refuses, and what
three rotation strengths take off the true peak, with the proof that
loudness and bands did not move. On a synthetic lopsided bass the best
of the three took 0.55 dB off (another clip, 1.66); which strength wins
differs by track, and a rotation can raise a peak. Must run causally: a
zero-phase pass cancels an all-pass (tested). Nothing built into the
chain until Jeff's report says tracks are held back.

**Answered: not built.** Jeff's 132 processed tracks (6f97c7a): rotation
RAISED the median true peak by about 1 dB at every strength (1.5 dB off
at best) -- these masters were limited, their tops flattened level, and
turning the bass's phase knocks those tops out of line. A rotator helps
before a limiter, which is where broadcast chains put it, not after
one. 28 of 132 were held under -16 by the ceiling, 1.4 dB (median), 3.6
at most -- mostly the de-clipped tracks, whose restored peaks are the
point of de-clipping; the level they cannot reach is the punch given
back, and recovering it would mean limiting those peaks off again. A
lower target does not fix it cleanly either (17 still held at -17, 10 at
-18). The report's summary first said "peaks down -0.97 dB" for peaks
that rose; it now uses the table's sign.

**The bottom end, measured before anything is built (2026-09-28).**
Jeff: why does BBE make such a difference, and what else can enhance
the bottom end? BBE's audible effect is mostly level (unmatched A/B),
its Lo Contour bass shelf, and its attack-tracking treble boost; Mach3Bass
is dramatic only on small speakers. Chosen next: (1) mono bass -- club
subs sum left and right, and bass differing between the channels
cancels there, bass out of step between them largely vanishes; (3) mud,
200-400 Hz, which Jeff wants sized per track against the reference like
the sub AND following the music over time rather than a fixed cut.
`Measure Low End.command` (`tools/low_end.py`) answers both from the
library, processing nothing: dB a mono sum loses over 31.5-125 Hz,
10 log10(mid / (mid + side)) weighted by each band's level (side/mid
stored as "no value" for identical channels, counted as mono), and the
200-400 Hz shape against the reference folder. On synthetic tracks a
phase-flipped bass loses 17 dB; its mud reads +11 too, because the bass
cancelling in the mid channel makes everything else read louder against
it -- fix the mono problem before trusting a mud figure on that track.

**Answered, and the mud cut built.** Jeff's 20 seventies tracks against
his disco reference: mono bass is not a problem (0.14 dB lost median,
1.13 worst, none out of step) -- nothing built. Mud is: 16 of 20 over by
more than 1 dB in 200-400 Hz, 3 the median, 4.8 at most. `mud.py`: the
band zero-phase, put back scaled (nothing else touched at any gain),
cut by a threshold on its level against the whole track's (400 ms
windows, 50 ms hop): every moment above it cut by how far above, none
below, the threshold solved so the band drops by the amount asked, to
0.02 dB. The first version kept each track's own least-built-up 30%
uncut; on a track thick throughout that capped the cut at 4.8 dB
whatever was asked (the per-track sizing test caught it, by accident).
`--mud` / "Clear the mud": with `auto`, a ceiling, each track getting
what its 200-400 Hz sits above the reference (`cli._mud_for`); a Mud
column in Results. Chain: declip, range, transient, mud, sub, air, level.

**Profiles per kind of music.** Jeff: "build profiles ... let the user
measure a series of folders per profile, such as dance, 2020s, pop,
disco". A profile now carries `references`, more folders pooled with
`reference` into one target (every track in any of them counts once);
`--reference-folder` on the command line, a folder list with "Add
reference folders..." in the app, saved with a personal profile. Each is
measured the first time a run uses it. One that matches nothing stops the
run, named, rather than being pooled around. Still open: the Survey's "vs
ref" reads only the single `reference`.

**"+0.00 dB" with no reason (2026-09-27).** Jeff was surprised by small
or zero sub on Prince-era and 90s tracks (Mary Jane Girls, Basement Jaxx,
Real McCoy at 0.00). With `--auto`, Sub is the track's shortfall under the
reference over 31.5-63 Hz, capped; a track within 0.5 dB gets none and
the job carried the reason as `skip` -- which is cleared when air is
sized too, so the track still gets its air, and the reason went with
it. The job now keeps it as `sub_note`, and the manifest carries
`sub_asked_db` (what the sub was asked for) and `sub_note` (why), shown
in Results as "Asked" and "Why". Not yet known for those tracks which it
was: at the reference already, or declined for a reason.

**A reference chosen as a folder (2026-09-27).** "--auto needs a
reference folder; '/Users/jeff/Downloads/Gathered/FLAC/New Music
2026-09-23' matched none": the app's "Other..." passes a full path, and
the reference was only ever matched against folder LABELS, which have no
leading "/" -- plus a new folder is not measured until processed, and
its tracks sat in subfolders, each its own label. Now a path is matched
by path (`cli.reference_folder`): every measured track under it,
subfolders included, and `subbass` measures the folder first when it is
not one being processed (only measured; the processing scope is
unchanged). A label naming a folder of subfolders pools them, but only
when they all sit under one folder of that name -- two albums' "CD1" are
never merged. Still open: the Survey's "vs ref" (Swift,
`Library.resolveReference`) does not understand a path, so it stays
blank for one; processing does not depend on it.

The app never ran any of this on its main actor: it runs the command as a
separate process and reads its progress, which is what keeps the window
responsive.

### A sub that follows the bassline: `--bass-sub`

"Sub follows the bassline too" in the app, shown under "Find kicks on the
drum track" and needing it. `bassline.py` tracks the notes of the bass
part kept with each separation (the report's 2 kHz bass, now in every
shared file) and builds a tone under them; `subbass.enhance(bassline=)`
mixes it with the kick bursts and sizes the one gain as before, so the
lift is what was asked for, only shared.

- **Tracking:** YIN at 2 kHz, a pitch every 10 ms, 35-250 Hz, with a
  level gate 30 dB under the part's loud frames and a 5-frame median. On
  a synthetic plucked line: 92% of frames well inside a note found, pitch
  within 0.15% (median) and 0.48% (95th), no rest frames taken for notes,
  18 s of bass tracked in 0.1 s.
- **An octave under the note**, two octaves above 150 Hz. A tone on the
  note's own pitch, started blind, would sum with the bass in whatever
  phase they met: a boost on one note, a hole on the next.
- **On a note under 56 Hz, on the note and in step with it** (`tones`'
  `locked`). An octave down would be under 28 Hz, and She Blinded Me With
  Science, notes around 41 Hz, got a tone 5% of the track. The pitch comes
  from the bass part; the PHASE from the recording, heterodyned by the
  tone's own running phase and low-passed at `LOCK_HZ` (6 Hz), so the
  tone lands on top of the note already there. On half-second notes at
  random phases with a kick on every one: in step at 0.998 or better on
  every note, every note's band up by more than 1 dB where the same tone
  at a guessed phase takes one down, and 99.95% of the tone within 6 Hz
  of its note. 4-20 Hz locks all work; 2 Hz lags a note change, 60 Hz
  prints the kick into the tone. About 4 s more per five-minute track.
- **The sub stage never flips the locked tone.** `enhance` flips what it
  adds when the kick bursts run against the track; flipped, the locked
  tone would cancel its note exactly. It travels apart
  (`bassline=(tone, share, locked)`), is sized with the tone, and is
  added after the flip. A test inverts the kick so one run flips and the
  other does not, and holds the deep notes in step in both.
- **As loud as the bass is there**, rising and falling over 15 ms: the
  half-level note gets a tone 6 dB down, a rest gets none, no click.
- **The share** is where the low end already is: the bass part's 30-120
  Hz energy against the drum part's. Too few kicks for bursts puts all of
  it on the tone.
- As with the kicks, only the notes are read: a 3 kHz whistle on the bass
  part does not reach the audio (under 1e-4 of what is added, above 1
  kHz).
- A separation kept before the bass part existed is redone once when the
  setting is on; the log says when a track had no bass part kept.

The report prints what it would do per track ("bassline: a note N% of the
track, around F Hz; a tone around S Hz ...; the bass carries X% of the
low end"). 17 tests, plus a report check; eight breakages each caught. `check_profiles.py`
now also fails on a setting either side that its name table misses --
bass_sub passed it silently before it was added. Not yet compiled on the
Mac, and not yet heard: the first run wants an A/B on She Blinded Me With
Science and Blue Monday.

### The kicks keep their whole lift; the bass tone goes on top (2026-10-14)

Jeff: Rock the Casbah's kicks came out less deep than other tracks on the
same run. It was given +6.3 dB, but 38% of that went to the bass tone:
the one lift was split share to share, so the kicks got about 60% of what
a track with no bass share gives its kicks. The deeper the bass, the
thinner the kick -- the opposite of what a dancefloor wants.

Now (`subbass._kicks_at_full_lift`) the tone is sized exactly as before,
and the kick bursts are resized to carry the whole `amount_db` on their
own, as with no tone. On the synthetic groove the kick gain is identical
to the no-tone run (0.742) at every share. The cost is the band ending
above what was asked, by the tone's part: +0.38 dB at a share of 0.3,
+1.46 at 0.9, bounded by 10*log10(1 + share). It shows as Sub above Asked
in Results. Not yet heard: wants an A/B on Rock the Casbah, and on a
bass-led record (She Blinded Me With Science) for the overshoot.

### Air: why none arrived, and air that follows the stems

The 1988 folder got no air on any track, and not by accident: with `auto`
on (the eighties profile), `--air` is a ceiling and each track gets its
8-20 kHz shortfall against the reference -- and that folder measures 4.56
dB BRIGHTER than the reference, so every track's shortfall was nothing.
`--air-fixed` ("Same air on every track") gives every track the figure
as set while the sub is still sized per track (`cli._air_for`).

`--air-stems` ("Air follows the vocals and instruments"): at separation
time the balance of 2-10 kHz energy between vocals+other and drums is
kept, as an envelope at 100 frames a second, beside the kick source
(`stems.load_air_guide`). The exciter's gain is set exactly as without it,
then its harmonics are scaled by that balance -- so where vocals and
instruments carry the top end the track gets precisely the air the same
setting gives unguided, and where hi-hats and cymbals do (bright already,
and where an exciter turns to grit) less or none. Subtler overall by
design. The harmonics are still made from the original: the stems steer,
nothing separated is heard. No guide for a track means no air on it, not
air everywhere. Separations from before the guide existed are redone
once when guided air is asked for.

An earlier draft described the setting as "the rise where the guide is
open". A test on a fixture whose voice had almost nothing above 8 kHz
showed that was false (+37 dB there, relatively) -- the statement above
is the one the code keeps, and the one the test holds it to.

### Punch put high-frequency artifacts on late-80s pop

Confirmed by ear on a Paula Abdul track processed with Punch at +3.5 dB:
audible high-frequency artifacts, gone with Punch at 0 and everything else
the same. `shape_attacks` lifts 2-6 kHz at each kick with a 1 ms rise and
an 8 ms fall. On disco that band at a kick is mostly beater click; on
late-80s pop it is hi-hats, snare rattle, claps and vocal sibilance, and
a gain moving that fast over them is heard as tick and grit. No built-in
profile turns Punch on, and on this material it should stay off until
the shaping is made slower or band-aware.

## Intro edits: an intro made from the track itself

`loudness-lab intro <file> --bars 8 16 32` (`loudnesslab/intro.py`,
`tests/test_intro.py`). Jeff asked for it 2026-10-03, after introedits.com:
a track that starts cold gets N bars in front of it, made by looping its own
instrumental, and then arrives where it always did, on the grid. Writes
copies into `~/Music/LoudnessLab/Intro Edits`; never the original.

How: Demucs (MLX, ONE piece at a time -- batch 2 swapped a 16 GB Mac for
10+ minutes on one track, see `scans/separation-speed-2026-09-29-*.txt`;
29 s a 4:41 track against 33 s for PyTorch) gives drums/bass/other/vocals.
The loop is drums+bass+other, so the vocal is out of it by construction;
the loop is chosen for little vocal, a real groove, and **repeating** (see
below). The join is the first bar line at or before the track's first sound,
and a vocal pickup ahead of it is kept: the original takes over at the
pickup. After the join the original's samples are copied untouched.

Things that were learned the hard way, so not to be learned again:

- **The tag is not a tempo.** A grid placed by the tagged BPM drifted half a
  beat across a track. The period is read from the kicks' own spacing
  (`fit_grid`), and bar lines are FOLLOWED bar by bar (`analyse`: each is
  looked for one bar after the last one found), not computed from a global
  tempo.
- **No global tempo is accurate enough to tile with.** On three real records
  the tempo read from kicks varied 0.3-0.5% between estimators, which is
  5-12 ms of hiccup at every seam of a 4-bar loop. So the loop's length is
  measured off the loop (`refine_length`): the drum envelope of its first
  bar is cross-correlated with the audio one loop later. Against the
  original's own bar-to-bar timing, the seam error went from 7-18 ms
  (attack-to-attack) to 0-4 ms on two of three records. The third
  (Lost In Music) picked a build that does not repeat; hence...
- **Rank on whether it repeats** (`Source.repeat`, `cost`): Pearson r of the
  first bar's drum envelope against the same place a loop on. A stretch
  with a fill or a build has no length that makes its seam land. Below
  `MIN_REPEAT` the result is warned about, not silently produced.
- **The kick detector's onset is ~10 ms late** (it reads a 60 Hz envelope's
  rise). A cut there lands inside the kick and the crossfade eats its front.
  `attack()` looks back on the drum stem for the first sample over 8% of the
  kick's peak, and cuts go `GUARD_S` ahead of that. The file also begins
  `SEAM_S` early so the first kick is not faded in.
- **A vocal stem exactly silent scored -120 dB**, which no other term could
  outweigh. `VOCAL_FLOOR_DB` stops that.
- **Serato cues and beatgrid are NOT carried** (`write(keep_markers=False)`):
  they describe the track without its intro and would be a whole intro
  early. Text tags and artwork travel.
- **A test that fits its grid to the thing it tests is blind.** The first
  "beat does not slip" test passed with the loop 40 samples long, because the
  grid fit absorbed the drift. It now uses the true period; a loop 40 samples
  long shows 3.7 ms against a 1.5 ms limit. When changing these tests,
  mutate the code and watch them fail.

Not measured / open: whether the result sounds right (only numbers have been
checked: seams, grid, level continuity); whether the downbeat guess is right
on tracks with even accents (it falls back to the song's start, and says so);
tracks with a long kick-less opening (the grid is extrapolated); a live
record that drifts.

**Where the song joins (added 2026-10-04, Jeff asked).** The original's own
opening is CUT OUT and the intro takes its place: the file is the loop, then
the song from a chosen bar line on. Before this the join was the first bar,
so an intro of full groove ended and dropped into 25 s of soft opening
("Ain't Nobody": -20 dB into -45 dB). `suggest_join` picks the bar where the
DRUMS come in: the first bar whose drum-stem level is within 6 dB of the
body's and stays there four bars, then the biggest jump in the two bars
before. Drums, not the whole mix: the first version read the mix and a vocal
swelling into the drop made the bar before it look like the arrival (a test
holds that). Whole mix only where there are no drums to find. On real records:
"Ain't Nobody" bar 10 at 25.6 s (exactly where its first kick is; the drum
level jumps ~23 dB), "Do You Love Me" bar 9 at 15.1 s, "Lost In Music" and
"Rock With You" bar 0 (they start at full level). A vocal lead-in ahead of a
join partway through the song is kept (`pickup_before`, up to 2 beats, where
the vocal stem is at least a quarter of the first bar after). `render(join_bar=)`
and `--join-bar` override it; `resolve_join` is the one place that turns a bar
into (sample, lead-in). Bars are the unit because the song has to arrive on
a downbeat.

**The picker** (`JoinPicker`, `JoinMath` in `Model/JoinPicking.swift`): the
track as three bands in a strip of the whole thing and a zoomable strip around
the join, bar lines drawn and the marker snapping to them, a bar slider with
nudge buttons, a Suggested button, and Hear it (plays the ORIGINAL from before
the join). The picture comes from `intro.envelope` (50 columns a second, 0-255,
shared scale), made in Python from the audio the bar lines were found in, NOT
decoded again in Swift: another decoder can disagree about an MP3's priming
samples by tens of milliseconds, which is visibly a different place at full
zoom. `prepared` carries `suggested_join_bar`, `join_reason` and `bar_seconds`
(every bar line). The detail strip's centre is frozen for the length of a drag,
or it follows the join and drags the picture out from under the pointer.

**Memory, measured the hard way.** A session left open in the user's Disco Tags
held **6.1 GB** idle for 49 minutes on a 16 GB Mac that had 34.8 of 35.8 GB of
swap in use. MLX keeps every GPU buffer a separation used in a cache: after
separating a 40-second clip the cache held 4,753 MB with 168 MB in use, and
`mx.clear_cache()` took it to zero. So `release_memory()` (MLX and PyTorch's
MPS cache, then `gc`) runs after every separation, success or failure. A
session also lets its track go after 10 idle minutes (`serve`, counted from the
last ANSWER, not the ask: a 30 s separation must not count as idleness) and
exits after 30; `--idle-release` and `--idle-exit` set them. Stdin is read with
`select` on the descriptor and our own buffer (`FdLines`), not `for line in
sys.stdin`, whose text buffer can hold a line the descriptor no longer reports
as readable. A request after a release is answered with `code: "no_track"`
(`NoTrack`), and `IntroEngine.ask` prepares the track again and retries ONCE,
keeping the person's chosen join: an idle session costs a pause, not an error.
Once, because a tool that still says it after a prepare is broken. A crash
recovers the same way. The processing path's own MLX use (if ever switched on)
has the same cache and no release.

**In the app.** The right pane has a third tab, **Intro** (`IntroPanel`,
`IntroEngine`, `IntroSession`). A host reaches it two ways, for the same
reason the Loudness seed has two: a notification posted before the view
exists is lost. On the FIRST open, `LoudnessLabView(introFocus: url)` starts
on Intro with that track chosen; once the view is alive,
`LoudnessLab.showIntro(focus: url)` switches it and `addSources` ticks the
tracks. Disco Tags' right-click **Make Intro Edit...** does exactly this
(`LibraryModel.requestMakeIntroEdit`, `LibraryView.sendToLoudnessLab(showIntro:)`);
it needs a selection and never falls back to the whole library, because
that is half a minute a track. It works on the
ticked tracks: pick one, Analyse (separates it, about 30 s), choose a loop
from the ranked list (each shows its vocal level and how well it repeats),
tick 8/16/32 bars, Make intro, then "Play the join" -- which starts 8 s
before the song arrives, because that is where a bad seam or a late
downbeat shows. "Make intros for all ticked" runs the one-shot command over
the lot with the best loop each.

How it talks to the Python: `loudness-lab intro --serve` reads JSON requests
on stdin (`prepare`, `sources`, `render`, `quit`; each with an `id`) and
writes JSON events on stdout, the last of which is `done` or `error`
carrying the `id` back (`intro.Session`). It keeps ONE separated track in
memory (~600 MB), because separating is the half minute and everything
after it is seconds -- run as a command per click, every change of loop
would pay it again. `IntroSession` is the Swift end: one request at a time,
a dead process is reported with its stderr rather than hanging, and the
next request starts a fresh one.

Tests: `tests/test_intro.py` (Python), `macapp/Tests/LoudnessLabUITests`
(Swift: decoding against REAL event lines, the session and the engine against
a stand-in tool that can forget its track, the picker's maths, one end-to-end
test). Two are off unless asked, because they need the
real tool or a window server:

```sh
LOUDNESSLAB_E2E_FILE=/path/to/track.mp3 swift test --package-path macapp --filter testRealToolEndToEnd
LOUDNESSLAB_SNAPSHOT_DIR=/tmp/intro swift test --package-path macapp --filter IntroSnapshotTests
```

The snapshot test draws the tab in five states to PNGs, because layout
cannot be judged from code (it found a hint that said "Analyse a track
first" in the middle of a batch). It uses an `NSHostingView` in a window,
not `ImageRenderer`, which does not draw native controls; and the window
needs `isReleasedWhenClosed = false` or ARC double-frees it and the test
segfaults after writing every picture.

Things to remember when changing the event format: the Swift decoder is
tested against lines copied from the Python's real output, and a `grep -v
warn` over that output once hid every `prepared` and `intro` event, because
they carry a `warnings` field.

## Outro edits: an outro made from the track itself

`loudness-lab outro <file> --bars 8 16 32` (`loudnesslab/outro.py`,
`tests/test_outro.py`), and `outro_sources` / `outro_render` requests to
`intro --serve`. Jeff asked for it 2026-10-07 once the intro was judged good
by ear: the mirror of an intro for a track that fades out or ends cold. The
original is kept up to a bar line (the EXIT) and N bars of its own
instrumental loop run from there. Writes copies into `~/Music/LoudnessLab/Outro
Edits`; never the original. It is a module of its own that imports `intro`: the
same separation, `Analysis`, `candidates`, seams and writer, so one 30 s
analysis serves an intro and an outro of the same track (the Session holds
one track). In the app it is the Intro tab's **Intro | Outro** switch
(`IntroEngine.Mode`), not a second tab.

Each step mirrors the intro's:

- **Exit** (`suggest_exit`): the end of the last stretch of bars that hold the
  body of the level (drum stem where there are drums), then the biggest drop in
  the next two bars. A fade-out exits where it starts to fall; a record at full
  level to its last bar exits at its last bar line and says so. A bar LINE, so
  the range is `MIN_EXIT_BAR`..`len(bar_lines)-1` (the last line is allowed:
  the whole song is kept).
- **Tail** (`tail_after`): a vocal ringing past the exit is kept, up to
  `PICKUP_STEPS` half beats; the loop is on the grid from the exit but is not
  heard until exit + tail, crossfaded with the original over `SEAM_S`.
- **Loop**: `intro.candidates(join_bar=exit_bar - loop_bars)`, i.e. the
  reference ("what the song sounds like there") is the bars BEFORE the exit.
- **Hand-in** (mirror of the intro's hand-over): in `beat` and `strip` the
  loop's drums and bass fade in under the song's last bar.
- **Styles**: `full`, `beat`, `strip` (the build run backwards: the rest of the
  band goes, then the bass, the drums end it). **Ending**: stop on the bar line,
  or `fade_bars`.
- Cues and beatgrid are NOT carried (`keep_markers=False`), same as an intro:
  a cue after the exit would point into the loop. The first version of the
  design said they could stay; they cannot.

Things learned the hard way, from the first real track (a 6:42 record, 199 bars)
after the synthetic tests all passed. Synthetic fixtures have a perfect grid
and stems that sum exactly to the mix, which hides both:

- **The bar lines lose the kicks and drift.** `_layout` follows bar lines bar
  by bar and only accepts a kick within 0.1 beat (`snap`); after a stretch
  without kicks, or a tempo wander, the lock is lost for good and the grid runs
  on at a fixed tempo. On that record 53 of 199 bars were `snapped`, 144 lines
  were more than 40 ms from a kick, and the last were +200 ms (0.4 of a beat)
  off. An outro leaves at the END, where it has built up: the loop's kicks sat
  0.4 beat from the song's, an audible skipped beat. `aligned_exit` reads where
  the kicks of the last `ALIGN_BARS` bars really fall (circular mean, needs
  `ALIGN_MIN_COHERENCE`), moves the exit by that, and warns. The kick it
  moves to is usually PAST the last real kick (the exit is where the music
  ends), so it is extrapolated along the beat, not looked for with `attack`
  (the first version looked for it and silently did nothing); the detector's
  onset-to-attack lag is read from the last kicks. The intro had the same
  lock loss; it was fixed at the source separately (PR #59, relock-bars), and
  re-running this record afterwards gave 191 of 199 bars snapped (was 53), 6
  bars more than 40 ms from a kick (was 144), and the exit needed to move only
  +20 ms (was +181). `aligned_exit` stays as a safety net for a drift the
  following still misses; it is tested against a drift put in by hand
  (`with_drifted_end`), not one the following may or may not produce, because
  the lost-lock fixture stopped losing its lock once the fix landed (the
  tests whose premise it was went red on `main`). The live mutation
  `test_without_the_alignment_the_beat_would_skip` keeps those tests honest.
- **The loop can be louder than the mix.** Stems summed overshoot (measured
  loop+hand-in peak 1.094 against a record peaking 0.941), and an encoder
  adds a little. The new material alone is brought under `CEILING` (0.97): the
  loop by one gain, the hand-in by the most that fits under the kept audio
  (down to none on a loud master), the seam clipped last. The original's
  samples are never changed. `loop_gain_db` in the report says when it acted.
- **A kick-phase check on the full mix is useless on real music** (coherence
  0.03 on a real record's last 40 s). Measure against the DRUM STEM's kicks
  (`a.kicks`), and compare like with like: the detector's onset follows the
  attack by ~30 ms, which also shows as +30 ms at bar lines that DID lock.

Not measured / open: whether the results sound right on real music (only
numbers have been checked: the seam, the level, the alignment, the peak; the
engine has not been listened to); a track whose drift exceeds half a beat (the
exit then lands on the nearest kick, which may be another beat of the bar:
beat-matched but a beat out of phrase); `Strip` against `Beat` by ear.

**In the app**: `IntroEngine.mode`/`exitBar`/`outroStyle`/`outroFadeBars`;
`JoinPicker` is the same picker with the marker flipped (shades what comes
AFTER the exit); `IntroPanel` has the switch, the outro options and "Make outro";
`LoudnessLabIntroView(kind:)` lets a host open it on Outro (Disco Tags'
**Make Outro Edit...**). Tests: `tests/test_outro.py` (42), `OutroTests.swift`
(decoding against REAL event lines, the exit maths, the engine against a
stand-in tool that logs what it was asked).

## Tempo drift: measured before any beat is replaced (2026-10-16)

Jeff asked whether a 1960s/70s record with a live drummer (Sweet Caroline)
could have its drums and bass replaced by a modern sampled rhythm section
that follows the drummer's drift, so the new beat stays on the old vocals
and instruments. Possibly; **nothing of it is built.** First the drift and
the beat map get measured on real records: `tools/measure_drift.py <folders>`,
or `Measure Tempo Drift.command` from Finder (pulls first, saves the report
in `scans/tempo-drift-*.txt` with the version at the top). Per track:

- **Tempo per bar** from beats FOLLOWED one at a time on the drum part
  (`intro.follow`, the intro's bar-follower -- pulled out of `_layout` for
  this, unchanged for the intro -- run a beat at a time), not a global
  tempo: start, end, lowest, highest, spread, the largest bar-to-bar step,
  and single beats' push and pull against the line through their
  neighbours. A bar's tempo is a line through 3 bars of found beats (a beat
  pushed 20 ms moves a bar read alone by 1%, the feel and not the tempo);
  the drift (spread, start, end) through 9.
- **Lock**: beats and bar lines on a real onset vs carried on, the longest
  stretch with none and where, and how often the beat was found again
  (`relock`) after one.
- **Held by**: each beat is tried on the kick, then the snare, then anything
  on the drum part, and the report says which held, and how each would do
  alone. The kicks are `select_kicks`' by weight: on a drum part the kick
  detector fires on snares too, and without the filter "the kick held" read
  100% on a kit with kicks only on 1 and 3. Snare onsets within 30 ms of a
  kick are that kick's click.
- **Drum bleed** in "other" and "vocals": transient energy (a
  harmonic/percussive split per STFT frame) that FOLLOWS the drums -- on the
  hits, less what the stem has between them -- against the drum part's, in
  dB. Kept in the shared cache beside the rest (`stems.keep_extra`), as
  envelopes at 100 frames a second. A steady noise pad reads -19 dB by the
  plain split and nothing by this one; that is why it is netted.
- **Bass per bar** (`bassline.track`): the record's offset from concert
  pitch (tape speed) taken out first, then the share of bars with a clear
  note, notes per bar, and how much of the notes' time is runs under 60 ms.

Checked on synthetic drummers with the drift put in by hand
(`tests/test_measure_drift.py`): +4% over 40 bars, every beat 5-20 ms early
or late, a two-bar stop, kick on 1 and 3, snare on 2 and 4. Found beats sit
within 6 ms of the beats as played (median under 2), bar tempo within 0.6%
RMS of the curve, spread within 0.4 points of the true 3.4%, the stop as
the longest unlocked stretch (8 beats), push/pull within 2 ms of what was
put in, a 3% step found at its bar, a kick 27 dB down for 12 bars handed to
the snare there and back after, 10 dB more bleed reading 10 dB more, a bass
30 cents sharp read as +30 with its one note in every bar. Eleven breakages
of the code each turned a test red.

**Not yet run on Jeff's records.** Synthetic drums are a weak proxy here as
everywhere (see Stems); in particular Demucs on a 1960s kit, quiet kicks,
room mics and tape are the unknowns the report is for. The first run wants
a folder of live-drummer records with Sweet Caroline in it.

## Beat warping: a drummer's drift taken out (2026-12-17)

Jeff asked whether the beats found on the drum stem could pull a whole song
onto one steady BPM, as DJ.Studio's "Stabilize" does (it chops a track into
beats and stretches each onto its grid, with Rubber Band by default; its
help centre says nothing of doing it per stem). Built as a test:
`loudnesslab/warp.py`, `tools/warp_beats.py`, and `Warp to Steady
Tempo.command` from Finder (songs, then "Keep the feel" or "Every beat
straight"; FLAC copies in `~/Music/LoudnessLab/Warped`, report in
`scans/warp-*.txt`). In the app since: "Steady the tempo", below.

- **The beats** are `measure_drift.measure`'s, unchanged. **The grid** is
  the line through the found beats (the song keeps its length and average
  tempo). **The map** pins each found beat to it; before the first and
  after the last, the audio plays at its own speed. **The stretch** is
  Signalsmith Stretch (MIT, so it can ship), on the WHOLE original mix;
  Rubber Band R3 (GPL -- not in anything sold without its commercial
  licence) stays as `--engine rubberband`, the reference.
  Not per stem: every stem would get the same map, so splitting buys only
  Demucs' artifacts, and the cached drum part is 8 kHz anyway.
- **Modes.** `feel` (default) pins each beat to the grid plus its own push
  or pull against a line through 8 found beats either side: the drift goes,
  the feel stays. `beats` pins each to the grid: machine-straight. `bars`
  pins found bar lines only -- the first idea for keeping the feel, and the
  weakest: Sweet Caroline has 68 bar lines on an onset, and between them the
  drift stayed.
- **Not pinned:** a beat carried on with no onset, a push over 60 ms
  (`MAX_PUSH_S`, a wrong beat and not feel), and a segment stretched over 8%
  between bar lines or 16% between beats (`MAX_STRETCH*`; at 8% the
  synthetic drummer's 5-20 ms push had three beats thrown out as wrong).
- **Rubber Band turns a song down if its output would clip.** Sweet
  Caroline's MP3 decodes with overs (peak 1.04) and came back 2.7 dB quieter
  throughout. `stretch` hands it the audio at peak 0.5 and scales back after
  (`STRETCH_PEAK`), and passes `--ignore-clipping`; its file writer clips at
  full scale even so, which the headroom is for. R3 itself loses 0.31 dB on
  white noise and 0.1-0.2 dB on music, with or without overs.

The check is the beats followed AGAIN on the warped drum part (the cached
drums and bass through the same map), not the map's own idea of where they
went. Synthetic drummer (4% over 40 bars, 5-20 ms push, a stop): bar lines
94 ms off one tempo before, 0.3 ms after (`bars`) / 0.6 (`beats`); tempo
spread 3.4% to 0.4% / 0.07%; `feel` keeps the push (median within 25% of
before) and `beats` takes it out. `tests/test_warp.py`, 15 tests; 13
breakages of the code tried, 12 turned them red (the one that did not: a
beat counted in its own neighbourhood when reading its push, about 6% less
push).

**Sweet Caroline (Single Version), the first real record:** drummer 124.8
to 130.8 BPM, spread 4.7%, steady tempo 127.8. Bar lines 91 ms off one
tempo before; after, 9.8 ms with `feel` (its push is 6.5 ms median), 3.5 ms
with `beats`, 21.6 with `bars`. Tempo spread after 1.3% / 1.1% / 3.1%. Only
256 of 408 beats sat on an onset (a 26-beat stretch with none), and those
in between ride. **Nobody has listened to it yet** -- whether the stretch is
audible on vocals and cymbals, and whether "steady" sounds better or just
stiffer, is the open question.

**Beats are numbered by time, not counted** (`warp.beat_numbers`). Disco
Inferno (The Trammps, 10:51) came out with its tempo spread barely moved,
by both engines -- and the stretch was right: warped beats sat within
0.2 ms of the map, minute by minute. The MAP was wrong: at 10:10 and 10:25
the follower took an off-beat hit as a beat (gaps of 230 ms where a beat is
466), every later beat there was counted one too many, pinned a beat late,
and that stretch came out at 124 BPM against 128.7. A "beat" under
`EXTRA_BEAT` (0.75) of a beat after the last is now an extra; of the two,
the one further from a whole number of beats after the beat before them is
dropped. A gap of n beats adds n. The report's "off one tempo" figures are
read against the same numbers, or an extra in the check reads as drift.
After it: bar lines 239 ms off one tempo before, 22 ms after, and to
10:00 the warped song sits on one tempo (half a minute at a time, within
the feel). The last 50 s were still wrong then; the next section fixed them.

### Twelve disco records, and what lost the beat on half of them (2026-12-17)

Jeff asked for disco from the DisCoTags library to fix. Twelve live-drummer
records from `/Volumes/Extreme SSD/All DJ Music/1970s/<year>/Disco` (mostly
12" mixes; left out: tempo changes the record means -- Love Hangover, Last
Dance, MacArthur Park, I Will Survive's intro -- and the machine-steady --
I Feel Love, Supernature, Stayin' Alive's loop, Rock Your Baby). The first
run fixed six and failed six (Disco Inferno 12", Love Is the Message, Get
Down Tonight, Turn the Beat Around, Native New Yorker, Boogie Nights). Three
things were wrong, and the check itself was one of them:

- **The check leaned on the follower.** The follower run again on the
  warped drums loses them where it lost the original, so a good warp could
  read as a failure: Turn the Beat Around read 86 ms after, and by its
  kicks it was 5. `warp.kick_drift_ms` is the check that does not lean on
  it: the KICKS, 8 s at a time, against one steady grid (their circular
  mean, folded at a beat; unwrapped along the song). The report gives it
  first. The window's place is where its kicks are, not where it starts
  (the song's last window is short; a test caught it).
- **A bug of mine: `push` chose a beat's neighbours by place in the list,
  not by number.** After `beat_numbers` came in, an extra or a skipped beat
  parts the two, and after a dozen the window slid off the beat it was for:
  Disco Inferno 12" kept 9 anchors of 1128, Get Down Tonight 7 of 934 --
  not warped at all. The fix alone made all twelve steady by their kicks.
- **The follower slides onto the off-beat.** Disco's open hi-hat is on
  every "and", as strong as the beat on the drum part. Native New Yorker at
  1:20: a "beat" half a beat after the last, then 20 s on the off-beat, the
  kick 14% on the followed beats and 31% half a beat off (89% on, elsewhere).
  `warp.drop_off_beats`: a beat is on the off-beat where, over 4 beats
  either side, more have a kick half a beat away than on them (and at least
  two). **They are taken out, not moved onto the kick.** Moving was tried
  twice and failed twice: one beat in a run left unmoved, or one moved onto
  a syncopated kick, sits half a beat from its neighbours, `beat_numbers`
  cannot tell 1.5 beats from 1 or 2, and every beat after is numbered wrong
  (Bad Luck's warped copy, 4 beats moved: bar lines 8 ms off one tempo to
  98; MFSB by its kicks, 5 ms to 110). Taken out, the beats either side are
  both on the beat. And `beat_numbers` now gives NaN to a "beat" within 0.2
  of half way between beats, up to 4 beats after the last kept (`HALF_OFF`):
  further on, a drummer's drift could put a real one there.
  **Not covered:** a slide onto the off-beat where there are no kicks (a
  breakdown), held past 4 beats -- it is numbered half a beat out.

After all three (Signalsmith, `feel`; kicks off one tempo, median ms):

| Record | before | after | off-beats taken out |
|---|---|---|---|
| Earth, Wind & Fire -- Boogie Wonderland (12") | 173 | 1.8 | 0 |
| Vicki Sue Robinson -- Turn the Beat Around (12") | 207 | 4.4 | 1 |
| MFSB -- Love Is the Message | 30 | 4.3 | 149 |
| Harold Melvin -- Bad Luck (12") | 170 | 4.5 | 0 |
| Thelma Houston -- Don't Leave Me This Way (12") | 92 | 4.8 | 0 |
| KC -- Get Down Tonight (long) | 120 | 4.8 | 6 |
| Trammps -- Disco Inferno (12") | 138 | 5.3 | 20 |
| Odyssey -- Native New Yorker (12") | 206 | 5.9 | 51 |
| Chic -- Good Times (longer) | 54 | 6.5 | 0 |
| Van McCoy -- The Hustle | 51 | 7.2 | 15 |
| Heatwave -- Boogie Nights | 36 | 8.2 | 13 |
| KC -- That's the Way I Like It (12") | 243 | 10.1 | 0 |
| The Trammps -- Disco Inferno (album) | 248 | 8.8 | 23 |
| Bee Gees -- Jive Talkin' | 10 | 5.3 | 15 |
| Neil Diamond -- Sweet Caroline | 36 | 9.0 | 41 |

The follower's bar lines, re-followed on the warped drums, now agree (all
fifteen 4-15 ms after; Disco Inferno 240 to 4.2). Disco Inferno's outro is
fixed: from 2:30 to 10:51 its kicks sit within about 10 ms of one place on
the grid (the first two minutes sit 30 ms earlier, a shift spread over
half a minute). MFSB has few kicks (a fifth of its windows judged) and 149
of 290 followed beats were on the off-beat; 95 pinned. Report:
`scans/warp-disco-shortlist-2026-12-17.txt`; copies in
`~/Music/LoudnessLab/Warped` (the "rubberband" ones, and Sweet Caroline's
"every beat" and "bar lines", are from before these fixes).
`tests/test_warp.py`: 32 tests; every new piece broken on purpose turned
one red (push by place, nothing dropped, no window, phase not followed,
no half-off rule, a steady copy read against a line, the window placed at
its start, a map that does nothing). **Still nobody has listened.**

### Signalsmith Stretch, so it can be sold (2026-12-17)

Rubber Band is GPL; Jeff asked what Signalsmith Stretch (MIT) would take.
Little: it is one header plus its `linear` library, vendored unchanged in
`native/vendor` (versions in its README). It has no time map -- a stretch is
an input block and an output block of different lengths -- so
`native/warp_stretch.cpp` makes one: output in 256-frame blocks, each fed
the input that brings the stretcher's processing time (output position plus
`outputLatency()`) to where the map puts it, plus `inputLatency()`; the
library's own recipe (`outputSeek`, `process`, `flush`) for the ends. Raw
float32 in and out, the map in Rubber Band's format. `warp.py` builds it
with clang++ -O3 and Accelerate on first use, into
`~/Library/Caches/LoudnessLab/warp_stretch-<hash of the source>`, so new
source builds anew. The Swift app could link the same header directly
(C++ interop) rather than run a program.

Clicks every half second through a 10% stretch land within 0.5 ms of the
map with Signalsmith, 1.5 ms with Rubber Band. Both engines pass every test
in `tests/test_warp.py` (the drummer class runs once per engine). Feeding
the input with no latency term, or at one fixed ratio, each turned them red.

### In the app: "Steady the tempo", the first stage of a run (2026-12-17)

Jeff: the warp happens before any other option, especially for disco. His
choices: **which tracks** -- by measured drift, one switch; **how** -- keep
the feel; **cues and grids** -- moved with the audio, one steady grid.

- `loudnesslab/steady.py`, `subbass --steady`, the switch at the top of the
  processing panel, on in the `disco-70s` profile (both sides: profiles.py
  and Profile.swift). `render._one` runs it right after decoding, so every
  stage works on the steady track and both sides of an A/B pair are cut
  from it ("A original steadied"): one decode, one timeline, nothing for
  the player to map. Warped against unwarped can't be lined up sample for
  sample; that comparison stays in `warp_beats.py`'s back-to-back file.
- The run's separation step separates a track wanting it (the drum and
  bass parts, `report=True`). The warp reads them from the cache and files
  a copy moved onto the warped timeline under the warped audio's key
  (`stems.retime_entry`), so the kick finder after it separates nothing.
- Warped only at `STEADY_MIN_MS` = 15 ms or more off one tempo (kicks,
  `warp.kick_drift_ms`); kept only under `KEPT_MAX_MS` = 15 ms and at
  most half as far off as before -- otherwise the track goes on unwarped
  and Results' Tempo column says why. I Feel Love read 7 ms: left alone.
- Tags (`loudnesslab/retime.py`, MP3 to MP3 only): Mixed In Key's
  CuePoints moved and BeatGrid made steady; Serato Markers2 cues and loops
  moved, flips dropped; Serato BeatGrid one marker at the new tempo;
  Autotags and TBPM the new tempo; Serato Markers_ and Offsets_ dropped
  (stale, unreadable to move). Frame header bytes kept; a frame that
  can't be read is dropped rather than left pointing at the original's
  moments; an unsynchronised or compressed tag is not rewritten and the
  file is written again without markers. `tests/test_retime.py`, 14.
- **The grid starts at the line, not at the first beat.** `TimeMap.grid_start`.
  The first version wrote the beatgrid from `target[0]`, which carries
  the first beat's own push: on the test drummer every cue sat 40 ms off.
  The steady line in `time_map` now starts on the trend too (first anchor
  less its push), so the first beat stays where it was played instead of
  being moved by its push a second time.
- Real copies (Disco Inferno, Good Times, I Feel Love; pairs with de-clip):
  kicks off one tempo 248 -> 6 and 54 -> 7 ms, both sides of each pair
  steady and aligned to the sample; the cues moved faithfully -- several
  sit 70-260 ms off the grid, and sat the same distance off the beat in
  the originals (Mixed In Key put them between beats).
- `tests/test_steady.py`, 8, on the drift tool's synthetic drummer with
  its true stems: the stage, the cache copy, and the whole command on an
  MP3 with Mixed In Key frames. Every piece broken on purpose turns one red.
- Not yet: a stem mix (`--stem-mix`) is prepared from the original and is
  not steadied; Intro/Outro edits on a steadied B start from the warped
  audio, but the intro tab's own runs from an original do not warp.
  Serato `Offsets_` is stale in the ordinary carry path too (not warped).

## Open

1. **`Disco Music` is 51 files that want re-ripping, not processing.** A
   27 dB cliff at 16k means a low-bitrate encode, and nothing here can
   put back what the encoder discarded. Worth doing before any of it goes
   through a lossy stage and gets a second generation on top.
2. **The `nineties` profile has never been listened to.** Its settings
   come from one measured corpus, which is how every other profile here
   was set, but nothing has been processed with it and no ear has been on
   the result. The two figures to check afterwards are crest (predicted
   10.0 -> about 11.5) and LRA (5.4 -> 7.0); if either misses, the
   exchange rate measured on a synthetic fixture does not hold on real
   music, which is a finding worth having.
3. **Serato markers only travel MP3 to MP3.** FLAC and M4A carry them
   too, in Vorbis comments and com.serato.dj atoms, but going between
   containers is translation rather than copying and needs a real Serato
   file of each to check against.
4. **Nobody but Jeff has run this.** No licence file, no signing
   identity, and ffmpeg's licensing needs a real answer before anything
   is sold. `libmp3lame` is GPL.


## Sounding like the song (2026-10-04)

The loop used to be ranked on vocal, repeat and distance from the song's
TYPICAL bar. Measured on four records, the top pick's rhythm pattern was
0.77 away from the bars the song arrives with on Play That Funky Music (the
nearest in the song was 0.41) and 0.28 on Break My Soul (nearest 0.04), and
its bar length was 0.5-2.4% off the join's on three of them: a step in speed
at the join. So loops are now judged against the bars at the join (`_reference`:
rhythm pattern, bar length, pitch content, level), a loop up to RETUNE_MAX off is
resampled to the song's tempo, and the intro can build from the song's own
stems (drums, then bass, then the rest) instead of dropping the whole
instrumental in at once.

Not settled by ear: whether Build up sounds better than Full loop, and the
weights in `cost`. The vocal-bleed warning now fires on all four test records
because the sections that match the song's opening are often the ones with a
vocal over them; that trade is real and was not measured.
