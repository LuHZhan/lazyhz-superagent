# check_visibility · 在指定容器内读取可见性

- 适用场景　检查弹层或列表内的子控件。
- 前置条件　目标的 container 指向唯一可定位的父容器。
- 输入参数　`target` 为本次绑定的目标名。
- 执行结果　先确认父容器，再读取目标可见性。
- 能力边界　父容器缺失或关系无法确认时不能证明子控件隐藏。

## steps 中的单项示例

```json
{"action":"check_visibility","target":"button"}
```
