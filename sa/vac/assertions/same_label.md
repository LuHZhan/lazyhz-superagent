# same_label

目标的非空 text 或 content-desc 去掉 description_prefix 并 trim 后，与 compare_to 指向的独立容器子树内某个完整 text 或 content-desc 相等。例如目标 {"description_prefix":"Active item","compare_to":"panel"} 对照 panel 内标题。

```json
{"target":"item","property":"same_label","expected":true}
```

## 能力边界
缺失、歧义或不可读取均待定。标签核对在标题截断、无独立匹配或容器嵌套回指时也待定。
