import AppKit
import ApplicationServices
import Carbon.HIToolbox
import ScreenCaptureKit

struct WeChatAutomationPause: LocalizedError {
    let message: String
    var errorDescription: String? { message }
}

@MainActor
final class WeChatAutomation {
    struct Capture {
        let image: CGImage
        let scale: CGFloat
        var reading: HeatReading? = nil
        let closeTabs: @MainActor () async throws -> Void
    }

    private let capture: WeChatCapture
    private var searchButton: SearchButton?

    init(capture: WeChatCapture) {
        self.capture = capture
    }

    func reset() {
        searchButton = nil
        capture.resetWindow()
    }

    func prepare(in window: NSWindow, showInstructions: Bool = true) async throws {
        guard #available(macOS 15.2, *) else {
            throw WeChatAutomationPause(message: "微信自动模式需要 macOS 15.2 或更新版本。")
        }
        guard CGPreflightPostEventAccess() else {
            _ = CGRequestPostEventAccess()
            let version = ProcessInfo.processInfo.operatingSystemVersion
            let setting = version.majorVersion == 27 && version.minorVersion < 3 ? "设备控制和数据访问"
                : (version.majorVersion >= 27 ? "无障碍" : "辅助功能")
            throw WeChatAutomationPause(message: "请在「系统设置 → 隐私与安全 → \(setting)」允许微信链接热度抓取，再运行一次。")
        }
        let reselecting = searchButton != nil
        if reselecting {
            let filter = try await capture.selectedWindow()
            if let selected = filter.includedWindows.first, windowDescription(selected.windowID) != nil { return }
            reset()
            NSApp.activate()
        }
        if showInstructions {
            let setup = NSAlert()
            setup.messageText = reselecting ? "重新选择微信窗口" : "设置微信自动抓取"
            setup.informativeText = "请先在电脑版微信打开「搜一搜」的内容窗口，收起网址输入框。继续后选择该窗口，再标记顶部的放大镜。新版微信的放大镜固定在窗口右上角。"
            setup.addButton(withTitle: "选择微信窗口")
            setup.addButton(withTitle: "取消")
            guard await setup.beginSheetModal(for: window) == .alertFirstButtonReturn else { throw CancellationError() }
        } else {
            NSApp.activate()
        }
        let filter = try await capture.selectedWindow()
        guard filter.includedWindows.count == 1 else {
            throw WeChatAutomationPause(message: "请选择单个微信内容窗口。")
        }
        // Use the same active toolbar appearance for marking and later matching.
        if !showInstructions, let selected = filter.includedWindows.first {
            try await capture.activateWeChat()
            _ = try await waitForSearchWindow(selected.windowID, at: CGPoint(x: filter.contentRect.width / 2, y: 20))
            try await Task.sleep(for: .milliseconds(250))
        }
        let scale = max(CGFloat(filter.pointPixelScale), 1)
        let frame = try await capture.rawFrame(filter)
        let toolbar = try ToolbarPixels(frame, scale: scale)
        let marker = NSAlert()
        marker.messageText = "标记微信顶部的放大镜"
        marker.informativeText = "先在上方预览点放大镜附近（新版在右上角），再在下方放大图点准图标中心。"
        let confirm = marker.addButton(withTitle: "使用此按钮")
        confirm.isEnabled = false
        marker.addButton(withTitle: "取消")
        let preview = ToolbarPreview(image: toolbar.image, maxWidth: window.frame.width - 80)
        preview.onSelection = { [weak preview] in confirm.isEnabled = preview?.selection != nil }
        marker.accessoryView = preview
        if !showInstructions {
            window.makeKeyAndOrderFront(nil)
            NSApp.activate()
        }
        guard await marker.beginSheetModal(for: window) == .alertFirstButtonReturn,
              let point = preview.selection else { throw CancellationError() }
        searchButton = try SearchButton(toolbar: toolbar, point: point)
    }

    func capturePage(url: URL, platform: LinkPlatform, waitForActivation: Bool = false) async throws -> Capture {
        guard #available(macOS 15.2, *), let searchButton else {
            throw WeChatAutomationPause(message: "请先设置微信自动抓取。")
        }
        let filter = try await capture.selectedWindow()
        guard let selected = filter.includedWindows.first, windowDescription(selected.windowID) != nil else {
            throw WeChatAutomationPause(message: "微信内容窗口已关闭。请重新打开「搜一搜」后重试。")
        }
        let scale = max(CGFloat(filter.pointPixelScale), 1)
        try await capture.activateWeChat()
        if waitForActivation {
            let offset = CGPoint(x: max(1, filter.contentRect.width - searchButton.distanceFromRight),
                                 y: searchButton.yInPoints)
            _ = try await waitForSearchWindow(selected.windowID, at: offset)
            try await Task.sleep(for: .milliseconds(250))
        }
        let before = try await capture.rawFrame(filter)
        let toolbar = try ToolbarPixels(before, scale: scale)
        let icon = try searchButton.location(in: toolbar)
        let originalTabs = toolbar.tabs(before: icon)
        let baseline = originalTabs.count
        guard let firstOriginalTab = originalTabs.first else {
            throw WeChatAutomationPause(message: "没能辨认微信已有的标签。请先打开「搜一搜」并保留它的标签。")
        }
        let searchOffset = CGPoint(x: icon.x / scale, y: icon.y / scale)
        let bounds = try await waitForSearchWindow(selected.windowID, at: searchOffset)
        guard abs(bounds.width - CGFloat(before.width) / scale) < 3,
              abs(bounds.height - CGFloat(before.height) / scale) < 3 else {
            throw WeChatAutomationPause(message: "微信窗口大小已变化，请重新设置自动抓取。")
        }
        let pointer = CGPoint(x: bounds.minX + searchOffset.x, y: bounds.minY + searchOffset.y)
        if !toolbar.hasSearchOutline() {
            try click(pointer, in: selected.windowID)
            var focused = false
            for delay in [350, 250, 350, 450] {
                try await Task.sleep(for: .milliseconds(delay))
                try checkFrontWindow(selected.windowID, at: pointer)
                let current = try await ToolbarPixels(capture.rawFrame(filter), scale: scale)
                if current.hasSearchOutline() {
                    focused = true
                    break
                }
            }
            guard focused else {
                throw WeChatAutomationPause(message: "没有确认顶部搜索框已打开。请检查微信窗口或重新标记放大镜。")
            }
        }
        try await submit(url, windowID: selected.windowID, pointer: pointer, filter: filter, scale: scale)
        let isVideo = platform == .wechatVideo
        let isShortLink = isVideo && (url.host?.lowercased() == "weixin.qq.com" ||
                                      url.path.hasPrefix("/finder-preview/pages/sph"))
        func showsSelectedPlayer(_ controls: ToolbarPixels, beforeCollapse: [Range<Int>]) -> Bool {
            guard let search = try? searchButton.location(in: controls) else { return false }
            let currentTabs = controls.tabs(before: search)
            if currentTabs == beforeCollapse, let last = currentTabs.last {
                return controls.selectedTab(in: currentTabs) == last
            }
            // WeChat automatically removes the first new tab for a share short link.
            guard isShortLink, beforeCollapse.count == baseline + 2, currentTabs.count == baseline + 1,
                  let first = currentTabs.first, let last = currentTabs.last,
                  controls.matchesLeadingTab(first, in: toolbar, original: firstOriginalTab) else { return false }
            return controls.selectedTab(in: currentTabs) == last
        }
        // Short videos may advance to the next work automatically. Keep the first confirmed
        // player frame, instead of waiting a fixed number of seconds after the player appears.
        let delays = isVideo
            ? [0] + Array(repeating: 145, count: 96)
            : [3000, 2000, 1500, 1500, 2000, 2000, 2000]
        var lastPageCapture: Capture?
        var sawTwoNewTabs = false
        for (attempt, delay) in delays.enumerated() {
            try await Task.sleep(for: .milliseconds(delay))
            _ = try windowBounds(selected.windowID)
            var frame = try await capture.rawFrame(filter)
            var current = try ToolbarPixels(frame, scale: scale)
            guard !current.hasSearchOutline(),
                  let search = try? searchButton.location(in: current) else { continue }
            let tabs = current.tabs(before: search)
            let added = tabs.count - baseline
            let lastAttempt = attempt == delays.count - 1
            if added == 0, lastAttempt, tabs == originalTabs,
               let active = current.selectedTab(in: tabs),
               toolbar.selectedTab(in: originalTabs) == active, !current.sameTab(as: toolbar, in: active) {
                // A page may replace the content of an existing tab. Keep that tab open.
                let image = try WeChatCapture.contentImage(frame, toolbar: current)
                return Capture(image: image, scale: scale) {}
            }
            guard let first = tabs.first,
                  current.matchesLeadingTab(first, in: toolbar, original: firstOriginalTab) else { continue }
            if isShortLink && added == 2 { sawTwoNewTabs = true }
            let remainingShortLinkPlayer = isShortLink && added == 1 && sawTwoNewTabs
            let activeTab = current.selectedTab(in: tabs)
            let provisionalPlayer = isVideo && added == 1 && !lastAttempt && activeTab == tabs.last
            guard let target = (provisionalPlayer || remainingShortLinkPlayer) ? tabs.last :
                    Self.openedTab(in: tabs, baseline: baseline, platform: platform, lastAttempt: lastAttempt) else { continue }
            let switchedTab = activeTab != target
            if switchedTab {
                try clickTab(target, scale: scale, in: selected.windowID)
                try movePointerOffToolbar(in: selected.windowID)
                try await Task.sleep(for: isVideo ? .milliseconds(130) : .milliseconds(450))
                frame = try await capture.rawFrame(filter)
                current = try ToolbarPixels(frame, scale: scale)
                guard showsSelectedPlayer(current, beforeCollapse: tabs) else { continue }
            }
            let image = try WeChatCapture.contentImage(frame, toolbar: current)
            let closeTabs: @MainActor () async throws -> Void = {
                try await self.closeOpenedTabs(from: baseline, expectedCount: tabs.count, shortLink: isShortLink, scale: scale,
                                               filter: filter, windowID: selected.windowID, button: searchButton,
                                               originalToolbar: toolbar, firstOriginalTab: firstOriginalTab)
            }
            let reading = await Task.detached(priority: .userInitiated) { HeatReader.read(image, scale: scale) }.value
            let candidate = Capture(image: image, scale: scale, reading: reading, closeTabs: closeTabs)
            if reading.unavailableNotice != nil { return candidate }
            if reading.hasToolbar {
                guard isVideo else { return candidate }
                let playerWindow = try windowBounds(selected.windowID)
                let center = CGPoint(x: playerWindow.midX, y: playerWindow.midY)
                var playing = VideoPlayback.pauseControl(in: image, scale: scale) != nil
                if !playing {
                    // At wide window sizes the controls stay hidden until the pointer enters the player.
                    try movePointer(to: center, in: selected.windowID)
                    for delay in [100, 125] {
                        try await Task.sleep(for: .milliseconds(delay))
                        let hoveredFrame = try await capture.rawFrame(filter)
                        let hoveredToolbar = try ToolbarPixels(hoveredFrame, scale: scale)
                        guard showsSelectedPlayer(hoveredToolbar, beforeCollapse: tabs) else { break }
                        let hoveredImage = try WeChatCapture.contentImage(hoveredFrame, toolbar: hoveredToolbar)
                        if VideoPlayback.pauseControl(in: hoveredImage, scale: scale) != nil {
                            playing = true
                            break
                        }
                    }
                }
                if playing {
                    // The saved frame still belongs to the first work even if the video ends as we click.
                    try click(center, in: selected.windowID)
                    for attempt in 0..<2 {
                        try await Task.sleep(for: .milliseconds(320))
                        let pausedFrame = try await capture.rawFrame(filter)
                        let pausedToolbar = try ToolbarPixels(pausedFrame, scale: scale)
                        guard showsSelectedPlayer(pausedToolbar, beforeCollapse: tabs) else { break }
                        let pausedImage = try WeChatCapture.contentImage(pausedFrame, toolbar: pausedToolbar)
                        if let button = VideoPlayback.pauseControl(in: pausedImage, scale: scale) {
                            // Some player layouts leave the central picture click unhandled.
                            if attempt == 0 {
                                let bounds = try windowBounds(selected.windowID)
                                let point = CGPoint(x: bounds.minX + button.x / scale,
                                                    y: bounds.minY + pausedToolbar.layout.heightInPoints + button.y / scale)
                                try click(point, in: selected.windowID)
                            }
                            continue
                        }
                        let afterPause = await Task.detached(priority: .userInitiated) {
                            HeatReader.read(pausedImage, scale: scale)
                        }.value
                        if !reading.values.isEmpty,
                           reading.values.allSatisfy({ afterPause.values[$0.key] == $0.value }),
                           afterPause.values.count > reading.values.count {
                            return Capture(image: pausedImage, scale: scale, reading: afterPause, closeTabs: closeTabs)
                        }
                        break
                    }
                }
                return candidate
            }
            // Keep the confirmed page so its new tabs can be cleaned up if the interaction bar never appears.
            if !provisionalPlayer || remainingShortLinkPlayer { lastPageCapture = candidate }
        }
        if let lastPageCapture { return lastPageCapture }
        throw WeChatAutomationPause(message: "未确认微信打开了本条链接，请检查微信内容窗口和链接。")
    }

    nonisolated static func openedTab(in tabs: [Range<Int>], baseline: Int, platform: LinkPlatform,
                                     lastAttempt: Bool) -> Range<Int>? {
        let added = tabs.count - baseline
        if platform == .wechatVideo {
            // The first new tab is the redirect. Normally WeChat adds a second, player tab.
            return added == 2 || (added == 1 && lastAttempt) ? tabs.last : nil
        }
        return added == 1 ? tabs.last : nil
    }

    private func clickTab(_ tab: Range<Int>, scale: CGFloat, in windowID: CGWindowID) throws {
        let bounds = try windowBounds(windowID)
        // Center-left stays clear of the close control even when the tab bar is crowded.
        let x = CGFloat(tab.lowerBound) + CGFloat(tab.count) * 0.38
        try click(CGPoint(x: bounds.minX + x / scale, y: bounds.minY + 20), in: windowID)
    }

    private func movePointerOffToolbar(in windowID: CGWindowID) throws {
        let bounds = try windowBounds(windowID)
        try movePointer(to: CGPoint(x: bounds.minX + 24, y: bounds.midY), in: windowID)
    }

    private func movePointer(to target: CGPoint, in windowID: CGWindowID) throws {
        try checkFrontWindow(windowID, at: target)
        guard let move = CGEvent(mouseEventSource: nil, mouseType: .mouseMoved,
                                 mouseCursorPosition: target, mouseButton: .left) else {
            throw WeChatAutomationPause(message: "无法移动微信窗口内的鼠标指针。")
        }
        move.post(tap: .cghidEventTap)
    }

    private func closeOpenedTabs(from baseline: Int, expectedCount: Int, shortLink: Bool, scale: CGFloat,
                                 filter: SCContentFilter, windowID: CGWindowID, button: SearchButton,
                                 originalToolbar: ToolbarPixels, firstOriginalTab: Range<Int>) async throws {
        func snapshot() async throws -> (ToolbarPixels, [Range<Int>])? {
            _ = try windowBounds(windowID)
            let toolbar = try await ToolbarPixels(capture.rawFrame(filter), scale: scale)
            // While WeChat is laying out the tab strip, the search button can be momentarily hidden.
            guard let location = try? button.location(in: toolbar) else { return nil }
            let tabs = toolbar.tabs(before: location)
            guard let first = tabs.first,
                  toolbar.matchesLeadingTab(first, in: originalToolbar, original: firstOriginalTab) else { return nil }
            return (toolbar, tabs)
        }

        let maxCount = shortLink ? baseline + 2 : expectedCount
        let countToClose = shortLink ? baseline + 1 : expectedCount
        var closeSent = false
        for _ in 0..<(shortLink ? 26 : 16) {
            try await Task.sleep(for: .milliseconds(200))
            guard let (_, tabs) = try await snapshot() else { continue }
            if tabs.count == baseline { return }
            guard (baseline...maxCount).contains(tabs.count) else { break }
            guard !closeSent, tabs.count == countToClose, let target = tabs.last else { continue }

            try clickTab(target, scale: scale, in: windowID)
            try await Task.sleep(for: .milliseconds(120))
            guard let (focused, focusedTabs) = try await snapshot() else { continue }
            if focusedTabs.count == baseline { return }
            guard focusedTabs.count == countToClose, focusedTabs.count > baseline,
                  let selected = focusedTabs.last,
                  focused.selectedTab(in: focusedTabs) == selected else { continue }
            let bounds = try windowBounds(windowID)
            let point = CGPoint(x: bounds.minX + CGFloat(selected.lowerBound + selected.count / 2) / scale,
                                y: bounds.minY + 20)
            try checkFrontWindow(windowID, at: point)
            // A long link closes both new tabs from the player. A short link has already removed its redirect.
            try key(CGKeyCode(kVK_ANSI_W), modifiers: .maskCommand)
            closeSent = true
        }
        throw WeChatAutomationPause(message: "未能确认只关闭了本条新增的微信标签。请保留原来的「搜一搜」标签。")
    }

    private func submit(_ url: URL, windowID: CGWindowID, pointer: CGPoint,
                        filter: SCContentFilter, scale: CGFloat) async throws {
        try checkFrontWindow(windowID, at: pointer)
        let clipboard = NSPasteboard.general
        let items = clipboard.pasteboardItems ?? []
        let previous = items.map { item in
            let copy = NSPasteboardItem()
            for type in item.types {
                if let data = item.data(forType: type) { copy.setData(data, forType: type) }
            }
            return copy
        }
        clipboard.clearContents()
        let written = clipboard.setString(url.absoluteString, forType: .string)
        let changed = clipboard.changeCount
        defer {
            if clipboard.changeCount == changed {
                clipboard.clearContents()
                if !previous.isEmpty { clipboard.writeObjects(previous) }
            }
        }
        guard written else {
            throw WeChatAutomationPause(message: "无法把链接复制到剪贴板。")
        }
        try key(0, modifiers: .maskCommand)
        try key(9, modifiers: .maskCommand)
        try await Task.sleep(for: .milliseconds(300))
        try checkFrontWindow(windowID, at: pointer)
        let pasted = try await ToolbarPixels(capture.rawFrame(filter), scale: scale)
        try checkFrontWindow(windowID, at: pointer)
        guard clipboard.changeCount == changed, pasted.hasSearchOutline() else {
            throw WeChatAutomationPause(message: "微信网址框或剪贴板已变化，本条抓取已暂停。")
        }
        try key(36)
        try movePointerOffToolbar(in: windowID)
    }

    private func visibleWindows() -> [[String: Any]] {
        CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]] ?? []
    }

    private func bounds(_ window: [String: Any]) -> CGRect? {
        guard let value = window[kCGWindowBounds as String] as? [String: Any] else { return nil }
        return CGRect(dictionaryRepresentation: value as CFDictionary)
    }

    private func windowBounds(_ id: CGWindowID) throws -> CGRect {
        guard let selected = visibleWindows().first(where: { $0[kCGWindowNumber as String] as? CGWindowID == id }),
              let frame = bounds(selected) else {
            throw WeChatAutomationPause(message: "微信内容窗口已关闭、最小化或移到其他桌面。")
        }
        return frame
    }

    private func windowDescription(_ id: CGWindowID) -> [String: Any]? {
        (CGWindowListCopyWindowInfo(.optionIncludingWindow, id) as? [[String: Any]])?
            .first { $0[kCGWindowNumber as String] as? CGWindowID == id }
    }

    private func windowIsInFront(_ id: CGWindowID, at point: CGPoint, windows: [[String: Any]]) -> Bool {
        guard let front = NSWorkspace.shared.frontmostApplication?.bundleIdentifier,
              WeChatCapture.ownsWindow(front) else { return false }
        let hit = windows.first { $0[kCGWindowLayer as String] as? Int == 0 && bounds($0)?.contains(point) == true }
        return hit?[kCGWindowNumber as String] as? CGWindowID == id
    }

    private func waitForSearchWindow(_ id: CGWindowID, at offset: CGPoint) async throws -> CGRect {
        var attemptedRaise = false
        for attempt in 0..<20 {
            try Task.checkCancellation()
            let windows = visibleWindows()
            let selected = windows.first { $0[kCGWindowNumber as String] as? CGWindowID == id }
            if let selected, let frame = bounds(selected) {
                let point = CGPoint(x: frame.minX + offset.x, y: frame.minY + offset.y)
                if windowIsInFront(id, at: point, windows: windows) { return frame }
            }
            if attempt == 2 {
                // App activation ordinarily brings forward only WeChat's main and key windows.
                try await capture.activateWeChat(includingAllWindows: true)
            }
            if attempt >= 4, !attemptedRaise {
                let known = selected ?? windowDescription(id)
                if let known, let frame = bounds(known), let owner = known[kCGWindowOwnerPID as String] as? pid_t {
                    raiseWindow(ownedBy: owner, matching: frame)
                    attemptedRaise = true
                }
            }
            try await Task.sleep(for: .milliseconds(125))
        }
        _ = try windowBounds(id)
        throw WeChatAutomationPause(message: "未能把选定的「搜一搜」内容窗口切到前台。请将它移到前台后重试。")
    }

    private func raiseWindow(ownedBy pid: pid_t, matching frame: CGRect) {
        guard AXIsProcessTrusted() else { return }
        let app = AXUIElementCreateApplication(pid)
        AXUIElementSetMessagingTimeout(app, 0.4)
        var value: CFTypeRef?
        guard AXUIElementCopyAttributeValue(app, kAXWindowsAttribute as CFString, &value) == .success,
              let windows = value as? [AXUIElement] else { return }
        let matches = windows.filter { window in
            guard let position = geometry(of: window, attribute: kAXPositionAttribute, as: .cgPoint),
                  let size = geometry(of: window, attribute: kAXSizeAttribute, as: .cgSize) else { return false }
            var origin = CGPoint.zero
            var extent = CGSize.zero
            guard AXValueGetValue(position, .cgPoint, &origin),
                  AXValueGetValue(size, .cgSize, &extent) else { return false }
            return abs(origin.x - frame.minX) < 2 && abs(origin.y - frame.minY) < 2 &&
                abs(extent.width - frame.width) < 2 && abs(extent.height - frame.height) < 2
        }
        // Only raise an unambiguous match for the selected ScreenCaptureKit window.
        guard matches.count == 1, let window = matches.first else { return }
        AXUIElementPerformAction(window, kAXRaiseAction as CFString)
    }

    private func geometry(of window: AXUIElement, attribute: String, as type: AXValueType) -> AXValue? {
        var value: CFTypeRef?
        guard AXUIElementCopyAttributeValue(window, attribute as CFString, &value) == .success,
              let value, CFGetTypeID(value) == AXValueGetTypeID() else { return nil }
        let geometry = value as! AXValue
        return AXValueGetType(geometry) == type ? geometry : nil
    }

    private func checkFrontWindow(_ id: CGWindowID, at point: CGPoint) throws {
        try Task.checkCancellation()
        guard CGPreflightPostEventAccess(), windowIsInFront(id, at: point, windows: visibleWindows()) else {
            throw WeChatAutomationPause(message: "微信内容窗口需要在前台且搜索框未被其他窗口遮挡。")
        }
    }

    private func click(_ point: CGPoint, in id: CGWindowID) throws {
        try checkFrontWindow(id, at: point)
        for type: CGEventType in [.leftMouseDown, .leftMouseUp] {
            guard let event = CGEvent(mouseEventSource: nil, mouseType: type,
                                      mouseCursorPosition: point, mouseButton: .left) else {
                throw WeChatAutomationPause(message: "无法点击微信窗口。")
            }
            event.setIntegerValueField(.mouseEventClickState, value: 1)
            event.post(tap: .cghidEventTap)
        }
    }

    private func key(_ code: CGKeyCode, modifiers: CGEventFlags = []) throws {
        try Task.checkCancellation()
        for down in [true, false] {
            guard let event = CGEvent(keyboardEventSource: nil, virtualKey: code, keyDown: down) else {
                throw WeChatAutomationPause(message: "无法向微信发送按键。")
            }
            event.flags = modifiers
            event.post(tap: .cghidEventTap)
        }
    }

}

