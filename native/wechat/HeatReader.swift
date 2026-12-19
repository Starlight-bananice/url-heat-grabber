import CoreGraphics
import Foundation

enum HeatMetric: Int, CaseIterable {
    case likes, shares, recommendations, comments

    var title: String {
        switch self {
        case .likes: return "点赞"
        case .shares: return "转发"
        case .recommendations: return "推荐"
        case .comments: return "评论"
        }
    }
}

struct HeatShape {
    let aspect: Double
    let rows: [UInt16]

    func distance(to other: Self) -> Double {
        let different = zip(rows, other.rows).reduce(0) { $0 + ($1.0 ^ $1.1).nonzeroBitCount }
        let occupied = zip(rows, other.rows).reduce(0) { $0 + ($1.0 | $1.1).nonzeroBitCount }
        guard occupied > 0 else { return 1 }
        return Double(different) / Double(occupied) + 0.45 * abs(log(aspect / other.aspect))
    }
}

private struct PixelBox {
    let left: Int
    let top: Int
    let right: Int
    let bottom: Int

    var width: Int { right - left }
    var height: Int { bottom - top }
    var centerX: Double { Double(left + right) / 2 }
    var centerY: Double { Double(top + bottom) / 2 }
}

private struct HeatInk {
    let width: Int
    let height: Int
    let pixels: [UInt8]

    func shape(in box: PixelBox) -> HeatShape {
        // Normalize the outlines with coverage sampling so 1× and Retina captures can use the same masks.
        let rows: [UInt16] = (0..<16).map { row in
            var mask: UInt16 = 0
            let top = row * box.height
            let bottom = top + box.height
            for column in 0..<16 {
                let left = column * box.width
                let right = left + box.width
                var area = 0
                for y in (top / 16)..<((bottom + 15) / 16) {
                    let dy = min(bottom, (y + 1) * 16) - max(top, y * 16)
                    for x in (left / 16)..<((right + 15) / 16) where pixels[(box.top + y) * width + box.left + x] != 0 {
                        area += dy * (min(right, (x + 1) * 16) - max(left, x * 16))
                    }
                }
                if area * 3 >= box.width * box.height { mask |= 1 << column }
            }
            return mask
        }
        return HeatShape(aspect: Double(box.width) / Double(box.height), rows: rows)
    }

    func iconBoxes(scale: CGFloat) -> [PixelBox] {
        let minSize = max(9, Int(10 * scale))
        let maxSize = Int(34 * scale)
        var remaining = pixels
        var queue: [Int] = []
        var boxes: [PixelBox] = []
        for start in remaining.indices where remaining[start] != 0 {
            remaining[start] = 0
            queue.removeAll(keepingCapacity: true)
            queue.append(start)
            var pointer = 0
            var left = width, right = 0, top = height, bottom = 0
            while pointer < queue.count {
                let p = queue[pointer]
                pointer += 1
                let x = p % width, y = p / width
                left = min(left, x)
                right = max(right, x + 1)
                top = min(top, y)
                bottom = max(bottom, y + 1)
                for ny in max(0, y - 1)...min(height - 1, y + 1) {
                    for nx in max(0, x - 1)...min(width - 1, x + 1) {
                        let next = ny * width + nx
                        if remaining[next] != 0 {
                            remaining[next] = 0
                            queue.append(next)
                        }
                    }
                }
            }
            guard (minSize...maxSize).contains(right - left),
                  (minSize...maxSize).contains(bottom - top) else { continue }
            let box = PixelBox(left: left, top: top, right: right, bottom: bottom)
            guard (0.68...1.44).contains(Double(box.width) / Double(box.height)),
                  queue.count * 100 >= box.width * box.height * 8,
                  queue.count * 100 <= box.width * box.height * 59 else { continue }
            boxes.append(box)
        }
        return boxes
    }

