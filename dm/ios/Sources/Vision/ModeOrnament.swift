// The Play window's leading ornament: Play and Settings, always present and always tappable.
// Gaze expansion is a system hover effect: the app is never told where the person looks, so nothing here reads hover state.
// The tray lays out icon plus label at full width; while no one looks at it, a clip shows only the icon column next to the window,
// and the labels are transparent. Looking at any part of the tray activates the whole group, which widens the clip and fades the labels in.
import SwiftUI

struct ModeOrnament: View {
    @Bindable var model: PlayerModel
    @Environment(\.openWindow) private var openWindow
    @Environment(\.dismissWindow) private var dismissWindow
    // Accessibility identifiers are idPrefix + "mode.play" / "mode.settings". The simulator harness puts a second copy in the window with its own prefix.
    var idPrefix = ""
    @Namespace private var hoverSpace

    static let iconColumn: CGFloat = 64

    var body: some View {
        let group = HoverEffectGroup(hoverSpace)
        VStack(alignment: .trailing, spacing: 6) {
            ModeButton(title: "Play", systemImage: "play.fill", selected: model.mode == .play, group: group, id: idPrefix + "mode.play") {
                Engine.log("ornament: Play")
                model.settingsClosed()
                dismissWindow(id: SceneID.settings)
            }
            ModeButton(title: "Settings", systemImage: "gearshape.fill", selected: model.mode == .settings, group: group, id: idPrefix + "mode.settings") {
                Engine.log("ornament: Settings")
                openWindow(id: SceneID.settings)   // a single Window: opening it again brings the open one forward
            }
        }
        .fixedSize()
        .padding(6)
        .glassBackgroundEffect(in: RoundedRectangle(cornerRadius: 26, style: .continuous))
        .hoverEffect(in: group) { effect, isActive, proxy in
            effect.clipShape(RoundedRectangle(cornerRadius: 26, style: .continuous)
                .size(width: isActive ? proxy.size.width : Self.iconColumn, height: proxy.size.height, anchor: .trailing))
        }
        .hoverEffectGroup(group)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier(idPrefix + "mode.tray")
    }
}

private struct ModeButton: View {
    let title: String
    let systemImage: String
    let selected: Bool
    let group: HoverEffectGroup
    let id: String
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            HStack(spacing: 10) {
                Text(title)
                    .font(.headline)
                    .lineLimit(1)
                    .fixedSize()
                    .hoverEffect(in: group) { effect, isActive, _ in effect.opacity(isActive ? 1 : 0) }
                Image(systemName: systemImage)
                    .font(.title2)
                    .frame(width: 32, height: 32)
            }
            .padding(.leading, 16)
            .padding(.trailing, 4)
            .frame(maxWidth: .infinity, alignment: .trailing)
            .frame(height: 52)
            .background(selected ? AnyShapeStyle(.tint) : AnyShapeStyle(.clear), in: Capsule())
            .contentShape(.hoverEffect, Capsule())
        }
        .buttonStyle(.plain)
        .hoverEffect(.highlight)
        .accessibilityLabel(title)
        .accessibilityIdentifier(id)
        .accessibilityAddTraits(selected ? .isSelected : [])
    }
}

// Fixed measurements of the Play window, in points. None of them depends on the curve, the curvature or the mode.
enum PlayLayout {
    // The depth of the Play window's content, flat and curved alike (DmVisionApp.swift PlayWindow). The curved screen's edges come forward by at
    // most this much, so the window's bounds never change when the curve turns on or the curvature moves, and nothing stands outside them.
    // 200 pt is about 15 cm (1 m is about 1360 pt). At full curvature that is a wrap of 74 degrees from edge to edge on a window 1280 pt wide, 100 degrees
    // (the geometry's limit) on one 640 pt wide, 46 degrees on one 2000 pt wide. The window's content box is this deep and the curve's centre is on the
    // glass at its back.
    static let sceneDepth: CGFloat = 200
    // The space between the tray and the window's left edge. The curved screen's forward edge, seen from a metre or two away, appears a little
    // outside the window's edge; this keeps it off the tray. Constant, so the tray never moves with the curvature.
    static let trayGap: CGFloat = 32
}