struct ToolbarPixels {
    enum Layout {
        case legacy, fixedRightSearch

        var heightInPoints: CGFloat { self == .fixedRightSearch ? 47 : 42 }
    }

    let image: CGImage
    let width: Int
    let height: Int
    let scale: CGFloat
    private let rgba: [UInt8]

    init(_ frame: CGImage, scale: CGFloat) throws {
        self.scale = scale
        let rect = CGRect(x: 0, y: 0, width: frame.width,
                          height: Int((Layout.fixedRightSearch.heightInPoints * scale).rounded()))
        guard let image = frame.cropping(to: rect),
              let context = CGContext(data: nil, width: image.width, height: image.height, bitsPerComponent: 8,
                                      bytesPerRow: image.width * 4, space: CGColorSpaceCreateDeviceRGB(),
                                      bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue),
              let bytes = context.data else {
            throw WeChatAutomationPause(message: "无法读取微信搜索栏。")
        }
        self.image = image
        width = image.width
        height = image.height
        context.draw(image, in: CGRect(origin: .zero, size: rect.size))
        rgba = Array(UnsafeBufferPointer(start: bytes.assumingMemoryBound(to: UInt8.self), count: width * height * 4))
    }

    func gray(_ x: Int, _ y: Int) -> Int {
        let i = (y * width + x) * 4
        return (Int(rgba[i]) + Int(rgba[i + 1]) + Int(rgba[i + 2])) / 3
    }

