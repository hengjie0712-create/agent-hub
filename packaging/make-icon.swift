import AppKit

// Renders the Agent Hub "#V5-B" (Antigravity-palette flat 2D singularity + hybrid solid-to-dot
// spiral arms + 6 smooth-gradient orbital spheres) macOS app icon at every size iconutil requires.
// Usage: swift packaging/make-icon.swift <output.iconset directory>
let arguments = CommandLine.arguments
guard arguments.count > 1 else {
    print("usage: swift packaging/make-icon.swift <output.iconset>")
    exit(1)
}
let directory = arguments[1]
try? FileManager.default.createDirectory(atPath: directory, withIntermediateDirectories: true)

/// Apple-style continuous superellipse squircle path (n = 5.0).
func squirclePath(in rect: NSRect) -> NSBezierPath {
    let path = NSBezierPath()
    let cx = rect.midX
    let cy = rect.midY
    let rx = rect.width * 0.5
    let ry = rect.height * 0.5
    let n: CGFloat = 5.0
    let invN = 2.0 / n
    let steps = 180
    for i in 0...steps {
        let theta = CGFloat(i) * (2.0 * .pi / CGFloat(steps))
        let ct = cos(theta)
        let st = sin(theta)
        let x = cx + (ct >= 0 ? 1 : -1) * pow(abs(ct), invN) * rx
        let y = cy + (st >= 0 ? 1 : -1) * pow(abs(st), invN) * ry
        if i == 0 {
            path.move(to: NSPoint(x: x, y: y))
        } else {
            path.line(to: NSPoint(x: x, y: y))
        }
    }
    path.close()
    return path
}

func rgb(_ hex: UInt32, alpha: CGFloat = 1.0) -> NSColor {
    NSColor(
        red: CGFloat((hex >> 16) & 0xFF) / 255.0,
        green: CGFloat((hex >> 8) & 0xFF) / 255.0,
        blue: CGFloat(hex & 0xFF) / 255.0,
        alpha: alpha
    )
}

func lerpHex(_ c1: UInt32, _ c2: UInt32, _ t: CGFloat) -> UInt32 {
    let clamped = max(0, min(1, t))
    let r1 = CGFloat((c1 >> 16) & 0xFF), g1 = CGFloat((c1 >> 8) & 0xFF), b1 = CGFloat(c1 & 0xFF)
    let r2 = CGFloat((c2 >> 16) & 0xFF), g2 = CGFloat((c2 >> 8) & 0xFF), b2 = CGFloat(c2 & 0xFF)
    let r = UInt32((r1 + (r2 - r1) * clamped).rounded())
    let g = UInt32((g1 + (g2 - g1) * clamped).rounded())
    let b = UInt32((b1 + (b2 - b1) * clamped).rounded())
    return (r << 16) | (g << 8) | b
}

func cgGradient(colors: [(UInt32, CGFloat)], locations: [CGFloat]) -> CGGradient? {
    let cgColors = colors.map { rgb($0.0, alpha: $0.1).cgColor } as CFArray
    return CGGradient(colorsSpace: CGColorSpaceCreateDeviceRGB(), colors: cgColors, locations: locations)
}

struct SphereSpec {
    let cx: CGFloat
    let cy: CGFloat
    let r: CGFloat
    let g1: UInt32
    let g2: UInt32
    let dotCount: Int
}

// Exact SVG coordinate space (squircle occupies [140, 884] x [140, 884], center = (512, 512), y down).
let svgTileMin: CGFloat = 140.0
let svgTileSize: CGFloat = 744.0
let svgCX: CGFloat = 512.0
let svgCY: CGFloat = 512.0
let svgCoreR: CGFloat = 95.0
let svgRingR: CGFloat = 105.0
let svgRingSW: CGFloat = 20.0
let svgCoreOuterR: CGFloat = svgRingR + svgRingSW * 0.5 // 115.0

