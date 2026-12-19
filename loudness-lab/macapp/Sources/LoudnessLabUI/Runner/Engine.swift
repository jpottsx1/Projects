import Foundation
import LoudnessKit

/// The work, run by the command line tool.
///
/// Both halves go through `loudness-lab` now: `analyze` to measure and
/// `subbass` to process. The Swift port of the DSP under `LoudnessKit` is
/// kept and still tested against the Python's own numbers, but it is not
/// what runs -- the Python is the implementation that was validated
/// against ffmpeg, tuned by measuring rather than guessing, and does its
/// arithmetic in numpy's C rather than in a loop written twice.
///
/// So this class builds arguments, drives the progress bar from the JSON
/// the tool writes a line at a time, and reads back what it left behind.
/// Nothing heavy happens on this actor, which is what keeps the window
/// alive and the Stop button clickable.
@MainActor
final class Engine: ObservableObject {

    @Published private(set) var isRunning = false
    @Published private(set) var log = ""
    @Published private(set) var manifest: Manifest?

    @Published private(set) var failure: String?
    @Published private(set) var progress: Double?

    @Published private(set) var progressNote: String?

    /// Cancellation has to be readable from worker tasks that are not on the
    /// main actor, and a `@Published` Bool is not -- reading it from another
    /// thread is exactly the race the compiler exists to stop.
    final class CancelFlag: @unchecked Sendable {
        private let lock = NSLock()
        private var value = false
        func cancel() { lock.lock(); value = true; lock.unlock() }
        func reset() { lock.lock(); value = false; lock.unlock() }
        var isCancelled: Bool { lock.lock(); defer { lock.unlock() }; return value }
    }
    private let flag = CancelFlag()
    private var cancelled: Bool { flag.isCancelled }

    /// What the run said about itself, read on the pipe's thread.
    ///
    /// The log and the progress bar are updated by hopping each event onto
    /// the main actor, which is right for them and wrong for this: the hop
    /// is queued, not awaited, so the last few can land AFTER the process
    /// has exited and `CLI.run` has returned. Anything the code below
    /// depends on -- where the manifest went, what the refusal said -- is
    /// therefore recorded synchronously here instead, and the hop is left
    /// to do only what it is safe to be late about.
    ///
    /// It was written the other way first. The symptom would have been a
    /// run that processed a folder correctly and then said "nothing was
    /// written", sometimes.
    final class Outcome: @unchecked Sendable {
        private let lock = NSLock()
        private var manifest: String?
        private var message: String?
        /// Tracks that failed to (re-)measure, before processing ever
        /// looked at them, and tracks that failed during processing
        /// itself -- two different stages, so kept apart rather than
        /// added together, in case only one of them ever fires for a
        /// given command.
        private var measuredErrors = 0
        private var doneErrors = 0

        func record(_ event: CLI.Event) {
            lock.lock(); defer { lock.unlock() }
            if event.event == "done", let path = event.manifest { manifest = path }
            if event.event == "error", let said = event.message { message = said }
            if event.event == "measured", let errors = event.errors { measuredErrors = errors }
            if event.event == "done", let errors = event.errors { doneErrors = errors }
        }

        var manifestPath: String? { lock.lock(); defer { lock.unlock() }; return manifest }
        var refusal: String? { lock.lock(); defer { lock.unlock() }; return message }

        /// A track measured but never processed, and a track that failed
        /// mid-process, are both a row missing from the results table --
        /// `subbass` can produce both in one run, so they add.
        var processFailures: Int { lock.lock(); defer { lock.unlock() }; return measuredErrors + doneErrors }
        /// `analyze` alone reports the same failures once, under whichever
        /// of the two event names it happens to use -- the larger of the
        /// two rather than the sum, so a track is not counted twice.
        var measureFailures: Int { lock.lock(); defer { lock.unlock() }; return max(measuredErrors, doneErrors) }
    }


