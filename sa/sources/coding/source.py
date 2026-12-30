"""同步 CODING 缺陷和评论，在工作台批准或直接受理时提交统一事件。"""

from __future__ import annotations

import base64
import http.client
import json
import threading
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import NamedTuple
from urllib.parse import urlsplit

from sa.db.store import Store
from sa.errors import BackendError
from sa.sources.pipeline import SourcePipeline
from sa.sources.trigger import IssueLabel, Trigger

from .attachments import MaterialReference, discover_materials, fetch_material
from .env import project_values
from .inbox import DefectInbox, approval_event, defect_url
from .token import load_coding_token


def _ids(value: str) -> frozenset[str]:
    return frozenset(part.strip() for part in value.split(",") if part.strip())


def command(raw: str) -> str | None:
    """识别以独立 @SA 标记开头的非空指令。

    Args:
        raw: 未经解析的评论正文。

    Returns:
        去掉标记的指令，未命中或没有正文时返回 None。
    """
    parts = raw.strip().split(maxsplit=1)
    if len(parts) == 2 and parts[0].lower() == "@sa":
        return parts[1]
    return None


def _identifier(value: object, name: str) -> str:
    if type(value) is int or (isinstance(value, str) and value.strip()):
        return str(value).strip()
    raise ValueError(f"CODING 缺少有效的 {name}")


def _created_at(value: object) -> float:
    """统一解析评论时间，用于核对监听起点和指令顺序。

    Args:
        value: 信源返回的 Unix 秒、毫秒或带时区的 ISO 时间。

    Returns:
        以秒为单位的 Unix 时间戳。

    Raises:
        ValueError: 缺少明确时区或时间格式无效。
    """
    if type(value) is int or isinstance(value, str) and value.isascii() and value.isdigit():
        timestamp = int(value)
        return timestamp / 1000 if timestamp >= 10**12 else float(timestamp)
    if isinstance(value, str):
        try:
            date = datetime.fromisoformat(value)
            if date.tzinfo is not None:
                return date.timestamp()
        except ValueError:
            pass
    raise ValueError("CODING CreatedAt 需要 Unix 时间或含时区的 ISO 时间")


class _Command(NamedTuple):
    """已核对作者和时间的指令，字段顺序也决定同一时间的草稿选择。"""

    created: float
    event_id: str
    instruction: str


def _rows(value: object, name: str) -> list[dict[str, object]]:
    if not isinstance(value, list) or any(not isinstance(row, dict) for row in value):
        raise ValueError(f"CODING 的 {name} 不是列表，请核对 API 返回结构")
    return value


def _labels(value: object) -> list[IssueLabel]:
    """从可选的工单元数据提取标签，标签只提供线索，不能授予权限。

    Args:
        value: 接口返回的 Labels 字段。

    Returns:
        按 ID 去重的有效标签，不可用时返回空列表。
    """
    if not isinstance(value, list):
        return []
    labels: dict[str, IssueLabel] = {}
    for row in value:
        if not isinstance(row, dict) or not isinstance(row.get("Name"), str):
            continue
        key, name = row.get("Id"), row["Name"].strip()
        if (
            (type(key) is not int and not isinstance(key, str))
            or not str(key).isascii()
            or not str(key).isdigit()
            or not name
        ):
            continue
        color = row.get("Color")
        labels[str(key)] = {"id": str(key), "name": name, "color": color if isinstance(color, str) else ""}
    return list(labels.values())