    func number(in box: PixelBox, iconSize: Double, centered: Bool, metric: HeatMetric) -> String? {
        let left = max(0, box.left), right = min(width, box.right)
        let top = max(0, box.top), bottom = min(height, box.bottom)
        guard left < right, top < bottom else { return nil }
        // Segment the value by column. A cut-off value or a column with unrecognized text invalidates the slot.
        var glyphs: [PixelBox] = []
        var start: Int?
        var inkTop = bottom, inkBottom = top
        for x in left...right {
            var columnTop = bottom, columnBottom = top
            if x < right {
                for y in top..<bottom where pixels[y * width + x] != 0 {
                    columnTop = min(columnTop, y)
                    columnBottom = y + 1
                }
            }
            if columnTop < columnBottom {
                if start == nil { start = x }
                inkTop = min(inkTop, columnTop)
                inkBottom = max(inkBottom, columnBottom)
            } else if let begin = start {
                glyphs.append(PixelBox(left: begin, top: inkTop, right: x, bottom: inkBottom))
                start = nil
                inkTop = bottom
                inkBottom = top
            }
        }
        guard let first = glyphs.first else { return nil }
        if centered {
            guard abs((Double(first.left + (glyphs.last?.right ?? first.right)) / 2) - box.centerX) <= iconSize * 0.32 else {
                return nil
            }
        } else {
            guard Double(first.left - left) < iconSize * 0.78 else { return nil }
        }
        // WeChat substitutes a button label for zero. Blank, clipped or unfamiliar
        // text is still unknown, even if the other three slots were readable.
        if let last = glyphs.last, first.left > left, last.right < right,
           let labelTop = glyphs.map(\.top).min(), let labelBottom = glyphs.map(\.bottom).max(),
           labelTop > top, labelBottom < bottom,
           (0.45...0.85).contains(Double(labelBottom - labelTop) / iconSize),
           let labels = HeatGlyphs.zeroLabels[metric] {
            let label = shape(in: PixelBox(left: first.left, top: labelTop, right: last.right, bottom: labelBottom))
            if labels.contains(where: { label.distance(to: $0) <= 0.34 }) { return "0" }
        }
        var value = ""
        var previous: PixelBox?
        for glyph in glyphs {
            if let previous, Double(glyph.left - previous.right) > iconSize * 0.32 {
                if centered { return nil }
                break
            }
            if glyph.height <= 2 && glyph.width <= 2 && Double(glyph.height) < iconSize * 0.18 { continue }
            guard glyph.top > top, glyph.bottom < bottom,
                  glyph.left > left, glyph.right < right,
                  let character = recognize(glyph, iconSize: iconSize) else { return nil }
            value.append(character)
            previous = glyph
        }
        guard value.range(of: #"^(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?[万萬亿億]?\+?$"#,
                          options: .regularExpression) != nil else { return nil }
        return value
    }

    private func recognize(_ box: PixelBox, iconSize: Double) -> Character? {
        let height = Double(box.height) / iconSize
        guard height >= 0.055, height <= 0.86 else { return nil }
        let glyph = shape(in: box)
        let candidates = HeatGlyphs.characters.compactMap { character, templates -> (Character, Double)? in
            let punctuation = character == "." || character == ","
            guard punctuation ? height <= 0.27 : (character == "+" ? height >= 0.20 : height >= 0.34) else { return nil }
            guard let distance = templates.map({ glyph.distance(to: $0) }).min() else { return nil }
            return (character, distance)
        }.sorted { $0.1 < $1.1 }
        guard let best = candidates.first, best.1 <= 0.54,
              candidates.dropFirst().first.map({ $0.1 - best.1 >= 0.045 }) ?? true else { return nil }
        return best.0
    }
}

struct HeatReading {
    let values: [HeatMetric: String]
    let hasToolbar: Bool
    var unavailableNotice: String? = nil

