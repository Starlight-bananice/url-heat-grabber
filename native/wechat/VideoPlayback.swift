import CoreGraphics

enum VideoPlayback {
    static func pauseControl(in image: CGImage, scale: CGFloat) -> CGPoint? {
        // The player shows two equal upright bars beside the playback time.
        // Limit testing to the left of the bottom playback controls.
        let height = min(image.height, Int(220 * scale))
        let width = min(image.width, image.width / 2 + Int(340 * scale))
        guard width > 100, height > 60,
              let crop = image.cropping(to: CGRect(x: 0, y: image.height - height, width: width, height: height)),
              let context = CGContext(data: nil, width: width, height: height, bitsPerComponent: 8,
                                      bytesPerRow: width * 4, space: CGColorSpaceCreateDeviceRGB(),
                                      bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue),
              let data = context.data else { return nil }
        context.draw(crop, in: CGRect(x: 0, y: 0, width: width, height: height))
        let bytes = data.assumingMemoryBound(to: UInt8.self)
        func bright(_ x: Int, _ y: Int) -> Bool {
            let p = (y * width + x) * 4
            let low = min(bytes[p], bytes[p + 1], bytes[p + 2])
            let high = max(bytes[p], bytes[p + 1], bytes[p + 2])
            return low > 152 && Int(high) - Int(low) < 34
        }

        let step = max(1, Int(scale.rounded()))
        let scanEnd = min(image.width / 2, width - Int(112 * scale))
        let minWidth = max(2, Int((2.2 * scale).rounded()))
        let maxWidth = max(minWidth, Int((6 * scale).rounded()))
        let minGap = max(2, Int((2.5 * scale).rounded()))
        let maxGap = Int((7 * scale).rounded())
        let minHeight = Int((10 * scale).rounded())
        let maxHeight = Int((18 * scale).rounded())

        func verticalExtent(x: Int, y: Int) -> Range<Int> {
            var top = y
            var bottom = y + 1
            while top > 0, y - top <= maxHeight, bright(x, top - 1) { top -= 1 }
            while bottom < height, bottom - y <= maxHeight, bright(x, bottom) { bottom += 1 }
            return top..<bottom
        }

        for y in stride(from: step, to: height - Int(62 * scale), by: step) {
            var runs: [Range<Int>] = []
            var start: Int?
            for x in 0...scanEnd {
                if x < scanEnd && bright(x, y) {
                    if start == nil { start = x }
                } else if let left = start {
                    if (minWidth...maxWidth).contains(x - left) { runs.append(left..<x) }
                    start = nil
                }
            }
            for (first, second) in zip(runs, runs.dropFirst()) {
                guard (minGap...maxGap).contains(second.lowerBound - first.upperBound),
                      abs(first.count - second.count) <= step else { continue }
                let a = verticalExtent(x: first.lowerBound + first.count / 2, y: y)
                let b = verticalExtent(x: second.lowerBound + second.count / 2, y: y)
                guard (minHeight...maxHeight).contains(a.count), (minHeight...maxHeight).contains(b.count),
                      abs(a.lowerBound - b.lowerBound) <= step, abs(a.upperBound - b.upperBound) <= step,
                      abs(y - (a.lowerBound + a.count / 2)) <= step else { continue }
                // The progress track shares the same horizontal center as the pause control.
                let startX = second.upperBound + Int(65 * scale)
                let endX = width - 1
                let radius = max(2, Int(4 * scale))
                guard startX < endX, y >= radius, y + radius < height else { continue }
                var track = 0
                for x in startX..<endX {
                    let p = (y * width + x) * 4
                    let center = Int(bytes[p]) + Int(bytes[p + 1]) + Int(bytes[p + 2])
                    let offset = radius * width * 4
                    let above = Int(bytes[p - offset]) + Int(bytes[p - offset + 1]) + Int(bytes[p - offset + 2])
                    let below = Int(bytes[p + offset]) + Int(bytes[p + offset + 1]) + Int(bytes[p + offset + 2])
                    if abs(2 * center - above - below) > 52 {
                        track += 1
                        if track >= Int(45 * scale) {
                            return CGPoint(x: (first.lowerBound + second.upperBound) / 2,
                                           y: image.height - height + y)
                        }
                    } else {
                        track = 0
                    }
                }
            }
        }
        return nil
    }
}
