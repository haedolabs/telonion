import AppKit

let app = NSApplication.shared
let viewer = TermsWindow()
app.setActivationPolicy(.accessory)
app.delegate = viewer
app.run()