// Exact #V5-B Antigravity-sampled palette and outward orbital layout.
let spheres: [SphereSpec] = [
    SphereSpec(cx: 637, cy: 273, r: 46, g1: 0x3C96E1, g2: 0x4290F7, dotCount: 4), // azure
    SphereSpec(cx: 764, cy: 402, r: 26, g1: 0x38B6F6, g2: 0x647AF8, dotCount: 4), // sky
    SphereSpec(cx: 646, cy: 749, r: 40, g1: 0xF9C449, g2: 0xF79432, dotCount: 4), // gold
    SphereSpec(cx: 399, cy: 729, r: 26, g1: 0xFE6A3E, g2: 0xE34A4F, dotCount: 3), // rose
    SphereSpec(cx: 264, cy: 626, r: 36, g1: 0x4FB271, g2: 0x2E9B87, dotCount: 4), // emerald
    SphereSpec(cx: 389, cy: 320, r: 28, g1: 0xF8B435, g2: 0xFE6A3E, dotCount: 3), // coral
]

func svgPolar(_ r: CGFloat, _ theta: CGFloat) -> CGPoint {
    CGPoint(x: svgCX + r * cos(theta), y: svgCY + r * sin(theta))
}

func evalBezier(_ p0: CGPoint, _ p1: CGPoint, _ p2: CGPoint, _ p3: CGPoint, _ t: CGFloat) -> CGPoint {
    let mt = 1.0 - t
    let mt2 = mt * mt, mt3 = mt2 * mt
    let t2 = t * t, t3 = t2 * t
    return CGPoint(
        x: mt3 * p0.x + 3 * mt2 * t * p1.x + 3 * mt * t2 * p2.x + t3 * p3.x,
        y: mt3 * p0.y + 3 * mt2 * t * p1.y + 3 * mt * t2 * p2.y + t3 * p3.y
    )
}

func sampleBezier(_ p0: CGPoint, _ p1: CGPoint, _ p2: CGPoint, _ p3: CGPoint, samples: Int = 80) -> ([CGPoint], [CGFloat], CGFloat) {
    let pts = (0...samples).map { evalBezier(p0, p1, p2, p3, CGFloat($0) / CGFloat(samples)) }
    var cum: [CGFloat] = [0]
    cum.reserveCapacity(pts.count)
    for i in 1..<pts.count {
        cum.append(cum[i - 1] + hypot(pts[i].x - pts[i - 1].x, pts[i].y - pts[i - 1].y))
    }
    let total = max(0.0001, cum.last ?? 1.0)
    return (pts, cum.map { $0 / total }, total)
}

