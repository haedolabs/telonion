import AppKit
import LocalAuthentication

// Authentication, receiving the private pipe, and displaying it are distinct steps.
// A late callback cannot reopen a viewer that closed or lost focus.
struct RevealGate {
    private enum Phase { case locked, authenticating, authenticated, reading, visible, closed }
    private var phase = Phase.locked
    var closed: Bool { phase == .closed }

    mutating func beginAuthentication(focused: Bool) -> Bool {
        guard phase == .locked, focused else { return false }
        phase = .authenticating
        return true
    }

    mutating func authenticate(_ success: Bool) {
        guard phase == .authenticating else { return }
        phase = success ? .authenticated : .closed
    }

    mutating func beginReading(focused: Bool) -> Bool {
        guard phase == .authenticated, focused else { return false }
        phase = .reading
        return true
    }

    mutating func show(focused: Bool) -> Bool {
        guard phase == .reading else { return false }
        phase = focused ? .visible : .closed
        return focused
    }

    mutating func loseFocus() {
        // The system panel can still own focus after its success callback. No terms have been requested yet.
        if phase != .authenticating && phase != .authenticated { close() }
    }

    mutating func close() { phase = .closed }
}

private struct Terms: Decodable {
    let blocked: [String]
    let permitted: [String]

    var text: String {
        func section(_ title: String, _ entries: [String]) -> String {
            return title + "\n\n" + (entries.isEmpty ? "None configured." : entries.joined(separator: "\n"))
        }
        return section("Blocked", blocked) + "\n\n\n" + section("Permitted", permitted)
    }
}

final class TermsWindow: NSObject, NSApplicationDelegate, NSWindowDelegate {
    private let context: LAContext
    private let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 560, height: 400),
                                  styleMask: [.titled, .closable, .resizable], backing: .buffered, defer: false)
    private let text = NSTextView()
    private var gate = RevealGate()
    private var finishing = false
    private var focused: Bool { NSApp.isActive && window.isKeyWindow && window.isVisible }

    init(context: LAContext = LAContext()) {
        self.context = context
        super.init()
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        window.title = "Telonion™ — Configured terms"
        window.isRestorable = false
        window.isReleasedWhenClosed = false
        window.sharingType = .none
        window.collectionBehavior = [.moveToActiveSpace, .fullScreenAuxiliary]
        window.tabbingMode = .disallowed
        window.delegate = self

        let scroll = NSScrollView(frame: window.contentView!.bounds)
        scroll.hasVerticalScroller = true
        text.frame = scroll.contentView.bounds
        text.autoresizingMask = [.width]
        text.isVerticallyResizable = true
        text.textContainer?.widthTracksTextView = true
        text.textContainerInset = NSSize(width: 16, height: 16)
        text.font = .monospacedSystemFont(ofSize: 14, weight: .regular)
        text.isRichText = false
        text.isEditable = false
        text.isSelectable = false
        text.allowsUndo = false
        text.isContinuousSpellCheckingEnabled = false
        text.isAutomaticDataDetectionEnabled = false
        text.string = "Authenticate with macOS to view the configured terms."
        scroll.documentView = text
        window.contentView = scroll
        window.center()

        let workspace = NSWorkspace.shared.notificationCenter
        for name in [NSWorkspace.sessionDidResignActiveNotification, NSWorkspace.willSleepNotification,
                     NSWorkspace.screensDidSleepNotification] {
            workspace.addObserver(self, selector: #selector(lockScreen(_:)), name: name, object: nil)
        }
        DistributedNotificationCenter.default().addObserver(self, selector: #selector(lockScreen(_:)),
            name: Notification.Name("com.apple.screenIsLocked"), object: nil)

        presentWindow()
    }

    // Called only for the initial prompt and its successful reply, while the window contains status text.
    private func presentWindow() {
        if NSApp.isHidden { NSApp.unhide(nil) }
        NSApp.activate(ignoringOtherApps: true)
        window.makeKeyAndOrderFront(nil)
        if !focused { window.orderFrontRegardless() }
        advanceIfFocused()
    }

    private func authenticate() {
        context.touchIDAuthenticationAllowableReuseDuration = 0
        guard context.canEvaluatePolicy(.deviceOwnerAuthentication, error: nil) else {
            text.string = "macOS authentication is unavailable."
            DispatchQueue.main.asyncAfter(deadline: .now() + 5) { self.finish() }
            return
        }
        context.evaluatePolicy(.deviceOwnerAuthentication, localizedReason: "View the configured Telonion terms.") {
            success, _ in
            DispatchQueue.main.async {
                self.gate.authenticate(success)
                guard !self.gate.closed else { self.finish(); return }
                DispatchQueue.main.asyncAfter(deadline: .now() + 60) { self.finish() }
                self.text.string = "Authenticated. Select this window to view the terms."
                self.presentWindow()
            }
        }
    }

    private func advanceIfFocused() {
        if gate.beginAuthentication(focused: focused) {
            authenticate()
            return
        }
        guard gate.beginReading(focused: focused) else { return }
        window.hidesOnDeactivate = true
        text.string = "Reading the repository policy."
        DispatchQueue.global(qos: .userInitiated).async {
            FileHandle.standardOutput.write(Data([1]))   // authentication signal; never write terms here
            let data = FileHandle.standardInput.readDataToEndOfFile()
            let terms = try? JSONDecoder().decode(Terms.self, from: data)
            DispatchQueue.main.async {
                guard self.gate.show(focused: self.focused) else { self.finish(); return }
                self.text.string = terms?.text ?? "The repository policy could not be read."
            }
        }
    }

    private func focusLost() {
        gate.loseFocus()
        if gate.closed { finish() }
    }

    private func finish() {
        guard !finishing else { return }
        finishing = true
        gate.close()
        context.invalidate()
        text.string = ""
        window.orderOut(nil)
        NSApp.terminate(nil)
    }

    @objc private func lockScreen(_ notification: Notification) { finish() }
    func windowDidBecomeKey(_ notification: Notification) { advanceIfFocused() }
    func applicationDidBecomeActive(_ notification: Notification) { advanceIfFocused() }
    func windowDidResignKey(_ notification: Notification) { focusLost() }
    func applicationWillResignActive(_ notification: Notification) { focusLost() }
    func windowWillClose(_ notification: Notification) { finish() }
}