    var status: String {
        if let unavailableNotice { return unavailableNotice.contains("删除") ? "已删除" : "已失效" }
        if values.count == HeatMetric.allCases.count { return "已抓取" }
        if !values.isEmpty { return "部分可读" }
        return hasToolbar ? "无可读数字" : "未识别互动栏"
    }
}

enum HeatReader {
    private struct Icon {
        let metric: HeatMetric
        let box: PixelBox
        let distance: Double
    }

    static func read(_ image: CGImage, scale: CGFloat) -> HeatReading {
        let width = image.width
        let height = min(image.height, max(Int(160 * scale), image.height / 5))
        let footer = CGRect(x: 0, y: image.height - height, width: width, height: height)
        if let reading = readBar(image, in: footer, scale: scale) { return reading }
        if let notice = DeletionNotice.message(in: image, scale: scale) {
            return HeatReading(values: [:], hasToolbar: false, unavailableNotice: notice)
        }
        // Gallery posts place the four buttons above related posts in the right column.
        // Overlap the footer by one button row, but never scan the embedded image on the left.
        if width >= Int(360 * scale), image.height > height {
            let column = CGRect(x: width / 2, y: 0, width: width - width / 2,
                                height: min(image.height, image.height - height + Int(60 * scale)))
            if let reading = readBar(image, in: column, scale: scale, gallery: true) { return reading }
        }
        return HeatReading(values: [:], hasToolbar: false)
    }

    private static func readBar(_ image: CGImage, in rect: CGRect, scale: CGFloat, gallery: Bool = false) -> HeatReading? {
        let width = Int(rect.width), height = Int(rect.height)
        guard let crop = image.cropping(to: rect),
              let context = CGContext(data: nil, width: width, height: height, bitsPerComponent: 8,
                                      bytesPerRow: width * 4, space: CGColorSpaceCreateDeviceRGB(),
                                      bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue),
              let data = context.data else { return nil }
        context.setFillColor(gray: 1, alpha: 1)
        context.fill(CGRect(x: 0, y: 0, width: width, height: height))
        context.draw(crop, in: CGRect(x: 0, y: 0, width: width, height: height))
        let bytes = data.assumingMemoryBound(to: UInt8.self)
        var dark = [UInt8](repeating: 0, count: width * height)
        var light = dark
        var faintLight = dark
        var strongLight = dark
        for i in dark.indices {
            let p = i * 4
            let r = bytes[p], g = bytes[p + 1], b = bytes[p + 2]
            if max(r, g, b) < 120 { dark[i] = 1 }
            if gallery { continue }
            let lightest = min(r, g, b)
            if lightest > 155 { light[i] = 1 }
            if lightest > 125 { faintLight[i] = 1 }
            if lightest > 185 { strongLight[i] = 1 }
        }
        if gallery {
            let ink = HeatInk(width: width, height: height, pixels: dark)
            guard let icons = toolbar(in: ink, scale: scale, gallery: true) else { return nil }
            return HeatReading(values: values(in: ink, icons: icons, below: true), hasToolbar: true)
        }
        var rows: [(Bool, HeatInk, [Icon])] = []
        for (isLight, pixels) in [(false, dark), (true, light), (true, strongLight)] {
            let ink = HeatInk(width: width, height: height, pixels: pixels)
            if let icons = toolbar(in: ink, scale: scale) { rows.append((isLight, ink, icons)) }
        }
        guard let (isLight, ink, icons) = rows.max(by: { rowScore($0.2) < rowScore($1.2) }) else { return nil }
        let side = values(in: ink, icons: icons, below: false)
        let below = values(in: ink, icons: icons, below: true)
        let values: [HeatMetric: String]
        if side.count == below.count, side != below {
            values = side.filter { below[$0.key] == $0.value }
        } else {
            let isBelow = below.count > side.count
            var best = isBelow ? below : side
            if isLight, !best.isEmpty, best.count < icons.count {
                let stronger = HeatInk(width: width, height: height, pixels: faintLight)
                let extra = Self.values(in: stronger, icons: icons, below: isBelow)
                // Retry low-contrast text only when the second pass agrees with the existing count(s).
                if best.allSatisfy({ extra[$0.key] == $0.value }) { best.merge(extra) { old, _ in old } }
            }
            values = best
        }
        return HeatReading(values: values, hasToolbar: true)
    }