func pointAtS(_ pts: [CGPoint], _ sVals: [CGFloat], _ targetS: CGFloat) -> CGPoint {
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

func subPolyline(_ pts: [CGPoint], _ sVals: [CGFloat], _ sStart: CGFloat, _ sEnd: CGFloat) -> [CGPoint] {
    var out = [pointAtS(pts, sVals, sStart)]
    for (p, s) in zip(pts, sVals) where s > sStart && s < sEnd {
        out.append(p)
    }
    out.append(pointAtS(pts, sVals, sEnd))
    return out
}

func render(_ pixels: Int) -> Data {
    let bitmap = NSBitmapImageRep(
        bitmapDataPlanes: nil, pixelsWide: pixels, pixelsHigh: pixels, bitsPerSample: 8,
        samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB,
        bytesPerRow: 0, bitsPerPixel: 0
    )!
    bitmap.size = NSSize(width: pixels, height: pixels)

    NSGraphicsContext.saveGraphicsState()
    let nsCtx = NSGraphicsContext(bitmapImageRep: bitmap)!
    nsCtx.imageInterpolation = .high
    NSGraphicsContext.current = nsCtx
    let ctx = nsCtx.cgContext
    ctx.setShouldAntialias(true)
    ctx.setAllowsAntialiasing(true)

    let side = CGFloat(pixels)
    let isTiny = pixels <= 32
    let tinyBoost: CGFloat = isTiny ? 1.18 : 1.0

    // macOS HIG safe-area inset (~9.8% per side -> ~824x824 tile inside 1024x1024).
    let inset = side * 0.098
    let tileRect = NSRect(x: inset, y: inset, width: side - inset * 2, height: side - inset * 2)
    let tile = squirclePath(in: tileRect)
    let scale = tileRect.width / svgTileSize

    // SVG top-left (y down) -> AppKit/CG bottom-left (y up).
    func mapPt(_ x: CGFloat, _ y: CGFloat) -> CGPoint {
        CGPoint(
            x: tileRect.minX + ((x - svgTileMin) / svgTileSize) * tileRect.width,
            y: tileRect.maxY - ((y - svgTileMin) / svgTileSize) * tileRect.height
        )
    }
    func mapPt(_ p: CGPoint) -> CGPoint { mapPt(p.x, p.y) }

    // 1. Soft native macOS drop shadow (crisp, airy for snow-white tile).
    if !isTiny {
        ctx.saveGState()
        let ambient = NSShadow()
        ambient.shadowColor = NSColor(calibratedWhite: 0, alpha: 0.22)
        ambient.shadowOffset = NSSize(width: 0, height: -side * 0.018)
        ambient.shadowBlurRadius = side * 0.032
        ambient.set()
        rgb(0xFFFFFF).setFill()
        tile.fill()
        ctx.restoreGState()

        ctx.saveGState()
        let contact = NSShadow()
        contact.shadowColor = NSColor(calibratedWhite: 0, alpha: 0.14)
        contact.shadowOffset = NSSize(width: 0, height: -side * 0.004)
        contact.shadowBlurRadius = side * 0.009
        contact.set()
        rgb(0xFFFFFF).setFill()
        tile.fill()
        ctx.restoreGState()
    }

    // 2. Pure snow-white squircle base (#FFFFFF top -> #F6F8FC bottom).
    ctx.saveGState()
    tile.addClip()

    if let bg = cgGradient(
        colors: [(0xFFFFFF, 1.0), (0xF6F8FC, 1.0)],
        locations: [0.0, 1.0]
    ) {
        ctx.drawLinearGradient(
            bg,
            start: CGPoint(x: tileRect.midX, y: tileRect.maxY),
            end: CGPoint(x: tileRect.midX, y: tileRect.minY),
            options: []
        )
    }

    // 3. #V5-B Hybrid Solid-to-Dot Clockwise Spiral Arms (underneath core & spheres).
    let coreArmHex: UInt32 = 0x4B6488
    let armLineWidth = 9.5 * scale * tinyBoost

    for sp in spheres {
        let dx = sp.cx - svgCX
        let dy = sp.cy - svgCY
        let R = hypot(dx, dy)
        let theta = atan2(dy, dx)
        let r0: CGFloat = 100.0
        let p0 = svgPolar(r0, theta - 40.0 * .pi / 180.0)
        let p1 = svgPolar(r0 + 0.42 * (R - r0), theta - 33.0 * .pi / 180.0)
        let p2 = svgPolar(r0 + 0.78 * (R - r0), theta - 11.0 * .pi / 180.0)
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

        // Solid inner pull arc clipped as stroked path with exact linear gradient.
        if let armGrad = cgGradient(
            colors: [(coreArmHex, 0.92), (midHex, 0.95)],
            locations: [0.0, 1.0]
        ) {
            let cgArm = CGMutablePath()
            cgArm.move(to: mapPt(solidPoly[0]))
            for pt in solidPoly.dropFirst() {
                cgArm.addLine(to: mapPt(pt))
            }
            ctx.saveGState()
            ctx.addPath(cgArm)
            ctx.setLineWidth(armLineWidth)
            ctx.setLineCap(.round)
            ctx.setLineJoin(.round)
            ctx.replacePathWithStrokedPath()
            ctx.clip()
            ctx.drawLinearGradient(
                armGrad,
                start: mapPt(solidPoly[0]),
                end: mapPt(solidPoly[solidPoly.count - 1]),
                options: [.drawsBeforeStartLocation, .drawsAfterEndLocation]
            )
            ctx.restoreGState()
        }

        // Trailing floating dots (+1 extra dot per arm).
        let sDotStart = sSolidEnd + (18.0 / totalLen)
        let dotRadii: [CGFloat] = sp.dotCount == 4 ? [6.2, 5.4, 4.6, 3.8] : [6.0, 5.0, 4.0]
        for idx in 0..<sp.dotCount {
            let frac = sp.dotCount > 1 ? CGFloat(idx) / CGFloat(sp.dotCount - 1) : 0.5
            let sd = sDotStart + frac * (sVisEnd - sDotStart)
            let dp = mapPt(pointAtS(pts, sVals, sd))
            let dr = dotRadii[idx] * scale * tinyBoost
            let dHex = lerpHex(midHex, sp.g2, 0.30 + 0.70 * frac)
            ctx.setFillColor(rgb(dHex, alpha: 1.0).cgColor)
            ctx.fillEllipse(in: CGRect(x: dp.x - dr, y: dp.y - dr, width: dr * 2, height: dr * 2))
        }
    }

    // 4. Enlarged Central Pure Flat Black Hole Singularity + Antigravity Spectrum Rim.
    let center = mapPt(svgCX, svgCY)
    let ringR = svgRingR * scale
    let ringSW = svgRingSW * scale * (isTiny ? 1.08 : 1.0)

    if let ringGrad = cgGradient(
        colors: [
            (0x329F85, 1.0),
            (0xF8B435, 1.0),
            (0xFE6A3E, 1.0),
            (0x4290F7, 1.0),
            (0x3C96E1, 1.0),
        ],
        locations: [0.0, 0.25, 0.50, 0.75, 1.0]
    ) {
        ctx.saveGState()
        let ringPath = CGMutablePath()
        ringPath.addEllipse(in: CGRect(x: center.x - ringR, y: center.y - ringR, width: ringR * 2, height: ringR * 2))
        ctx.addPath(ringPath)
        ctx.setLineWidth(ringSW)
        ctx.replacePathWithStrokedPath()
        ctx.clip()
        ctx.drawLinearGradient(
            ringGrad,
            start: mapPt(407, 407),
            end: mapPt(617, 617),
            options: [.drawsBeforeStartLocation, .drawsAfterEndLocation]
        )
        ctx.restoreGState()
    }

    let coreR = svgCoreR * scale
    ctx.setFillColor(rgb(0x0B0E14, alpha: 1.0).cgColor)
    ctx.fillEllipse(in: CGRect(x: center.x - coreR, y: center.y - coreR, width: coreR * 2, height: coreR * 2))

    // 5. Six Enlarged Antigravity-Palette Smooth-Gradient Orbital Spheres.
    for sp in spheres {
        let sc = mapPt(sp.cx, sp.cy)
        let sr = sp.r * scale
        if let sGrad = cgGradient(colors: [(sp.g1, 1.0), (sp.g2, 1.0)], locations: [0.0, 1.0]) {
            ctx.saveGState()
            let sPath = CGMutablePath()
            sPath.addEllipse(in: CGRect(x: sc.x - sr, y: sc.y - sr, width: sr * 2, height: sr * 2))
            ctx.addPath(sPath)
            ctx.clip()
            ctx.drawLinearGradient(
                sGrad,
                start: mapPt(sp.cx - sp.r, sp.cy - sp.r),
                end: mapPt(sp.cx + sp.r, sp.cy + sp.r),
                options: [.drawsBeforeStartLocation, .drawsAfterEndLocation]
            )
            ctx.restoreGState()
        }
    }

    // 6. Hairline slate edge border to separate crisp white tile from light wallpapers.
    let borderW = max(1.0, side * 0.0028)
    let borderRect = tileRect.insetBy(dx: borderW * 0.5, dy: borderW * 0.5)
    let borderPath = squirclePath(in: borderRect)
    rgb(0x0F172A, alpha: 0.075).setStroke()
    borderPath.lineWidth = borderW
    borderPath.stroke()

    ctx.restoreGState() // end tile clip
    NSGraphicsContext.restoreGraphicsState()

    guard let png = bitmap.representation(using: .png, properties: [:]) else {
        print("could not encode PNG at \(pixels)px")
        exit(1)
    }
    return png
}

func write(_ pixels: Int, to name: String) throws {
    try render(pixels).write(to: URL(fileURLWithPath: "\(directory)/\(name).png"))
}

for pixels in [16, 32, 128, 256, 512] {
    try write(pixels, to: "icon_\(pixels)x\(pixels)")
}
try write(32, to: "icon_16x16@2x")
try write(64, to: "icon_32x32@2x")
try write(256, to: "icon_128x128@2x")
try write(512, to: "icon_256x256@2x")
try write(1024, to: "icon_512x512@2x")
print("iconset written to \(directory)")
