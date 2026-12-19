import SwiftUI
import AppKit
import LoudnessKit

struct ContentView: View {
    /// Paths a host asked to be ticked once the queue has scanned, and the
    /// flag that makes that happen once rather than on every refresh — a
    /// run measures tracks and refreshes the queue, and re-imposing the
    /// host's original selection there would silently undo whatever the
    /// person had ticked since.
    private let initialInclude: Set<String>?
    private let initialIntroFocus: URL?
    /// Whether this view has its own Intro tab. A host that shows intro edits
    /// somewhere else turns it off; the standalone app leaves it on.
    private let showsIntro: Bool
    @State private var didSeedSelection = false

    /// - Parameters:
    ///   - initialFolders: folders to scan on appear, for a host that
    ///     already knows what it wants worked on.
    ///   - initialInclude: paths to tick once that scan lands. Nil keeps
    ///     the queue's own default of everything it found.
    ///   - initialIntroFocus: open on the Intro tab with this track selected.
    ///   - showsIntro: keep the Intro tab. Off, the engine below only plays
    ///     the queue's previews and leaves intro drafts alone.
    init(initialFolders: [URL] = [], initialInclude: Set<String>? = nil,
         initialIntroFocus: URL? = nil, showsIntro: Bool = true) {
        self.initialInclude = initialInclude
        self.initialIntroFocus = showsIntro ? initialIntroFocus : nil
        self.showsIntro = showsIntro
        _folders = State(initialValue: initialFolders)
        _intro = StateObject(wrappedValue: IntroEngine(clearsDrafts: showsIntro))
        if showsIntro, initialIntroFocus != nil { _rightTab = State(initialValue: .intro) }
    }

    @Environment(\.openWindow) private var openWindow
    @StateObject private var engine = Engine()
    @StateObject private var player = ABPlayer()
    @StateObject private var queue = Queue()
    @StateObject private var personal = PersonalProfiles()
    @StateObject private var intro: IntroEngine

    @State private var folders: [URL] = []
    @State private var profile = Profile()
    @State private var profileName = ""
    @State private var limit = 10
    /// Off by default: a folder added is a folder meant to be worked on,
    /// and a silent cap of ten on three hundred tracks is a surprise
    /// rather than a convenience.
    @State private var limited = false
    @State private var compare = true
    @State private var savingFinished = false
    @State private var dryRun = false
    /// Never remembered between launches: replacing originals is asked
    /// for each time, and confirmed each time.
    @State private var replaceOriginals = false
    @State private var confirmingReplace = false
    @State private var chosen: Manifest.Track?
    @State private var blind = false
    @State private var rightTab = RightTab.survey
    /// Processed files sent to the Intro tab from Results. While set, the
    /// tab works on these rather than the ticked tracks.
    @State private var sentToIntro: [URL]?
    @State private var wideWaveform = false
    /// The stem mix open in the Stem Mix tab, if any. Owned here, not by
    /// the tab, so the mix stays open while the Results are looked at.
    @State private var stemSession: StemMixSession?
    /// The track highlighted in the list.
    @State private var highlighted: String?
    /// The track last picked, in the list or in the Results: what the Stem
    /// Mix tab offers to mix when no mix is open.
    @State private var focusedPath: String?
    @State private var confirmingClearOutput = false
    /// Set only when the search fails and the file is pointed at by hand.
    /// `@AppStorage` so the view redraws the moment it is chosen, and so
    /// the choice survives a restart -- being asked twice for the same
    /// answer is its own small insult.
    @AppStorage(CLI.overrideKey) private var cliOverride = ""
    @AppStorage("outputDirectory") private var outputOverride = ""
    @AppStorage("outputFormat") private var formatName = AudioWriter.Format.flac.rawValue

    /// Survey first, deliberately. You cannot choose a policy for a folder
    /// you have not looked at, and looking at it used to mean a terminal.
    enum RightTab: String, CaseIterable, Identifiable {
        case survey = "Survey", results = "Results", stemMix = "Stem Mix", intro = "Intro"
        var id: String { rawValue }
    }

    /// The tabs this view offers.
    private var rightTabs: [RightTab] {
        RightTab.allCases.filter { showsIntro || $0 != .intro }
    }

    /// Where processed files go. Changeable, because a DJ library does not
    /// live where an app would like it to.
    private var outputDirectory: URL {
        outputOverride.isEmpty ? defaultDirectory
            : URL(fileURLWithPath: outputOverride, isDirectory: true)
    }