    /// Tells any host embedding this view what a compare run wrote, and
    /// remembers it for a window opened after a relaunch. Built from the
    /// manifest's own "processed" variant rather than the first non-original
    /// one -- a manifest can carry more than two variants once comparison
    /// grows a third option, and "processed" is the one name that is
    /// guaranteed to mean the finished render.
    private func reportFinishedRun(_ manifest: Manifest) {
        let outputs = manifest.tracks.compactMap { track -> LoudnessRun.Output? in
            guard let processed = track.variants.first(where: { $0.kind == "processed" })
            else { return nil }
            return LoudnessRun.Output(source: URL(fileURLWithPath: track.source),
                                       processed: processed.url, name: track.name)
        }
        guard !outputs.isEmpty else { return }
        let run = LoudnessRun(date: Date(), outputs: outputs)
        run.persist()
        NotificationCenter.default.post(name: .loudnessLabRunFinished, object: run)
    }

    /// Keeps one track's finished version and throws its comparison files away.
    ///
    /// The pair's B is levelled as the finished track would be, but it is
    /// named as a comparison file, carries no level tag, and comes down to
    /// meet an A whose peaks held it short. So the track is run again on
    /// its own, without comparing, which writes one file at the proper
    /// level under the song's own name. Only once that has worked are
    /// the old A and B files deleted, and the manifest, which a one-track run
    /// would otherwise have replaced whole, keeps every other track.
    /// What a run does to the Results already showing.
    enum ResultsMode {
        /// A new run: its results replace them.
        case replace
        /// A stem mix committed into them: its row joins the run there
        /// (`merging`), and if it writes nothing they come back as they were.
        case merge
        /// A stem mix saved to a file of its own: they stay as they were.
        case keep
    }

    func saveFinished(_ track: Manifest.Track, folders: [URL], profile: Profile,
                      outputDirectory: URL, databaseURL: URL,
                      format: AudioWriter.Format) async {
        guard !isRunning, let before = manifest,
              track.variants.count > 1 else { return }
        // A stem mix is written again from the layers it was heard from;
        // an ordinary run here would quietly put back the settings' mix.
        var stemMix: URL?
        if let record = track.stemMix {
            guard let choice = record.choice, FileManager.default.fileExists(atPath: choice),
                  FileManager.default.fileExists(atPath: URL(fileURLWithPath: choice)
                    .deletingLastPathComponent().appendingPathComponent("mix.json").path)
            else {
                failure = "\(track.name)'s stem mix layers are gone, so its finished "
                    + "version cannot be written from them. Open Stem Mix on it again."
                return
            }
            stemMix = URL(fileURLWithPath: choice)
        }
        await run(folders: folders, profile: profile, limit: Int.max, compare: false,
                  dryRun: false, outputDirectory: outputDirectory,
                  databaseURL: databaseURL, format: format,
                  only: [track.source], replaceOriginals: false, report: false,
                  stemMix: stemMix)
        guard let made = manifest?.tracks.first(where: { $0.source == track.source }),
              let final = made.variants.first(where: { $0.kind == "processed" }),
              FileManager.default.fileExists(atPath: final.path) else {
            // Nothing finished: put the comparison back as it was.
            manifest = before
            if failure == nil { failure = "\(track.name) could not be saved as a finished file." }
            return
        }
        for variant in track.variants where variant.path != final.path {
            try? FileManager.default.removeItem(atPath: variant.path)
        }
        // A stem mix's layers have done their job once it is written.
        if let stemMix { try? FileManager.default.removeItem(at: stemMix.deletingLastPathComponent()) }
        let merged = Manifest(version: before.version, rate: before.rate,
                              aligned: before.aligned, profile: before.profile,
                              settings: before.settings,
                              tracks: before.tracks.map { $0.source == made.source ? made : $0 })
        manifest = merged
        // The one-track run overwrote manifest.json; write the whole one back.
        let manifestURL = outputDirectory.appendingPathComponent("manifest.json")
        if let data = try? JSONEncoder().encode(merged) {
            try? data.write(to: manifestURL, options: .atomic)
        }
        reportFinishedRun(merged)
        say("Saved \(final.url.lastPathComponent); deleted its comparison files.")
    }

