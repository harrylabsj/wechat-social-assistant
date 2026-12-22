import AppKit
import Foundation

// Only service phases and a numeric badge arrive on stdin. No window titles, images or messages.
let application = NSApplication.shared
application.setActivationPolicy(.accessory)
let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
let menu = NSMenu()
menu.autoenablesItems = false
let summary = NSMenuItem(title: "微信助手 · 启动中", action: nil, keyEquivalent: "")
summary.isEnabled = false
menu.addItem(summary)
menu.addItem(.separator())

final class Controls: NSObject {
    @objc func selectAction(_ sender: NSMenuItem) {
        guard let action = sender.representedObject as? String else { return }
        print(action)
        fflush(stdout)
    }

    func add(_ label: String, _ action: String) -> NSMenuItem {
        let button = NSMenuItem(title: label, action: #selector(selectAction(_:)), keyEquivalent: "")
        button.target = self
        button.representedObject = action
        menu.addItem(button)
        return button
    }
}

let controls = Controls()
let brief = controls.add("查看今日简报", "open_brief")
menu.addItem(.separator())
let pause = controls.add("暂停采集", "watch_pause")
let resume = controls.add("恢复前台微信采集", "watch_resume")
let stop = controls.add("停止本次服务", "watch_stop")
let statusOnly = CommandLine.arguments.contains("--status-only")
if statusOnly {
    item.button?.toolTip = "微信采集状态 · 请在 WorkBuddy 中管理"
} else {
    item.menu = menu
}
item.button?.title = "微信助手"
DispatchQueue.global().async {
    while let line = readLine() {
        let parts = line.split(separator: " ")
        guard parts.count == 2, let count = Int(parts[1]), (-1...3).contains(count) else { continue }
        let phase = String(parts[0])
        DispatchQueue.main.async {
            let titles = ["running": "微信采集", "paused": "微信已暂停", "scheduled": "微信待采集",
                          "error": "微信采集异常", "stopping": "微信停止中"]
            let badge = count == -1 ? " •" : (count > 0 ? " · \(count)" : "")
            item.button?.title = (titles[phase] ?? "微信助手") + badge
            brief.title = count == -1 ? "今日简报已就绪 · 暂无建议" :
                (count > 0 ? "今日简报 · \(count) 项建议" : "查看今日简报")
            summary.title = phase == "error" ? "请检查屏幕录制权限与日志" : "微信助手 · 仅前台窗口"
            pause.isEnabled = phase != "paused" && phase != "stopping"
            resume.isEnabled = phase == "paused"
            stop.isEnabled = phase != "stopping"
        }
    }
    DispatchQueue.main.async { application.terminate(nil) }
}
application.run()
