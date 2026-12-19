# Loudness Lab

A tool for normalising and repairing a DJ library. It measures what a
folder of records **is**, and then does only what the measurement says is
needed — per track, not per era.

## Two rules it will not break

**Originals are never written to.** Every stage writes a copy. The folders
you point it at are opened for reading and nothing else.

There is one exception, and you have to ask for it every time:
**Replace originals when done**. It does not write to an original and it
does not delete one. It moves each original aside, intact, and puts the
finished track where it was. See *Putting the result in your library*
below.

**Serato's cue points and beatgrids survive.** Going MP3 to MP3 the
original's whole ID3 tag is copied onto the new file, bytes unread, so the
markers arrive intact and land on the right beat. Going to FLAC or M4A the
text tags travel but the markers do not yet — that needs translating
between two formats rather than copying, and it has not been checked
against a real Serato file.

## How a session goes

1. **Add folders.** Anything not audio is counted and reported rather than
   quietly skipped.
2. **Measure.** This reads the files and writes nothing. It fills in the
   Survey tab and puts the track list in order — thinnest low end first,
   because those are the ones the sub stage is for.
3. **Read the Survey.** This is the step people skip and should not. It
   says what the folder is, and every setting worth changing is set from
   something in it.
4. **Choose a profile**, adjust if the Survey tells you to, and untick
   anything in the middle pane you do not want.
5. **Process.** Copies are written to the output folder with a
   `manifest.json` beside them. **Clear** empties that folder of audio
   first, so a new batch is not mixed in with an old one.
6. **Listen.** The Results tab plays the before and after, level-matched,
   and Shift-Space switches between them on the same sample.
   A track the settings cannot get right — a vocal too far forward, a
   drum kit buried — can be mixed by ear in the **Stem Mix** tab, and the
   mix comes back into the Results beside the run's own version. See
   *Mixing one track by ear* below.
7. **Only then, if you want it, put the result in your library.** That is a
   separate run with Replace originals ticked, covered below.

## Reading the Survey

**Masters that were already clipped.** Runs of samples pinned at full
scale. Above roughly a quarter of a folder, turn de-clipping on; below it,
the damage is not worth a lossy generation.

**How many tracks would need a boost.** A negative gain is free. A
positive one eventually meets the peak ceiling, and past it the peak
limit takes the peaks down to make room -- a cost on the loudest hits,
capped. Pick the loudest target where little needs a boost, or accept
that the quiet masters will be limited to reach it.

**Low end by folder.** How far each folder sits under the reference across
31.5–63 Hz. This is where a sub cap comes from: set it just above the
worst folder you intend to process.

**Dynamics by folder.** Two different injuries, and the stage that repairs
one does nothing for the other:

- **LRA** is range over bars — verse against chorus, breakdown against
  drop. Loudness-war pop runs 4 to 6, a well-mastered record 8 to 10.
- **Crest** is punch over milliseconds — peak minus loudness. Hard-limited
  records read about 10, untouched ones about 12 and up.

The `wants` column needs both to be low before it suggests range work. A
groove that holds one level for seven minutes is the arrangement, not a
compressor, and expanding it would invent dynamics the record never had.

**Top end by folder.** `cliff` is the drop from 16k to 20k. Music rolls
off a few decibels across that step; a lossy codec falls off a wall. A `!`
means 20 dB or more — those files are low-bitrate, and no setting here can
put back what the encoder discarded. Re-rip them.

## What the stages do, in the order they run

**Steady the tempo** goes before everything, when it is on: a live drummer
who drifts is stretched onto one steady tempo, keeping the feel, and every
stage after works on the steady track. Each track is measured first, and
one already steady is left exactly as it is; Results' **Tempo** column says
which were steadied and why the others were not. In an MP3 the cue points
move with the music and the beatgrid becomes one steady grid. On in the
`disco-70s` profile.

**De-clip** goes next, on the file exactly as it arrived, because it puts
peaks back and everything after it has to fit under the peak it restores.
It is the only stage that recovers anything: the shape of the surviving
waveform says where the flattened peak was heading.

**Loudness range** widens the gap between the quiet passages and the loud
ones, by pulling the quiet ones down — never by pushing the loud ones up,
because a squashed master has no headroom left. The levelling at the end
gives the average back, so the drop comes out louder than it went in.

**Attack** gives back the transients a fast limiter flattened. It acts
only where the signal is rising, so it cannot turn a quiet passage down
and cannot breathe.