@dataclass(frozen=True)
class CodingConfig:
    endpoint: str
    project: str
    author: str
    assignees: frozenset[str]
    closed_statuses: frozenset[str]
    token: str = field(repr=False)
    username: str = ""

    def __post_init__(self) -> None:
        """在发起请求前核对服务地址、处理人范围和必需的项目设置。

        Raises:
            ValueError: 地址、账号或项目配置无法满足监听约束。
        """
        url = urlsplit(self.endpoint)
        if (
            url.scheme != "https"
            or not (url.hostname or "").endswith(".coding.net")
            or url.username is not None
            or url.password is not None
            or url.fragment
            or url.query
            or url.port not in (None, 443)
        ):
            raise ValueError("CODING_ENDPOINT 需要 CODING 的 HTTPS 接口地址")
        if not (1 <= len(self.assignees) <= 2 and self.author and self.author in self.assignees):
            raise ValueError("CODING_ASSIGNEE_IDS 需要 1～2 个不同的处理人 ID，且包含 CODING_AUTHOR_ID 指定的本人")
        if any(not user_id.isascii() or not user_id.isdecimal() for user_id in self.assignees):
            raise ValueError("CODING_AUTHOR_ID 和 CODING_ASSIGNEE_IDS 需要填写 CODING 的数字用户 ID")
        if not (self.project and self.token and self.closed_statuses):
            raise ValueError("请配置 CODING 项目、关闭状态 ID 和令牌")

    @property
    def source_instance(self) -> str:
        return f"coding:{urlsplit(self.endpoint).hostname}/{self.project}"


def _attachment_refs(code: str, description: str, comment: str, comment_id: str | None) -> list[dict[str, object]]:
    """将正文和评论附件绑定到原始工单，防止下载时按错误来源核对。

    Args:
        code: 缺陷编号。
        description: 工单描述。
        comment: 原评论中的指令，没有草稿时为空字符串。
        comment_id: 对应的评论标识，无评论时为 None。

    Returns:
        可保存到统一输入事件的信源引用，仅评论附件携带评论标识。
    """
    references: list[dict[str, object]] = []
    for item in discover_materials(description, comment):
        reference: dict[str, object] = {**item, "issueCode": code}
        if item["origin"] == "comment" and comment_id is not None:
            reference["commentId"] = comment_id
        references.append(reference)
    return references