    var layout: Layout {
        // The fixed-right layout draws both tab edges lower than the old layout.
        // The first tab's x position varies with the navigation buttons on the left.
        let left = Int((82 * scale).rounded())
        let right = min(width, Int((350 * scale).rounded()))
        let top = Int((8 * scale).rounded())
        let bottom = Int((40 * scale).rounded()) - 1
        let background = Int((2 * scale).rounded())
        guard right > left, bottom < height else { return .legacy }

        var run = 0
        for x in left..<right {
            let threshold = gray(x, background) - 4
            if gray(x, top) <= threshold && gray(x, bottom) <= threshold {
                run += 1
                if run >= Int((40 * scale).rounded()) { return .fixedRightSearch }
            } else {
                run = 0
            }
        }
        return .legacy
    }

    func selectedTab(in tabs: [Range<Int>]) -> Range<Int>? {
        let newLayout = layout == .fixedRightSearch
        if newLayout && tabs.count == 1 { return tabs.first }
        let y = Int(((newLayout ? 12 : 7) * scale).rounded())
        let background = Int((2 * scale).rounded())
        guard y < height else { return nil }
        let selected = tabs.filter { tab in
            let x = tab.lowerBound + tab.count / 2
            return newLayout ? gray(x, y) <= gray(x, background) - 6 : gray(x, y) >= 246
        }
        return selected.count == 1 ? selected.first : nil
    }

