import SwiftUI
import AppKit
import LoudnessKit

// MARK: - Choosing what to work on

/// The sources, not their contents.
///
/// This used to list every URL it was given, which meant that adding files
/// put a second copy of the track list in the left column -- the same names
/// the middle pane now shows, in a worse place, pushing the settings down
/// the window. So folders are listed, because a folder is a thing you
/// manage here, and files are rolled into one line, because the list of
/// them belongs in the list.
struct SourcePanel: View {
    @Binding var folders: [URL]
    /// Called by Clear, after the folders go, so the list can be emptied too.
    var onClear: () -> Void = {}

    private var directories: [URL] { folders.filter(SourcePanel.isFolder) }
    private var files: [URL] { folders.filter { !SourcePanel.isFolder($0) } }
    /// Folders, plus one line for however many loose files there are.
    private var sourceRows: Int { directories.count + (files.isEmpty ? 0 : 1) }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text("Music").font(.headline)
                Spacer()
                // One click rather than one per folder. Seven folders
                // measured means seven minus buttons before a new one can
                // be looked at on its own, and the list in the middle pane
                // is sorted by low end -- so a folder added to an existing
                // set arrives interleaved through it rather than together.
                Button("Clear") { folders.removeAll(); onClear() }
                    .buttonStyle(.link)
                    .disabled(folders.isEmpty)
                    .help("Remove every folder, to start on something else. "
                          + "Nothing measured is lost -- it stays in the "
                          + "library and comes back the moment the folder "
                          + "is added again.")
            }

            if folders.isEmpty {
                Text("No folders chosen.").font(.caption).foregroundStyle(.secondary)
            } else {
                // Bounded, so twenty folders cannot push the settings and
                // the Process button off the bottom of the window.
                ScrollView {
                    VStack(alignment: .leading, spacing: 4) {
                        ForEach(directories, id: \.self) { folder in
                            row(Image(systemName: "folder"),
                                folder.lastPathComponent) {
                                folders.removeAll { $0 == folder }
                            }
                        }
                        if !files.isEmpty {
                            row(Image(systemName: "music.note"),
                                "\(files.count) file\(files.count == 1 ? "" : "s")") {
                                folders.removeAll { !SourcePanel.isFolder($0) }
                            }
                        }
                    }
                }
                // An explicit height, because a ScrollView takes whatever it
                // is offered: given a range it would claim the full 108 for
                // a single folder and leave a gap under it.
                .frame(height: min(CGFloat(sourceRows) * 24 + 2, 110))
            }

            HStack {
                Button("Add folder…") { pick(folders: true) { folders += $0 } }
                    .help(Help.folders.summary)
                Button("Add files…") { pick(folders: false) { folders += $0 } }
                    .help(Help.folders.summary)
            }
            Text("Measured into ~/Music/LoudnessLab. Nothing is written to "
                 + "the folders you choose.")
                .font(.caption).foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
                .help(Help.folders.detail)
        }
    }

    private func row(_ icon: Image, _ label: String,
                     remove: @escaping () -> Void) -> some View {
        HStack(spacing: 6) {
            icon.foregroundStyle(.secondary).font(.caption)
            Text(label).lineLimit(1).truncationMode(.head)
            Spacer()
            Button(action: remove) { Image(systemName: "minus.circle") }
                .buttonStyle(.borderless)
                .help("Remove this from the run")
        }
        .font(.callout)
    }

    /// Asked of the file system rather than the URL. `hasDirectoryPath`
    /// reads the trailing slash, which is a fact about how the URL was
    /// spelled and not about what is on disk.
    private static func isFolder(_ url: URL) -> Bool {
        var isDirectory: ObjCBool = false
        let exists = FileManager.default.fileExists(atPath: url.path,
                                                    isDirectory: &isDirectory)
        return exists ? isDirectory.boolValue : url.hasDirectoryPath
    }

    private func pick(folders wantFolders: Bool, then apply: @escaping ([URL]) -> Void) {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = wantFolders
        panel.canChooseFiles = !wantFolders
        panel.allowsMultipleSelection = true
        if panel.runModal() == .OK { apply(panel.urls) }
    }
}

// MARK: - The variables

