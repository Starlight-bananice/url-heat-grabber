import AppKit
import ScreenCaptureKit

enum LinkPlatform: String {
    case wechatArticle = "微信公众号"
    case wechatVideo = "视频号"

    init?(_ url: URL) {
        guard ["http", "https"].contains(url.scheme?.lowercased() ?? ""),
              url.user == nil, url.password == nil, url.port == nil else { return nil }
        switch url.host?.lowercased() {
        case "mp.weixin.qq.com" where url.path == "/s" || url.path.hasPrefix("/s/"):
            self = .wechatArticle
        case "weixin.qq.com" where url.path.hasPrefix("/sph/") && url.path.count > 5,
             "channels.weixin.qq.com" where !url.path.isEmpty && url.path != "/":
            self = .wechatVideo
        default: return nil
        }
    }
}

struct Failure: LocalizedError {
    let errorDescription: String?
    init(_ message: String) { errorDescription = message }
}

@MainActor
final class WeChatCapture: NSObject, SCContentSharingPickerObserver {
    static let bundleID = "com.tencent.xinWeChat"
    private let picker = SCContentSharingPicker.shared
    private var selection: CheckedContinuation<SCContentFilter, Error>?
    private var windowFilter: SCContentFilter?

    static func ownsWindow(_ identifier: String) -> Bool {
        identifier == bundleID || identifier.hasPrefix(bundleID + ".") ||
            identifier == "com.tencent.flue.WeChatAppEx" ||
            identifier.hasPrefix("com.tencent.flue.WeChatAppEx.")
    }

    func activateWeChat(includingAllWindows: Bool = false) async throws {
        if let running = NSRunningApplication.runningApplications(withBundleIdentifier: Self.bundleID).first {
            if NSApp.isActive { NSApp.yieldActivation(to: running) }
            running.activate(options: includingAllWindows ? [.activateAllWindows] : [])
            return
        }
        guard let installed = NSWorkspace.shared.urlForApplication(withBundleIdentifier: Self.bundleID) else {
            throw Failure("未找到电脑版微信。请先打开微信。")
        }
        _ = try await NSWorkspace.shared.openApplication(at: installed, configuration: .init())
    }

    func selectedWindow() async throws -> SCContentFilter {
        if let windowFilter { return windowFilter }
        let filter = try await selectWindow()
        windowFilter = filter
        return filter
    }

    func rawFrame(_ filter: SCContentFilter) async throws -> CGImage {
        let size = filter.contentRect.size
        let scale = max(CGFloat(filter.pointPixelScale), 1)
        guard size.width >= 160, size.height >= 120 else {
            throw Failure("微信内容窗口已关闭或最小化，请重新选择。")
        }
        let configuration = SCStreamConfiguration()
        configuration.width = Int((size.width * scale).rounded())
        configuration.height = Int((size.height * scale).rounded())
        configuration.showsCursor = false
        configuration.ignoreShadowsSingleWindow = true
        let retryDelays: [Duration] = [.milliseconds(350), .milliseconds(900)]
        var delays = retryDelays.makeIterator()
        while true {
            try Task.checkCancellation()
            do {
                let image = try await SCScreenshotManager.captureImage(contentFilter: filter, configuration: configuration)
                try Task.checkCancellation()
                return image
            } catch let error as SCStreamError where
                error.code == .internalError || error.code == .failedToStart ||
                error.code == .failedApplicationConnectionInterrupted {
                guard let delay = delays.next() else {
                    throw Failure("macOS 截取微信窗口失败，已自动重试两次。\(error.localizedDescription)")
                }
                try await Task.sleep(for: delay)
            }
        }
    }

    func resetWindow() { windowFilter = nil }

    static func contentImage(_ image: CGImage, toolbar: ToolbarPixels) throws -> CGImage {
        let strip = Int((toolbar.layout.heightInPoints * toolbar.scale).rounded())
        guard image.height > strip,
              let cropped = image.cropping(to: CGRect(x: 0, y: strip, width: image.width, height: image.height - strip))
        else { throw Failure("无法截取微信窗口内容") }
        return cropped
    }

    private func selectWindow() async throws -> SCContentFilter {
        let excluded = NSWorkspace.shared.runningApplications.compactMap(\.bundleIdentifier)
            .filter { !Self.ownsWindow($0) }
        var configuration = SCContentSharingPickerConfiguration()
        configuration.allowedPickerModes = [.singleWindow]
        configuration.excludedBundleIDs = Array(Set(excluded))
        picker.defaultConfiguration = configuration
        picker.add(self)
        picker.isActive = true
        defer {
            picker.remove(self)
            picker.isActive = false
        }
        return try await withCheckedThrowingContinuation { continuation in
            selection = continuation
            picker.present(using: .window)
        }
    }

    private func complete(_ result: Result<SCContentFilter, Error>) {
        let continuation = selection
        selection = nil
        continuation?.resume(with: result)
    }

    nonisolated func contentSharingPicker(_ picker: SCContentSharingPicker, didCancelFor stream: SCStream?) {
        Task { @MainActor in self.complete(.failure(Failure("已取消选择微信窗口。"))) }
    }

    nonisolated func contentSharingPicker(_ picker: SCContentSharingPicker, didUpdateWith filter: SCContentFilter, for stream: SCStream?) {
        Task { @MainActor in
            if #available(macOS 15.2, *) {
                let windows = filter.includedWindows
                let owner = windows.first?.owningApplication?.bundleIdentifier
                guard windows.count == 1, let owner, Self.ownsWindow(owner) else {
                    self.complete(.failure(Failure("请选择微信里的文章或视频内容窗口。")))
                    return
                }
            }
            self.complete(.success(filter))
        }
    }

    nonisolated func contentSharingPickerStartDidFailWithError(_ error: Error) {
        Task { @MainActor in self.complete(.failure(error)) }
    }
}
