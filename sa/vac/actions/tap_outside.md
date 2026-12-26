# tap_outside · 点击弹层外的专用空白区

- 适用场景　验证点击外部关闭弹层。
- 前置条件　目标为可见弹层，outside 关联到专用空白控件。
- 输入参数　`target` 为本次绑定的目标名。
- 执行结果　驱动在弹层外选取不遮挡其他交互控件的点，点击一次。
- 能力边界　找不到安全空白区域时停止。关闭结果另用 visible 判断。

## steps 中的单项示例

```json
{"action":"tap_outside","target":"dialog"}
```
