"""宿主保存试跑程序与设备证据。探索与正式回执使用不同记录类型。"""

import json
from dataclasses import dataclass

from ...db import program_dao
from ...db import verification_dao as dbs
from ..protocol import StepOutput, check, encode, program_digest
from ..tools import TestTools
from .evidence import Report, result_for
from .manifest import Program, manifest
from .runner import Receipt, run_program


@dataclass
class ProgramRegistry:
    """只绑定当前节点，程序版本不能从其他尝试导入。"""

    tools: TestTools

    def _save(
        self, kind: str, content: bytes | str, tool: str, mime: str = "application/json", success: bool = True
    ) -> str:
        """由宿主分配证据编号，校验尝试仍然有效。"""
        with self.tools.engine.store.transaction() as db:
            run, _ = self.tools.get_active_attempt(db)
            return dbs.save_artifact(db, run, self.tools.attempt, kind, content, tool=tool, mime=mime, success=success)

    def _execute(self, source: str, *, formal: bool) -> Receipt:
        """试跑和正式运行使用同一执行器，原始证据严格隔离。"""
        tools = self.tools
        with tools.engine.store.transaction() as db:
            run, _ = tools.get_active_attempt(db)

        def save(action: str, data: bytes, mime: str) -> str:
            return self._save("program_device" if formal else "probe_device", data, action, mime)

        return run_program(
            tools.executor, tools.config, tools.criteria, source, tools.device, lambda: tools._check_device(run), save
        )

    def probe(self, source: str) -> dict[str, object]:
        """探索允许不带断言，只有完整试跑可以成为提交版本。"""
        check(len(source.encode()) <= 65536, "试跑程序过长")
        receipt = self._execute(source, formal=False)
        full = not receipt["error"] and set(receipt["checks"]) == set(self.tools.criteria)
        ref = self._save("program_probe", encode({"source": source, "receipt": receipt}), "sandbox_run", success=full)
        return {"probe_id": ref, "complete": full, **receipt}

    def select(self, submission: dict[str, object]) -> tuple[Program, Receipt]:
        """从当前尝试回读已试跑的代码，不接受 Tester 自报的结果。"""
        key = submission.get("probe_id")
        tools = self.tools
        check(isinstance(key, str), "需要完整的试跑编号")
        with tools.engine.store.transaction() as db:
            run, step = tools.get_active_attempt(db)
            probe = program_dao.probe_source(db, run, step, key)
            commit = json.loads(run["repo_commits_json"])[tools.config["repository_id"]]
        return manifest(submission, probe["source"], tools.config, tools.criteria, commit), probe["receipt"]

    def finish(self, digest: str, reason: str = "") -> tuple[StepOutput, Report]:
        """执行前在数据库重新读取已审程序，避免使用可变的模型输入。"""
        if digest:
            with self.tools.engine.store.transaction() as db:
                run, step = self.tools.get_active_attempt(db)
                program, approved = program_dao.approved(db, run, step)
                check(approved == digest == program_digest(program), "审批后程序已变化")
            self._save("program_request", encode({"digest": digest}), "program_request")
            receipt = self._execute(program["source"], formal=True)
        else:
            receipt = Receipt(events=[], checks={}, error=reason or "尚未通过独立审查", log="")
        report = Report(digest=digest, receipt=receipt)
        ref = self._save("program_report", encode(report), "program_report", success=not receipt["error"])
        return result_for(ref, report, self.tools.criteria), report