class CodingSource:
    PAGE_SIZE = 100

    def __init__(
        self,
        config: CodingConfig,
        store: Store,
        service: SourcePipeline,
        *,
        reload_accounts: Callable[[], CodingConfig] | None = None,
        inbox: DefectInbox | None = None,
    ) -> None:
        self.config = config
        self.store = store
        self.service = service
        self.inbox = inbox
        self._reload_accounts = reload_accounts
        self._stopped = threading.Event()

    @classmethod
    def from_env(
        cls,
        env: Mapping[str, str],
        store: Store,
        service: SourcePipeline,
        *,
        project_root: Path | None = None,
        inbox: DefectInbox | None = None,
    ) -> CodingSource | None:
        """按项目配置创建信源，轮询或批准受理时重新读取账号范围。

        Args:
            env: 进程环境变量。
            store: 持久化监听起点和已受理事件的存储。
            service: 统一输入管线。
            project_root: 读取项目配置和令牌的目录，省略时使用当前目录。
            inbox: 工作台收件箱，省略时直接受理有效评论。

        Returns:
            已绑定账号策略的信源，未配置 CODING 项目时返回 None。

        Raises:
            ValueError: 已启用项目但令牌或账号设置无效。
        """
        root = (project_root or Path.cwd()).resolve()
        settings = project_values(env, root, "CODING_PROJECT", "CODING_ENDPOINT", "CODING_CLOSED_STATUS_IDS")
        project = settings["CODING_PROJECT"]
        if not project:
            return None

        username = env.get("CODING_USERNAME", "").strip()
        if username:
            token = env.get("CODING_TOKEN", "").strip()
            if not token:
                raise ValueError("使用 CODING 项目令牌时，请同时设置 CODING_USERNAME 和 CODING_TOKEN。")
        else:
            token = load_coding_token(env, root)
            if not token:
                raise ValueError("请在项目根目录的 .env.local 填写 CODING_TOKEN，或在启动环境中提供个人令牌。")

        closed_statuses = _ids(settings["CODING_CLOSED_STATUS_IDS"])

        def load_accounts() -> CodingConfig:
            accounts = project_values(env, root, "CODING_AUTHOR_ID", "CODING_ASSIGNEE_IDS")
            return CodingConfig(
                endpoint=settings["CODING_ENDPOINT"] or "https://e.coding.net/open-api",
                project=project,
                author=accounts["CODING_AUTHOR_ID"],
                assignees=_ids(accounts["CODING_ASSIGNEE_IDS"]),
                closed_statuses=closed_statuses,
                token=token,
                username=username,
            )

        return cls(load_accounts(), store, service, reload_accounts=load_accounts, inbox=inbox)

    def close(self) -> None:
        self._stopped.set()

    def fetch_attachment(self, reference: MaterialReference) -> tuple[str, bytes]:
        """使用当前信源身份核对附件出处并读取内容。

        Args:
            reference: 受理时固定的缺陷或评论附件引用。

        Returns:
            图片的 MIME 类型和文件内容。

        Raises:
            MaterialError: 来源、下载地址或内容无法核验。
        """
        return fetch_material(self.config, reference)

    def _call(self, action: str, **params: object) -> dict[str, object]:
        """向当前项目发送一次 CODING 请求，网络失败后由下一轮轮询决定是否再试。

        Args:
            action: 本次 Open API 操作。
            params: 该操作需要的业务参数。

        Returns:
            拆除 Response 外层后的响应对象。

        Raises:
            RuntimeError: 连接中断、HTTP 状态异常或信源返回错误。
            ValueError: 响应无法解析为 JSON。
        """
        url = urlsplit(self.config.endpoint)
        authorization = f"token {self.config.token}"
        if self.config.username:
            credentials = f"{self.config.username}:{self.config.token}".encode()
            authorization = "Basic " + base64.b64encode(credentials).decode("ascii")
        body = json.dumps({"Action": action, "ProjectName": self.config.project, **params}).encode()
        connection = http.client.HTTPSConnection(url.hostname, timeout=15)
        try:
            connection.request(
                "POST",
                url.path or "/",
                body,
                {
                    "Authorization": authorization,
                    "Content-Type": "application/json",
                },
            )
            response = connection.getresponse()
            if response.status != 200:
                raise RuntimeError(f"CODING {action} HTTP {response.status}")
            result = json.load(response)
        except (http.client.HTTPException, OSError) as error:
            raise RuntimeError(f"CODING {action} 连接中断，等待下次轮询") from error
        finally:
            connection.close()
        payload = result.get("Response", result) if isinstance(result, dict) else None
        if not isinstance(payload, dict) or payload.get("Error"):
            raise RuntimeError(f"CODING {action} 返回错误，请核对访问权限和项目")
        return payload

    def poll(self) -> None:
        """按同一份账号配置扫描工单，先同步状态和收件箱，再读取评论并回查遗漏的在途工单。

        Raises:
            RuntimeError: 信源调用失败，单个工单失败时继续处理其余工单后再报告。
            ValueError: 分页、账号或工单字段无效。
        """
        if self._stopped.is_set():
            return
        config = self._reload_accounts() if self._reload_accounts else self.config
        self.config = config
        instance = config.source_instance
        since = self.store.listening_since(instance)
        outstanding = self.store.tracked_issue_codes(instance)
        first_error = None
        issues = list(self._list_issues(config))
        if self._stopped.is_set():
            return
        in_scope = []
        for code, issue in issues:
            outstanding.discard(code)
            try:
                if self._observe_issue(config, code, issue):
                    in_scope.append((code, issue))
            except (RuntimeError, ValueError) as error:
                first_error = first_error or error
        if self.inbox is not None and first_error is None:
            self.inbox.sync(
                instance,
                [
                    {
                        "issue": code,
                        "title": self._title(issue, code),
                        "description": str(issue.get("Description") or ""),
                        "assigneeId": str(issue["AssigneeId"]),
                        "labels": _labels(issue.get("Labels")),
                        "url": defect_url(instance, config.project, code),
                    }
                    for code, issue in in_scope
                ],
            )
        for code, issue in in_scope:
            if self._stopped.is_set():
                return
            try:
                self._scan_issue(config, code, issue, since)
            except (RuntimeError, ValueError) as error:
                first_error = first_error or error
        # 筛选结果缺少工单不能证明已经转派，必须逐一回查仍有任务的工单。
        for code in sorted(outstanding):
            if self._stopped.is_set():
                return
            try:
                self._refresh_tracked_issue(config, code)
            except (RuntimeError, ValueError) as error:
                first_error = first_error or error
        if first_error:
            raise first_error

    def _list_issues(self, config: CodingConfig) -> Iterator[tuple[str, dict[str, object]]]:
        """遍历处理人范围内的缺陷，跨页按编号去重，遇到缺页或重复页时停止。

        Args:
            config: 本轮固定的账号及处理人范围。

        Yields:
            首次出现的缺陷编号及列表记录。

        Raises:
            ValueError: 缺少分页对象、页码不匹配或分页未推进。
        """
        page = 1
        seen_codes: set[str] = set()
        conditions = [{"Key": "ASSIGNEE", "Value": ",".join(sorted(config.assignees))}]
        while not self._stopped.is_set():
            payload = self._call(
                "DescribeIssueListWithPage",
                IssueType="DEFECT",
                PageNumber=page,
                PageSize=self.PAGE_SIZE,
                SortKey="CODE",
                SortValue="ASC",
                Conditions=conditions,
            )
            data = payload.get("Data")
            if not isinstance(data, dict):
                raise ValueError("CODING 工单列表缺少分页对象 Data")  # noqa: TRY004 - 外部数据错误由轮询的 ValueError 分支处理。
            issues = _rows(data.get("List"), "Data.List")
            total_pages = int(_identifier(data["TotalPage"], "TotalPage")) if "TotalPage" in data else None
            if total_pages is not None and (total_pages < 0 or total_pages == 0 and issues):
                raise ValueError("CODING TotalPage 与返回的工单列表不符")
            if (
                "PageNumber" in data
                and int(_identifier(data["PageNumber"], "PageNumber")) != page
                and (issues or page != 1 or total_pages != 0)
            ):
                raise ValueError("CODING 返回的页码与请求不符")
            previous_count = len(seen_codes)
            for issue in issues:
                if self._stopped.is_set():
                    return
                code = _identifier(issue.get("Code", issue.get("IssueCode")), "Code")
                if code not in seen_codes:
                    seen_codes.add(code)
                    yield code, issue
            if total_pages is not None:
                last_page = page >= total_pages
            else:
                last_page = len(issues) < self.PAGE_SIZE
            if (issues and len(seen_codes) == previous_count) or (not issues and not last_page):
                raise ValueError("CODING 返回重复或缺失的分页，请核对 PageNumber 和 TotalPage")
            if last_page:
                return
            page += 1

    def _issue_details(self, code: str) -> dict[str, object]:
        """核对返回的工单编号并将处理人统一为列表接口使用的标识。

        Args:
            code: 需要再次核对的工单编号。

        Returns:
            补充 AssigneeId 后的工单详情，未分配时该值为 None。

        Raises:
            ValueError: 工单编号不匹配或缺少有效处理人字段。
            RuntimeError: 远程调用失败。
        """
        detail = self._call("DescribeIssue", IssueCode=int(code)).get("Issue")
        if not isinstance(detail, dict) or _identifier(detail.get("Code"), "Code") != code:
            raise ValueError(f"CODING 工单详情与请求的 BUG {code} 不符")
        if "Assignee" not in detail:
            raise ValueError("CODING 工单详情缺少 Assignee")
        assignee = detail["Assignee"]
        if assignee is not None:
            if not isinstance(assignee, dict):
                raise ValueError("CODING 工单详情 Assignee 格式有误")
            assignee = _identifier(assignee.get("Id"), "Assignee.Id")
        return {**detail, "AssigneeId": assignee}

    def _refresh_tracked_issue(self, config: CodingConfig, code: str) -> None:
        self._observe_issue(config, code, self._issue_details(code))

    @staticmethod
    def _title(issue: dict[str, object], code: str) -> str:
        return str(issue.get("Name") or issue.get("Title") or f"BUG {code}")

    def approve(
        self,
        code: str,
        draft_id: str | None,
        instruction: str,
        *,
        workspace_kind: str = "clone",
        merge_mode: str = "review",
        criteria_draft: str = "",
        worker_type_id: str | None = None,
    ) -> str:
        """按最新工单详情复核受理范围，已批准的缺陷直接返回原任务。

        Args:
            code: 待批准的缺陷编号。
            draft_id: 预填指令对应的评论标识，没有草稿时为空。
            instruction: 本人最终批准的任务指令。
            workspace_kind: 任务使用的工作区模式。
            merge_mode: 任务的交付方式。
            criteria_draft: 同时保存的验收草稿。
            worker_type_id: 新建任务选择的 Worker 类型，省略时使用默认类型。

        Returns:
            已受理的任务 ID。

        Raises:
            ValueError: 收件箱不可用、草稿变化或缺陷已关闭或转出。
            BackendError: 无法向信源核对最新状态。
        """
        if self.inbox is None:
            raise ValueError("当前信源未启用工作台审批")
        config = self._reload_accounts() if self._reload_accounts else self.config
        instance = config.source_instance
        defects = self.inbox.snapshot(instance, code)
        if not defects:
            raise ValueError("缺陷已离开当前监听范围，请刷新后查看")
        defect = defects[0]
        if defect["taskId"]:
            return defect["taskId"]
        self.service.ensure_worker_type_available(worker_type_id)
        draft = self.inbox.draft(instance, code, draft_id)
        try:
            detail = self._issue_details(code)
            in_scope = self._observe_issue(config, code, detail)
        except (RuntimeError, ValueError) as error:
            raise BackendError("无法核对 CODING 缺陷状态，请稍后重试") from error
        if not in_scope:
            raise ValueError("缺陷处理人已转出范围")
        status = _identifier(detail.get("IssueStatusId", detail.get("StatusId")), "IssueStatusId")
        if status in config.closed_statuses:
            raise ValueError("缺陷已关闭，不能启动任务")
        description = str(detail.get("Description", defect["description"]) or "")
        attachments = _attachment_refs(
            code,
            description,
            draft.content if draft else "",
            draft.event_id if draft else None,
        )
        return self.service.accept(
            Trigger(
                source="coding",
                source_instance=instance,
                event_id=approval_event(code),
                thread_id=f"{instance}/bugs/{code}",
                issue=code,
                title=self._title(detail, code),
                actor_id=config.author,
                content=instruction,
                description=description,
                attachments=attachments,
                labels=_labels(detail["Labels"]) if "Labels" in detail else defect["labels"],
                workspace_kind=workspace_kind,
                merge_mode=merge_mode,
                criteria_draft=criteria_draft,
                worker_type_id=worker_type_id,
            )
        )

    def _observe_issue(self, config: CodingConfig, code: str, issue: dict[str, object]) -> bool:
        """核验工单字段并同步处理范围和关闭状态。

        Args:
            config: 当前信源实例的账号与关闭状态配置。
            code: 工单编号。
            issue: 已规范化处理人字段的工单。

        Returns:
            处理人是否在监听范围内，关闭状态独立同步。

        Raises:
            ValueError: 编号、处理人或状态标识无效。
        """
        if not code.isascii() or not code.isdigit():
            raise ValueError("CODING 工单编号 Code 应为数字")
        if "AssigneeId" not in issue:
            raise ValueError("CODING 工单缺少 AssigneeId")
        assignee = issue["AssigneeId"]
        in_scope = assignee is not None and _identifier(assignee, "AssigneeId") in config.assignees
        status = _identifier(issue.get("IssueStatusId", issue.get("StatusId")), "IssueStatusId")
        self.service.observe_issue(config.source_instance, code, in_scope, status in config.closed_statuses)
        return in_scope

    def _list_commands(self, config: CodingConfig, code: str, since: float) -> list[_Command]:
        """仅从指定作者在扫描起点之后发布的评论中提取指令。

        Args:
            config: 本轮轮询使用的账号配置。
            code: 缺陷编号。
            since: 排除该时间及更早的评论。

        Returns:
            按接口返回顺序排列的有效指令。

        Raises:
            ValueError: 作者、时间、原文或指令编号无法核对。
        """
        payload = self._call("DescribeIssueCommentList", IssueCode=int(code))
        events = []
        for comment in _rows(payload.get("CommentList"), "CommentList"):
            if _identifier(comment.get("CreatorId"), "CreatorId") != config.author:
                continue
            created = _created_at(comment.get("CreatedAt"))
            if created <= since:
                continue
            raw = comment.get("RawContent")
            if not isinstance(raw, str):
                raise ValueError("CODING 评论缺少可核对口令的 RawContent")  # noqa: TRY004 - 保持轮询异常恢复契约。
            instruction = command(raw)
            if instruction:
                event_id = _identifier(comment.get("CommentId"), "CommentId")
                events.append(_Command(created, event_id, instruction))
        return events

    def _command_labels(
        self,
        code: str,
        issue: dict[str, object],
        *,
        has_new_command: bool,
    ) -> list[IssueLabel]:
        """列表缺少标签且确有新指令时才请求详情。

        Args:
            code: 用于比对详情的缺陷编号。
            issue: 当前工单。
            has_new_command: 是否需要为未受理指令补充线索。

        Returns:
            可用标签。补充请求失败不影响指令受理。
        """
        if "Labels" in issue or not has_new_command:
            return _labels(issue.get("Labels"))
        try:
            detail = self._call("DescribeIssue", IssueCode=int(code)).get("Issue")
            if isinstance(detail, dict) and _identifier(detail.get("Code"), "Code") == code:
                return _labels(detail.get("Labels"))
        except (RuntimeError, ValueError):
            return []
        return []

    def _scan_issue(self, config: CodingConfig, code: str, issue: dict[str, object], since: float) -> None:
        """收件箱只预填最新未处理指令，直接受理模式按时间顺序逐条去重。

        Args:
            config: 本轮账号和信源范围。
            code: 缺陷编号。
            issue: 当前工单的列表或详情数据。
            since: 本轮扫描起点。
        """
        instance = config.source_instance
        events = self._list_commands(config, code, since)
        if not events:
            return
        recorded = self.store.recorded_event_ids(instance, [event.event_id for event in events])
        pending = [event for event in events if event.event_id not in recorded]
        if self.inbox is not None:
            if pending:
                latest = max(pending)
                self.inbox.suggest(
                    Trigger(
                        source="coding",
                        source_instance=instance,
                        event_id=latest.event_id,
                        thread_id=f"{instance}/bugs/{code}",
                        issue=code,
                        title=self._title(issue, code),
                        actor_id=config.author,
                        content=latest.instruction,
                    ),
                    latest.created,
                )
            return

        labels = self._command_labels(code, issue, has_new_command=bool(pending))
        for _, event_id, instruction in sorted(pending, key=lambda event: event.created):
            if self._stopped.is_set():
                return
            if event_id in recorded:
                continue
            description = str(issue.get("Description") or "")
            attachments = _attachment_refs(code, description, instruction, event_id)
            self.service.accept(
                Trigger(
                    source="coding",
                    source_instance=instance,
                    event_id=event_id,
                    thread_id=f"{instance}/bugs/{code}",
                    issue=code,
                    title=self._title(issue, code),
                    actor_id=config.author,
                    content=instruction,
                    description=description,
                    attachments=attachments,
                    labels=labels,
                )
            )
            recorded.add(event_id)
