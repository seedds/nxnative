// The Play window's leading ornament: Play (Pause while the game runs) and Settings, always present and always tappable.
// Gaze expansion is a system hover effect: the app is never told where the person looks, so nothing here reads hover state.
// The tray lays out icon plus label at full width; while no one looks at it, a clip shows only the icon column next to the window,
// and the labels are transparent. Looking at any part of the tray activates the whole group, which widens the clip and fades the labels in.
import SwiftUI

struct ModeOrnament: View {
    @Bindable var model: PlayerModel
    @Environment(\.openWindow) private var openWindow
    // Accessibility identifiers are idPrefix + "mode.play" / "mode.settings". The simulator harness puts a second copy in the window with its own prefix.
    var idPrefix = ""
    @Namespace private var hoverSpace

    // The tray's padding plus a button's height: the collapsed tray is a pill exactly one button wide, and its corners are concentric with the
    // buttons' (outer radius = button radius + padding), so the glass, the highlight and the tray all curve together.
    static let pad: CGFloat = 6
    static let button: CGFloat = 52
    static let iconColumn: CGFloat = button + 2 * pad
    static let radius: CGFloat = button / 2 + pad

    var body: some View {
        let group = HoverEffectGroup(hoverSpace)
        VStack(alignment: .trailing, spacing: 6) {
            // One button that toggles: it names what a click does, so it reads Pause while the game runs and Play while paused. Settings stays as it is.
            ModeButton(title: model.userPaused ? "Play" : "Pause", systemImage: model.userPaused ? "play.fill" : "pause.fill", selected: model.mode == .play, group: group, id: idPrefix + "mode.play") {
                Engine.log("ornament: \(model.userPaused ? "Play" : "Pause")")
                model.togglePause()
            }
            ModeButton(title: "Settings", systemImage: "gearshape.fill", selected: model.mode == .settings, group: group, id: idPrefix + "mode.settings") {
                Engine.log("ornament: Settings")
                openWindow(id: SceneID.settings)   // a single Window: opening it again brings the open one forward
            }
        }
        .fixedSize()
        .padding(Self.pad)
        .glassBackgroundEffect(in: RoundedRectangle(cornerRadius: Self.radius, style: .continuous))
        .hoverEffect(in: group) { effect, isActive, proxy in
            effect.clipShape(RoundedRectangle(cornerRadius: Self.radius, style: .continuous)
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
                    .frame(width: ModeOrnament.button, height: ModeOrnament.button)   // centred in the circle the collapsed tray shows
            }
            .padding(.leading, 16)
            .frame(maxWidth: .infinity, alignment: .trailing)
            .frame(height: ModeOrnament.button)
            // The selection fill follows the tray: a circle round the icon while collapsed, the full capsule once the group is active. Filling the
            // whole capsule and leaving it to the tray's clip cut it off square at the clip's edge, with no padding, so it ran out to the glass's rim.
            .background {
                if selected {
                    Capsule().fill(.tint)
                        .hoverEffect(in: group) { effect, isActive, proxy in
                            effect.clipShape(Capsule().size(width: isActive ? proxy.size.width : ModeOrnament.button, height: proxy.size.height, anchor: .trailing))
                        }
                }
            }
            .contentShape(.hoverEffect, Capsule())
        }
        .buttonStyle(.plain)
        .hoverEffect(.highlight)
        .accessibilityLabel(title)
        .accessibilityIdentifier(id)
        .accessibilityAddTraits(selected ? .isSelected : [])
    }
}

// Fixed measurements of the Play window, in points.
enum PlayLayout {
    // The depth of the Play window's content, flat and curved alike (DmVisionApp.swift PlayWindow). The curved screen's edges come forward by at
    // most this much, so the window's bounds never change when the curve turns on or the curvature moves, and nothing stands outside them.
    // 200 pt is about 15 cm (1 m is about 1360 pt). At full curvature that is a wrap of 74 degrees from edge to edge on a window 1280 pt wide, 100 degrees
    // (the geometry's limit) on one 640 pt wide, 46 degrees on one 2000 pt wide. The window's content box is this deep and the curve's centre is on the
    // glass at its back.
    static let sceneDepth: CGFloat = 200
    // The space between the tray and the screen's left edge: the trailing padding on the ornament (DmVisionApp.swift PlayWindow). 14 pt looks
    // deliberate without crowding the window; the 32 pt it replaces left the flat tray a little too far out. Any system spacing visionOS adds
    // round a leading ornament comes on top of it. Curved, the tray follows the curved screen's left edge (trayFollow), so the gap stays this.
    static let trayGap: CGFloat = 14
    // visionOS floats an ornament a little in front of the place it is attached to, flat and curved alike, so the tray stood forward of the picture
    // (the glass, the back of the content box: the flat view and the curve's centre are both there). Apple does not document how far; this is an
    // estimate, taken off the content in z. Raise it if the tray still stands forward of the picture on the headset, lower it if it sinks behind.
    static let trayStandoff: CGFloat = 20

    // How far the curved screen's left edge moves from where it is flat, in points: dx to the right (inwards), dz forwards (toward the person).
    // The tray moves by the same amount, so it stays trayGap from that edge at every curvature instead of being overlapped by it. dx moves the
    // ornament's attachment anchor, not its content: an .offset(x:) pushes the content out of the ornament's own frame, which clips it, and cut the
    // tray's right side off in a straight line at the window's left edge. dz offsets the content (see trayStandoff).
    // The maths is the mesh's own (curve_geom.c): the picture keeps its width W along the arc, so at arc A (dm_curve_arc_for_amount, limited by the
    // depth as in CurvedScreenEntity.update) the radius is R = W / A and the left edge, dm_curve_map at u = 0, is at x = -R sin(A/2),
    // z = R (1 - cos(A/2)). Flat it is at x = -W/2, z = 0, so dx = W/2 - R sin(A/2) and dz = R (1 - cos(A/2)), the edge depth dm_curve_depth_mm.
    // Translation only: the tray keeps facing the person rather than turning with the edge's tangent.
    static func trayFollow(windowWidth: CGFloat, windowHeight: CGFloat, aspect: Double, amount: Double,
                           metrics: PhysicalMetricsConverter) -> (dx: CGFloat, dz: CGFloat) {
        guard windowWidth > 0, windowHeight > 0 else { return (0, 0) }
        let mmPerPoint = Float(metrics.convert(1, to: .meters)) * 1000   // points to the millimetres curve_geom.c works in
        let a = aspect > 0.2 ? Float(aspect) : 16 / 9
        // As CurvedScreenEntity.update: the picture fits the window, and the slider's 1 is the strongest wrap PlayLayout.sceneDepth allows.
        let width = min(Float(windowWidth), Float(windowHeight) * a) * mmPerPoint
        let fitted = min(max(Float(amount), 0), 1) * dm_curve_amount_within(width, Float(sceneDepth) * mmPerPoint)
        let edge = dm_curve_map(0, 0.5, width, width / a, dm_curve_radius_for(width, fitted))
        return (CGFloat((edge.x + width / 2) / mmPerPoint), CGFloat(edge.z / mmPerPoint))
    }
}
