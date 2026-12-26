# VaC 内置能力
动作记录中间状态，只有最终断言能判定结果。需要稳定的 Android 控件标识。无法遍历全应用、读取 Figma、测量线宽或进行截图像素比对。

## 动作
- `find_element` 在当前界面树中查找唯一控件
- `read_visibility` 读取控件可见性
- `read_position` 记录控件左上角位置
- `wait_until_visible` 等待指定控件出现
- `tap_element` 点击可操作控件
- `tap_outside` 点击弹层外的专用空白区
- `swipe_down` 从弹层拖动区向下滑动
- `press_back` 在指定控件存在时返回
- `open_dialog` 打开弹层并等待出现
- `open_item_and_return` 进入详情并返回列表
- `check_visibility` 在指定容器内读取可见性

## 断言
- `visible` 判断目标控件最终是否可见
- `position_unchanged` 比较操作前后控件的左上角位置
