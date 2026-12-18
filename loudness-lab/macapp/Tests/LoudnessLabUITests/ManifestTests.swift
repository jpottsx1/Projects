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
}
