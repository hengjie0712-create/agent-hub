import CoreGraphics
import Foundation

// MARK: - Pet Preferences

enum PetSkin: String, CaseIterable, Identifiable {
    case nest
    case lens
    case pupil
    case eyes

    var id: String { rawValue }

    var label: String {
        switch self {
        case .nest: return "软栖 NEST（Google 配色）"
        case .lens: return "经典奇点 · 透镜微弧"
        case .pupil: return "经典奇点 · 纯光瞳"
        case .eyes: return "经典奇点 · 柔和萌眼"
        }
    }
}

enum PetSizePreset: String, CaseIterable, Identifiable {
    case compact
    case standard
    case large

    var id: String { rawValue }

    var label: String {
        switch self {
        case .compact: return "紧凑 (56pt)"
        case .standard: return "标准 (72pt)"
        case .large: return "舒展 (92pt)"
        }
    }

    /// Visual span of the #V5-B constellation in points.
    var visualSize: CGFloat {
        switch self {
        case .compact: return 56
        case .standard: return 72
        case .large: return 92
        }
    }

    /// Tight NSPanel square side including outer glow/badge padding.
    var panelSize: CGFloat {
        switch self {
        case .compact: return 86
        case .standard: return 104
        case .large: return 126
        }
    }
}

enum PetDockEdge: String, CaseIterable, Identifiable {
    case none
    case right
    case left

    var id: String { rawValue }

    var label: String {
        switch self {
        case .none: return "自由停放"
        case .right: return "右侧边缘自动隐藏"
        case .left: return "左侧边缘自动隐藏"
        }
    }
}

enum PetNotificationChannel: String, CaseIterable, Identifiable {
    case petBubbleOnly
    case systemBannerOnly
    case both

    var id: String { rawValue }

    var label: String {
        switch self {
        case .petBubbleOnly: return "桌宠气泡优先（推荐）"
        case .systemBannerOnly: return "仅系统通知横幅"
        case .both: return "桌宠气泡 + 系统通知"
        }
    }
}

// MARK: - Pet Runtime State & Bubble Models

enum PetBaseState: Equatable {
    case idle
    case active(Int)
    case alertYellow(Int)
    case alertRed(Int)

    var isAlert: Bool {
        switch self {
        case .alertYellow, .alertRed: return true
        default: return false
        }
    }

    var isRedAlert: Bool {
        if case .alertRed = self { return true }
        return false
    }

    var isActive: Bool {
        if case .active = self { return true }
        return false
    }
}

enum PetBubbleKind: Equatable {
    case watchdogAlert(
        convId: String,
        title: String,
        projectName: String,
        level: String,
        tokens: Int,
        reason: String,
        handoffReady: Bool,
        handoffPrompt: String?,
        alertAt: String,
        extraRedCount: Int
    )
    case runFinished(
        runId: String,
        title: String,
        agents: [String],
        succeeded: Bool,
        summary: String
    )
    case proactiveInsight(
        insightId: String,
        category: String,
        title: String,
        body: String,
        suggestedPrompt: String
    )
    case companionReply(
        threadId: String,
        title: String,
        preview: String,
        agentName: String,
        isBackground: Bool
    )
}

struct PetBubbleItem: Equatable, Identifiable {
    let id: String
    let kind: PetBubbleKind
    let createdAt: Date
    let autoHideSeconds: TimeInterval

    var isRedAlert: Bool {
        if case .watchdogAlert(_, _, _, let level, _, _, _, _, _, _) = kind {
            return level == "red"
        }
        return false
    }
}

// MARK: - SSE Event DTOs

/// SSE `watchdog_alert` payload from `hub/watchdog.py` (uses `prompt` rather than `handoff_prompt`).
struct HubWatchdogAlertEventDTO: Decodable {
    let conversation_id: String
    let title: String?
    let project_id: String?
    let project_name: String?
    let alert_level: String?
    let context_tokens: Int?
    let reasons: [String]?
    let handoff_ready: Bool?
    let handoff_path: String?
    let prompt: String?
    let last_alert_at: String?
}

/// SSE `run_update` payload from `hub/orchestrator.py`.
struct HubRunUpdateEventDTO: Decodable {
    let id: String?
    let run_id: String?
    let status: String?
    let title: String?
    let agents: [String]?
    let kind: String?

    var resolvedId: String { id ?? run_id ?? "" }
}