    func tabs(before search: CGPoint) -> [Range<Int>] {
        let newLayout = layout == .fixedRightSearch
        let first = Int(((newLayout ? 82 : 125) * scale).rounded())
        let end = min(width, Int(search.x))
        let edge = newLayout ? Int((40 * scale).rounded()) - 1 : Int((35.5 * scale).rounded())
        let background = Int((2 * scale).rounded())
        let minimumContrast = newLayout ? 4 : 9
        guard end > first, edge < height else { return [] }
        // Tab bottoms have a continuous border. The narrower search button is excluded.
        var tabs: [Range<Int>] = []
        var start: Int?
        for x in first...end {
            if x < end && gray(x, edge) <= gray(x, background) - minimumContrast {
                if start == nil { start = x }
            } else if let left = start {
                if x - left >= Int((40 * scale).rounded()) { tabs.append(left..<x) }
                start = nil
            }
        }
        return tabs
    }

    func sameTab(as other: Self, in range: Range<Int>) -> Bool {
        guard width == other.width, height == other.height else { return false }
        let step = max(1, Int((3 * scale).rounded()))
        var samples = 0
        var changed = 0
        for y in stride(from: Int(11 * scale), to: min(height, Int(28 * scale)), by: step) {
            for x in stride(from: range.lowerBound + step, to: range.upperBound - step, by: step) {
                samples += 1
                if abs(gray(x, y) - other.gray(x, y)) > 15 { changed += 1 }
            }
        }
        return samples > 0 && changed * 35 < samples
    }