    /// A stem mix's results joined to the run already in the Results:
    /// its row replaces that track's row, or is added after the others.
    /// Where the run had made its own version of the track, that version
    /// is kept as one more side to switch to, so the mix is heard against
    /// what the settings alone gave it, not only against the original.
    nonisolated static func merging(_ made: Manifest, into previous: Manifest?,
                                    exists: (String) -> Bool = {
                                        FileManager.default.fileExists(atPath: $0)
                                    }) -> Manifest {
        guard var merged = previous else { return made }
        for var track in made.tracks {
            guard let at = merged.tracks.firstIndex(where: { $0.source == track.source }) else {
                merged.tracks.append(track)
                continue
            }
            let earlier = merged.tracks[at]
            // The run's own version: its processed side, or, where the
            // track was already a stem mix, the run's version that mix kept.
            let carried = earlier.stemMix == nil
                ? earlier.variants.first { $0.kind == "processed" }.map {
                    Manifest.Variant(kind: Manifest.Variant.earlierKind,
                                     label: "\($0.label) (before stem mix)", path: $0.path,
                                     seconds: $0.seconds, lufsI: $0.lufsI, sP95: $0.sP95,
                                     truePeakDBTP: $0.truePeakDBTP)
                }
                : earlier.variants.first { $0.kind == Manifest.Variant.earlierKind }
            if let carried, exists(carried.path),
               !track.variants.contains(where: { $0.path == carried.path }) {
                track.variants.append(carried)
            }
            merged.tracks[at] = track
        }
        return merged
    }

    func cancel() { flag.cancel() }

    func say(_ line: String) { log += line + "\n" }

    @Published private(set) var survey: Survey?

    /// Measure and report, touching nothing.
    ///
    /// Separate from `run` because it answers a different question. `run`
    /// asks what a policy would do to a folder; this asks what the folder
    /// IS -- how much of it arrived clipped, how far its low end sits under
    /// another folder's. Those are the numbers a profile's caps are meant
    /// to come from, and until now they only existed in the command line.
    func measure(folders: [URL], databaseURL: URL, reference: String?) async {
        guard !isRunning, !folders.isEmpty else { return }
        isRunning = true; flag.reset(); failure = nil
        log = ""; progress = nil
        defer { isRunning = false; progress = nil; progressNote = nil }

        let outcome = Outcome()
        do {
            try await measurePass(folders: folders, databaseURL: databaseURL, outcome: outcome)
            if cancelled { say("  Stopped."); return }
            // Otherwise a folder with a few unreadable files just looks
            // smaller in the survey afterward, with no line saying why.
            if outcome.measureFailures > 0 {
                failure = "\(outcome.measureFailures) track(s) failed to measure "
                    + "— see the log below for which, and why."
            }

            progress = nil
            progressNote = "Building the survey…"
            survey = await Task.detached(priority: .userInitiated) {
                guard let reader = try? Library(at: databaseURL) else { return nil }
                return try? Survey.of(reader, under: folders, reference: reference)
            }.value
        } catch {
            failure = error.localizedDescription
        }
    }

    /// Measure a set of folders into the database, by running the CLI.
    ///
    /// Shared by Measure and by Process, which needs the same numbers
    /// before it can choose what to work on.
    private func measurePass(folders: [URL], databaseURL: URL, outcome: Outcome? = nil) async throws {
        guard let tool = CLI.locate() else { throw CLI.Failure(CLI.missing) }
        // The database's folder, because the CLI will not make it and a
        // first run has nowhere to put the file.
        try FileManager.default.createDirectory(
            at: databaseURL.deletingLastPathComponent(),
            withIntermediateDirectories: true)

        // First line of every run, so a result is never separated from the
        // build that produced it.
        say(BuildInfo.summary)
        say("Measuring \(folders.count) folder(s)…")
        progressNote = "Starting…"
        let arguments = ["analyze"] + folders.map(\.path)
            + ["--db", databaseURL.path, "--porcelain"]

        try await CLI.run(tool, arguments,
                          isCancelled: { [flag] in flag.isCancelled }) { [weak self] line in
            guard let event = CLI.Event(line) else { return }
            outcome?.record(event)
            Task { @MainActor in self?.apply(event) }
        }
    }