// MARK: - Exact #V5-B Geometry (ported verbatim from packaging/make-icon.swift)

struct PetSatelliteSpec {
    let key: String
    let agentId: String
    let displayName: String
    let cx: CGFloat
    let cy: CGFloat
    let r: CGFloat
    let g1: UInt32
    let g2: UInt32
    let dotCount: Int
}

struct PetArmGeometry {
    let spec: PetSatelliteSpec
    let pts: [CGPoint]
    let sVals: [CGFloat]
    let sVisStart: CGFloat
    let sVisEnd: CGFloat
    let sSolidEnd: CGFloat
    let sDotStart: CGFloat
    let solidPoly: [CGPoint]
    let midHex: UInt32
    let dotRadii: [CGFloat]
}

enum PetGeometry {
    static let svgTileMin: CGFloat = 140.0
    static let svgTileSize: CGFloat = 744.0
    static let svgCX: CGFloat = 512.0
    static let svgCY: CGFloat = 512.0
    static let svgCoreR: CGFloat = 95.0
    static let svgRingR: CGFloat = 105.0
    static let svgRingSW: CGFloat = 20.0
    static let svgCoreOuterR: CGFloat = svgRingR + svgRingSW * 0.5 // 115.0
    static let coreArmHex: UInt32 = 0x4B6488
    static let coreFillHex: UInt32 = 0x0B0E14

    static let spectrumColors: [(UInt32, CGFloat)] = [
        (0x329F85, 0.0),
        (0xF8B435, 0.25),
        (0xFE6A3E, 0.50),
        (0x4290F7, 0.75),
        (0x3C96E1, 1.0),
    ]

    static let satellites: [PetSatelliteSpec] = [
        PetSatelliteSpec(key: "azure",   agentId: "antigravity", displayName: "Antigravity", cx: 637, cy: 273, r: 46, g1: 0x3C96E1, g2: 0x4290F7, dotCount: 4),
        PetSatelliteSpec(key: "sky",     agentId: "codex",       displayName: "Codex",       cx: 764, cy: 402, r: 26, g1: 0x38B6F6, g2: 0x647AF8, dotCount: 4),
        PetSatelliteSpec(key: "gold",    agentId: "claude",      displayName: "Claude",      cx: 646, cy: 749, r: 40, g1: 0xF9C449, g2: 0xF79432, dotCount: 4),
        PetSatelliteSpec(key: "rose",    agentId: "zcode",       displayName: "ZCode",       cx: 399, cy: 729, r: 26, g1: 0xFE6A3E, g2: 0xE34A4F, dotCount: 3),
        PetSatelliteSpec(key: "emerald", agentId: "workbuddy",   displayName: "WorkBuddy",   cx: 264, cy: 626, r: 36, g1: 0x4FB271, g2: 0x2E9B87, dotCount: 4),
        PetSatelliteSpec(key: "coral",   agentId: "minimax",     displayName: "MiniMax",     cx: 389, cy: 320, r: 28, g1: 0xF8B435, g2: 0xFE6A3E, dotCount: 3),
    ]

    static func lerpHex(_ c1: UInt32, _ c2: UInt32, _ t: CGFloat) -> UInt32 {
        let clamped = max(0, min(1, t))
        let r1 = CGFloat((c1 >> 16) & 0xFF), g1 = CGFloat((c1 >> 8) & 0xFF), b1 = CGFloat(c1 & 0xFF)
        let r2 = CGFloat((c2 >> 16) & 0xFF), g2 = CGFloat((c2 >> 8) & 0xFF), b2 = CGFloat(c2 & 0xFF)
        let r = UInt32((r1 + (r2 - r1) * clamped).rounded())
        let g = UInt32((g1 + (g2 - g1) * clamped).rounded())
        let b = UInt32((b1 + (b2 - b1) * clamped).rounded())
        return (r << 16) | (g << 8) | b
    }

    static func svgPolar(_ r: CGFloat, _ theta: CGFloat) -> CGPoint {
        CGPoint(x: svgCX + r * cos(theta), y: svgCY + r * sin(theta))
    }

