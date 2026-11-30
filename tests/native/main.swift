import AppKit
import LocalAuthentication

// This separate test executable returns success with the viewer offscreen, as a system panel can.
final class PanelAuthentication: LAContext {
    override func canEvaluatePolicy(_ policy: LAPolicy, error: NSErrorPointer) -> Bool { true }

    override func evaluatePolicy(_ policy: LAPolicy, localizedReason: String,
                                 reply: @escaping @Sendable (Bool, Error?) -> Void) {
        DispatchQueue.main.async {
            guard let window = NSApp.keyWindow else { exit(1) }
            window.orderOut(nil)
            NSApp.deactivate()
            DispatchQueue.main.async {
                guard !window.isVisible, !window.isKeyWindow else { exit(1) }
                reply(true, nil)
            }
        }
    }
}

let app = NSApplication.shared
let viewer = TermsWindow(context: PanelAuthentication())
app.setActivationPolicy(.accessory)
app.delegate = viewer

let expected = "Blocked\n\nsample blocked term\n\n\nPermitted\n\nsample permitted term"
var displayed: NSTextView?
let center = NotificationCenter.default
center.addObserver(forName: NSTextStorage.didProcessEditingNotification, object: nil, queue: .main) { _ in
    DispatchQueue.main.async {
        guard displayed == nil, app.isActive, let window = app.keyWindow, window.isVisible,
              let scroll = window.contentView as? NSScrollView, let text = scroll.documentView as? NSTextView,
              text.string == expected, !text.isEditable, !text.visibleRect.isEmpty else { return }
        displayed = text
        app.deactivate()
    }
}
center.addObserver(forName: NSApplication.willTerminateNotification, object: nil, queue: .main) { _ in
    exit(displayed?.string == "" ? 0 : 1)
}
DispatchQueue.main.asyncAfter(deadline: .now() + 15) { exit(2) }
app.run()