struct SettingsPanel: View {
    @Binding var profile: Profile
    @Binding var profileName: String
    @Binding var limit: Int
    @Binding var limited: Bool
    @Binding var compare: Bool
    @Binding var dryRun: Bool
    @Binding var replaceOriginals: Bool
    @ObservedObject var personal: PersonalProfiles
    /// The folders already measured, for the reference list.
    let folders: [String]

    /// Marks the free-text row in the reference list. A path is not a
    /// folder label, so it cannot collide with a real one.
    static let otherReference = "\u{0000}other"

    @Environment(\.openWindow) private var openWindow
    @State private var typedReference = false
    @State private var showingSave = false
    @State private var savingName = ""

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 10) {
                HStack {
                    Text("Settings").font(.headline)
                    Spacer()
                    // Every control below says what it does on hover. This
                    // opens the longer answer, including why the defaults
                    // are the numbers they are.
                    Button(action: { openWindow(id: "help") }) {
                        Image(systemName: "questionmark.circle")
                    }
                    .buttonStyle(.borderless)
                    .help("What every setting does, and why (⌘?)")
                }

                // Listed from the profiles themselves. Typed out by hand,
                // a profile added to the kit stayed invisible in the app --
                // which is the same drift the help checker exists to catch,
                // one layer down.
                HStack {
                    Picker("Profile", selection: $profileName) {
                        Text("none").tag("")
                        ForEach(Profile.builtIn.keys.sorted(), id: \.self) {
                            Text($0).tag($0)
                        }
                        if !personal.profiles.isEmpty {
                            Divider()
                            ForEach(personal.profiles.keys.sorted(), id: \.self) {
                                Text($0).tag($0)
                            }
                        }
                    }
                    .help(Help.profile.summary)
                    .onChange(of: profileName) { _, name in
                        // A profile replaces every setting at once, so that
                        // what is on screen is the policy being run and not
                        // a mixture of it and whatever was there before.
                        if let chosen = Profile.builtIn[name] ?? personal.profiles[name] {
                            profile = chosen
                        }
                    }
                    Button("Save…") {
                        savingName = personal.profiles[profileName] != nil
                            ? profileName : ""
                        showingSave = true
                    }
                    .buttonStyle(.link)
                    .help("Save the current settings as a personal preset, "
                          + "to recall later.")
                    if personal.profiles[profileName] != nil {
                        Button("Delete") {
                            personal.delete(profileName)
                            profileName = ""
                        }
                        .buttonStyle(.link)
                        .foregroundStyle(.red)
                        .help("Delete this personal preset. Built-in "
                              + "profiles cannot be deleted.")
                    }
                }
                .alert("Save Preset", isPresented: $showingSave) {
                    TextField("Name", text: $savingName)
                    Button("Save") {
                        if personal.save(profile, as: savingName) {
                            profileName = savingName.trimmingCharacters(
                                in: .whitespacesAndNewlines)
                        }
                    }
                    Button("Cancel", role: .cancel) {}
                } message: {
                    Text("Saved under this name, alongside the built-in "
                         + "profiles, so it can be recalled later. A name "
                         + "matching a built-in profile is refused.")
                }
                Text(profile.description.isEmpty
                     ? "A profile fixes what is allowed. How much each track "
                       + "gets still comes from measuring that track."
                     : profile.description)
                    .font(.caption).foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
                    .help(Help.profile.detail)

                // First, because it runs first: every option below works on
                // the steadied track.
                Toggle("Steady the tempo", isOn: $profile.steady)
                    .help(Help.steady.summary)

                Group {
                    Toggle("Restore clipped peaks", isOn: $profile.declip)
                        .help(Help.declip.summary)
                    if profile.declip {
                        slider(Help.declipMax, $profile.declipMax, 1...12, "dB",
                               // A clipped peak that needs more than
                               // 8 dB back is not a clipped peak.
                               sweet: 4...8)
                    }
                }

                Divider()

                slider(Help.amount, $profile.amount, 0...10, "dB",
                       // Measured deficits ran 4.8 to 10.9 dB; as one
                       // figure for everything, the middle of that.
                       sweet: 4...8)
                Text("31.5–63 Hz, laid under the kicks. Zero turns it off.")
                    .font(.caption).foregroundStyle(.secondary)
                    .help(Help.amount.detail)
                Toggle("Size it per track against a reference", isOn: $profile.auto)
                    .help(Help.auto.summary)
                if profile.auto {
                    referencePicker
                    if isTypedReference {
                        TextField("folder name or path", text: Binding(
                            get: { profile.reference ?? "" },
                            set: { profile.reference = $0 }))
                            .help(Help.reference.summary)
                    }
                    referenceFolders
                    slider(Help.maxAmount, $profile.maxAmount, 1...16, "dB",
                           // disco-70s caps at 8, eighties at 11, both
                           // just above their measured worst. Up to 16 for
                           // a single track run on its own: Strut hit 11
                           // and still came out light (2026-10-14).
                           sweet: 8...11)
                    slider(Help.subOffset, $profile.subOffset, -6...6, "dB",
                           // Zero is "match the reference". Jeff's first
                           // ask was Blue Monday "more like +3".
                           sweet: -1...3)
                }
                slider(Help.minActivity, $profile.minActivity, 8...30, "dB",
                         // Static rumble swings about 11 dB, a real
                         // groove about 44. The judgement is between.
                         sweet: 16...22)
                Toggle("Find kicks on the drum track", isOn: $profile.stemKicks)
                    .help(Help.stemKicks.summary)
                if profile.stemKicks {
                    Toggle("Sub follows the bassline too", isOn: $profile.bassSub)
                        .help(Help.bassSub.summary)
                }

                Divider()

                slider(Help.punch, $profile.punch, 0...10, "dB",
                   // Off is the default and every profile keeps it
                   // there; past 4 dB it stops being an attack.
                   sweet: 0...4)
                if profile.punch > 0 {
                    slider(Help.punchDecay, $profile.punchDecay, 2...30, "ms",
                       // Default 8. Longer runs into the body of the
                       // kick and reads as a lift, not an attack.
                       sweet: 5...12)
                }

                Divider()

                slider(Help.targetLRA, $profile.targetLRA, 0...14, "LU",
                       // Off is the default. A squashed master measures 3
                       // to 5; past about 9 a track starts ducking under
                       // the next record, which for a DJ is the failure.
                       sweet: 0...9)
                Text("Widens the gap between the quiet parts and the loud "
                     + "ones, by pulling the quiet ones down. Zero turns it off.")
                    .font(.caption).foregroundStyle(.secondary)
                    .help(Help.targetLRA.detail)
                if profile.targetLRA > 0 {
                    slider(Help.maxAttenuation, $profile.maxAttenuation, 1...12, "dB",
                           // Past a few dB a quiet intro stops being quiet
                           // and starts being missing.
                           sweet: 3...6)
                }

                slider(Help.transient, $profile.transient, 0...8, "dB",
                       // About half a dB of crest comes back per dB asked
                       // for, measured. Past 4 it stops being an attack.
                       sweet: 0...4)
                if profile.transient > 0 {
                    slider(Help.minCrest, $profile.minCrest, 8...18, "dB",
                           // Limited hard measures 8-11; untouched, 13 up.
                           sweet: 11...14)
                }

                Divider()

                slider(Help.mud, $profile.mud, 0...8, "dB",
                       // Jeff's seventies records sat 1-4.8 dB above his
                       // disco reference in 200-400 Hz, 3 the median.
                       sweet: 2...5)
                Text("200–400 Hz, cut where it builds up. Zero turns it off.")
                    .font(.caption).foregroundStyle(.secondary)
                    .help(Help.mud.detail)

                Divider()

                slider(Help.body, $profile.body, 0...10, "dB",
                       // Jeff's 80s batch sat 4-8 dB under MODERN DANCE in
                       // 80-125 Hz after processing (2026-10-12).
                       sweet: 3...6)
                Text("63–160 Hz, the kick and bass's weight. Zero turns it off.")
                    .font(.caption).foregroundStyle(.secondary)
                    .help(Help.body.detail)

                Divider()

                slider(Help.air, $profile.air, 0...24, "dB",
                       // dB in the top octave (16-20 kHz). A missing top
                       // octave fills to 12 for nothing; a full one costs
                       // about 5 dB of peak at 6 -- as a per-track
                       // ceiling, 6 to 12 spends it where it is cheap.
                       sweet: 6...12)
                Text("16–20 kHz, made from harmonics rather than lifting "
                     + "one that is not there. Zero turns it off.")
                    .font(.caption).foregroundStyle(.secondary)
                    .help(Help.air.detail)
                if profile.air > 0 {
                    if profile.auto {
                        Toggle("Same air on every track", isOn: $profile.airFixed)
                            .help(Help.airFixed.summary)
                    }
                    Toggle("Air follows the vocals and instruments",
                           isOn: $profile.airStems)
                        .help(Help.airStems.summary)
                    // In kHz, because the shared slider steps by 0.5 and
                    // half a hertz across a six-kilohertz range is a
                    // control nobody can place.
                    slider(Help.airTune, Binding(
                        get: { profile.airTune / 1000 },
                        set: { profile.airTune = $0 * 1000 }),
                        1.5...8.0, "kHz",
                        // Measured: 3 dB of air cost 2.2 dB of peak tuned
                        // at 2 kHz, 4.3 at 3.5 and 7.3 at 5.
                        sweet: 2.0...4.0)
                }

                Divider()

                slider(Help.target, $profile.target, -24...(-8), "LUFS",
                       // Around Platinum Notes' level: -11.52 LUFS-I
                       // measured on its "Break My Heart" (profiles.py).
                       sweet: (-12)...(-11))
                Picker("On", selection: $profile.estimator) {
                    ForEach(Profile.estimators, id: \.self) { Text($0).tag($0) }
                }
                .help(Help.estimator.summary)
                slider(Help.peakCeiling, $profile.peakCeiling, -6...0, "dBTP",
                       // -1 rather than -0.1: true-peak detection is
                       // only good to about 0.5 dB and MP3 moves peaks.
                       sweet: (-2)...(-1))
                slider(Help.peakLimit, $profile.peakLimit, 0...12, "dB",
                       // What three 1984 tracks needed to reach -11.5
                       // under -1 dBTP: 2.9, 4.5 and 5.5 dB.
                       sweet: 3...6)

                Divider()

                HStack {
                    Toggle("Only the first", isOn: $limited)
                    Stepper("\(limit)", value: $limit, in: 1...500)
                        .disabled(!limited)
                    Text(limited ? "tracks" : "— all of them")
                        .foregroundStyle(.secondary)
                }
                .help(Help.limit.summary)
                Toggle("Write A/B pairs", isOn: $compare)
                    .help(Help.compare.summary)
                    .disabled(replaceOriginals)
                Toggle("Dry run (measure, write nothing)", isOn: $dryRun)
                    .help(Help.dryRun.summary)
                    .disabled(replaceOriginals)
                // A pair's B is a listening copy and a dry run
                // writes nothing to swap in, so replacing turns both off.
                Toggle("Replace originals when done", isOn: $replaceOriginals)
                    .help(Help.replaceOriginals.summary)
                    .onChange(of: replaceOriginals) { _, on in
                        if on { compare = false; dryRun = false }
                    }
            }
        }
    }

    /// Takes a help entry rather than a string, so the label and the
    /// explanation cannot come apart -- and so a new slider cannot be added
    /// without someone having to write down what it does.
    /// The measured folders, plus a row for typing something else.
    ///
    /// A list rather than a text field because the names are long, exact,
    /// and already known -- "100 Hits - The New Romantics (2011)/Disc 4" is
    /// not something anyone should be asked to type, and a near miss
    /// silently resolves to nothing.
    private var referencePicker: some View {
        Picker("Against", selection: Binding(
            get: {
                let current = profile.reference ?? ""
                return folders.contains(current) ? current
                    : (current.isEmpty ? "" : SettingsPanel.otherReference)
            },
            set: { chosen in
                if chosen == SettingsPanel.otherReference {
                    // Keep whatever was typed; only switch the row.
                    if folders.contains(profile.reference ?? "") {
                        profile.reference = ""
                    }
                    typedReference = true
                } else {
                    typedReference = false
                    profile.reference = chosen
                }
            })) {
            Text("choose…").tag("")
            ForEach(folders, id: \.self) { Text($0).tag($0) }
            Divider()
            Text("Other…").tag(SettingsPanel.otherReference)
        }
        .help(Help.reference.summary)
    }

    /// More folders pooled into the target: a profile per kind of music
    /// ("Disco", "2020s pop"), each measured against several folders of
    /// it. Saved with the profile; measured the first time it is used.
    private var referenceFolders: some View {
        VStack(alignment: .leading, spacing: 4) {
            ForEach(profile.references, id: \.self) { folder in
                HStack(spacing: 4) {
                    Image(systemName: "folder")
                        .foregroundStyle(.secondary)
                    Text(URL(fileURLWithPath: folder).lastPathComponent)
                        .lineLimit(1)
                        .truncationMode(.middle)
                        .help(folder)
                    Spacer()
                    Button {
                        profile.references.removeAll { $0 == folder }
                    } label: {
                        Image(systemName: "minus.circle")
                    }
                    .buttonStyle(.borderless)
                    .help("Stop measuring against this folder")
                }
            }
            Button("Add reference folders…") { addReferenceFolders() }
                .help(Help.references.summary)
        }
    }

    private func addReferenceFolders() {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.allowsMultipleSelection = true
        panel.message = "Folders of music that sound the way this kind of music should."
        guard panel.runModal() == .OK else { return }
        for url in panel.urls where !profile.references.contains(url.path) {
            profile.references.append(url.path)
        }
    }

    private var isTypedReference: Bool {
        typedReference || (!(profile.reference ?? "").isEmpty
                           && !folders.contains(profile.reference ?? ""))
    }

    private func slider(_ help: HelpEntry, _ value: Binding<Double>,
                        _ range: ClosedRange<Double>, _ unit: String,
                        sweet: ClosedRange<Double>? = nil) -> some View {
        VStack(spacing: 2) {
            HStack {
                Text(help.title).frame(width: 92, alignment: .leading)
                Slider(value: value, in: range, step: 0.5)
                Text(String(format: "%+.1f %@", value.wrappedValue, unit))
                    .font(.system(.caption, design: .monospaced))
                    .foregroundStyle(sweet.map { zone(value.wrappedValue, $0).colour }
                                     ?? .primary)
                    .frame(width: 78, alignment: .trailing)
            }
            if let sweet {
                HStack(spacing: 0) {
                    Spacer().frame(width: 96)
                    SettingsPanel.band(range: range, sweet: sweet)
                    Spacer().frame(width: 82)
                }
            }
        }
        .help(help.summary)
    }

    /// Where a value sits relative to what was measured.
    ///
    /// Not a judgement about taste: green is the range this project has
    /// evidence for, and the colours either side say which direction you
    /// have left it in. Blue is conservative -- the setting will do less
    /// than the measurements suggest it could. Orange and red are past
    /// what any corpus here supports, and red is where the setting starts
    /// doing something the stage was not built to do.
    enum Zone {
        case under, right, over, far
        var colour: Color {
            switch self {
            case .under: return .blue
            case .right: return .green
            case .over: return .orange
            case .far: return .red
            }
        }
    }

    func zone(_ value: Double, _ sweet: ClosedRange<Double>) -> Zone {
        if value < sweet.lowerBound { return .under }
        if value <= sweet.upperBound { return .right }
        // A quarter of the sweet spot's own width past it is still just
        // "more than measured"; beyond that it is a different setting.
        let slack = max((sweet.upperBound - sweet.lowerBound) * 0.5, 1.0)
        return value <= sweet.upperBound + slack ? .over : .far
    }

    /// The strip under a slider: blue, green where the evidence is, then
    /// orange and red.
    @ViewBuilder
    static func band(range: ClosedRange<Double>,
                     sweet: ClosedRange<Double>) -> some View {
        let span = max(range.upperBound - range.lowerBound, 0.0001)
        let start = min(max((sweet.lowerBound - range.lowerBound) / span, 0), 1)
        let end = min(max((sweet.upperBound - range.lowerBound) / span, 0), 1)
        LinearGradient(
            stops: [
                .init(color: .blue.opacity(0.55), location: 0),
                .init(color: .green.opacity(0.75), location: start),
                .init(color: .green.opacity(0.75), location: end),
                .init(color: .orange.opacity(0.7),
                      location: min(end + (1 - end) * 0.45, 0.999)),
                .init(color: .red.opacity(0.7), location: 1),
            ],
            startPoint: .leading, endPoint: .trailing)
            .frame(height: 3)
            .clipShape(Capsule())
    }
}

