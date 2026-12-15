import SwiftUI
import AppKit

/// Colours a host app can give the embedded interface so it matches the
/// host's own theme. DiscoTags sets these from its Club Dark theme.
///
/// Every colour is optional, and one left nil is the system colour this view
/// always used — so the standalone app, which sets none, looks exactly as it
/// did. Set with `.environment(\.loudnessLabAppearance, ...)` on the view.
public struct LoudnessLabAppearance: Sendable {
    /// The accent: selected chips, highlighted queue rows, playheads.
    public var accent: Color?
    /// The pane's own background (the system window background otherwise).
    public var surface: Color?
    /// Raised cards (the system control background otherwise).
    public var card: Color?
    /// Wells that hold a waveform or an editor (the system text background
    /// otherwise).
    public var well: Color?

    public init(accent: Color? = nil, surface: Color? = nil, card: Color? = nil, well: Color? = nil) {
        self.accent = accent
        self.surface = surface
        self.card = card
        self.well = well
    }

    var accentColor: Color { accent ?? .accentColor }
    var surfaceColor: Color { surface ?? Color(nsColor: .windowBackgroundColor) }
    var cardColor: Color { card ?? Color(nsColor: .controlBackgroundColor) }
    var wellColor: Color { well ?? Color(nsColor: .textBackgroundColor) }
}

private struct LoudnessLabAppearanceKey: EnvironmentKey {
    static let defaultValue = LoudnessLabAppearance()
}

extension EnvironmentValues {
    /// The host's colours for the embedded interface; see `LoudnessLabAppearance`.
    public var loudnessLabAppearance: LoudnessLabAppearance {
        get { self[LoudnessLabAppearanceKey.self] }
        set { self[LoudnessLabAppearanceKey.self] = newValue }
    }
}