    func matchesLeadingTab(_ tab: Range<Int>, in reference: Self, original: Range<Int>) -> Bool {
        let step = max(1, Int(scale.rounded()))
        let left = 4 * step
        let right = min(62 * step, min(tab.count, original.count) - 18 * step)
        let bottom = min(29 * step, min(height, reference.height))
        guard scale == reference.scale, left < right, 11 * step < bottom,
              tab.lowerBound >= 0, tab.upperBound <= width,
              original.lowerBound >= 0, original.upperBound <= reference.width else { return false }

        // Compare the favicon and start of the title, ignoring the selection background and close control.
        for offset in [0, -1, 1, -2, 2] {
            var marked = 0
            var changed = 0
            for y in stride(from: 11 * step, to: bottom, by: step) {
                for x in stride(from: left, to: right, by: step) {
                    let currentInk = gray(tab.lowerBound + x + offset, y) < 155
                    let originalInk = reference.gray(original.lowerBound + x, y) < 155
                    if originalInk { marked += 1 }
                    if currentInk != originalInk { changed += 1 }
                }
            }
            if marked >= 12 && changed * 3 <= marked { return true }
        }
        return false
    }

    func hasSearchOutline() -> Bool {
        // The input expands in different directions in the two layouts.
        for y in 0..<Int((layout.heightInPoints * scale).rounded()) {
            var run = 0
            for x in 0..<width {
                let i = (y * width + x) * 4
                let green = Int(rgba[i + 1])
                if green > 105 && green > Int(rgba[i]) + 30 && green > Int(rgba[i + 2]) + 20 {
                    run += 1
                    if run > Int(110 * scale) { return true }
                } else {
                    run = 0
                }
            }
        }
        return false
    }
}