// MARK: - What came out

struct ResultsPanel: View {
    let manifest: Manifest?
    @Binding var chosen: Manifest.Track?
    /// Opens the stem mix on a row's source track. Nil hides the way in.
    var onStemMix: ((String) -> Void)?

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            if let manifest {
                Table(manifest.tracks, selection: Binding(
                    get: { chosen.map { Set([$0.id]) } ?? [] },
                    set: { ids in chosen = manifest.tracks.first { ids.contains($0.id) } })) {
                    TableColumn("Track") { row in Self.trackCell(row) }
                    levelColumns
                    treatmentColumns
                    clipColumns
                }
                .contextMenu(forSelectionType: Manifest.Track.ID.self) { ids in
                    let files = Self.processedFiles(manifest.tracks.filter { ids.contains($0.id) })
                    if let onStemMix {
                        Button(manifest.tracks.first { ids.contains($0.id) }?.stemMix == nil
                               ? "Stem Mix…" : "Stem Mix Again…") {
                            if let source = ids.first { onStemMix(source) }
                        }
                        .disabled(ids.count != 1)
                        .help(Help.stemMix.summary)
                        Divider()
                    }
                    Button(files.count > 1 ? "Send \(files.count) to Intro/Outro"
                                           : "Send to Intro/Outro") {
                        LoudnessLab.sendToIntro(files)
                    }
                    .disabled(files.isEmpty)
                    Button("Show in Finder") {
                        NSWorkspace.shared.activateFileViewerSelecting(files)
                    }
                    .disabled(files.isEmpty)
                }
                .help(Help.results.detail)
            } else {
                Text("Nothing processed yet.")
                    .foregroundStyle(.secondary)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        }
        .frame(minHeight: 180)
    }
}

