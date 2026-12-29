"""Read CODING defect comments through the project's Open API."""

from __future__ import annotations

import base64
import http.client
import json
import threading
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from sa.db.store import Store
from sa.errors import BackendError
from sa.sources.pipeline import SourcePipeline
from sa.sources.trigger import Trigger

from .attachments import discover_materials, fetch_material
from .env import project_values
from .inbox import DefectInbox, approval_event, defect_url
from .token import load_coding_token


def _ids(value: str) -> frozenset[str]:
    return frozenset(part.strip() for part in value.split(",") if part.strip())


def command(raw: str) -> str | None:
    parts = raw.strip().split(maxsplit=1)
    if len(parts) == 2 and parts[0].lower() == "@sa":
        return parts[1]
    return None


def _identifier(value: object, name: str) -> str:
    if type(value) is int or (isinstance(value, str) and value.strip()):
        return str(value).strip()
    raise ValueError(f"CODING 缺少有效的 {name}")


def _created_at(value: object) -> float:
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


def _rows(value: object, name: str) -> list[dict]:
    if not isinstance(value, list) or any(not isinstance(row, dict) for row in value):
        raise ValueError(f"CODING 的 {name} 不是列表，请核对 API 返回结构")
    return value


def _labels(value: object) -> list[dict]:
    """Optional issue metadata is evidence, never a repository or permission grant."""
    if not isinstance(value, list):
        return []
    labels = {}
    for row in value:
        if not isinstance(row, dict) or not isinstance(row.get("Name"), str):
            continue
        key, name = row.get("Id"), row["Name"].strip()
        if (type(key) is not int and not isinstance(key, str)) or not str(key).isascii() or not str(key).isdigit() or not name:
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
        url = urlsplit(self.endpoint)
        if (url.scheme != "https" or not (url.hostname or "").endswith(".coding.net")
                or url.username is not None or url.password is not None or url.fragment
                or url.query or url.port not in (None, 443)):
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