**Mud** takes the thickness out of 200–400 Hz. Early-seventies records sit
thick in the lower midrange, enough to blur the bass line and the kick into
each other. It is a dynamic cut: as deep as the band is built up at each
moment relative to the rest of the track, and nothing where it is not, so a
verse of voice and guitar is not thinned for something it never had. The
amount you ask for is the amount the band as a whole drops by, and the log
reports what it actually did. Off at zero.

**Sub** adds what a 1979 cutting lathe could not hold, sized from each
track's own shortfall against a reference folder and gated where there is
no bassline to reinforce.

**Air** makes a top end out of harmonics where a shelf would have nothing
to lift. This is the one stage that invents rather than restores. With
per-track sizing on it is measured against the reference folder's top end
the way the sub is measured against its bottom, and the amount becomes a
ceiling rather than a flat figure.

**Level** is always last, because every stage before it moves loudness.

**Stages that separate the track first.** Two settings, **Find kicks on the drum track** and **Air follows the vocals
and instruments**, separate each song into drums, bass, vocals and the rest
with Demucs before they work. Both use the separated parts only to decide
*where* to act: the sub is still added to the untouched original, and the
air's harmonics are still made from it, so nothing the separation got wrong
can be heard.

Separating is the slowest thing a run does, roughly half a minute a song,
and only the first time: what it finds is kept, so the same folder run again
with different settings separates nothing. Both need Demucs installed, which
`Measure Kick Detection.command` does for you.

## Choosing a profile

A profile fixes what the tool is **allowed** to do. It does not fix what
each track gets — that still comes from measuring the track, and the
distinction is the whole design.

There are no era profiles keyed on the year, and that was a measurement
rather than a preference: every clean corpus here is a compilation
carrying a reissue date, so a rule reading the year treats old masters as
modern.

| profile | for | notes |
|---|---|---|
| `level-only` | anything | Lossless. No decode, no re-encode, reversible. |
| `restore` | unknown material | Levelling plus a sub sized per track. Needs a reference. |
| `disco-70s` | 1970s disco | 6–9 dB short at 32–63 Hz. Tempo steadied where the drummer drifts, de-clipping on, and a 5 dB mud cut. |
| `eighties` | 1980s pop, new wave | 6–11 dB short. De-clipping off — it measured clean. |
| `nineties` | late 1990s pop | Low end nearly there; hard-limited instead, so range and attack do the work. |

**Reference folders.** The reference is what every track is measured
against, so it decides what each one is pushed towards. One modern folder is
the wrong target for 1977 disco. A profile can carry several folders of the
music it is for, and every track in them counts once, pooled into a single
target. Save the settings as a profile and the folders go with it.

**Save…** keeps whatever is on the sliders under a name of your own,
listed below the built-in ones. It carries no measured claim — that is the
difference, and it is why a personal preset cannot take a built-in's name.

## Putting the result in your library

Processing writes copies to the output folder, and that is all it does until
you tick **Replace originals when done**. With it on, each finished track is
moved into its original's place, same name and same folder, so Serato and
anything else that knows the track by where it is now plays the processed
one.

**Nothing is deleted.** Each original is moved into Music › LoudnessLab ›
Replaced originals › the date and time of the run, under its full folder
path, with a log of every swap. Double-click **Restore Originals** and
choose that run to put the whole batch back.

Two conditions, both deliberate:

- It only applies to a run that writes **finished tracks**, not A/B pairs.
  A pair's second file is a listening copy: named as one, without a level
  tag, and brought down to meet the original where its peaks held it short.
- The format must match the original's. A FLAC written for an MP3 original
  is left in the output folder, because a different file type would break
  its path in your library. Set the format to MP3 for an MP3 library.

You are asked to confirm every time, and the setting is never remembered.
Going MP3 to MP3 carries the whole tag, cue points and beatgrid included,
but a re-encoded MP3 may sit a few milliseconds off the original in Serato.
**Check the cue points on one song before replacing a library.**

## Making an intro for a track that starts cold

A song that opens straight into the groove, or that has a long opening of its
own before the drop, leaves you nowhere to mix in. The **Intro** tab, beside
Survey and Results, gives it an intro made from itself: 8, 16 or 32 bars of
the song's own instrumental, then the song arriving exactly where it always
did, on the beat. **The song's own opening is cut out and the intro takes its
place**, so the file goes from the intro straight into the first big
downbeat. It writes copies to Music › LoudnessLab › Intro Edits, never over
the original.