extension ResultsPanel {
    // In parts: a table takes ten columns to a group, and the compiler
    // gave up type-checking them all in one expression.

    @TableColumnBuilder<Manifest.Track, Never>
    var levelColumns: some TableColumnContent<Manifest.Track, Never> {
        TableColumn("Level") { row in
            Self.levelCell(row)
        }
        TableColumn("Gain") { row in
            Text(row.gainDB.map { String(format: "%+.1f dB", $0) } ?? "—")
        }
        TableColumn("Limit") { row in
            Text(row.limitDB.map { $0 > 0 ? String(format: "-%.1f dB", $0) : "—" } ?? "—")
        }
        TableColumn("Tempo") { row in
            Self.tempoCell(row)
        }
    }

    /// The name, and under it the stem levels where the row is a stem mix,
    /// so what was chosen by ear reads beside what the settings did.
    @ViewBuilder
    static func trackCell(_ row: Manifest.Track) -> some View {
        if let mix = row.stemMix {
            VStack(alignment: .leading, spacing: 1) {
                Text(row.name)
                Label("Stem mix: " + mix.levels, systemImage: "slider.vertical.3")
                    .font(.caption2).foregroundStyle(.secondary)
                    .lineLimit(1)
            }
            .help(mix.summary)
        } else {
            Text(row.name)
        }
    }

