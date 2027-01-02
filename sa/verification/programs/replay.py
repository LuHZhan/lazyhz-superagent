"""只读任务库，冷启动独立的设备会话并写入全新的证据目录。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

from ...db.store import identifier, now
from ...execution.sandbox import load_sdk
from .. import mumu
from ..protocol import StepOutput, check, encode
from .evidence import Report, result_for, verify_receipts
from .manifest import verify
from .runner import check_profile, run_program

if TYPE_CHECKING:
    from ..vac_replay import _ReplayAccess


def replay_program(access: _ReplayAccess, output: Path) -> StepOutput:
    """复跑来自审批库的同一版程序，不使用旧观察或模型会话。

    Args:
        access: 已核验原始任务、程序和版本的只读访问上下文。
        output: 必须是全新证据目录。

    Returns:
        复跑独有的机器判定，不写回原工作台。
    """
    plan = access.plan
    config = plan.config
    criteria = {item["id"]: item["description"] for item in plan.items}
    program = verify(plan.program, config, criteria, plan.commit, plan.source.digest)
    executor = access.workspace.executor
    access.authorize()
    check(config["runtime"] == mumu.freeze(access.root, config, executor), "复跑环境已变化")
    check_profile(executor, config)
    load_sdk(executor.state_dir, config["sdk_id"])
    check(
        executor.image_id(executor.catalog.get(config["environment"]).image) == config["image_id"],
        "已审 SDK 或镜像已变化",
    )
    output.mkdir(exist_ok=False)
    execution = identifier()
    records = []
    metadata = {
        "task": plan.source.task_id,
        "attempt": plan.source.attempt,
        "digest": plan.source.digest,
        "commit": plan.commit,
        "execution": execution,
        "started_at": now(),
        "wait_for_start": plan.source.wait_for_start,
    }
    (output / "program.json").write_bytes(encode(program).encode())
    (output / "test.py").write_bytes(program["source"].encode())
    (output / "source.json").write_bytes(encode(metadata).encode())

    def save(kind: str, data: bytes, mime: str) -> str:
        """各条原始记录保留在本轮目录，文件名由宿主指定。"""
        suffix = {"image/png": "png", "application/xml": "xml", "text/plain": "txt"}[mime]
        name = f"{len(records):03}-{kind}.{suffix}"
        ref = identifier()
        (output / name).write_bytes(data)
        records.append({"id": ref, "kind": kind, "file": name, "digest": hashlib.sha256(data).hexdigest()})
        return ref

    with (
        TemporaryDirectory(prefix="sa-replay-") as directory,
        mumu.session(executor, config, execution, plan.repo, plan.commit, directory, access.check_device) as (
            device,
            session,
        ),
    ):
        check(session["commit_id"] == plan.commit, "设备加载版本不一致")
        if plan.source.wait_for_start:
            start = "".join(ch for ch in program["start"] if ch.isprintable())
            print("请准备已审程序的起点，输入 ready 后继续。", start, flush=True)
            try:
                check(input().strip() == "ready", "未确认复跑起点，已停止")
            except EOFError as error:
                raise ValueError("未收到复跑起点确认") from error
            access.authorize()
            metadata["ready_at"] = now()
        receipt = run_program(executor, config, criteria, program["source"], device, access.authorize, save)
    access.authorize()
    raw = {r["id"]: (r["kind"], (output / r["file"]).read_bytes(), r["digest"]) for r in records}
    verify_receipts(receipt, raw, config["device_actions"])
    report = Report(digest=plan.source.digest, receipt=receipt)
    result = result_for("report.json", report, criteria)
    (output / "report.json").write_bytes(encode(report).encode())
    summary = {**metadata, "finished_at": now(), "device_session": session, "records": records, "output": result}
    (output / "result.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf8")
    return result