    private static func rowScore(_ icons: [Icon]) -> Double {
        Double(icons.count) - icons.reduce(0) { $0 + $1.distance } / Double(icons.count)
    }

    private static func toolbar(in ink: HeatInk, scale: CGFloat, gallery: Bool = false) -> [Icon]? {
        let candidates = ink.iconBoxes(scale: scale).compactMap { box -> Icon? in
            let shape = ink.shape(in: box)
            let matches = HeatGlyphs.icons.map { (metric: $0.0, distance: shape.distance(to: $0.1)) }
                .sorted { $0.distance < $1.distance }
            guard let best = matches.first, best.distance <= 0.47,
                  matches.first(where: { $0.metric != best.metric }).map({ $0.distance - best.distance >= 0.09 }) ?? true else {
                return nil
            }
            return Icon(metric: best.metric, box: box, distance: best.distance)
        }
        let rows = candidates.compactMap { candidate -> [Icon]? in
            let size = Double(candidate.box.height)
            let row = HeatMetric.allCases.compactMap { metric in
                candidates.filter {
                    $0.metric == metric && abs($0.box.centerY - candidate.box.centerY) <= size * 0.28 &&
                        (0.69...1.45).contains(Double($0.box.height) / size) &&
                        abs($0.box.centerX - candidate.box.centerX) <= size * 16
                }.min(by: { $0.distance < $1.distance })
            }
            guard row.count >= 3 else { return nil }
            let spacing = zip(row, row.dropFirst()).map { first, next in
                (next.box.centerX - first.box.centerX) / Double(next.metric.rawValue - first.metric.rawValue)
            }
            guard let shortest = spacing.min(), let longest = spacing.max(),
                  shortest >= size * 1.65, longest <= size * 5.6, longest <= shortest * 1.55 else { return nil }
            if gallery {
                guard row.count == 4, longest <= shortest * 1.12,
                      (32...55).contains(shortest / scale) else { return nil }
            }
            return row
        }
        return rows.max { rowScore($0) < rowScore($1) }
    }

    private static func values(in ink: HeatInk, icons: [Icon], below: Bool) -> [HeatMetric: String] {
        var values: [HeatMetric: String] = [:]
        let widths = icons.map { max($0.box.width, $0.box.height) }.sorted()
        let bottomEdges = icons.map { $0.box.bottom }.sorted()
        let rowSize = Double(widths[widths.count / 2])
        let rowBottom = bottomEdges[bottomEdges.count / 2]
        for (index, icon) in icons.enumerated() {
            let box = icon.box
            let size = Double(max(box.width, box.height))
            let region: PixelBox
            if below {
                let radius = Int(rowSize * 1.10)
                region = PixelBox(left: Int(box.centerX) - radius,
                                  top: max(box.bottom, rowBottom) + Int(rowSize * 0.13),
                                  right: Int(box.centerX) + radius,
                                  bottom: rowBottom + Int(rowSize * 1.28))
            } else {
                let nextLeft = index + 1 < icons.count ? icons[index + 1].box.left : ink.width
                region = PixelBox(left: box.right + max(1, Int(size * 0.10)),
                                  top: Int(box.centerY - size * 0.49),
                                  right: min(nextLeft - 2, box.right + Int(size * 2.70)),
                                  bottom: Int(box.centerY + size * 0.52))
            }
            values[icon.metric] = ink.number(in: region, iconSize: below ? rowSize : size, centered: below, metric: icon.metric)
        }
        return values
    }
}