class CodingSource:
    PAGE_SIZE = 100

    def __init__(self, config: CodingConfig, store: Store, service: SourcePipeline,
                 *, reload_accounts: Callable[[], CodingConfig] | None = None, inbox: DefectInbox | None = None):
        self.config = config
        self.store = store
        self.service = service
        self.inbox = inbox
        self._reload_accounts = reload_accounts
        self._stopped = threading.Event()

    @classmethod
    def from_env(cls, env: Mapping[str, str], store: Store, service: SourcePipeline,
                 *, project_root: Path | None = None, inbox: DefectInbox | None = None) -> CodingSource | None:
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
                project=project, author=accounts["CODING_AUTHOR_ID"],
                assignees=_ids(accounts["CODING_ASSIGNEE_IDS"]), closed_statuses=closed_statuses,
                token=token, username=username,
            )

        return cls(load_accounts(), store, service, reload_accounts=load_accounts, inbox=inbox)

    def close(self) -> None:
        self._stopped.set()

    def fetch_attachment(self, reference: dict) -> tuple[str, bytes]:
        return fetch_material(self.config, reference)

    def _call(self, action: str, **params: object) -> dict:
        url = urlsplit(self.config.endpoint)
        authorization = f"token {self.config.token}"
        if self.config.username:
            credentials = f"{self.config.username}:{self.config.token}".encode()
            authorization = "Basic " + base64.b64encode(credentials).decode("ascii")
        body = json.dumps({"Action": action, "ProjectName": self.config.project, **params}).encode()
        connection = http.client.HTTPSConnection(url.hostname, timeout=15)
        try:
            connection.request("POST", url.path or "/", body, {
                "Authorization": authorization, "Content-Type": "application/json",
            })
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
        if self._stopped.is_set():
            return
        # One validated account policy covers every page and comment in this scan.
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
            self.inbox.sync(instance, [
                {"issue": code, "title": self._title(issue, code),
                 "description": str(issue.get("Description") or ""),
                 "assigneeId": str(issue["AssigneeId"]), "labels": _labels(issue.get("Labels")),
                 "url": defect_url(instance, config.project, code)}
                for code, issue in in_scope
            ])
        for code, issue in in_scope:
            if self._stopped.is_set():
                return
            try:
                self._scan_issue(config, code, issue, since)
            except (RuntimeError, ValueError) as error:
                first_error = first_error or error
        # Missing from a filtered page is not proof of reassignment.
        for code in sorted(outstanding):
            if self._stopped.is_set():
                return
            try:
                self._refresh_tracked_issue(config, code)
            except (RuntimeError, ValueError) as error:
                first_error = first_error or error
        if first_error:
            raise first_error

    def _list_issues(self, config: CodingConfig) -> Iterator[tuple[str, dict]]:
        page = 1
        seen_codes: set[str] = set()
        conditions = [{"Key": "ASSIGNEE", "Value": ",".join(sorted(config.assignees))}]
        while not self._stopped.is_set():
            payload = self._call("DescribeIssueListWithPage", IssueType="DEFECT", PageNumber=page,
                                 PageSize=self.PAGE_SIZE, SortKey="CODE", SortValue="ASC", Conditions=conditions)
            data = payload.get("Data")
            if not isinstance(data, dict):
                raise ValueError("CODING 工单列表缺少分页对象 Data")  # noqa: TRY004 - 外部数据错误由轮询的 ValueError 分支处理。
            issues = _rows(data.get("List"), "Data.List")
            total_pages = int(_identifier(data["TotalPage"], "TotalPage")) if "TotalPage" in data else None
            if total_pages is not None and (total_pages < 0 or total_pages == 0 and issues):
                raise ValueError("CODING TotalPage 与返回的工单列表不符")
            if ("PageNumber" in data and int(_identifier(data["PageNumber"], "PageNumber")) != page
                    and (issues or page != 1 or total_pages != 0)):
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

    def _issue_details(self, code: str) -> dict:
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
    def _title(issue: dict, code: str) -> str:
        return str(issue.get("Name") or issue.get("Title") or f"BUG {code}")

    def approve(self, code: str, draft_id: str | None, instruction: str, *,
                workspace_kind: str = "clone", merge_mode: str = "review", criteria_draft: str = "",
                worker_type_id: str | None = None) -> str:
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
        attachments = [{**reference, "issueCode": code,
                        **({"commentId": draft.event_id} if reference["origin"] == "comment" and draft else {})}
                       for reference in discover_materials(description, draft.content if draft else "")]
        return self.service.accept(Trigger(
            source="coding", source_instance=instance, event_id=approval_event(code),
            thread_id=f"{instance}/bugs/{code}", issue=code, title=self._title(detail, code),
            actor_id=config.author, content=instruction, description=description,
            attachments=attachments, labels=_labels(detail["Labels"]) if "Labels" in detail else defect["labels"],
            workspace_kind=workspace_kind, merge_mode=merge_mode, criteria_draft=criteria_draft,
            worker_type_id=worker_type_id,
        ))

    def _observe_issue(self, config: CodingConfig, code: str, issue: dict) -> bool:
        if not code.isascii() or not code.isdigit():
            raise ValueError("CODING 工单编号 Code 应为数字")
        if "AssigneeId" not in issue:
            raise ValueError("CODING 工单缺少 AssigneeId")
        assignee = issue["AssigneeId"]
        in_scope = assignee is not None and _identifier(assignee, "AssigneeId") in config.assignees
        status = _identifier(issue.get("IssueStatusId", issue.get("StatusId")), "IssueStatusId")
        self.service.observe_issue(config.source_instance, code, in_scope, status in config.closed_statuses)
        return in_scope

    def _scan_issue(self, config: CodingConfig, code: str, issue: dict, since: float) -> None:
        instance = config.source_instance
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
                events.append((created, event_id, instruction))
        if not events:
            return
        recorded = self.store.recorded_event_ids(instance, [event_id for _, event_id, _ in events])
        if self.inbox is not None:
            # Review drafts use only the latest eligible comment. A confirmed task
            # continues on its own workbench thread.
            latest = max((event for event in events if event[1] not in recorded), default=None)
            if latest:
                created, event_id, instruction = latest
                self.inbox.suggest(Trigger(
                    source="coding", source_instance=instance, event_id=event_id,
                    thread_id=f"{instance}/bugs/{code}", issue=code, title=self._title(issue, code),
                    actor_id=config.author, content=instruction,
                ), created)
            return
        labels = _labels(issue.get("Labels"))
        if "Labels" not in issue and any(event_id not in recorded for _, event_id, _ in events):
            # Only fetch metadata for new commands. Never add a detail request to every poll row.
            try:
                detail = self._call("DescribeIssue", IssueCode=int(code)).get("Issue")
                if isinstance(detail, dict) and _identifier(detail.get("Code"), "Code") == code:
                    labels = _labels(detail.get("Labels"))
            except (RuntimeError, ValueError):
                # Missing optional clues must not prevent accepting an otherwise valid command.
                # [] means no available label evidence, not a claim that CODING has no labels.
                labels = []
        for _, event_id, instruction in sorted(events, key=lambda event: event[0]):
            if self._stopped.is_set():
                return
            if event_id in recorded:
                continue
            description = str(issue.get("Description") or "")
            attachments = [{**reference, "issueCode": code,
                            **({"commentId": event_id} if reference["origin"] == "comment" else {})}
                           for reference in discover_materials(description, instruction)]
            self.service.accept(Trigger(
                source="coding", source_instance=instance, event_id=event_id,
                thread_id=f"{instance}/bugs/{code}", issue=code, title=self._title(issue, code),
                actor_id=config.author, content=instruction, description=description, attachments=attachments,
                labels=labels,
            ))
            recorded.add(event_id)