**Preview a track first.** Click a song in the list and press the space
bar to hear it from the start, and again to stop. Up and down arrows move
the highlight. It plays the song as it is, so you can hear whether it
starts cold before ticking it.

1. **Tick the track** in the list, choose it in the Intro tab, and press
   **Analyse**. It separates the song into drums, bass and the rest, which
   takes about half a minute, and finds the beat. After that, choosing and
   rendering takes seconds.
2. **Check where the song starts.** *Where the song starts* shows the track
   as a picture, bass in red, mids in green, treble in blue. The tool puts
   the marker where the drums come in: a song that opens at full level starts
   at its first bar, a song with a soft opening starts at the drop. Everything
   to the left of the marker, shaded, is replaced by the intro. The top strip
   is the whole track: click or drag in it to find the drop. The lower strip
   is zoomed in on the marker, with the bar lines numbered: click or drag in
   it to place the marker, which always snaps to a bar line, because the song
   has to arrive on a downbeat. The **Bar** slider and the **−4 −1 +1 +4**
   buttons move it a bar at a time, **Zoom** sets how many seconds the lower
   strip shows, and **Suggested** puts it back where the tool chose. An
   orange dashed line marks the suggestion once you have moved off it. Press
   **Hear it** to play the original from a few seconds before the marker.
   If a vocal leads into the drop, the lead-in is kept.
   **Beat one** moves which beat is called the first of the bar, a beat at a
   time. The tool picks it from the accents in the low end, which a
   four-on-the-floor record does not have; when the numbered bar lines in the
   lower strip do not sit on the heaviest kick and bass hit, move them. The
   small ticks in that strip are the beats, the fainter ones the half beats. **◀ ½** and **½ ▶** move the whole grid half a beat, for a song whose kicks sit between its beats: the tool can lock onto those and put every bar line on the offbeat, which moving a whole beat cannot fix.
   Moving it separates nothing again, so it takes a moment, and the loops are
   found again on the new bar lines.
3. **Choose the loop.** The tab ranks stretches of the song to repeat, and
   ranks them first by how much they sound like the bars the song arrives
   with: the same rhythm, the same bar length (tempo), the same key and the
   same level. An intro that is busier, louder or faster than the song it
   leads into is a different song glued on, however clean it is. Each loop
   shows how much vocal is in it (*no vocal* is what you want), how well its
   drums *repeat* one loop later, *feels like the song* (the rhythm match
   against the bars the song arrives with) and its *tempo* against the song at
   the join. A repeat score under 0.6 means a build or a fill: the seam will
   not land on the beat, and the tab says so. A loop up to 1.2% off the song's
   tempo is resampled to it when the intro is made, so the intro does not
   change speed at the join; further off than that it is left alone and the
   tab says so. Move the join and the loops are found again for it.
   *Grid-timed* means the loop's ends could not be tied to a real kick.
   *Has a fill* means a bar in it differs from the groove around it: a loop
   is heard several times over, so a fill is heard every time, the last one
   right before the song arrives. The ranking already counts it against a
   loop, and the tab says when the best one left still has one.
4. **Choose the lengths** (more than one is fine), the loop size and the
   style, and press **Make intro**. *Build up* brings the song's own stems in
   one at a time: the drums first, the bass a quarter of the way in, the rest
   of the band half way, and the last repeat whole, so the intro builds into
   the song. *Full loop* plays the whole instrumental from the start. *Underlay* keeps the song's own opening exactly as it is and lays the loop's drums and bass under it, rising to full by the bar the song's groove lands on and fading out just after, so an opening with no drums gets a beat without being replaced; it needs the join set after an opening, and the length picks how many bars of the opening get the beat. *Beat* runs only the song's own drums and bass under every repeat, a groove with none of the other instruments, for a record whose band is never free of vocal. In both of those, the loop's drums and bass do not stop where the song starts: they carry on under the song's first bar and fade out, so the song arrives on a groove already running instead of being cut to. *End on the song's own break or fill* makes the
   intro's last bar the song's own break, the bar before its drums come back,
   with the vocal taken out, so the intro leads into the song the way the song
   leads into a drop. It only applies when the song has one that sounds like
   the bar the song arrives at, and says so when it does not. It is off by
   default: listen to both with **Play the join**.
5. **Press Play the join.** It starts eight seconds before the song arrives,
   which is where a bad seam or a late downbeat shows. This is the check
   that matters: the numbers can tell you a seam is timed well, but not
   that it sounds right.