    private var defaultDirectory: URL {
        FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Music/LoudnessLab", isDirectory: true)
    }

    /// The database does NOT follow the output directory.
    ///
    /// It holds every measurement ever taken, and pointing the output
    /// somewhere else for one run should not hide them. Moving with the
    /// output would mean a folder measured on Tuesday vanishing on
    /// Wednesday because the files were being written elsewhere.
    private var databaseURL: URL {
        defaultDirectory.appendingPathComponent("library.db")
    }

    /// Folders smaller than this stay out of the reference list. The list
    /// is every folder ever measured, and most of those are a handful of
    /// tracks swept in by a run -- a genre folder holding one House track
    /// is not a target anything should be sized against.
    private static let minimumReferenceTracks = 20

    /// The measured folders offered as a reference: the ones big enough to
    /// be one, plus whichever is chosen now, so a small folder already in
    /// use is never silently swapped for "Other…".
    private var referenceChoices: [String] {
        let chosen = profile.reference ?? ""
        return (engine.survey?.folders ?? [])
            .filter { $0.tracks >= Self.minimumReferenceTracks || $0.folder == chosen }
            .map(\.folder)
    }

    private var format: AudioWriter.Format {
        AudioWriter.Format(rawValue: formatName) ?? .flac
    }

    var body: some View {
        HSplitView {
            // What to do.
            VStack(alignment: .leading, spacing: 14) {
                SourcePanel(folders: $folders, onClear: { queue.clearAll() })
                Divider()
                SettingsPanel(profile: $profile, profileName: $profileName,
                              limit: $limit, limited: $limited,
                              compare: $compare, dryRun: $dryRun,
                              replaceOriginals: $replaceOriginals,
                              personal: personal,
                              folders: referenceChoices)
                Divider()
                runControls
            }
            .padding(16)
            .frame(minWidth: 330, idealWidth: 350, maxWidth: 420)

            // What it will be done to, and what came out of it -- split so
            // that widening the player below can spread under both rather
            // than being boxed into the results column alone.
            VStack(spacing: 0) {
                HSplitView {
                    QueuePanel(queue: queue, limit: limited ? limit : Int.max,
                               previewPlayer: intro.player, previewing: intro.playing,
                               onPreview: { path in
                                   player.stop()
                                   stemSession?.player.pause()
                                   intro.togglePreview(path)
                               },
                               onStemMix: openStemMix,
                               highlighted: $highlighted)
                        .frame(minWidth: 260, idealWidth: 320, maxWidth: 480)

                    // What the folders are, and what came out of them.
                    VStack(spacing: 0) {
                        Picker("", selection: $rightTab) {
                            ForEach(rightTabs) { Text($0.rawValue).tag($0) }
                        }
                        .pickerStyle(.segmented)
                        .labelsHidden()
                        .padding(.horizontal, 12).padding(.top, 8).padding(.bottom, 4)

                        switch rightTab {
                        case .survey:
                            SurveyPanel(
                                survey: engine.survey,
                                isMeasuring: engine.isRunning,
                                progress: engine.progress,
                                progressNote: engine.progressNote,
                                reference: Binding(get: { profile.reference ?? "" },
                                                   set: { profile.reference = $0 }),
                                onMeasure: measure,
                                onForget: { label in
                                    Task {
                                        await engine.forget(folder: label, folders: folders,
                                                            databaseURL: databaseURL,
                                                            reference: profile.reference)
                                    }
                                },
                                onForgetAll: {
                                    Task { await engine.forgetEverything(databaseURL: databaseURL) }
                                })
                        case .results:
                            ResultsPanel(manifest: engine.manifest, chosen: $chosen,
                                         onStemMix: openStemMix)
                        case .stemMix:
                            stemMixTab
                        case .intro:
                            if let sent = sentToIntro {
                                // Files sent from Results: the processed
                                // versions, which are not in the queue.
                                VStack(alignment: .leading, spacing: 0) {
                                    HStack {
                                        Label("\(sent.count) processed track\(sent.count == 1 ? "" : "s") from Results",
                                              systemImage: "arrow.turn.down.right")
                                            .font(.callout).foregroundStyle(.secondary)
                                        Spacer()
                                        Button("Use Ticked Tracks") { sentToIntro = nil }
                                            .help("Go back to making edits from the tracks ticked in the list")
                                    }
                                    .padding(.horizontal, 12).padding(.vertical, 6)
                                    Divider()
                                    IntroPanel(engine: intro,
                                               ticked: LoudnessLabIntroView.items(for: sent),
                                               emptyText: "No processed tracks to make edits from.",
                                               batchNoun: "processed track")
                                }
                            } else {
                                IntroPanel(engine: intro,
                                           ticked: queue.items.filter(\.included))
                            }
                        }
                        // The A/B player is for a processing run's versions;
                        // the Intro and Stem Mix tabs have their own players.
                        if !wideWaveform && !ownPlayer {
                            Divider()
                            ComparePanel(player: player, track: chosen, blind: $blind,
                                         wide: $wideWaveform, estimator: profile.estimator,
                                         onSaveFinished: saveFinished, saving: savingFinished)
                        }
                        Divider()
                        LogPanel(text: engine.log,
                                 failure: engine.failure ?? player.problem ?? intro.player.problem,
                                 collapsed: rightTab != .survey)
                    }
                    .frame(minWidth: 520)
                }
                if wideWaveform && !ownPlayer {
                    Divider()
                    ComparePanel(player: player, track: chosen, blind: $blind,
                                 wide: $wideWaveform, estimator: profile.estimator,
                                 onSaveFinished: saveFinished, saving: savingFinished)
                        .padding(.horizontal, 4)
                }
            }
        }
        .onChange(of: chosen) { _, track in
            loadIntoPlayer(track)
            if let track { focusedPath = track.source }
        }
        .onChange(of: highlighted) { _, path in
            if let path { focusedPath = path }
        }
        // Two players, one pair of ears: whichever tab is left stops.
        .onChange(of: rightTab) { old, new in
            if old == .intro { intro.stopPlaying() }
            if old == .stemMix { stemSession?.player.pause() }
            if new == .intro || new == .stemMix { player.stop() }
            if new == .stemMix { intro.stopPlaying() }
        }
        // A host's own preview is starting.
        .onReceive(NotificationCenter.default.publisher(for: .loudnessLabStopPreview)) { _ in
            intro.stopPlaying()
            player.stop()
            stemSession?.player.pause()
        }
        .onReceive(NotificationCenter.default.publisher(for: .loudnessLabSendToIntro)) { note in
            // A host with its own intro view takes these itself.
            guard showsIntro, let urls = note.object as? [URL], let first = urls.first else { return }
            sentToIntro = urls
            intro.focus(first.path)
            rightTab = .intro
        }
        .onReceive(NotificationCenter.default.publisher(for: .loudnessLabShowIntro)) { note in
            guard showsIntro else { return }
            if let url = note.object as? URL { intro.focus(url.path) }
            rightTab = .intro
        }
        .onAppear {
            if let initialIntroFocus { intro.focus(initialIntroFocus.path) }
        }
        // Adding or removing a folder by hand ends a host's "only these
        // tracks": the folder's tracks should show.
        .onChange(of: folders) { _, _ in queue.showEverything() }
        // The queue follows the folders, and refreshes after a run because
        // a run measures tracks that had no numbers before.
        .task(id: folders) {
            await queue.refresh(folders: folders, databaseURL: databaseURL)
            // Once, after the first scan: the host's selection can only be
            // applied to items that exist, and refresh is what creates them.
            if !didSeedSelection, let initialInclude {
                didSeedSelection = true
                // Show exactly what the host meant, not the whole folder with
                // some of it ticked.
                queue.show(only: initialInclude.map { URL(fileURLWithPath: $0) })
            }
        }
        // Reads the library the moment a folder is added, rather than
        // waiting for Measure -- the reference picker's list is every
        // folder ever measured, and a brand new folder (with nothing of
        // its own yet) is exactly the case it exists to serve.
        .task(id: folders) {
            engine.refreshSurvey(folders: folders, databaseURL: databaseURL,
                                 reference: profile.reference)
        }
        // Changing the reference re-reads the library; it does not re-measure.
        .onChange(of: profile.reference) { _, name in
            engine.refreshSurvey(folders: folders, databaseURL: databaseURL,
                                 reference: name)
        }
        .onReceive(NotificationCenter.default.publisher(for: .showHelp)) { _ in
            openWindow(id: "help")
        }
        .onReceive(NotificationCenter.default.publisher(for: .loudnessLabAddSources)) { note in
            guard let urls = note.object as? [URL] else { return }
            queue.show(only: urls)
        }
    }

