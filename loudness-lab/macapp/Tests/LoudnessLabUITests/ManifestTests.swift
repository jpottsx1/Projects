import XCTest
@testable import LoudnessLabUI
import LoudnessKit

/// A results manifest is read back from disk, including ones written by older
/// versions of the tool, so a malformed one must not take the app down.
final class ManifestTests: XCTestCase {

    /// The 2026-10-12 crash: "Pt. 1" put A and B on one path, and opening
    /// the track trapped on the duplicate key.
    func testTwoVersionsOnOnePathDoNotTrap() throws {
        let path = "/tmp/002 - Janet Jackson - Nasty (Cool Summer Mix _ Pt.mp3"
        let json = """
            {"source": "/src/002 - Janet Jackson - Nasty (Cool Summer Mix _ Pt. 1).mp3",
             "name": "Nasty", "folder": "Funk", "sub_db": 0, "punch_db": 4,
             "clips_restored": 0, "clip_lift_db": 0,
             "variants": [
               {"kind": "original", "label": "original", "path": "\(path)",
                "seconds": 1, "lufs_i": -15, "s_p95": -12, "true_peak_dbtp": -1},
               {"kind": "processed", "label": "punch+4dB", "path": "\(path)",
                "seconds": 1, "lufs_i": -14, "s_p95": -10, "true_peak_dbtp": -1}]}
            """
        let track = try JSONDecoder().decode(Manifest.Track.self, from: Data(json.utf8))
        let gains = track.matchGains(using: \.sP95)
        XCTAssertEqual(gains.count, 1)
        XCTAssertEqual(try XCTUnwrap(gains[path]), -2, accuracy: 1e-6)
    }

