"""只在测试容器中导入的设备与断言接口，不持有 ADB 或主机权限。"""

from . import device, evidence

__all__ = ["device", "evidence"]
