---
id: android-dialog
name: Android 弹层验证示例
roles: [real_test]
requires_device: true
device_type: android_mumu
tools: [device_ui_tree, device_action]  # device_action 仅授权 VaC 驱动执行手势
vac:
  package: com.example.reader
  screen: chapters
  actions: [find_element, read_visibility, tap_element, wait_until_visible, tap_outside, open_dialog, check_visibility, swipe_down, press_back]
  targets:
    chapters: {id: "com.example.reader:id/chapters"}
    chapter_entry: {id: "com.example.reader:id/chapter_entry"}
    chapter_dialog: {id: "com.example.reader:id/chapter_dialog", entry: chapter_entry, outside: backdrop, handle: drag_handle}
    backdrop: {id: "com.example.reader:id/backdrop"}
    drag_handle: {id: "com.example.reader:id/drag_handle"}
    chapter_actions: {id: "com.example.reader:id/actions", container: chapter_dialog}
---

设备须已进入章节列表。由管理员在安装前将包名和控件标识改成项目实际值。
chapters 是打开和关闭弹层时均可确认的原页面标记，backdrop 须为弹层外专用空白区域。
如需使用无障碍标识，以 description 替换对应目标的 id。不要把动态文本当作稳定标识。

按已确认的验收项编写规则，每种关闭方式在 checks 中单独列出。
例如核对点击空白处关闭弹层时，在 request.steps 中按顺序写入
tap_element(chapter_entry)、wait_until_visible(chapter_dialog)、tap_outside(chapter_dialog)。
在 request.expect 中声明 chapter_dialog 的 visible 应为 false。SA 统一执行并汇总报告。
如果所有检查都缺少必要前提，返回空的 checks 并用 reason 说明原因。