private struct SearchButton {
    let layout: ToolbarPixels.Layout
    let yInPoints: CGFloat
    let distanceFromRight: CGFloat
    let samples: [Int]

    init(toolbar: ToolbarPixels, point: CGPoint) throws {
        layout = toolbar.layout
        yInPoints = point.y / toolbar.scale
        distanceFromRight = (CGFloat(toolbar.width) - point.x) / toolbar.scale
        let center = (Int(point.x.rounded()), Int(point.y.rounded()))
        let step = max(1, Int(toolbar.scale.rounded()))
        let radius = 8 * step
        guard center.0 >= radius, center.0 + radius < toolbar.width,
              center.1 >= radius, center.1 + radius < toolbar.height else {
            throw WeChatAutomationPause(message: "请标记放大镜图标的中心。")
        }
        samples = stride(from: -radius, through: radius, by: 2 * step).flatMap { dy in
            stride(from: -radius, through: radius, by: 2 * step).map { dx in
                toolbar.gray(center.0 + dx, center.1 + dy)
            }
        }
        guard (samples.max() ?? 0) - (samples.min() ?? 0) > 85 else {
            throw WeChatAutomationPause(message: "所标记的位置没有读到放大镜轮廓，请重新标记。")
        }
    }

    func location(in toolbar: ToolbarPixels) throws -> CGPoint {
        guard toolbar.layout == layout else {
            throw WeChatAutomationPause(message: "微信标签栏布局已变化，请重新标记顶部放大镜。")
        }
        let step = max(1, Int(toolbar.scale.rounded()))
        let radius = 8 * step
        let y = Int((yInPoints * toolbar.scale).rounded())
        let minY = max(radius, y - 3 * step)
        let maxY = min(toolbar.height - radius - 1, y + 3 * step)
        guard minY <= maxY, toolbar.width > radius * 2 else {
            throw WeChatAutomationPause(message: "微信标签栏尺寸已经变化。")
        }
        let offsets = stride(from: -radius, through: radius, by: 2 * step)
        let candidates = radius..<(toolbar.width - radius)
        let expectedX = toolbar.width - Int((distanceFromRight * toolbar.scale).rounded())
        let drift = 12 * step
        let searchRange = layout == .fixedRightSearch
            ? ((expectedX - drift)..<(expectedX + drift + 1)).clamped(to: candidates)
            : candidates
        var matches: [(Int, CGPoint)] = []
        for x in searchRange {
            var best = (11 * samples.count, CGPoint.zero)
            for candidateY in minY...maxY {
                var difference = 0
                var offset = 0
                for dy in offsets {
                    for dx in offsets {
                        difference += abs(toolbar.gray(x + dx, candidateY + dy) - samples[offset])
                        offset += 1
                    }
                    if difference >= best.0 { break }
                }
                if difference < best.0 { best = (difference, CGPoint(x: x, y: candidateY)) }
            }
            if best.1 != .zero { matches.append(best) }
        }
        guard let best = matches.min(by: { $0.0 < $1.0 }),
              !matches.contains(where: { abs($0.1.x - best.1.x) > CGFloat(radius) && $0.0 <= best.0 + samples.count * 3 }) else {
            throw WeChatAutomationPause(message: "没有唯一识别到微信顶部放大镜，请重新标记。")
        }
        return best.1
    }
}