    /// What makes two rows the same record.
    ///
    /// Artist and title, with case, punctuation and spacing thrown away,
    /// because "Earth, Wind & Fire - Let's Groove" and "Earth Wind and
    /// Fire - Lets Groove" are the same song off two compilations. An
    /// untagged file falls back to its own path, which is unique -- so a
    /// track with no tags is never mistaken for another track with no tags.
    static func identity(of row: Library.TrackRow) -> String {
        let artist = row.artist ?? "", title = row.title ?? ""
        guard !artist.isEmpty || !title.isEmpty else { return row.path }
        let joined = (artist + "\u{001F}" + title).lowercased()
        let kept = joined.unicodeScalars.filter {
            CharacterSet.alphanumerics.contains($0) || $0 == "\u{001F}"
        }
        return String(String.UnicodeScalarView(kept))
    }

    /// One line of the CLI's report, turned into what is on screen.
    ///
    /// Only failures and totals are written to the log. A line per track
    /// would bury the few that matter under three hundred that do not, and
    /// the progress bar already says which track is being worked on.
    ///
    /// A processing run has two halves and one bar: it measures whatever
    /// is not already current, then processes. The `phase` on each event
    /// is what keeps "2 of 2" from happening twice with no explanation.
    private func apply(_ event: CLI.Event) {
        switch event.event {
        case "progress":
            if let done = event.done, let total = event.total, total > 0 {
                progress = Double(done) / Double(total)
                let verb: String
                switch event.phase {
                case "process": verb = "Processed"
                // Before processing, once per track, and the slow part
                // of a first run with the drum stem on.
                case "separate": verb = "Separated"
                default: verb = "Measured"
                }
                progressNote = "\(verb) \(done) of \(total) — \(event.name ?? "")"
            }
            switch event.status ?? "ok" {
            case "ok":
                break
            case "skipped":
                // Not a failure: the policy declining to act, which is most
                // of what a good policy does. Worth a line, because
                // otherwise a run that did nothing looks like a run that
                // broke.
                say("  \(event.name ?? "?"): \(event.reason ?? "skipped")")
            default:
                say("  failed: \(event.name ?? "?")"
                    + ((event.reason ?? event.error).map { " — \($0)" } ?? ""))
            }
        case "measured":
            let seconds = event.seconds.map { String(format: " in %.1fs", $0) } ?? ""
            say("\(event.found ?? 0) found, \(event.analysed ?? 0) measured, "
                + "\(event.skipped ?? 0) already current, "
                + "\(event.errors ?? 0) failed\(seconds).")
            progress = 0
            progressNote = "Choosing what to work on…"
        case "selected":
            if let reference = event.reference { say("Reference: \(reference)") }
            say("\(event.selected ?? 0) track(s) to process"
                + (event.format.map { " as \($0)" } ?? "") + ".")
            // Choosing is over, but the first per-track report only comes
            // when a track is finished -- after any drum separation and the
            // render, which for one track is most of the run. Say what is
            // happening meanwhile, not what already did.
            progressNote = "Processing \(event.selected ?? 0) track(s)…"
            if let duplicates = event.duplicates, duplicates > 0 {
                say("  \(duplicates) duplicate(s) skipped — same artist and "
                    + "title already in this batch.")
            }
        case "done":
            let seconds = event.seconds.map { String(format: " in %.1fs", $0) } ?? ""
            // `analyze` and `subbass` both finish with a `done`. The one
            // that wrote files says how many.
            if event.dryRun == true {
                say("Dry run — nothing written. \(event.selected ?? 0) "
                    + "track(s) would be processed\(seconds).")
            } else if let written = event.written {
                say("\(written) track(s) written"
                    + (event.out.map { " to \($0)" } ?? "")
                    + (event.errors.map { $0 > 0 ? ", \($0) failed" : "" } ?? "")
                    + "\(seconds).")
            } else {
                say("  \(event.found ?? 0) found, \(event.analysed ?? 0) measured, "
                    + "\(event.skipped ?? 0) already current, "
                    + "\(event.errors ?? 0) failed\(seconds).")
            }
        case "note":
            // Something the run has to say in words: where a processing
            // run's time went (separating or processing), at its end.
            if let message = event.message { say(message) }
        case "error":
            // Not shown here: `Outcome` has it, and `run` states it once --
            // as the failure, where the window can show it, rather than as
            // one more line in the log.
            break
        default:
            break
        }
    }


