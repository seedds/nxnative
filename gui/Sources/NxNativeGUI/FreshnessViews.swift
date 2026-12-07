import NxNativeCore
import SwiftUI

/// A library card's corner badge for an app that is behind the checkout; none for an app that is current or has no stamps.
struct FreshnessBadge: View {
    let freshness: AppFreshness
    private let text: String
    private let urgent: Bool

    init?(_ freshness: AppFreshness) {
        switch freshness {
        case .shadersStale:
            text = "Rebuild"; urgent = true
        case .behind(let n):
            text = "\(n) behind"; urgent = false
        case .differentCommit:
            text = "Update"; urgent = false
        case .notInHistory:
            text = "Other branch"; urgent = false
        case .current, .unknown:
            return nil
        }
        self.freshness = freshness
    }

    var body: some View {
        Text(text)
            .font(.caption2.weight(.semibold))
            .foregroundStyle(urgent ? .white : .secondary)
            .padding(.horizontal, 6)
            .padding(.vertical, 2)
            .background(urgent ? Color.orange : Color.secondary.opacity(0.16), in: Capsule())
            .help(freshness.summary)
    }
}

/// The detail view's line saying how the app compares with the checkout.
struct FreshnessLine: View {
    let freshness: AppFreshness

    var body: some View {
        HStack(spacing: 6) {
            Image(systemName: icon)
                .foregroundStyle(color)
            Text(freshness.summary)
                .font(.caption)
                .foregroundStyle(.secondary)
        }
    }

    private var icon: String {
        switch freshness {
        case .current: return "checkmark.circle.fill"
        case .shadersStale: return "exclamationmark.triangle.fill"
        case .behind, .differentCommit, .notInHistory: return "clock.arrow.circlepath"
        case .unknown: return "questionmark.circle"
        }
    }

    private var color: Color {
        switch freshness {
        case .current: return .green
        case .shadersStale: return .orange
        case .behind, .differentCommit, .notInHistory, .unknown: return .secondary
        }
    }
}