    private var runControls: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Button(engine.isRunning ? "Running…" : "Process") {
                    if replaceOriginals { confirmingReplace = true } else { start() }
                }
                    .disabled(engine.isRunning || runFolders.isEmpty
                              || queue.includedPaths.isEmpty)
                    .keyboardShortcut(.return, modifiers: .command)
                    .help(replaceOriginals
                          ? "Measure, process the chosen folders, then put each "
                            + "finished track in its original's place (⌘↩). "
                            + "The originals are kept."
                          : "Measure, then process the chosen folders (⌘↩). "
                            + "Originals are never written to.")
                    .confirmationDialog(
                        "Replace the originals?",
                        isPresented: $confirmingReplace
                    ) {
                        Button("Process and Replace") { start() }
                        Button("Cancel", role: .cancel) {}
                    } message: {
                        Text("Each finished \(format.rawValue.uppercased()) "
                             + "is put where its original was, same name, same "
                             + "folder. Originals in another format are left "
                             + "alone. Nothing is deleted: the originals are "
                             + "moved to Music › LoudnessLab › Replaced "
                             + "originals, and Restore Originals puts them "
                             + "back. Check one song's cue points in Serato "
                             + "before doing a whole library.")
                    }
                if engine.isRunning {
                    Button("Stop") { engine.cancel() }
                }
            }
            if engine.isRunning {
                // A bar with a number on it. "Running…" for four minutes
                // with nothing moving is indistinguishable from hung.
                VStack(alignment: .leading, spacing: 3) {
                    if let progress = engine.progress {
                        ProgressView(value: progress)
                    } else {
                        ProgressView().controlSize(.small)
                    }
                    Text(engine.progressNote ?? "Starting…")
                        .font(.caption2).foregroundStyle(.secondary)
                        .lineLimit(1).truncationMode(.middle)
                }
            }
            if CLI.locate() == nil { toolMissing }
            output
            Text((replaceOriginals
                  ? "Originals will be replaced, and kept in Replaced originals. "
                  : "Originals are never written to. ")
                 + "Every version is rendered "
                 + "from one decode, which is what lets them be switched "
                 + "between mid-bar.")
                .font(.caption)
                .foregroundStyle(.secondary)
                .help(Help.folders.detail)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    /// Where the results go, and in what.
    private var output: some View {
        VStack(alignment: .leading, spacing: 6) {
            Picker("Format", selection: $formatName) {
                ForEach(AudioWriter.Format.allCases, id: \.rawValue) {
                    Text($0.rawValue).tag($0.rawValue)
                }
            }
            .help(Help.format.summary)
            HStack(spacing: 6) {
                Text("To").frame(width: 24, alignment: .leading)
                Button(outputDirectory.lastPathComponent) {
                    // Nothing has necessarily been written yet -- a first
                    // launch with nothing processed has no folder to open
                    // otherwise, and "take me there" should not depend on
                    // having already run something.
                    try? FileManager.default.createDirectory(
                        at: outputDirectory, withIntermediateDirectories: true)
                    NSWorkspace.shared.open(outputDirectory)
                }
                .buttonStyle(.link)
                .lineLimit(1).truncationMode(.head)
                .help("Open \(outputDirectory.path) in Finder")
                Spacer()
                Button("Change…") { chooseOutput() }
                    .buttonStyle(.link)
                Button("Clear") { confirmingClearOutput = true }
                    .buttonStyle(.link)
                    .foregroundStyle(.red)
                    .disabled(audioFilesInOutputDirectory.isEmpty)
                    .help("Delete every audio file in this folder. "
                          + "Anything else in it -- the manifest, "
                          + "anything you put there yourself -- is left "
                          + "alone.")
            }
            .font(.callout)
        }
        .help(Help.output.detail)
        .confirmationDialog(
            "Clear \(outputDirectory.lastPathComponent)?",
            isPresented: $confirmingClearOutput
        ) {
            Button("Delete \(audioFilesInOutputDirectory.count) File(s)",
                  role: .destructive) { clearOutputDirectory() }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text("Deletes every FLAC, MP3 and M4A file directly in this "
                 + "folder -- both sides of every A/B pair -- and the "
                 + "stems the last run kept for the Stem Mix. The manifest "
                 + "and anything else in the folder are left as they "
                 + "are. This cannot be undone.")
        }
    }

    /// Every audio file sitting directly in the destination -- what
    /// `AudioWriter` itself ever writes there, both A and B of a pair,
    /// so this is exactly what "empty of audio, nothing else touched"
    /// needs to find.
    private var audioFilesInOutputDirectory: [URL] {
        let extensions = Set(AudioWriter.Format.allCases.map(\.fileExtension))
        let contents = try? FileManager.default.contentsOfDirectory(
            at: outputDirectory, includingPropertiesForKeys: nil)
        return (contents ?? []).filter { extensions.contains($0.pathExtension.lowercased()) }
    }

    private func clearOutputDirectory() {
        let files = audioFilesInOutputDirectory
        var removed = 0
        for file in files {
            if (try? FileManager.default.removeItem(at: file)) != nil { removed += 1 }
        }
        // The stems the last run kept for the Stem Mix go with its files.
        let keptStems = defaultDirectory.appendingPathComponent("stem-cache/full", isDirectory: true)
        let hadStems = FileManager.default.fileExists(atPath: keptStems.path)
        try? FileManager.default.removeItem(at: keptStems)
        engine.say("Cleared \(removed) audio file(s) from "
                   + "\(outputDirectory.lastPathComponent)"
                   + (hadStems ? ", and the stems the last run kept." : "."))
    }

    private func chooseOutput() {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.canCreateDirectories = true
        panel.message = "Where should the processed files go?"
        if panel.runModal() == .OK, let url = panel.url {
            outputOverride = url.path
        }
    }

    /// Shown only when the tool cannot be found. The work is done by the
    /// command-line program, so without it the buttons below cannot do
    /// anything -- better to say that here, with the fix attached, than to
    /// let Measure fail and explain afterwards.
    private var toolMissing: some View {
        VStack(alignment: .leading, spacing: 6) {
            Label("The loudness-lab tool was not found.",
                  systemImage: "exclamationmark.triangle")
                .foregroundStyle(.orange)
            Text("It is the file called loudness-lab in the project folder, "
                 + "beside macapp.")
                .font(.caption).foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
            Button("Choose it…") { chooseTool() }
        }
        .padding(8)
        .background(Color.orange.opacity(0.08))
        .clipShape(RoundedRectangle(cornerRadius: 6))
    }

    private func chooseTool() {
        let panel = NSOpenPanel()
        panel.canChooseFiles = true
        panel.canChooseDirectories = false
        panel.allowsMultipleSelection = false
        panel.message = "Select the loudness-lab file in the project folder."
        if panel.runModal() == .OK, let url = panel.url {
            cliOverride = url.path
        }
    }

    /// Measuring is not processing: it reads the files, writes nothing, and
    /// answers what the folder is rather than what a profile would do to it.
    private func measure() {
        Task {
            await engine.measure(folders: folders, databaseURL: databaseURL,
                                 reference: profile.reference)
            await queue.refresh(folders: folders, databaseURL: databaseURL)
        }
    }

    /// What a run works on: the folders added, plus each ticked track none of
    /// them contains, as the file itself. A host can send single files (a
    /// crate, a playlist) with no folder added at all; without this the
    /// queue showed ticked tracks and Process stayed greyed out. The files,
    /// not their parent folders: the CLI measures everything under a root,
    /// so a parent folder made one ticked track measure its whole folder.
    private var runFolders: [URL] {
        var result = folders
        let roots = folders.map { $0.standardizedFileURL.path + "/" }
        for path in queue.includedPaths.sorted() where !roots.contains(where: { path.hasPrefix($0) }) {
            result.append(URL(fileURLWithPath: path))
        }
        return result
    }

    private func start() {
        player.stop()
        chosen = nil
        Task {
            await engine.run(folders: runFolders, profile: profile,
                             limit: limited ? limit : Int.max,
                             compare: compare && !replaceOriginals,
                             dryRun: dryRun && !replaceOriginals,
                             outputDirectory: outputDirectory,
                             databaseURL: databaseURL, format: format,
                             only: queue.includedPaths,
                             replaceOriginals: replaceOriginals,
                             keepStems: true)
            chosen = engine.manifest?.tracks.first
            // Measurements exist now that did not before, so the order and
            // the numbers in the list are no longer the best available.
            await queue.refresh(folders: folders, databaseURL: databaseURL)
        }
    }

    /// Whether the tab showing has its own player, so the A/B player
    /// below is hidden.
    private var ownPlayer: Bool { rightTab == .intro || rightTab == .stemMix }

    /// The Stem Mix tab: the mix open, or the track picked and a way to
    /// start one. A mix open for one track while another is picked says
    /// so, rather than following the pick and throwing the mix away.
    @ViewBuilder private var stemMixTab: some View {
        VStack(spacing: 0) {
            if let session = stemSession {
                if let focusedPath, focusedPath != session.path {
                    HStack(spacing: 8) {
                        Label("Picked: \(Self.trackName(focusedPath))", systemImage: "arrow.turn.down.right")
                            .font(.callout).foregroundStyle(.secondary)
                            .lineLimit(1).truncationMode(.middle)
                        Spacer()
                        Button("Mix This One Instead") { openStemMix(focusedPath) }
                            .disabled(session.phase == .committing)
                            .help(session.hasChanged && session.phase == .ready
                                  ? "Close this mix without writing it, and split the picked track."
                                  : "Close this mix and split the picked track.")
                    }
                    .padding(.horizontal, 12).padding(.vertical, 6)
                    Divider()
                }
                StemMixPanel(
                    session: session,
                    busy: engine.isRunning,
                    prepare: { prepareStemMix(session) },
                    commit: { choice, saveAs in await commitStemMix(session.path, choice, saveAs) },
                    showResult: {
                        chosen = engine.manifest?.tracks.first { $0.source == session.path }
                        rightTab = .results
                    },
                    close: closeStemMix,
                    saveDirectory: outputDirectory,
                    format: format)
            } else {
                stemMixStart
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
    }

    /// No mix open: the picked track, and the button that splits it.
    private var stemMixStart: some View {
        VStack(alignment: .leading, spacing: 12) {
            if let focusedPath {
                VStack(alignment: .leading, spacing: 2) {
                    Text(Self.trackName(focusedPath)).font(.headline)
                        .lineLimit(1).truncationMode(.middle)
                    Text(URL(fileURLWithPath: focusedPath).deletingLastPathComponent().path)
                        .font(.caption).foregroundStyle(.secondary)
                        .lineLimit(1).truncationMode(.head)
                }
                Text("Splits this track into drums, bass guitar, melody and "
                     + "vocals (about a minute, skipped where the last run "
                     + "kept its stems), lays out the sub, Punch and the air "
                     + "(about half a minute), then plays it with a fader "
                     + "for each, and Bass, Punch and Air, all heard as they "
                     + "move. It starts from the settings on the left. Commit "
                     + "puts the mix in the Results, in the A/B player, beside "
                     + "the original and the run's own version.")
                    .font(.callout).foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
                Button("Split into Stems") { openStemMix(focusedPath) }
                    .disabled(CLI.locate() == nil)
                    .help(Help.stemMix.summary)
            } else {
                Text("Pick a track in the list, or a row in the Results, to "
                     + "mix its stems.")
                    .foregroundStyle(.secondary)
            }
        }
        .padding(16)
        .frame(maxWidth: 640, alignment: .leading)
        .frame(maxWidth: .infinity, alignment: .leading)
        .help(Help.stemMix.summary)
    }

    private static func trackName(_ path: String) -> String {
        URL(fileURLWithPath: path).deletingPathExtension().lastPathComponent
    }

    /// Opens the Stem Mix tab on a track -- from the list, the Results or
    /// the tab itself -- and splits it, unless its mix is already open.
    private func openStemMix(_ path: String) {
        player.stop()
        intro.stopPlaying()
        focusedPath = path
        rightTab = .stemMix
        if let open = stemSession, open.path == path { return }
        stemSession?.cancel()
        let session = StemMixSession(path: path)
        stemSession = session
        prepareStemMix(session)
    }

    private func closeStemMix() {
        stemSession?.cancel()
        stemSession = nil
    }

    /// Splits the session's track with the window's settings as they are
    /// now, scoped to the track's own folder so a track outside the folders
    /// listed (or unticked) is still the one worked on. The layer folders a
    /// Results row still points at are kept.
    private func prepareStemMix(_ session: StemMixSession) {
        let scope = [URL(fileURLWithPath: session.path).deletingLastPathComponent()]
        let arguments = Engine.processArguments(
            folders: scope, profile: profile, limit: Int.max,
            outputDirectory: outputDirectory, databaseURL: databaseURL, format: format,
            compare: compare, dryRun: false)
        let keep = Set((engine.manifest?.tracks ?? []).compactMap { track in
            track.stemMix?.choice.map { URL(fileURLWithPath: $0).deletingLastPathComponent().path }
        })
        Task { await session.prepare(arguments: arguments, bassSub: profile.bassSub, keep: keep) }
    }

    /// Writes the mix: into the Results, joined to the run already there
    /// and loaded in the A/B player, or with Save As to one file of its own.
    private func commitStemMix(_ path: String, _ choice: URL, _ saveAs: URL?) async -> String? {
        let scope = [URL(fileURLWithPath: path).deletingLastPathComponent()]
        player.stop()
        // Save As writes one finished file (no A/B pair) into a scratch
        // folder, then moves it where it was asked for, and leaves the
        // Results as they were.
        let scratch = saveAs.map { _ in
            StemMixSession.scratch.appendingPathComponent("save-\(UUID().uuidString)",
                                                         isDirectory: true)
        }
        defer { if let scratch { try? FileManager.default.removeItem(at: scratch) } }
        let before = chosen
        if saveAs == nil { chosen = nil }
        await engine.run(folders: scope, profile: profile, limit: Int.max,
                         compare: saveAs == nil ? compare : false, dryRun: false,
                         outputDirectory: scratch ?? outputDirectory,
                         databaseURL: databaseURL, format: format,
                         only: [path], report: saveAs == nil, stemMix: choice,
                         results: saveAs == nil ? .merge : .keep)
        if let saveAs {
            // The Results came back as they were; this run's file is the
            // one to move.
            guard engine.failure == nil, let made = Self.finishedFile(in: scratch, format: format) else {
                return engine.failure ?? "The track was processed but no finished file came back."
            }
            do {
                let files = FileManager.default
                if files.fileExists(atPath: saveAs.path) { try files.removeItem(at: saveAs) }
                try files.moveItem(at: made, to: saveAs)
            } catch {
                return "Could not save to \(saveAs.path): \(error.localizedDescription)"
            }
            return nil
        }
        if let failure = engine.failure { chosen = before; return failure }
        guard let track = engine.manifest?.tracks.first(where: { $0.source == path }),
              track.stemMix != nil else {
            chosen = before
            return "Nothing was written. The log in the main window says why."
        }
        chosen = track
        rightTab = .results
        return nil
    }

    /// The one audio file a Save As run left in its scratch folder.
    private static func finishedFile(in folder: URL?, format: AudioWriter.Format) -> URL? {
        guard let folder else { return nil }
        let contents = (try? FileManager.default.contentsOfDirectory(
            at: folder, includingPropertiesForKeys: nil)) ?? []
        return contents.first { $0.pathExtension.lowercased() == format.fileExtension }
    }

    /// Keeps the chosen track's finished version and deletes its A/B files.
    private func saveFinished(_ track: Manifest.Track) {
        player.stop()
        savingFinished = true
        Task {
            await engine.saveFinished(track, folders: runFolders, profile: profile,
                                      outputDirectory: outputDirectory,
                                      databaseURL: databaseURL, format: format)
            chosen = engine.manifest?.tracks.first { $0.source == track.source }
            savingFinished = false
        }
    }

    private func loadIntoPlayer(_ track: Manifest.Track?) {
        // Stepping through the results with the arrow keys while listening
        // carries on listening: the next song starts from the top, on the
        // same side (A or B) that was playing (Jeff, 2026-09-28). Stopped
        // stays stopped.
        let wasPlaying = player.isPlaying
        let side = player.selected.flatMap { id in
            player.loaded.firstIndex { $0.id == id }
        }
        guard let track else { player.stop(); return }
        let gains = track.matchGains(using: estimatorPath)
        player.loadOrReport(track.variants.map {
            ABPlayer.Source(id: $0.id, label: $0.label, url: $0.url,
                            matchGainDB: gains[$0.id] ?? 0)
        })
        if let side, side < player.loaded.count {
            player.select(player.loaded[side].id)
        }
        if wasPlaying && !player.loaded.isEmpty { player.play() }
    }

    private var estimatorPath: KeyPath<Manifest.Variant, Double?> {
        profile.estimator == "lufs_i" ? \.lufsI : \.sP95
    }
}
