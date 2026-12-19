import AppKit
import SwiftUI
import UniformTypeIdentifiers
import LoudnessKit

/// The stem mix, in the right pane's Stem Mix tab: four stem faders, Bass,
/// where the kicks come from and whether the sub follows the bass line,
/// Punch and Air, a transport, and Commit. The window owns the session
/// (`ContentView`), so the mix stays open while the tab is left for the
/// Results and back. See `StemMixSession` and `Help.stemMix` for what
/// happens underneath.
struct StemMixPanel: View {
    @ObservedObject var session: StemMixSession
    /// A processing run is already going: Commit waits for it.
    let busy: Bool
    /// Splits the track again, with the settings as they are now.
    let prepare: () -> Void
    /// Processes this track with the choice file attached -- into the
    /// Results, or to the Save As file when there is one; nil once
    /// written, or why not.
    let commit: (URL, URL?) async -> String?
    /// Shows the committed row in the Results tab.
    let showResult: () -> Void
    let close: () -> Void
    /// Where Save As starts, and the format it writes.
    let saveDirectory: URL
    let format: AudioWriter.Format

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(session.name).font(.headline)
                        .lineLimit(1).truncationMode(.middle)
                    Text(URL(fileURLWithPath: session.path).deletingLastPathComponent().path)
                        .font(.caption).foregroundStyle(.secondary)
                        .lineLimit(1).truncationMode(.head)
                }
                content
            }
            .padding(16)
            .frame(maxWidth: 640, alignment: .leading)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .help(Help.stemMix.summary)
    }

    @ViewBuilder private var content: some View {
        switch session.phase {
        case .idle, .preparing:
            VStack(alignment: .leading, spacing: 10) {
                ProgressView()
                // What the tool says it is doing: with the stems kept from
                // the last run there is no splitting, and saying "splitting"
                // through the half minute of laying out read as if there was.
                Text(session.step ?? "Starting…")
                    .font(.callout)
                    .fixedSize(horizontal: false, vertical: true)
                Text("Splitting takes about a minute, and is skipped where the "
                     + "last run kept this track's stems. Laying out the sub, "
                     + "Punch and the air takes about half a minute for five "
                     + "minutes of music either way.")
                    .font(.caption).foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            buttons(ready: false)
        case .failed(let message):
            Text(message).font(.callout).foregroundStyle(.red)
                .textSelection(.enabled)
                .fixedSize(horizontal: false, vertical: true)
            HStack {
                Spacer()
                Button("Close") { close() }
                Button("Try Again") { prepare() }
            }
        case .ready, .committing:
            if let bundle = session.bundle {
                Transport(player: session.player)
                mixer(bundle)
                Text("Nothing is written until Commit. Commit writes this mix "
                     + "with the current settings' format and output folder, "
                     + "levelled to the target like every finished track, and "
                     + "puts it in the Results and the A/B player.")
                    .font(.caption).foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let problem = session.problem {
                Text(problem).font(.callout).foregroundStyle(.red)
                    .textSelection(.enabled)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if session.phase == .committing {
                HStack(spacing: 8) {
                    ProgressView().controlSize(.small)
                    Text("Writing the track…").font(.callout)
                }
            }
            buttons(ready: session.phase == .ready)
        case .committed:
            if let saved = session.savedTo {
                Text("Saved as \(saved.lastPathComponent) in \(saved.deletingLastPathComponent().path).")
                    .font(.callout).textSelection(.enabled)
                    .fixedSize(horizontal: false, vertical: true)
            } else {
                Text("Committed. It is in the Results, loaded in the A/B player "
                     + "against the original -- and against the run's own "
                     + "version, where the run made one. Change the Mix to try "
                     + "again from these faders; the new commit replaces this one.")
                    .font(.callout)
                    .fixedSize(horizontal: false, vertical: true)
            }
            HStack {
                if session.canReopen {
                    Button("Change the Mix") { session.reopen() }
                        .help("Back to the faders where they were, to adjust and Commit again.")
                }
                Spacer()
                if let saved = session.savedTo {
                    Button("Show in Finder") {
                        NSWorkspace.shared.activateFileViewerSelecting([saved])
                    }
                } else {
                    Button("Show in Results") { showResult() }
                }
                Button("Done") { close() }
                    .help("Close the mix. A committed mix stays in the Results.")
            }
        }
    }

    private func buttons(ready: Bool) -> some View {
        HStack {
            Button("Reset") { session.reset() }
                .disabled(!ready || !session.hasChanged)
                .help("Every stem back to 0 dB; Bass, Punch, Air and the kicks back to what the settings give this track.")
            Spacer()
            Button("Discard") { close() }
                .help("Close the mix without writing anything. The stems are thrown away.")
            Button("Save As…") { saveAs() }
                .disabled(!ready || busy)
                .help(busy ? "A run is going; save when it has finished."
                      : "Write this mix to a file you name, in \(format.rawValue), "
                        + "instead of the output folder.")
            Button("Commit") {
                Task { await session.commit(run: commit) }
            }
            .disabled(!ready || busy)
            .help(busy ? "A run is going; Commit when it has finished."
                  : "Write this track with these levels, this Bass, Punch and Air, "
                    + "into the Results and the A/B player.")
        }
    }

    /// Ask where, then commit there.
    private func saveAs() {
        let panel = NSSavePanel()
        panel.title = "Save Stem Mix"
        panel.prompt = "Save"
        panel.directoryURL = saveDirectory
        panel.nameFieldStringValue = "\(session.name) (stem mix).\(format.fileExtension)"
        if let type = UTType(filenameExtension: format.fileExtension) {
            panel.allowedContentTypes = [type]
        }
        panel.canCreateDirectories = true
        panel.isExtensionHidden = false
        guard panel.runModal() == .OK, let url = panel.url else { return }
        Task { await session.commit(saveAs: url, run: commit) }
    }

    private func mixer(_ bundle: StemMix.Bundle) -> some View {
        let limits = bundle.limits
        return VStack(alignment: .leading, spacing: 10) {
            GroupBox("Stems") {
                VStack(spacing: 6) {
                    ForEach(StemMix.stems, id: \.self) { stem in
                        control(StemMix.label(stem), value: level(stem),
                                range: limits.floorDB...limits.levelMaxDB,
                                readout: StemMix.readout(level(stem).wrappedValue,
                                                         floor: limits.floorDB),
                                zero: 0)
                    }
                }
                .padding(4)
            }
            GroupBox("Enhancement") {
                VStack(alignment: .leading, spacing: 6) {
                    control("Bass", value: amount(\.subDB), range: 0...limits.subMaxDB,
                            readout: String(format: "+%.1f dB", session.choice?.subDB ?? 0),
                            zero: bundle.defaults.subDB, enabled: bundle.sub.available)
                    if !bundle.sub.available {
                        note("No sub for this track: \(bundle.sub.note ?? "nothing to put it under").")
                    }
                    kickControls(bundle)
                    control("Punch", value: amount(\.punchDB), range: 0...limits.punchMaxDB,
                            readout: String(format: "+%.1f dB", session.choice?.punchDB ?? 0),
                            zero: bundle.defaults.punchDB,
                            enabled: bundle.punchPart(kicks).available)
                        .help(Help.punch.summary + " Here it shapes the drum track only.")
                    if let why = bundle.punchPart(kicks).note, !bundle.punchPart(kicks).available {
                        note("No punch with these kicks: \(why).")
                    }
                    control("Air", value: amount(\.airDB), range: 0...limits.airMaxDB,
                            readout: String(format: "+%.1f dB", session.choice?.airDB ?? 0),
                            zero: bundle.defaults.airDB, enabled: bundle.air.available)
                    if !bundle.air.available {
                        note("No air for this track: \(bundle.air.note ?? "nothing to make it from").")
                    }
                }
                .padding(4)
            }
        }
        .disabled(session.phase != .ready)
    }

    /// One labelled slider. Double-clicking the reading puts it back.
    private func control(_ label: String, value: Binding<Double>, range: ClosedRange<Double>,
                         readout: String, zero: Double, enabled: Bool = true) -> some View {
        HStack(spacing: 10) {
            Text(label).frame(width: 90, alignment: .leading)
            Slider(value: value, in: range)
            Text(readout)
                .font(.system(.callout, design: .monospaced))
                .frame(width: 76, alignment: .trailing)
                .onTapGesture(count: 2) { value.wrappedValue = zero }
                .help("Double-click to put this back")
        }
        .disabled(!enabled)
        .opacity(enabled ? 1 : 0.5)
    }

    private var kicks: StemMix.Kicks { session.choice?.kicks ?? .drums }

    /// Where the kicks are found, and whether the sub follows the bass
    /// line too -- the settings' two switches, heard live.
    @ViewBuilder private func kickControls(_ bundle: StemMix.Bundle) -> some View {
        HStack(spacing: 10) {
            Text("Kicks from").frame(width: 90, alignment: .leading)
            Picker("Kicks from", selection: Binding(
                get: { kicks }, set: { session.choice?.kicks = $0 })) {
                ForEach(StemMix.Kicks.allCases) { Text($0.label).tag($0) }
            }
            .pickerStyle(.segmented)
            .labelsHidden()
            .fixedSize()
            Spacer()
        }
        .help(Help.stemKicks.summary)
        if bundle.sub.available, let why = bundle.subPart(kicks).note,
           !bundle.subPart(kicks).available {
            note("No sub under these kicks: \(why).")
        }
        HStack(spacing: 10) {
            Spacer().frame(width: 90)
            Toggle("Sub follows the bass line too", isOn: Binding(
                get: { (session.choice?.bassline ?? false) && kicks == .drums },
                set: { session.choice?.bassline = $0 }))
            Spacer()
        }
        .disabled(kicks != .drums || !bundle.sub.tone.available || !bundle.sub.available)
        .help(kicks == .drums ? Help.bassSub.summary
              : "Following the bass line needs the kicks from the drum track.")
        if kicks == .drums, bundle.sub.available, !bundle.sub.tone.available {
            note("No bass line to follow: \(bundle.sub.tone.note ?? "none found").")
        }
    }

    private func note(_ text: String) -> some View {
        Text(text).font(.caption).foregroundStyle(.secondary)
            .fixedSize(horizontal: false, vertical: true)
    }

    private func level(_ stem: String) -> Binding<Double> {
        Binding(get: { session.choice?.levelsDB[stem] ?? 0 },
                set: { session.choice?.levelsDB[stem] = ($0 * 10).rounded() / 10 })
    }

    private func amount(_ key: WritableKeyPath<StemMix.Choice, Double>) -> Binding<Double> {
        Binding(get: { session.choice?[keyPath: key] ?? 0 },
                set: { session.choice?[keyPath: key] = ($0 * 10).rounded() / 10 })
    }
}

/// Play, pause and where we are, for the stem mix's player.
private struct Transport: View {
    @ObservedObject var player: ABPlayer

    var body: some View {
        HStack(spacing: 10) {
            Button {
                player.isPlaying ? player.pause() : player.play(from: player.position)
            } label: {
                Image(systemName: player.isPlaying ? "pause.fill" : "play.fill")
                    .frame(width: 18)
            }
            // No Space shortcut here, as there was in the sheet: in a tab
            // it would take Space from the profile name's text field and
            // from the list's own preview.
            .help("Play or pause the mix")
            Slider(value: Binding(get: { player.position },
                                  set: { player.seek(to: $0) }),
                   in: 0...max(player.duration, 0.1))
            Text(Self.time(player.position) + " / " + Self.time(player.duration))
                .font(.system(.caption, design: .monospaced))
                .foregroundStyle(.secondary)
            if let problem = player.problem {
                Image(systemName: "exclamationmark.triangle").foregroundStyle(.orange)
                    .help(problem)
            }
        }
    }

    static func time(_ seconds: Double) -> String {
        let s = Int(seconds.rounded(.down))
        return String(format: "%d:%02d", s / 60, s % 60)
    }
}