    /// "Steadied 128.6" where the first stage warped the track, with how far
    /// its kicks sat off one tempo before and after; "—" where it did not,
    /// with why ("already steady", "the warp did not hold the beat").
    @ViewBuilder
    static func tempoCell(_ row: Manifest.Track) -> some View {
        if let steady = row.steady {
            if steady.warped, let bpm = steady.bpm {
                Text(String(format: "Steadied %.1f", bpm))
                    .help(String(format: "Warped onto one steady tempo, the feel kept: kicks "
                                 + "%.0f ms off one tempo before, %.0f after. Cues moved with "
                                 + "the music; the beatgrid is steady.",
                                 steady.beforeMS ?? 0, steady.afterMS ?? 0))
            } else {
                Text("—").help("Not steadied: " + (steady.reason ?? "no reason given"))
            }
        } else {
            Text("—").help("Steadying the tempo was not asked for.")
        }
    }

    @TableColumnBuilder<Manifest.Track, Never>
    var treatmentColumns: some TableColumnContent<Manifest.Track, Never> {
        TableColumn("Sub") { row in Text(String(format: "%+.2f dB", row.subDB)) }
        TableColumn("Asked") { row in
            Text(row.subAskedDB.map { String(format: "%+.2f dB", $0) } ?? "—")
        }
        TableColumn("Air") { row in
            Text(row.airDB.map { String(format: "%+.2f dB", $0) } ?? "—")
        }
        TableColumn("Mud") { row in
            Text(row.mudDB.map { String(format: "%+.2f dB", $0) } ?? "—")
                .help(row.mudNote ?? "")
        }
        TableColumn("Body") { row in
            Text(row.bodyDB.map { String(format: "%+.2f dB", $0) } ?? "—")
                .help(row.bodyNote ?? "")
        }
        TableColumn("Punch") { row in Text(String(format: "%+.1f dB", row.punchDB)) }
    }