    /// Recompute the survey from what the library already holds, without
    /// measuring anything -- for when only the reference folder changed.
    func refreshSurvey(folders: [URL], databaseURL: URL, reference: String?) {
        guard FileManager.default.fileExists(atPath: databaseURL.path),
              let library = try? Library(at: databaseURL) else { return }
        survey = try? Survey.of(library, under: folders, reference: reference)
    }

    /// Forget a folder's measurements, so the library can be rebuilt more
    /// selectively than "everything ever measured".
    ///
    /// Nothing on disk is touched -- this removes the folder's rows from
    /// the database, which is the only place "measured" is recorded.
    /// Off the main actor because a folder can be thousands of tracks and
    /// this is a delete plus a full survey rebuild, not a lookup.
    func forget(folder: String, folders: [URL], databaseURL: URL, reference: String?) async {
        let outcome: (removed: Int, survey: Survey?)? = await Task.detached(priority: .userInitiated) {
            guard let library = try? Library(at: databaseURL) else { return nil }
            guard let removed = try? library.forget(folder: folder) else { return nil }
            return (removed, try? Survey.of(library, under: folders, reference: reference))
        }.value
        guard let outcome, outcome.removed > 0 else { return }
        survey = outcome.survey
        say("Cleared \(outcome.removed) track(s) measured under \"\(folder)\".")
    }

    /// Forget everything the database has ever measured, so a new set of
    /// reference standards can be ingested without the old ones still
    /// counting toward a median or a corpus curve.
    func forgetEverything(databaseURL: URL) async {
        let removed: Int? = await Task.detached(priority: .userInitiated) {
            guard let library = try? Library(at: databaseURL) else { return nil }
            return try? library.forgetEverything()
        }.value
        guard let removed, removed > 0 else { return }
        survey = Survey()
        say("Cleared \(removed) track(s) — the whole library's measured history.")
    }

