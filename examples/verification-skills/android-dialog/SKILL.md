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

按已确认验收项选择操作。例如核对点击空白处关闭弹层时，向 vac_device 提交
tap_element(chapter_entry)、wait_until_visible(chapter_dialog)、tap_outside(chapter_dialog)，
最终只检查 chapter_dialog 的 visible 是否为 false。不同关闭方式分别调用和引用报告。
无法确保操作前提时停止，说明缺失的条件。
