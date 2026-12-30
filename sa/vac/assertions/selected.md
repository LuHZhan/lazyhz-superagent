# selected

选中独立定位的唯一节点。读取设备的 selected 布尔属性，不能用该属性反向定位当前项。

```json
{"target":"item","property":"selected","expected":true}
```

## 能力边界
缺失、歧义或不可读取均待定。标签核对在标题截断、无独立匹配或容器嵌套回指时也待定。
