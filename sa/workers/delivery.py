"""在 SA 业务库记录 ACP 投递，只有正常收束的提议可以恢复。"""

import json
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING

from ..db.delivery_dao import DeliveryDAO, DeliveryKey
from .runtime import DeliveryUncertain, WorkerOutput

if TYPE_CHECKING:
    from ..db.store import Store
    from .tools import WorkerIdentity


@dataclass(frozen=True)
class Delivery:
    """一次已登记的投递，供本轮结果回调和协议终态分别确认。"""

    store: "Store"
    key: DeliveryKey

    def propose(self, value: WorkerOutput | dict[str, object]) -> None:
        """在回复工具调用前登记已经过结构校验的唯一结果。"""
        if isinstance(value, WorkerOutput) != (self.key.phase == "work"):
            raise DeliveryUncertain("ACP 结果与投递阶段不匹配")
        result = asdict(value) if isinstance(value, WorkerOutput) else value
        with self.store.transaction() as db:
            if not DeliveryDAO.record(db, self.key, json.dumps(result, ensure_ascii=False, allow_nan=False)):
                raise DeliveryUncertain("ACP 结果已提交或投递已失效")

    def complete(self) -> None:
        """收到匹配的协议终态后封存提议，业务发布仍由任务服务处理。"""
        with self.store.transaction() as db:
            if not DeliveryDAO.record(db, self.key):
                raise DeliveryUncertain("ACP 终态无法匹配当前委派和已提交结果")


@dataclass(frozen=True)
class DeliveryJournal:
    """使用工厂绑定的不可变身份，不从模型输入重新推导委派。"""

    store: "Store"
    identity: "WorkerIdentity"

    def reserve_session(self, session_id: str) -> None:
        """先保留新会话的唯一归属，失效或中断时也禁止转给另一轮工作。"""
        owner = self.identity
        with self.store.transaction() as db:
            DeliveryDAO.reserve_session(
                db, owner.worker_type_id, session_id, owner.task_id, owner.worker_id, owner.assignment_id
            )

    def begin(self, session_id: str, *, run_id: str | None, permission: bool) -> Delivery:
        """权限会话不接收工作上下文，按已保存的独立会话核对权限批次。"""
        owner = self.identity
        with self.store.transaction() as db:
            key = DeliveryDAO.begin(
                db,
                owner.task_id,
                owner.worker_id,
                owner.assignment_id,
                session_id,
                run_id,
                worker_type_id=owner.worker_type_id,
                config_id=owner.config_id,
                permission=permission,
            )
        return Delivery(self.store, key)