The intro is built from the instrumental only, so the vocal is not in it,
but a stretch where the separation leaked some vocal will carry a little of
it, and the tab warns when no clean stretch exists.

**Cue points and the beatgrid are not copied** to the new file. They
describe the song without its intro and would all be an intro's length too
early. Text tags and artwork do travel; set the cues again in Serato.

The suggestion is only a starting point. It reads the drums, so it can be
fooled by a song whose drums play under a long opening, or by a drop that is
quieter than what led into it; that is what the picture is for. It suits
tracks with a steady groove: a live record that drifts in tempo fits less
well, and the warnings under the track say when the beat was a guess. In
Disco Tags, right-click a track and choose **Make Intro Edit…** to open this
tab on it. **Make intros for all ticked** does the whole selection, joining
each where its groove lands and using the best loop, at about half a minute
a song.

**Memory.** Separating takes a lot of it while it runs. The tab hands it back
when it is done, and a tab left alone for ten minutes lets go of the track
altogether. The next thing you do loads it again, which takes the half minute
once, and nothing is lost: your chosen marker and loop stay where they were.

## Making an outro for a track that ends cold or fades out

The other end of the same job. A song that fades away, or stops dead,
leaves you nowhere to mix out. Switch the Intro tab to **Outro** and it gives
the song an outro made from itself: **the song is kept up to a bar line, and
8, 16 or 32 bars of its own instrumental run from there.** The part of the
song after that bar line, the fade or the last hit, is replaced. It writes
copies to Music › LoudnessLab › Outro Edits, never over the original.

It is the same tab and the same analysis, so a track you have already
analysed for an intro is ready: switching to Outro takes seconds, not another
half minute. The loop, length and bar-line controls work as they do for an
intro, with these differences.

- **Where the song leaves.** The marker is the bar line the song leaves at,
  and what is shaded to the right of it is replaced by the outro. The tool
  suggests the end of the last stretch that holds the record's level, so a
  fade-out is replaced from where it starts to fall. A record that holds full
  level to its last bar exits at its last bar line, and the note under the
  picture says so. If the song's final bars are a hit or a stop you want to
  keep, move the marker back.
- **The loop** is chosen to sound like the bars the song plays up to the
  exit, not the bars after a join.
- **A vocal still ringing** past the exit bar is kept, so a held last note is
  not cut mid-word; the loop takes over after it, on the beat.
- **Style.** *Strip* takes the band away a part at a time, the rest first,
  then the bass, and the drums play the last repeat alone. *Beat* is only the
  song's own drums and bass throughout, a groove to mix out on. *Full loop* is
  the whole instrumental throughout. In the first two, the loop's drums and
  bass also fade in under the song's last bar, so the loop arrives as a groove
  that is already running.
- **Ending.** *Stop* ends on a bar line; *Fade out* fades the outro away over
  its last four bars.

Press **Make outro**, then **Play the exit**, which starts eight seconds before
the song leaves, because that is where a bad seam or a late downbeat shows.

**The bar lines can drift.** They are followed bar by bar from the start of
the song, and on a record whose tempo wanders, or that has a long stretch
without kicks, they can lose the kicks and end up well off them by the last
bars, which is exactly where an outro leaves. The tool measures where the
kicks near the exit really fall and moves the exit onto them, and says so
under the edit ("had drifted 181 ms from the kicks"). Listen to the exit when
it does.

**The outro never clips.** The loop is the stems added together, which can be
louder than the song they came from, so the new part is brought under full
scale where it needs it. The original is never changed.

**Cue points and the beatgrid are not copied**, the same as for an intro. A cue
after the exit would point into the loop. In Disco Tags, right-click a track
and choose **Make Outro Edit…** to open the tab on Outro. **Make outros for
all** does the selection, exiting where each groove ends and using the best
loop.

## Listening to the result

The pair's B is the finished track, levelled to the target, so you hear
what you would play out. Knowing which version is which biases you, so
the original is written level-matched to it, and neither wins on loudness
alone. Louder reliably wins a blind test whatever else is true of it.
Where the original's peaks stop it short of B, B comes down to meet it,
and the Level column says where it ended.

Shift-Space switches mid-track. Both versions are scheduled together on
one clock, so the switch lands on the same sample with no tick.

The waveform shows the original pale and whatever this run added vivid on
top of it, in the bass, mid and treble colours a mixer's overview uses, so
*where* something changed reads at a glance. **Overlay** puts both in one
row; **Compare** stacks the two full silhouettes on a shared scale, which
is slower to read and more literal — a track that got louder is visibly
taller.