private final class ToolbarPreview: NSView {
    private let image: CGImage
    private let overview: NSImage
    private let zoomWidth: Int
    private var zoomStart: Int
    private(set) var selection: CGPoint?
    var onSelection: (() -> Void)?
    override var isFlipped: Bool { true }

    init(image: CGImage, maxWidth: CGFloat) {
        self.image = image
        overview = NSImage(cgImage: image, size: .zero)
        let width = min(860, max(420, maxWidth), CGFloat(image.width))
        zoomWidth = min(image.width, image.height * 5)
        zoomStart = max(0, min(image.width - zoomWidth, image.width / 4 - zoomWidth / 2))
        let overviewHeight = width * CGFloat(image.height) / CGFloat(image.width)
        let zoomHeight = width * CGFloat(image.height) / CGFloat(zoomWidth)
        super.init(frame: CGRect(x: 0, y: 0, width: width, height: overviewHeight + 12 + zoomHeight))
    }

    required init?(coder: NSCoder) { nil }

    private var overviewRect: CGRect {
        CGRect(x: 0, y: 0, width: bounds.width, height: bounds.width * CGFloat(image.height) / CGFloat(image.width))
    }

    private var zoomRect: CGRect {
        let top = overviewRect.maxY + 12
        return CGRect(x: 0, y: top, width: bounds.width, height: max(0, bounds.height - top))
    }