    @TableColumnBuilder<Manifest.Track, Never>
    var clipColumns: some TableColumnContent<Manifest.Track, Never> {
        TableColumn("Clips") { row in Text("\(row.clipsRestored)") }
        TableColumn("Lift") { row in Text(String(format: "%+.2f dB", row.clipLiftDB)) }
        // Why the sub got what it got: "already within 0.3 dB of
        // the reference", a skip, or what the kicks and bass did.
        TableColumn("Why") { row in
            Text(row.subNote ?? "").help(row.subNote ?? "")
        }
    }

    /// "-19.0 → -13.6", in orange where the track ended short of the
    /// target -- the limiter could take no more off its peaks -- so a track
    /// that only got part of the way doesn't read as one left alone.
    @ViewBuilder
    static func levelCell(_ row: Manifest.Track) -> some View {
        if let before = row.levelBefore, let after = row.levelAfter {
            let scale = row.levelEstimator == "s_p95" ? "p95" : "LUFS"
            let text = String(format: "%.1f → %.1f %@", before, after, scale)
            if let short = row.shortOfTarget, let target = row.levelTarget {
                Text(text)
                    .foregroundStyle(.orange)
                    .help(String(format: "%.1f dB short of %.1f: the peaks would have needed more taken off "
                                 + "them than the peak limit, raised to 9 dB where it is lower.", short, target))
            } else {
                Text(text).help(String(format: "Levelled to %.1f %@", row.levelTarget ?? after, scale))
            }
        } else {
            Text("—").help("Not levelled: a dry run, or a run from before this column.")
        }
    }

