# open_item_and_return · 进入详情并返回列表

- 适用场景　检查往返后列表项的位置。
- 前置条件　目标为可点击列表项，detail 指向初始不可见的详情标记。
- 输入参数　`target` 为本次绑定的目标名。
- 执行结果　点击列表项，等待详情，返回并等待原列表项出现。
- 能力边界　比较位置须先 read_position 并在最终断言中使用 position_unchanged。

## steps 中的单项示例

```json
{"action":"open_item_and_return","target":"item"}
```
