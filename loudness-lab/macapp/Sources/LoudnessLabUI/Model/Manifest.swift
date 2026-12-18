import Foundation
import LoudnessKit

/// What `loudness-lab subbass` writes beside the audio it renders.
///
/// The player reads this rather than scanning a folder, for one reason: the
/// manifest is where the tool states that a track's versions came out of a
/// single decode and are therefore sample-aligned. A folder of files makes
/// no such promise.
struct Manifest: Codable {
    let version: Int
    let rate: Int
    let aligned: Bool
    let profile: String?
    let settings: Profile
    /// `var` so a stem mix committed later can join the run's results.
    var tracks: [Track]

    struct Track: Codable, Identifiable, Equatable {
        let source: String
        let name: String
        let folder: String
        let subDB: Double
        let punchDB: Double
        /// Nil for a manifest written before this was added -- an older
        /// run genuinely has no air figure to show, not a zero one.
        let airDB: Double?
        /// The 200-400 Hz change the mud cut made (negative), and why a
        /// track got none. Nil in a manifest from before the cut existed.
        let mudDB: Double?
        let mudNote: String?
        /// The 63-160 Hz lift the body stage made, and why a track got
        /// none. Nil in a manifest from before the stage existed.
        let bodyDB: Double?
        let bodyNote: String?
        let clipsRestored: Int
        let clipLiftDB: Double
        /// `var` so a stem mix can keep the run's earlier version of the
        /// track as a third side to compare against.
        var variants: [Variant]
        /// What the sub was asked for (the track's shortfall against the
        /// reference, capped) and why it got what it got. Nil in a
        /// manifest written before these were added.
        let subAskedDB: Double?
        let subNote: String?
        /// dB the limiter took off the tallest peak, 0 where it did not run.
        let limitDB: Double?
        /// What the levelling did: the level on `levelEstimator` ("lufs_i"
        /// or "s_p95") going in and coming out, the target, and the gain.
        /// For an A/B pair, the B's. Nil where nothing was levelled -- a dry
        /// run, or a manifest from before these were written.
        let levelEstimator: String?
        let levelTarget: Double?
        let levelBefore: Double?
        let levelAfter: Double?
        let gainDB: Double?
        /// What steadying the tempo did, the first stage: warped onto one
        /// tempo, or why not. Nil where it was not asked for, and in a
        /// manifest from before it existed.
        let steady: Steady?
        /// The levels chosen by ear where this track is a stem mix; nil for
        /// an ordinary run's track, and in a manifest from before it existed.
        let stemMix: StemMixRecord?

        var id: String { source }

        /// How far the levelled track ended under its target, where it
        /// ended more than a tenth of a dB under: the peaks stopped it.
        var shortOfTarget: Double? {
            guard let levelTarget, let levelAfter, levelTarget - levelAfter > 0.1 else { return nil }
            return levelTarget - levelAfter
        }

        enum CodingKeys: String, CodingKey {
            case source, name, folder, variants
            case subDB = "sub_db"
            case punchDB = "punch_db"
            case airDB = "air_db"
            case mudDB = "mud_db"
            case mudNote = "mud_note"
            case bodyDB = "body_db"
            case bodyNote = "body_note"
            case clipsRestored = "clips_restored"
            case clipLiftDB = "clip_lift_db"
            case subAskedDB = "sub_asked_db"
            case subNote = "sub_note"
            case limitDB = "limit_db"
            case levelEstimator = "level_estimator"
            case levelTarget = "level_target"
            case levelBefore = "level_before"
            case levelAfter = "level_after"
            case gainDB = "gain_db"
            case steady
            case stemMix = "stem_mix"
        }
    }

    struct Steady: Codable, Equatable {
        let warped: Bool
        let reason: String?
        let bpm: Double?
        /// The kicks' distance off one steady tempo, median ms, before and
        /// after the warp.
        let beforeMS: Double?
        let afterMS: Double?

        enum CodingKeys: String, CodingKey {
            case warped, reason, bpm
            case beforeMS = "before_ms"
            case afterMS = "after_ms"
        }
    }

    /// What a stem mix was committed at (`stemmix.record`): each stem's
    /// level, nil where its fader was off; Bass, Punch and Air; where the
    /// kicks were found; the sentence the Python wrote; and the choice file,
    /// which Save Finished hands back to write the same mix.
    struct StemMixRecord: Codable, Equatable {
        let drumsDB: Double?
        let bassDB: Double?
        let otherDB: Double?
        let vocalsDB: Double?
        let subDB: Double
        let punchDB: Double
        let airDB: Double
        let kicks: String
        let bassline: Bool
        let summary: String
        let choice: String?

        enum CodingKeys: String, CodingKey {
            case drumsDB = "drums_db", bassDB = "bass_db", otherDB = "other_db"
            case vocalsDB = "vocals_db", subDB = "sub_db", punchDB = "punch_db"
            case airDB = "air_db", kicks, bassline, summary, choice
        }

        /// The stems moved from 0 dB, short: "Vocals off, Drums +2.0".
        /// "All stems 0 dB" when none were.
        var levels: String {
            let moved: [String] = [("Drums", drumsDB), ("Bass gtr", bassDB),
                                   ("Melody", otherDB), ("Vocals", vocalsDB)]
                .compactMap { name, db in
                    guard let db else { return "\(name) off" }
                    return abs(db) < 0.05 ? nil : String(format: "%@ %+.1f", name, db)
                }
            return moved.isEmpty ? "All stems 0 dB" : moved.joined(separator: ", ")
        }
    }

    struct Variant: Codable, Identifiable, Equatable {
        let kind: String
        let label: String
        let path: String
        let seconds: Double
        let lufsI: Double?
        let sP95: Double?
        let truePeakDBTP: Double?

        var id: String { path }
        var url: URL { URL(fileURLWithPath: path) }

        /// The run's own version of a track, kept beside a stem mix
        /// committed over it (`Engine.merging`).
        static let earlierKind = "earlier"

        enum CodingKeys: String, CodingKey {
            case kind, label, path, seconds
            case lufsI = "lufs_i"
            case sP95 = "s_p95"
            case truePeakDBTP = "true_peak_dbtp"
        }
    }

    static func read(_ url: URL) throws -> Manifest {
        try JSONDecoder().decode(Manifest.self, from: Data(contentsOf: url))
    }
}

extension Manifest.Track {
    /// Per-version gain that brings every version to the quietest of them.
    ///
    /// Downwards only, and on the same estimator the tool levels on. Matching
    /// upwards would risk clipping the thing you are auditioning, and not
    /// matching at all would mean the louder version wins on loudness alone --
    /// which it reliably does, whatever else is true of it.
    ///
    /// Two versions on one path keep the larger cut rather than trapping. The
    /// tool once wrote a dotted name's A and B to the same file ("Pt. 1" made
    /// both "...Pt.mp3"), and `uniqueKeysWithValues` on that manifest took
    /// DiscoTags down the moment the track was opened (2026-10-12).
    func matchGains(using estimator: KeyPath<Manifest.Variant, Double?>) -> [String: Float] {
        let levels = variants.compactMap { $0[keyPath: estimator] }
        guard levels.count == variants.count, let quietest = levels.min() else {
            return Dictionary(variants.map { ($0.id, Float(0)) }, uniquingKeysWith: min)
        }
        return Dictionary(variants.map {
            ($0.id, Float(quietest - ($0[keyPath: estimator] ?? quietest)))
        }, uniquingKeysWith: min)
    }
}