    /// The processed version of each track, the one an intro or outro is
    /// made on: the "B" of a comparison, or the only file a finished run
    /// writes. A track the run wrote nothing new for has none.
    static func processedFiles(_ tracks: [Manifest.Track]) -> [URL] {
        tracks.compactMap { track in
            track.variants.first { $0.kind == "processed" }?.url
        }
    }
}

struct LogPanel: View {
    let text: String
    let failure: String?
    /// True in the Results tab: the run that produced these results is
    /// over, so its progress text is history rather than something to
    /// watch, and the room it was taking is worth more to the waveform
    /// below. A failure still says so -- collapsed hides the transcript,
    /// not the fact that something went wrong.
    var collapsed: Bool = false

    var body: some View {
        if collapsed {
            if let failure {
                Label(failure, systemImage: "exclamationmark.triangle")
                    .foregroundStyle(.orange).font(.callout)
                    .padding(.horizontal, 8).padding(.vertical, 4)
            }
        } else {
            VStack(alignment: .leading, spacing: 4) {
                if let failure {
                    Label(failure, systemImage: "exclamationmark.triangle")
                        .foregroundStyle(.orange).font(.callout).padding(.horizontal, 8)
                }
                ScrollView {
                    Text(text)
                        .font(.system(.caption, design: .monospaced))
                        .textSelection(.enabled)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(8)
                }
            }
            .frame(minHeight: 120, maxHeight: 200)
        }
    }
}
