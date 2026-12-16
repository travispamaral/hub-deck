// Deck menu bar helper.
// Shows a menu bar icon and runs the deck daemon (deck.py) only while the desk display is connected.
// Away from the desk it idles: no icon, no daemon, no open ports.
import AppKit

final class AppDelegate: NSObject, NSApplicationDelegate, NSMenuDelegate {
    private let repo: URL
    private let port: Int
    private let deskMatch: String
    private let supportDir = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support/Deck")
    private let logURL = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Logs/Deck/deck.log")

    private var statusItem: NSStatusItem?
    private var daemon: Process?
    private var state: [String: Any] = [:]
    private var forced = false      // opened by hand while away from the desk
    private var wasAtDesk = false
    private var quitting = false
    private var pollTimer: Timer?
    private var pending: DispatchWorkItem?
    private var leaving: DispatchWorkItem?
    private var termSource: DispatchSourceSignal?

    private var autoCast: Bool {
        get { UserDefaults.standard.object(forKey: "autoCast") as? Bool ?? true }
        set { UserDefaults.standard.set(newValue, forKey: "autoCast") }
    }

    private lazy var session: URLSession = {
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = 4
        config.connectionProxyDictionary = [:]
        return URLSession(configuration: config)
    }()

    override init() {
        let path = Bundle.main.object(forInfoDictionaryKey: "DeckRepoPath") as? String
            ?? FileManager.default.currentDirectoryPath
        repo = URL(fileURLWithPath: path)
        let supportConfig = supportDir.appendingPathComponent("config.json")
        let repoConfig = repo.appendingPathComponent("config.json")
        let configURL = FileManager.default.fileExists(atPath: supportConfig.path) ? supportConfig : repoConfig
        let data = (try? Data(contentsOf: configURL)) ?? Data()
        let config = ((try? JSONSerialization.jsonObject(with: data)) as? [String: Any]) ?? [:]
        port = config["editor_port"] as? Int ?? 8767
        deskMatch = (config["desk_display"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        super.init()
    }

    // MARK: Lifecycle

    func applicationDidFinishLaunching(_ note: Notification) {
        NotificationCenter.default.addObserver(self, selector: #selector(screensChanged),
                                               name: NSApplication.didChangeScreenParametersNotification, object: nil)
        // Treat SIGTERM like Quit, so the daemon can close the deck on the Hub before it exits.
        signal(SIGTERM, SIG_IGN)
        let source = DispatchSource.makeSignalSource(signal: SIGTERM, queue: .main)
        source.setEventHandler { NSApp.terminate(nil) }
        source.resume()
        termSource = source
        wasAtDesk = atDesk
        evaluate()
        pollTimer = Timer.scheduledTimer(withTimeInterval: 4, repeats: true) { [weak self] _ in self?.poll() }
    }

    /// Opening Deck.app again while it runs: show the icon even away from the desk, and open the editor.
    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        forced = true
        evaluate()
        openEditor(attempt: 0)
        return false
    }

    func applicationWillTerminate(_ note: Notification) {
        quitting = true
        guard let daemon, daemon.isRunning else { return }
        daemon.terminate()  // SIGTERM: the daemon closes the deck on the Hub before it exits
        let deadline = Date().addingTimeInterval(5)
        while daemon.isRunning && Date() < deadline { usleep(100_000) }
    }

    // MARK: Desk detection

    private var atDesk: Bool {
        if deskMatch.isEmpty { return true }
        return NSScreen.screens.contains { $0.localizedName.range(of: deskMatch, options: .caseInsensitive) != nil }
    }

    @objc private func screensChanged() {
        pending?.cancel()
        let work = DispatchWorkItem { [weak self] in
            guard let self else { return }
            let now = self.atDesk
            if self.wasAtDesk && !now { self.forced = false }
            self.wasAtDesk = now
            self.evaluate()
        }
        pending = work
        DispatchQueue.main.asyncAfter(deadline: .now() + 2, execute: work)
    }

    private func evaluate() {
        leaving?.cancel()
        if atDesk || forced {
            showItem()
            startDaemon()
        } else if daemon != nil {
            // The desk display can drop out for a few seconds (cable, dock, monitor waking).
            // Only shut down if it is still gone after 30 seconds.
            let work = DispatchWorkItem { [weak self] in
                guard let self, !(self.atDesk || self.forced) else { return }
                self.stopDaemon()
                self.hideItem()
            }
            leaving = work
            DispatchQueue.main.asyncAfter(deadline: .now() + 30, execute: work)
        } else {
            hideItem()
        }
    }

    // MARK: Daemon

    private func startDaemon() {
        guard daemon == nil else { return }
        let python = repo.appendingPathComponent(".venv/bin/python")
        guard FileManager.default.isExecutableFile(atPath: python.path) else {
            state = ["status": "missing"]
            updateIcon()
            return
        }
        try? FileManager.default.createDirectory(at: logURL.deletingLastPathComponent(), withIntermediateDirectories: true)
        if let size = try? FileManager.default.attributesOfItem(atPath: logURL.path)[.size] as? Int, size > 1_000_000 {
            try? FileManager.default.removeItem(at: logURL)
        }
        if !FileManager.default.fileExists(atPath: logURL.path) { FileManager.default.createFile(atPath: logURL.path, contents: nil) }
        let log = try? FileHandle(forWritingTo: logURL)
        _ = try? log?.seekToEnd()

        let process = Process()
        process.executableURL = python
        process.arguments = [repo.appendingPathComponent("deck.py").path, "--watch-parent"] + (autoCast ? ["--cast"] : [])
        process.currentDirectoryURL = repo
        var env = ProcessInfo.processInfo.environment
        env["PYTHONUNBUFFERED"] = "1"
        process.environment = env
        process.standardOutput = log
        process.standardError = log
        process.terminationHandler = { [weak self] finished in
            DispatchQueue.main.async { self?.daemonExited(finished) }
        }
        do {
            try process.run()
            daemon = process
        } catch {
            state = ["status": "missing"]
        }
        updateIcon()
    }

    private func stopDaemon() {
        daemon?.terminate()
    }

    private func daemonExited(_ finished: Process) {
        guard finished === daemon else { return }
        daemon = nil
        state = [:]
        updateIcon()
        if !quitting && (atDesk || forced) {
            DispatchQueue.main.asyncAfter(deadline: .now() + 5) { [weak self] in self?.evaluate() }
        }
    }

    // MARK: Talking to the daemon (127.0.0.1 only, with the token it wrote)

    private var token: String? {
        (try? String(contentsOf: supportDir.appendingPathComponent("token"), encoding: .utf8))?
            .trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private func request(_ path: String, body: [String: Any]? = nil, done: (([String: Any]?) -> Void)? = nil) {
        guard let token, let url = URL(string: "http://127.0.0.1:\(port)\(path)") else { done?(nil); return }
        var req = URLRequest(url: url)
        req.setValue(token, forHTTPHeaderField: "X-Deck-Token")
        if let body {
            req.httpMethod = "POST"
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try? JSONSerialization.data(withJSONObject: body)
        }
        session.dataTask(with: req) { data, _, _ in
            let json = data.flatMap { try? JSONSerialization.jsonObject(with: $0) } as? [String: Any]
            DispatchQueue.main.async { done?(json) }
        }.resume()
    }

    private func poll() {
        guard daemon != nil else { return }
        request("/api/state") { [weak self] json in
            guard let self, let json else { return }
            self.state = json
            self.updateIcon()
        }
    }

    // MARK: Menu bar

    private func showItem() {
        guard statusItem == nil else { return }
        let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        let menu = NSMenu()
        menu.delegate = self
        item.menu = menu
        statusItem = item
        updateIcon()
    }

    private func hideItem() {
        guard let item = statusItem else { return }
        NSStatusBar.system.removeStatusItem(item)
        statusItem = nil
    }

    private var statusText: String {
        let hub = state["hub"] as? String ?? "the Hub"
        switch state["status"] as? String {
        case "showing": return "Showing on \(hub)"
        case "starting": return "Starting on \(hub)…"
        case "busy": return "\(hub) is busy. Waiting for it to finish."
        case "retrying": return "Trying to reach \(hub)…"
        case "off": return "Not showing on \(hub)"
        case "missing": return "Deck is not set up. Run ./install.sh and ./setup.sh"
        default: return "Starting…"
        }
    }

    private func updateIcon() {
        let showing = (state["status"] as? String) == "showing"
        let image = NSImage(systemSymbolName: showing ? "square.grid.3x3.fill" : "square.grid.3x3",
                            accessibilityDescription: "Deck")
        image?.isTemplate = true
        statusItem?.button?.image = image
        statusItem?.button?.toolTip = statusText
    }

    func menuNeedsUpdate(_ menu: NSMenu) {
        menu.removeAllItems()
        menu.addItem(disabled(statusText))
        if state["warning"] is String { menu.addItem(disabled("Needs attention. See Edit squares…")) }
        menu.addItem(.separator())
        let want = state["want"] as? Bool ?? false
        menu.addItem(item(want ? "Stop showing" : "Show on Hub", #selector(toggleCast)))
        menu.addItem(item("Edit squares…", #selector(editSquares), key: "e"))
        menu.addItem(.separator())
        let auto = item("Show automatically at my desk", #selector(toggleAuto))
        auto.state = autoCast ? .on : .off
        menu.addItem(auto)
        menu.addItem(item("Open log", #selector(openLog)))
        menu.addItem(.separator())
        menu.addItem(item("Quit Deck", #selector(quit), key: "q"))
    }

    private func disabled(_ title: String) -> NSMenuItem {
        let item = NSMenuItem(title: title, action: nil, keyEquivalent: "")
        item.isEnabled = false
        return item
    }

    private func item(_ title: String, _ action: Selector, key: String = "") -> NSMenuItem {
        let item = NSMenuItem(title: title, action: action, keyEquivalent: key)
        item.target = self
        return item
    }

    @objc private func toggleCast() {
        let want = state["want"] as? Bool ?? false
        request("/api/cast", body: ["on": !want]) { [weak self] json in
            guard let self, let json else { return }
            self.state = json
            self.updateIcon()
        }
    }

    @objc private func editSquares() {
        openEditor(attempt: 0)
    }

    /// The daemon may have only just started; wait for it to answer before opening the page.
    private func openEditor(attempt: Int) {
        request("/api/state") { [weak self] json in
            guard let self else { return }
            if json != nil, let token = self.token, let url = URL(string: "http://127.0.0.1:\(self.port)/#t=\(token)") {
                NSWorkspace.shared.open(url)
            } else if attempt < 10 {
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { self.openEditor(attempt: attempt + 1) }
            }
        }
    }

    @objc private func toggleAuto() {
        autoCast.toggle()
    }

    @objc private func openLog() {
        NSWorkspace.shared.open(logURL)
    }

    @objc private func quit() {
        NSApp.terminate(nil)
    }
}

@main
struct DeckApp {
    static func main() {
        let app = NSApplication.shared
        let delegate = AppDelegate()
        app.delegate = delegate
        app.setActivationPolicy(.accessory)
        app.run()
    }
}
