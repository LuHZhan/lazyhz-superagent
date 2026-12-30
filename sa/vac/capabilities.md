# VaC 内置能力
动作记录中间状态，只有最终断言能判定结果。需要稳定的 Android 控件标识。无法遍历全应用、读取 Figma、测量线宽或进行截图像素比对。
动态目标可用 container 限定祖先，也可用 has 指向一个独立基础选择器，要求存在对应后代。has 排除自身，用于区分同名容器和子项。两者均引用 targets 中的名称。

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
- `selected` 判断唯一目标的 Android selected 属性，与描述中表示当前状态的内容相互独立
- `lower_half` 判断目标中心是否位于应用窗口的下半部
- `appeared` 在准备完成后用 read_visibility 记录不可见，随后一次触发使目标变为可见
- `same_label` 用目标标签对照 compare_to 指向的另一控件或其子树内的标题
- `visible` 判断目标控件最终是否可见
- `position_unchanged` 比较操作前后控件的左上角位置
