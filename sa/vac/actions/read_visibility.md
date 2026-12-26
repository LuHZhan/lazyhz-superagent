# read_visibility · 读取控件可见性

- 适用场景　记录操作前的控件状态。
- 前置条件　目标已绑定，所在页面可确认。
- 输入参数　`target` 为本次绑定的目标名。
- 执行结果　返回可见、不可见或无法确定。
- 能力边界　只记录当时状态。最终预期须在 expect 中使用 visible。

## steps 中的单项示例

```json
{"action":"read_visibility","target":"button"}
```
