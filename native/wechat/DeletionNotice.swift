import Foundation
import CoreGraphics
import Vision

enum DeletionNotice {
    // 105 × 12 occupancy masks for the two standard WeChat headings.
    private static let headings: [(String, Data)] = [
        ("该内容已被发布者删除", Data(base64Encoded: "AAAAAAAAAAAAAAAAAAABAggAAAAUEAAAICCwDwb//Wcebfzjn0/uQJ9/2gPMf/75z5//fGcWmfwnGHf8Y8F//vnPfTL5zT//8OMfHv4zBvP0co4Af+HnLf/85z/+OOc/gb7jB0v++c893BGIMQJ7Rw72+POb//gkHH/889935PHnN3kBQBBCAAACgkBACGlCAAAAAAAAAAAAAAAAAAA=")!),
        ("此内容因违规无法查看", Data(base64Encoded: "AAAAAAAAAAAAAAAAAAAAAggAAAIAAAABAsBgAwb//Wcf+/wzhn/+4ZZ/2puJPv9BwD9+/OM/mfz3H3zsg8AIt/nPHzL5bS/7/Pc///zzjzf0cs5O/LMPD/7x4x9vOee/54jnDhok8ec//haIMccZRx+2bcYPf7wnHH/+89/+5svvP/4AQBBCCAQeQIABEAAIAQAAAAAAAAAAAAAAAAA=")!)
    ]

    private static func standardHeading(in image: CGImage, scale: CGFloat) -> String? {
        let width = Int(210 * scale)
        guard image.width >= width else { return nil }
        for toolbarHeight in [0, 47, 42] {
            let rect = CGRect(x: (image.width - width) / 2, y: Int((150.5 + CGFloat(toolbarHeight)) * scale),
                              width: width, height: Int(24 * scale))
            guard let crop = image.cropping(to: rect), crop.height == Int(rect.height),
                  let context = CGContext(data: nil, width: 105, height: 12, bitsPerComponent: 8,
                                          bytesPerRow: 105, space: CGColorSpaceCreateDeviceGray(),
                                          bitmapInfo: CGImageAlphaInfo.none.rawValue),
                  let data = context.data else { continue }
            context.interpolationQuality = .high
            context.draw(crop, in: CGRect(x: 0, y: 0, width: 105, height: 12))
            let pixels = data.assumingMemoryBound(to: UInt8.self)
            var mask = [UInt8](repeating: 0, count: (105 * 12 + 7) / 8)
            for i in 0..<(105 * 12) where pixels[i] < 175 {
                mask[i / 8] |= 1 << (i % 8)
            }
            for (message, reference) in headings {
                let differences = zip(mask, reference).reduce(0) { $0 + ($1.0 ^ $1.1).nonzeroBitCount }
                if differences < 150 { return message }
            }
        }
        return nil
    }

    // Check the centered warning icon before running OCR. The image can include the tab strip.
    static func message(in image: CGImage, scale: CGFloat) -> String? {
        let width = Int(64 * scale)
        let height = min(image.height, Int(185 * scale))
        guard image.width >= width, height >= Int(90 * scale),
              let strip = image.cropping(to: CGRect(x: (image.width - width) / 2, y: 0, width: width, height: height)),
              let context = CGContext(data: nil, width: 64, height: 185, bitsPerComponent: 8,
                                      bytesPerRow: 256, space: CGColorSpaceCreateDeviceRGB(),
                                      bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue),
              let data = context.data else { return nil }
        context.draw(strip, in: CGRect(x: 0, y: 0, width: 64, height: 185))
        let pixels = data.assumingMemoryBound(to: UInt8.self)
        var coloredRows = 0
        for y in 0..<185 {
            let matches = [18, 46].allSatisfy { x in
                let i = (y * 64 + x) * 4
                return pixels[i] > 210 && pixels[i + 1] < 225 && pixels[i + 2] < 135
            }
            if matches { coloredRows += 1 }
        }
        let textWidth = min(image.width, Int(440 * scale))
        let rect: CGRect
        if coloredRows >= 20 {
            if let heading = standardHeading(in: image, scale: scale) { return heading }
            rect = CGRect(x: (image.width - textWidth) / 2, y: Int(105 * scale),
                          width: textWidth, height: Int(165 * scale))
        } else if let center = outlinedWarning(in: image, scale: scale) {
            rect = CGRect(x: (image.width - textWidth) / 2, y: center + Int(30 * scale),
                          width: textWidth, height: Int(40 * scale))
        } else {
            return nil
        }
        guard let title = image.cropping(to: rect) else { return nil }
        let request = VNRecognizeTextRequest()
        request.recognitionLanguages = ["zh-Hans"]
        request.usesLanguageCorrection = false
        do {
            try VNImageRequestHandler(cgImage: title).perform([request])
        } catch {
            return nil
        }
        for observation in request.results ?? [] {
            guard let text = observation.topCandidates(1).first?.string else { continue }
            let line = text.filter { !$0.isWhitespace && !$0.isPunctuation }
            switch line {
            case "视频已被作者删除": return line
            case "根据作者隐私设置无法查看该内容": return "根据作者隐私设置，无法查看该内容"
            case "此账号已自主注销内容无法查看": return "此账号已自主注销，内容无法查看"
            case "视频因违规无法播放": return line
            default: break
            }
            if ["该内容已被发布者删除", "此内容已被发布者删除", "该内容因违规无法查看", "此内容因违规无法查看",
                "该内容已被作者删除", "此内容已被作者删除", "该内容已被删除", "此内容已被删除"].contains(line) {
                return line
            }
        }
        return nil
    }

    // Video notices can also use a white outlined exclamation mark on a black player.
    // Locate the ring first so the text crop follows the window height and tab strip.
    private static func outlinedWarning(in image: CGImage, scale: CGFloat) -> Int? {
        let width = Int(64 * scale)
        let height = Int(CGFloat(image.height) * 0.65 / scale)
        guard height > 50,
              let strip = image.cropping(to: CGRect(x: (image.width - width) / 2, y: 0,
                                                     width: width, height: Int(CGFloat(height) * scale))),
              let context = CGContext(data: nil, width: 64, height: height, bitsPerComponent: 8,
                                      bytesPerRow: 64, space: CGColorSpaceCreateDeviceGray(),
                                      bitmapInfo: CGImageAlphaInfo.none.rawValue),
              let data = context.data else { return nil }
        context.draw(strip, in: CGRect(x: 0, y: 0, width: 64, height: height))
        let pixels = data.assumingMemoryBound(to: UInt8.self)
        for y in 23..<(height - 23) {
            let c = y * 64 + 32
            guard pixels[c - 19] > 120, pixels[c + 18] > 120, pixels[c] > 120,
                  pixels[c - 10] < 45, pixels[c + 10] < 45,
                  pixels[c - 23] < 45, pixels[c + 23] < 45 else { continue }
            let top = (16...22).contains { pixels[c - $0 * 64] > 120 }
            let bottom = (16...22).contains { pixels[c + $0 * 64] > 120 }
            if top && bottom { return Int(CGFloat(y) * scale) }
        }
        return nil
    }
}