    /// What steadying the tempo did, as the Python writes it, reaches the
    /// Tempo column -- and a manifest from before it reads as not asked.
    func testTheSteadyRecordIsRead() throws {
        func track(_ steady: String) throws -> Manifest.Track {
            let json = """
                {"source": "/src/a.mp3", "name": "a", "folder": "f", "sub_db": 0,
                 "punch_db": 0, "clips_restored": 0, "clip_lift_db": 0, "variants": []
                 \(steady)}
                """
            return try JSONDecoder().decode(Manifest.Track.self, from: Data(json.utf8))
        }
        let warped = try track(#", "steady": {"warped": true, "off_beats": 23, "#
            + #""first_beat_s": 0.29, "pinned": 1358, "before_ms": 247.9, "bpm": 128.64, "#
            + #""after_ms": 8.8, "tags": {"TBPM": "new tempo"}}"#)
        XCTAssertEqual(warped.steady?.warped, true)
        XCTAssertEqual(try XCTUnwrap(warped.steady?.bpm), 128.64, accuracy: 1e-9)
        XCTAssertEqual(try XCTUnwrap(warped.steady?.beforeMS), 247.9, accuracy: 1e-9)
        XCTAssertEqual(try XCTUnwrap(warped.steady?.afterMS), 8.8, accuracy: 1e-9)
        let left = try track(#", "steady": {"warped": false, "#
            + #""reason": "already steady (7 ms off one tempo)", "before_ms": 7.3, "bpm": 126.41}"#)
        XCTAssertEqual(left.steady?.warped, false)
        XCTAssertEqual(left.steady?.reason, "already steady (7 ms off one tempo)")
        XCTAssertNil(try track("").steady)
        XCTAssertNil(try track(", \"steady\": null").steady)
    }

    /// The switch reaches the command, and is on in the disco profile.
    func testTheSteadySwitchReachesTheCommand() {
        func arguments(_ profile: Profile) -> [String] {
            Engine.processArguments(
                folders: [URL(fileURLWithPath: "/music")], profile: profile, limit: 10,
                outputDirectory: URL(fileURLWithPath: "/out"),
                databaseURL: URL(fileURLWithPath: "/db"), format: .mp3,
                compare: false, dryRun: false)
        }
        var profile = Profile()
        XCTAssertFalse(arguments(profile).contains("--steady"))
        profile.steady = true
        XCTAssertTrue(arguments(profile).contains("--steady"))
        XCTAssertEqual(Profile.builtIn["disco-70s"]?.steady, true)
        XCTAssertEqual(Profile.builtIn["eighties"]?.steady, false)
        // A saved preset from before the switch loads with it off.
        let old = try? JSONDecoder().decode(Profile.self, from: Data("{\"declip\": true}".utf8))
        XCTAssertEqual(old?.steady, false)
    }

    // MARK: - A stem mix committed into the Results

    private func track(_ source: String, variants: [(String, String)], stemMix: String = "") throws -> Manifest.Track {
        let list = variants.map { kind, path in
            #"{"kind": "\#(kind)", "label": "\#(kind)", "path": "\#(path)", "seconds": 1, "#
                + #""lufs_i": -14, "s_p95": -10, "true_peak_dbtp": -1}"#
        }.joined(separator: ", ")
        let json = """
            {"source": "\(source)", "name": "n", "folder": "f", "sub_db": 0, "punch_db": 0,
             "clips_restored": 0, "clip_lift_db": 0, "variants": [\(list)] \(stemMix)}
            """
        return try JSONDecoder().decode(Manifest.Track.self, from: Data(json.utf8))
    }

    private func manifest(_ tracks: [Manifest.Track]) -> Manifest {
        Manifest(version: 1, rate: 48000, aligned: true, profile: nil,
                 settings: Profile(), tracks: tracks)
    }

    private static let record = #", "stem_mix": {"drums_db": 2.0, "bass_db": 0.0, "#
        + #""other_db": 0.0, "vocals_db": null, "sub_db": 5.0, "punch_db": 0.0, "#
        + #""air_db": 0.5, "kicks": "drums", "bassline": true, "#
        + #""summary": "stem mix: ...", "choice": "/scratch/x/choice.json"}"#

    /// The stem levels are read, and said short for the Results row.
    func testTheStemMixRecordIsRead() throws {
        let mixed = try track("/s/a.mp3", variants: [], stemMix: Self.record)
        let mix = try XCTUnwrap(mixed.stemMix)
        XCTAssertNil(mix.vocalsDB)
        XCTAssertEqual(mix.levels, "Drums +2.0, Vocals off")
        XCTAssertEqual(mix.choice, "/scratch/x/choice.json")
        XCTAssertNil(try track("/s/a.mp3", variants: []).stemMix)
        XCTAssertNil(try track("/s/a.mp3", variants: [], stemMix: #", "stem_mix": null"#).stemMix)
    }

    /// The mix replaces its track's row, keeps every other row, and keeps
    /// the run's own version as a third side to switch to.
    func testACommittedMixJoinsTheRun() throws {
        let run = manifest([
            try track("/s/a.mp3", variants: [("original", "/o/a A"), ("processed", "/o/a B")]),
            try track("/s/b.mp3", variants: [("original", "/o/b A"), ("processed", "/o/b B")]),
        ])
        let mix = manifest([try track("/s/a.mp3", variants: [("original", "/o/a A"),
                                                             ("processed", "/o/a B stem mix")],
                                      stemMix: Self.record)])
        let merged = Engine.merging(mix, into: run, exists: { _ in true })
        XCTAssertEqual(merged.tracks.map(\.source), ["/s/a.mp3", "/s/b.mp3"])
        XCTAssertNotNil(merged.tracks[0].stemMix)
        XCTAssertEqual(merged.tracks[0].variants.map(\.path), ["/o/a A", "/o/a B stem mix", "/o/a B"])
        XCTAssertEqual(merged.tracks[0].variants[2].kind, Manifest.Variant.earlierKind)
        XCTAssertEqual(merged.tracks[0].variants[2].label, "processed (before stem mix)")
        XCTAssertEqual(merged.tracks[1], run.tracks[1])

        // Committed again: the run's version is carried on, not the first mix.
        let again = manifest([try track("/s/a.mp3", variants: [("original", "/o/a A"),
                                                               ("processed", "/o/a B mix 2")],
                                        stemMix: Self.record)])
        let twice = Engine.merging(again, into: merged, exists: { _ in true })
        XCTAssertEqual(twice.tracks[0].variants.map(\.path), ["/o/a A", "/o/a B mix 2", "/o/a B"])

        // A run's file that has gone is not offered; a track the run did not
        // have is added after the others; no run at all is the mix alone.
        XCTAssertEqual(Engine.merging(mix, into: run, exists: { _ in false })
            .tracks[0].variants.count, 2)
        let other = manifest([try track("/s/c.mp3", variants: [("processed", "/o/c")],
                                        stemMix: Self.record)])
        XCTAssertEqual(Engine.merging(other, into: run, exists: { _ in true }).tracks.map(\.source),
                       ["/s/a.mp3", "/s/b.mp3", "/s/c.mp3"])
        XCTAssertEqual(Engine.merging(mix, into: nil).tracks, mix.tracks)
    }
}