    /// Process, by running the command line tool.
    ///
    /// The chain is the Python's: it is the implementation that was
    /// validated against ffmpeg, tuned by measuring rather than guessing,
    /// and does its arithmetic in numpy's C. This builds the arguments,
    /// drives the bar from the JSON it writes, and reads the manifest it
    /// leaves behind.
    ///
    /// Every setting is passed explicitly rather than by naming a profile,
    /// so what runs is what is on screen. A profile named on the command
    /// line would be read from the repository's `profiles.json`, which the
    /// app does not edit -- so a slider moved here would have changed
    /// nothing, silently.
    ///
    /// `only` is the queue's selection: the paths the user left ticked. Nil
    /// means everything found. The selection is applied BEFORE the limit,
    /// so unticking a track promotes the next one into range rather than
    /// leaving a gap.
    func run(folders: [URL], profile: Profile, limit: Int, compare: Bool,
             dryRun: Bool, outputDirectory: URL, databaseURL: URL,
             format: AudioWriter.Format = .flac,
             only: Set<String>? = nil,
             replaceOriginals: Bool = false,
             report: Bool = true,
             stemMix: URL? = nil,
             results: ResultsMode = .replace,
             keepStems: Bool = false) async {
        guard !isRunning, !folders.isEmpty else { return }
        let previous = results == .replace ? nil : manifest
        isRunning = true; flag.reset(); failure = nil; manifest = nil
        log = ""; progress = nil
        defer {
            isRunning = false; progress = nil; progressNote = nil
            if results == .keep || (results == .merge && manifest == nil) {
                manifest = previous
            }
        }

        let outcome = Outcome()
        do {
            guard let tool = CLI.locate() else { throw CLI.Failure(CLI.missing) }
            if only?.isEmpty == true {
                failure = "Nothing is ticked in the list."
                return
            }
            try FileManager.default.createDirectory(
                at: databaseURL.deletingLastPathComponent(),
                withIntermediateDirectories: true)

            // The ticked list goes in a file rather than on the command
            // line. A batch is hundreds of paths and argv has a limit;
            // a file has none, and the tool reads one either way.
            var selection: URL?
            if let only {
                let url = FileManager.default.temporaryDirectory
                    .appendingPathComponent("loudnesslab-selection-\(UUID().uuidString).txt")
                try only.sorted().joined(separator: "\n").write(
                    to: url, atomically: true, encoding: .utf8)
                selection = url
            }
            defer { if let selection { try? FileManager.default.removeItem(at: selection) } }

            // First line of every run, so a result is never separated from
            // the build that produced it.
            say(BuildInfo.summary)
            progressNote = "Starting…"

            var arguments = Self.processArguments(
                folders: folders, profile: profile, limit: limit,
                outputDirectory: outputDirectory, databaseURL: databaseURL,
                format: format, compare: compare, dryRun: dryRun,
                replaceOriginals: replaceOriginals)
            if let selection { arguments += ["--select", selection.path] }
            // A stem mix chosen by ear: the one ticked track, built from
            // the layers that were heard (StemMixSession).
            if let stemMix { arguments += ["--stem-mix", stemMix.path] }
            // Process keeps the stems it separates for the Stem Mix, and
            // drops those of tracks not in this run. Not a one-track run
            // (Save Finished, a stem mix): that would drop the rest.
            if keepStems && !dryRun { arguments += ["--keep-stems"] }

            try await CLI.run(tool, arguments,
                              isCancelled: { [flag] in flag.isCancelled }) { [weak self] line in
                guard let event = CLI.Event(line) else { return }
                outcome.record(event)
                Task { @MainActor in self?.apply(event) }
            }
            if cancelled { say("Stopped."); return }
            // A refusal can come back with a zero exit status -- "this
            // profile asks for no spectral change" is the tool declining,
            // not failing. Without this the run would end quietly and the
            // reason would only be in the log.
            if let refusal = outcome.refusal { failure = refusal; return }
            guard !dryRun else { return }

            // Read back what the tool wrote, rather than rebuilding it from
            // the events. The manifest is where the run states that a
            // track's versions came out of one decode and are therefore
            // sample-aligned, and that claim belongs to whoever wrote them.
            if let path = outcome.manifestPath {
                manifest = try Manifest.read(URL(fileURLWithPath: path))
                // Only for a run that left both sides on disk -- a
                // `--replace-originals` run has already done that job
                // itself and has no separate original left to hand back.
                if !replaceOriginals, report, let manifest {
                    reportFinishedRun(manifest)
                }
                if results == .merge, let made = manifest {
                    let merged = Self.merging(made, into: previous)
                    manifest = merged
                    // The one-track run wrote a manifest of one; write the
                    // whole one back, as Save Finished does.
                    if let data = try? JSONEncoder().encode(merged) {
                        try? data.write(to: outputDirectory.appendingPathComponent("manifest.json"),
                                        options: .atomic)
                    }
                }
                // A replacing run's manifest points each swapped track's
                // processed file at its source: those files are new audio
                // under old names, carrying the old tags. Any host keeping
                // readings of them is told which.
                if replaceOriginals, let manifest {
                    let replaced = manifest.tracks.compactMap { track -> URL? in
                        guard track.variants.contains(where: { $0.kind == "processed" && $0.path == track.source })
                        else { return nil }
                        return URL(fileURLWithPath: track.source)
                    }
                    if !replaced.isEmpty {
                        LoudnessRun.forgetLatest()
                        NotificationCenter.default.post(name: .loudnessLabOriginalsReplaced, object: replaced)
                    }
                }
            } else {
                say("Nothing was written -- every track was already at the "
                    + "reference, or gated out.")
            }
            // A track that failed to (re-)measure is dropped before
            // selection ever sees it; one that failed during processing
            // is dropped from the manifest afterward. Either way it is
            // simply missing from the results table above, with nothing
            // there to say why -- so it is said here instead.
            if outcome.processFailures > 0 {
                failure = "\(outcome.processFailures) track(s) did not make it "
                    + "into the results — see the log below for which, and why."
            }

            let wanted = profile.reference
            survey = await Task.detached(priority: .userInitiated) {
                guard let reader = try? Library(at: databaseURL) else { return nil }
                return try? Survey.of(reader, under: folders, reference: wanted)
            }.value
        } catch {
            // A refusal the tool reported itself says more than its exit
            // status does -- "name one of the folders you have measured"
            // against "exited with 2".
            failure = outcome.refusal ?? error.localizedDescription
        }
    }


