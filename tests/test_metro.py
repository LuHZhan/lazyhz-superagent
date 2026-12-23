"""仓库方案、设备会话和 VaC 联合测试。使用临时 Git 与本机替身，不触碰真实模拟器。"""

import json
import socket
import tempfile
import threading
import unittest
from dataclasses import asdict
from pathlib import Path
from unittest.mock import Mock, patch

from sa.execution.environments import Environment, EnvironmentCatalog
from sa.verification import metro, mumu
from sa.verification.tools import Device


class BridgeTests(unittest.TestCase):
    """验证宿主桥接和资源回收的边界。"""

    def test_offline_localhost(self):
        """Expo 的离线参数和本机监听参数互斥，离线设置必须通过容器环境变量传入。"""
        env = Environment("app", "expo:test")
        executor = Mock(catalog=EnvironmentCatalog({"app": env}))
        executor.ready.return_value = {"containerId": "cid"}
        executor._inspect.return_value = {"Image": "image"}
        executor._run.return_value.code = 0
        runtime = {"profile": asdict(env), "image_id": "image", "port": 8081}
        with patch.object(metro, "_ready", return_value=True), metro.serve(
            executor, "test", runtime, Path("app"), "marker", Mock()
        ):
            command = executor._run.call_args.args[0]
            self.assertEqual(command[command.index("node") + 1], "--dns-result-order=ipv4first")
            self.assertIn("--localhost", command)
            self.assertNotIn("--offline", command)
            index = command.index("EXPO_OFFLINE=1")
            self.assertEqual(command[index - 1], "--env")
            self.assertLess(index, command.index("cid"))

    def test_instance(self):
        """只启动指定实例，使用该实例报告的端口。"""
        initial = json.dumps({"index": "0", "is_process_started": False})
        ready = json.dumps({"index": "0", "is_android_started": True, "adb_port": 16416})
        runtime = {"manager": "manager", "index": 0, "adb_port": 5038}
        with patch.object(mumu, "_run", side_effect=[initial, "", ready, "", "device"]) as command:
            device = mumu._connect(runtime, Mock())
        self.assertEqual(command.call_args_list[1].args[0], ["manager", "control", "-v", "0", "launch"])
        self.assertEqual(device.serial, "127.0.0.1:16416")
        self.assertEqual(command.call_args.args[0], ["adb", "-P", "5038", "-s", device.serial, "get-state"])

    def test_process_marker(self):
        """旧标记和日志片段不算回执，链接限定本机和应用。"""
        step = {"runtime": {"port": 8081}, "package": "com.example.reader", "scheme": "exp+reader"}
        with (patch.object(mumu, "_foreground", return_value="421"),
              patch.object(metro.time, "sleep"),
              patch.object(mumu, "_adb", side_effect=["", "old", "other marker", "marker"]) as adb):
            pid = mumu._load(Mock(), step, "marker", Mock())
        self.assertEqual(pid, "421")
        self.assertEqual(adb.call_count, 4)
        self.assertIn("exp+reader://expo-development-client/?url=http%3A%2F%2F127.0.0.1%3A8081",
                      adb.call_args_list[0].args)
        self.assertIn("--pid=421", adb.call_args.args)

    def test_drift(self):
        """同一端口被重用时保留其他任务的转发，恢复仅停止本轮容器。"""
        executor = Mock()
        executor.state_dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = executor.state_dir / "metro" / "attempt.json"
        path.parent.mkdir()
        for port in (9301, 9302):
            path.write_text(json.dumps({"serial": "127.0.0.1:16416", "adb_port": 5038, "port": 8081, "local": 9301}))
            with patch.object(mumu, "_adb", return_value=f"UsbFfs tcp:8081 tcp:{port}") as adb:
                mumu.recover(executor)
            self.assertEqual(adb.call_count, 2 if port == 9301 else 1)
            executor.stop_task.assert_called_with("metro-attempt")
            self.assertFalse(path.exists())

    def test_stale_session(self):
        """只回收同一设备和 ADB 服务的残留。失败时保留凭据供下轮重试。"""
        executor = Mock()
        executor.state_dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = executor.state_dir / "metro" / "attempt.json"
        path.parent.mkdir()
        device = Device("127.0.0.1:16416", 5038)
        path.write_text(json.dumps({"serial": device.serial, "adb_port": 5038, "port": 8081, "local": 9301}))
        with patch.object(mumu, "_adb", side_effect=ValueError("设备离线")) as adb:
            self.assertEqual(mumu._recover_device(executor, device, {"adb_port": 5039}), 0)
            adb.assert_not_called()
            with self.assertRaisesRegex(ValueError, "清理上轮 MuMu 会话失败"):
                mumu._recover_device(executor, device, {"adb_port": 5038})
        self.assertTrue(path.exists())
        with patch.object(mumu, "_adb", return_value="UsbFfs tcp:8081 tcp:9900") as adb:
            self.assertEqual(mumu._recover_device(executor, device, {"adb_port": 5038}), 1)
            self.assertEqual(adb.call_count, 1)
        self.assertFalse(path.exists())

    def test_cancel_wait(self):
        """取消的尝试不再探测或启动实例。"""
        probe = Mock()
        with self.assertRaisesRegex(ValueError, "中止"):
            metro.wait_for(probe, Mock(side_effect=ValueError("中止")), "超时")
        probe.assert_not_called()

    def test_native_changes(self):
        """涉及原生依赖时阻止沿用旧包，也拒绝错误的 APK 摘要。"""
        with (patch.object(mumu, "_git", return_value="android/build.gradle"),
              self.assertRaisesRegex(ValueError, "手工安装")):
            mumu._verify_native(Mock(), "new", {"native_commit": None})
        with (patch.object(mumu, "_adb", side_effect=["versionName=1", "package:/app/base.apk", "old  /app/base.apk"]),
              self.assertRaisesRegex(ValueError, "摘要不符")):
            mumu._check_client(Mock(), "com.example.reader", "1", {"apk_sha256": "new"})

    def test_busy_port(self):
        """已有转发不覆盖，失败也停止本轮服务。"""
        executor = Mock()
        executor.state_dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        app = executor.state_dir / "metro"
        app.mkdir()
        (app / "app.json").write_text('{"expo":{"android":{"package":"com.example.reader"},"version":"1"}}')
        repo = Mock()
        repo.head.return_value = "v2"
        step = {"package": "com.example.reader", "runtime": {"port": 8081, "adb_port": 5038}}
        with (patch.object(mumu, "_verify_native"), patch.object(mumu, "_connect", return_value=Device("device")),
              patch.object(mumu, "_check_client"), patch.object(metro, "serve") as serve,
              patch.object(mumu, "_adb", return_value="UsbFfs tcp:8081 tcp:4321") as adb):
            serve.return_value.__enter__.return_value = ("container", 4321)
            with self.assertRaisesRegex(ValueError, "已有转发"), mumu.session(
                    executor, step, "attempt", repo, "v2", executor.state_dir, Mock()):
                self.fail("不应在已有转发上运行")
            self.assertEqual(adb.call_count, 1)
            executor.stop_task.assert_called_once_with("metro-attempt")

    def test_relay(self):
        """用本地 Node TCP 回显验证实际桥接字节和长连接关闭。"""
        with socket.socket() as backend:
            backend.bind(("127.0.0.1", 0))
            backend.listen()
            backend.settimeout(5)
            bridge = metro._Bridge("docker", "cid", backend.getsockname()[1])
            self.assertEqual(bridge.server_address[0], "127.0.0.1")
            bridge.command = bridge.command[4:]
            threading.Thread(target=bridge.serve_forever, daemon=True).start()
            self.addCleanup(bridge.stop)
            with socket.create_connection(bridge.server_address, 5) as client:
                client.sendall(b"bundle")
                with backend.accept()[0] as service:
                    service.settimeout(5)
                    self.assertEqual(service.recv(6), b"bundle")
                    service.sendall(b"reply")
                    self.assertEqual(client.recv(5), b"reply")