Listen against the original before committing a folder to a lossy
generation.

## Mixing one track by ear

The settings decide a whole folder at once. Now and then one record needs
something no setting gives it — the vocal sits too hot, the kick is buried
under the guitars, the sub wants to follow the bass line on this song and
not the next. That is what the **Stem Mix** tab is for. It sits beside
Survey and Results and works on whichever track you last picked: one
highlighted in the list, or a row in the Results.

**Getting there.** Pick a track and open the Stem Mix tab, then press
**Split into Stems**. Or right-click the track — in the list, or its row in
the Results — and choose **Stem Mix…**, which does both. The list's footer
has the same button for the highlighted track. Splitting takes about a
minute: the track is separated into drums, bass guitar, melody and vocals,
and the sub and the air are laid out as layers of their own.

For a track you have just processed the splitting is skipped. Laying out
the sub, Punch and the air still takes about half a minute for five minutes
of music, so expect that wait either way; the tab says which step it is on,
and "Using the stems the last run kept" means nothing is being split. When **Find kicks on the drum track**, **Air guided by the stems** or
**Steady the tempo** is on, Process splits each track anyway, and it keeps
those stems for the Stem Mix. Only the latest run's are kept — about
100 MB a track — and the next Process, or **Clear**, removes them. A track
an earlier run had already split is not split again just to keep its
stems, so the Stem Mix splits that one the first time you open it.

**Mixing.** It then plays, and every fader is heard the moment it moves:
the four stems, Bass (the sub), where the kicks are found, whether the sub
follows the bass line, Punch and Air. It starts where a processing run
would — the de-clipping, range, attack, mud and body the settings on the
left ask for, and the Bass and Air they would give this track — so you are
adjusting the run's answer, not starting from nothing. The A/B player is
hidden while this tab is showing, because the mix has its own; switching
tabs pauses it, and the mix stays open.

**Committing.** **Commit** writes the track from the same layers at the
same gains — what you heard is what is written — then levels it to the
target like every finished track. It lands in the **Results**: the row for
that track is replaced, or added if the run did not have it, and every
other row stays. It is loaded in the A/B player straight away, with three
sides where the run had made its own version of the track: the original,
the stem mix, and the run's version marked *before stem mix*, so you hear
whether the mix beat what the settings alone did. The row shows the stem
levels you chose under the track's name.

Not right yet? Go back to the Stem Mix tab and press **Change the Mix**:
the faders are where you left them, and a new Commit replaces the old one.
**Save finished version** on a stem-mixed row writes the mix you chose,
without compare files, not an ordinary run of the track. **Save As…**
writes the mix to a file you name instead and leaves the Results alone.
**Discard** throws the stems away without writing anything.

**When to use it, and when not.** Use it for the handful of tracks that
stand out after a run — a problem you can name in one record. If a whole
folder needs the same change, change the setting instead: a stem mix is
one track's decision and is not remembered for the next. Picking another
track while a mix is open does not close it; the tab says which track is
picked and offers **Mix This One Instead**.

The stems wait in Music › LoudnessLab › stem-mix, about 115 MB for five
minutes of music. A mix's stems are kept while its row is in the Results
(Save finished version needs them) and removed when the next mix is
split after that row is gone, or once the finished version is saved.

## When something goes wrong

**"Could not find the loudness-lab command."** The app drives a command
line tool that lives beside it in the project folder. Run `setup.sh` there
once, or point the app at the tool with the button in the message.

**"missing required tool(s): ffmpeg, ffprobe."** Install them with
`brew install ffmpeg`. If the message says the app *can* see them, that is
a PATH problem rather than a missing install — please report it.

**A run that writes nothing.** Not a failure. Every stage declines when
the measurement says there is nothing to do, and the log says which
declined and why. Most of what a good policy does is decline.

**Replaced the wrong thing, or the cue points are off.** Double-click
**Restore Originals** and choose the run. Nothing was deleted; every
original is where the log says.

**An intro that starts in the wrong place.** Move the marker: drag in the
top strip to find the drop, then place it in the lower strip against the
downbeat and press **Hear it**. Zero keeps the whole opening.

**An intro whose seam sounds wrong.** Pick a different loop in the list, or
a longer one. If every option scores low on *repeats*, the song has no
stretch that comes round cleanly, and an intro may not suit it.

**MP3 refused.** Some ffmpeg builds ship without `libmp3lame`. Choose FLAC
or AAC, or install a build that has it.
