import AppKit
import Foundation

// Each request contains one client’s rows, with their original spreadsheet indices.
struct Item: Decodable {
    let index: Int
    let url: String
}

struct Job: Decodable {
    let client: String
    let metrics: Bool
    let repair: Bool
    let items: [Item]
}

func send(_ event: [String: Any]) {
    guard var data = try? JSONSerialization.data(withJSONObject: event) else { exit(2) }
    data.append(10)
    FileHandle.standardOutput.write(data)
}

func result(_ item: Item, _ status: String, _ detail: String, _ fields: [String: String] = [:]) {
    var row = fields
    row["链接状态"] = status
    row["说明"] = detail
    send(["index": item.index, "row": row])
}

func notes(_ job: Job, stop: StopToken) throws {
    var inputs: [NoteInput] = []
    var items: [Item] = []
    func flush() throws {
        guard !inputs.isEmpty else { return }
        let options = JobOptions(repair: job.repair, metrics: job.metrics)
        let settings = UserDefaults(suiteName: "com.starlightbananice.xhsnotetoolkit")
        try NoteRunner(stop: stop).run(inputs: inputs, options: options,
            adbPath: settings?.string(forKey: "adbPath") ?? "", serial: settings?.string(forKey: "serial") ?? "",
            progress: { offset, note in
                guard note.status != "处理中", note.status != "未完成" else { return }
                let status = note.successful ? "正常" : note.status
                var fields = ["作者": note.author, "点赞": note.likes,
                              "收藏": note.collects, "评论/回复": note.comments]
                if job.repair {
                    fields["分享链接"] = note.shareURL
                    fields["展开链接"] = note.expandedURL
                    fields["分享文案"] = note.shareText
                }
                result(items[offset], status, note.detail, fields)
            }, message: { send(["message": $0]) })
        inputs.removeAll()
        items.removeAll()
    }
    for item in job.items {
        try stop.check()
        guard let url = URL(string: item.url), Links.official(url),
              Links.noteID(url) != nil || (Links.isShort(url) && url.path.count > 1) else {
            try flush()
            result(item, "不支持", "请提供小红书笔记长链或官方分享短链。")
            continue
        }
        inputs.append(NoteInput(original: url.absoluteString, noteID: Links.noteID(url) ?? ""))
        items.append(item)
    }
    try flush()
}

@MainActor
final class WeChatSession {
    private let automation = WeChatAutomation(capture: WeChatCapture())
    private(set) var selectingWindow = false

    private func prepare() async throws {
        let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 920, height: 420),
                              styleMask: [.titled], backing: .buffered, defer: false)
        window.title = "链接热度抓取 · 微信窗口设置"
        window.center()
        selectingWindow = true
        defer {
            selectingWindow = false
            window.orderOut(nil)
        }
        do {
            try await automation.prepare(in: window, showInstructions: false)
        } catch {
            automation.reset()
            throw error
        }
    }

    func run(_ job: Job, stop: StopToken) async throws {
        var first = true
        for item in job.items {
            try stop.check()
            guard let url = URL(string: item.url), let platform = LinkPlatform(url) else {
                result(item, "不支持", "请提供公众号文章或视频号分享链接。")
                continue
            }
            if first {
                // Revalidate the cached window once per batch without presenting a sheet.
                try await prepare()
                first = false
                try stop.check()
            }
            try await read(item, url: url, platform: platform, metrics: job.metrics)
        }
    }

    private func read(_ item: Item, url: URL, platform: LinkPlatform, metrics: Bool) async throws {
        send(["message": "正在读取第 \(item.index) 条，请勿操作微信。"])
        let capture = try await automation.capturePage(url: url, platform: platform, waitForActivation: true)
        var cleanupError: Error?
        do { try await capture.closeTabs() } catch { cleanupError = error }
        let reading = capture.reading ?? HeatReader.read(capture.image, scale: capture.scale)
        let status: String
        if reading.unavailableNotice != nil { status = reading.status }
        else if !reading.hasToolbar { status = "未识别互动栏" }
        else if !metrics || reading.status == "已抓取" { status = "正常" }
        else { status = reading.status }
        var fields: [String: String] = [:]
        if metrics {
            fields["点赞"] = reading.values[.likes]
            fields["分享/转发"] = reading.values[.shares]
            fields["推荐"] = reading.values[.recommendations]
            fields["评论/回复"] = reading.values[.comments]
        }
        let hint = reading.hasToolbar ? "页面未显示或未识别的数值已留空。" : "未识别到微信互动栏，无法确认页面状态。"
        result(item, status, reading.unavailableNotice ?? (status == "正常" ? "" : hint), fields)
        if let cleanupError { throw cleanupError }
    }
}

@MainActor var wechat: WeChatSession?
let requests = AsyncStream<(Job, StopToken)> { stream in
    DispatchQueue.global().async {
        var active: StopToken?
        func cancel() {
            active?.stop()
            Task { @MainActor in if wechat?.selectingWindow == true { exit(0) } }
        }
        while let line = readLine() {
            if line == "stop" {
                cancel()
                continue
            }
            guard let job = try? JSONDecoder().decode(Job.self, from: Data(line.utf8)) else { exit(2) }
            let token = StopToken()
            active = token
            stream.yield((job, token))
        }
        cancel()
        stream.finish()
    }
}

MainActor.assumeIsolated {
    let app = NSApplication.shared
    app.setActivationPolicy(.accessory)
    Task { @MainActor in
        for await (job, stop) in requests {
            do {
                switch job.client {
                case "小红书":
                    try await Task.detached { try notes(job, stop: stop) }.value
                case "微信":
                    let session = wechat ?? WeChatSession()
                    wechat = session
                    try await session.run(job, stop: stop)
                default: exit(2)
                }
            } catch {
                let detail = error is CancellationError ? "已取消微信窗口设置。" : error.localizedDescription
                send(["error": detail.replacingOccurrences(of: "微信链接热度抓取", with: "链接热度抓取")])
            }
            send(["done": true])
        }
        exit(0)
    }
    app.run()
}
