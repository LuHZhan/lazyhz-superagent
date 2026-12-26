# position_unchanged · 比较操作前后控件的左上角位置

- 适用场景　检查打开详情再返回时列表项是否留在原位。
- 前置条件　先对同一目标执行 read_position。屏幕方向和页面边界须保持一致。
- 输入参数　`target` 为本次绑定的目标名。`expected` 为布尔值。
- 判定方式　最后一次基准采集与最终采集的左上角坐标相同即为 true，目标丢失或布局不可比时为待定。
- 能力边界　不检查控件尺寸、颜色、线宽或整个页面的布局。

## expect 中的单项示例

```json
{"target":"item","property":"position_unchanged","expected":true}
```