    override func draw(_ dirtyRect: NSRect) {
        let small = overviewRect
        overview.draw(in: small, from: .zero, operation: .sourceOver, fraction: 1, respectFlipped: true, hints: nil)
        let scale = small.width / CGFloat(image.width)
        let region = NSBezierPath(roundedRect: CGRect(x: CGFloat(zoomStart) * scale, y: 0,
                                                      width: CGFloat(zoomWidth) * scale, height: small.height)
            .insetBy(dx: 1, dy: 1), xRadius: 4, yRadius: 4)
        NSColor.controlAccentColor.setStroke()
        region.lineWidth = 2
        region.stroke()

        let large = zoomRect
        if let region = image.cropping(to: CGRect(x: zoomStart, y: 0, width: zoomWidth, height: image.height)) {
            let detail = NSImage(cgImage: region, size: .zero)
            detail.draw(in: large, from: .zero, operation: .sourceOver, fraction: 1, respectFlipped: true, hints: nil)
        }
        if let selection {
            let x = large.minX + (selection.x - CGFloat(zoomStart)) * large.width / CGFloat(zoomWidth)
            let y = large.minY + selection.y * large.height / CGFloat(image.height)
            let circle = NSBezierPath(ovalIn: CGRect(x: x - 12, y: y - 12, width: 24, height: 24))
            circle.lineWidth = 3
            circle.stroke()
        }
    }

    override func mouseDown(with event: NSEvent) {
        let point = convert(event.locationInWindow, from: nil)
        if overviewRect.contains(point) {
            let x = Int(point.x * CGFloat(image.width) / overviewRect.width)
            zoomStart = max(0, min(image.width - zoomWidth, x - zoomWidth / 2))
            selection = nil
        } else if zoomRect.contains(point) {
            let x = CGFloat(zoomStart) + (point.x - zoomRect.minX) * CGFloat(zoomWidth) / zoomRect.width
            let y = (point.y - zoomRect.minY) * CGFloat(image.height) / zoomRect.height
            selection = CGPoint(x: x, y: y)
        } else {
            return
        }
        needsDisplay = true
        onSelection?()
    }
}