    static func evalBezier(_ p0: CGPoint, _ p1: CGPoint, _ p2: CGPoint, _ p3: CGPoint, _ t: CGFloat) -> CGPoint {
        let mt = 1.0 - t
        let mt2 = mt * mt, mt3 = mt2 * mt
        let t2 = t * t, t3 = t2 * t
        return CGPoint(
            x: mt3 * p0.x + 3 * mt2 * t * p1.x + 3 * mt * t2 * p2.x + t3 * p3.x,
            y: mt3 * p0.y + 3 * mt2 * t * p1.y + 3 * mt * t2 * p2.y + t3 * p3.y
        )
    }

    static func sampleBezier(_ p0: CGPoint, _ p1: CGPoint, _ p2: CGPoint, _ p3: CGPoint, samples: Int = 80) -> ([CGPoint], [CGFloat], CGFloat) {
        let pts = (0...samples).map { evalBezier(p0, p1, p2, p3, CGFloat($0) / CGFloat(samples)) }
        var cum: [CGFloat] = [0]
        cum.reserveCapacity(pts.count)
        for i in 1..<pts.count {
            cum.append(cum[i - 1] + hypot(pts[i].x - pts[i - 1].x, pts[i].y - pts[i - 1].y))
        }
        let total = max(0.0001, cum.last ?? 1.0)
        return (pts, cum.map { $0 / total }, total)
    }

    static func pointAtS(_ pts: [CGPoint], _ sVals: [CGFloat], _ targetS: CGFloat) -> CGPoint {
        if targetS <= 0 { return pts[0] }
        if targetS >= 1 { return pts[pts.count - 1] }
        for i in 1..<sVals.count {
            if sVals[i] >= targetS {
                let denom = max(0.00001, sVals[i] - sVals[i - 1])
                let u = (targetS - sVals[i - 1]) / denom
                return CGPoint(
                    x: pts[i - 1].x + u * (pts[i].x - pts[i - 1].x),
                    y: pts[i - 1].y + u * (pts[i].y - pts[i - 1].y)
                )
            }
        }
        return pts[pts.count - 1]
    }

    static func subPolyline(_ pts: [CGPoint], _ sVals: [CGFloat], _ sStart: CGFloat, _ sEnd: CGFloat) -> [CGPoint] {
        var out = [pointAtS(pts, sVals, sStart)]
        for (p, s) in zip(pts, sVals) where s > sStart && s < sEnd {
            out.append(p)
        }
        out.append(pointAtS(pts, sVals, sEnd))
        return out
    }

    static let arms: [PetArmGeometry] = satellites.map { sp in
        let dx = sp.cx - svgCX
        let dy = sp.cy - svgCY
        let rDist = hypot(dx, dy)
        let theta = atan2(dy, dx)
        let r0: CGFloat = 100.0
        let p0 = svgPolar(r0, theta - 40.0 * .pi / 180.0)
        let p1 = svgPolar(r0 + 0.42 * (rDist - r0), theta - 33.0 * .pi / 180.0)
        let p2 = svgPolar(r0 + 0.78 * (rDist - r0), theta - 11.0 * .pi / 180.0)
        let p3 = CGPoint(x: sp.cx, y: sp.cy)

        let (pts, sVals, totalLen) = sampleBezier(p0, p1, p2, p3, samples: 80)

        var sVisStart: CGFloat = 0.0
        for (p, s) in zip(pts, sVals) {
            if hypot(p.x - svgCX, p.y - svgCY) >= svgCoreOuterR + 2.0 {
                sVisStart = s
                break
            }
        }
        var sVisEnd: CGFloat = 1.0
        for (p, s) in zip(pts.reversed(), sVals.reversed()) {
            if hypot(p.x - sp.cx, p.y - sp.cy) >= sp.r + 18.0 {
                sVisEnd = s
                break
            }
        }

        let sSolidEnd = sVisStart + 0.34 * (sVisEnd - sVisStart)
        let solidPoly = subPolyline(pts, sVals, 0.0, sSolidEnd)
        let midHex = lerpHex(coreArmHex, sp.g2, 0.56)
        let sDotStart = sSolidEnd + (18.0 / totalLen)
        let dotRadii: [CGFloat] = sp.dotCount == 4 ? [6.2, 5.4, 4.6, 3.8] : [6.0, 5.0, 4.0]
        return PetArmGeometry(
            spec: sp,
            pts: pts,
            sVals: sVals,
            sVisStart: sVisStart,
            sVisEnd: sVisEnd,
            sSolidEnd: sSolidEnd,
            sDotStart: sDotStart,
            solidPoly: solidPoly,
            midHex: midHex,
            dotRadii: dotRadii
        )
    }
}