    /// The processing command for these settings, without the selection:
    /// what Process runs, and what the stem mix prepares its preview with,
    /// so the preview starts where a run would.
    nonisolated static func processArguments(
        folders: [URL], profile: Profile, limit: Int,
        outputDirectory: URL, databaseURL: URL,
        format: AudioWriter.Format, compare: Bool, dryRun: Bool,
        replaceOriginals: Bool = false) -> [String] {
        var arguments = ["subbass"] + folders.map(\.path) + [
            "--db", databaseURL.path,
            "--out", outputDirectory.path,
            "--format", format.cliName,
            "--porcelain",
            "--limit", String(limit == Int.max ? Int(Int32.max) : limit),
            "--target", String(profile.target),
            "--estimator", profile.estimator,
            "--peak-ceiling", String(profile.peakCeiling),
            "--peak-limit", String(profile.peakLimit),
            "--amount", String(profile.amount),
            "--max-amount", String(profile.maxAmount),
            "--sub-offset", String(profile.subOffset),
            "--min-activity", String(profile.minActivity),
            "--punch", String(profile.punch),
            "--punch-decay", String(profile.punchDecay),
            "--declip-max", String(profile.declipMax),
            "--target-lra", String(profile.targetLRA),
            "--max-attenuation", String(profile.maxAttenuation),
            "--transient", String(profile.transient),
            "--min-crest", String(profile.minCrest),
            "--air", String(profile.air),
            "--mud", String(profile.mud),
            "--body", String(profile.body),
            "--air-tune", String(profile.airTune),
        ]
        // The app's list is already deduplicated by the eye; the batch is
        // not. A library of compilations is mostly the same forty songs.
        // But replacing originals levels the library itself, and there a
        // skipped copy is one left at its old level: every copy is done.
        if !replaceOriginals { arguments += ["--skip-duplicates"] }
        if profile.auto { arguments += ["--auto"] }
        if let reference = profile.reference, !reference.isEmpty {
            arguments += ["--reference", reference]
        }
        // Each further reference folder: pooled with the one above
        // into a single target, and measured first if it never was.
        for folder in profile.references where !folder.isEmpty {
            arguments += ["--reference-folder", folder]
        }
        if profile.steady { arguments += ["--steady"] }
        if profile.declip { arguments += ["--declip"] }
        if profile.stemKicks { arguments += ["--stem-kicks"] }
        if profile.stemKicks && profile.bassSub { arguments += ["--bass-sub"] }
        if profile.airFixed { arguments += ["--air-fixed"] }
        if profile.airStems { arguments += ["--air-stems"] }
        if !compare || replaceOriginals { arguments += ["--no-compare"] }
        if dryRun && !replaceOriginals { arguments += ["--dry-run"] }
        // Confirmed in the app before the run starts; the tool asks for
        // --yes so that nothing replaces originals without being asked.
        if replaceOriginals { arguments += ["--replace-originals", "--yes"] }
        return arguments
    }
}
