"""Recognize explicit repository write scope in the owner's accepted instructions."""

import re


# Keep implicit or compound permissions for the task's one-time confirmation.
# Match a complete clause: an occurrence inside a question, quotation or negation is not a grant.
_REPAIR_VERB = r"(?:请(?:你)?\s*)?(?:帮我\s*)?(?:继续\s*)?(?:修复|修好|修一下|修|解决|fix)\s*"
_REPAIR = re.compile(
    _REPAIR_VERB +
    r"(?:(?:这[张个条项]?|该|此|当前(?:的)?|本次)?\s*(?:bug|缺陷|问题|工单))?",
    re.IGNORECASE,
)
# Allow a single repair imperative with a concrete symptom. Inspect just its
# subject for modifiers, so "点击保存没有反应" and "不要修改" remain distinct.
_REPAIR_SYMPTOM = re.compile(
    _REPAIR_VERB + r"(?P<subject>[\w\- ]{1,80}?)"
    r"(?:一直转圈|转圈|卡住|卡死|崩溃|闪退|报错|出错|失败|超时|黑屏|白屏|卡顿|无响应|没有反应|"
    r"没反应|无法(?:打开|保存|加载|登录|提交|生成|显示)|丢失|消失|返回\s*[45]\d\d)"
    r"(?:\s*的?\s*(?:bug|问题|故障|错误))?",
    re.IGNORECASE,
)
_SCOPE_OR_CONDITION = re.compile(
    r"只|仅|限|别|勿|禁|除|不|没|未|若|如果|假如|等到|的话|再|先|暂|但|不过|以及|"
    r"同时|否则|顺便|另外|然后|并|或者|还是|可以|允许|同意|确认|请勿|"
    r"前端|后端|服务端|客户端|仓库|目录|分支|权限|frontend|backend|repo\b|only\b|except\b",
    re.IGNORECASE,
)
_TARGET = re.compile(
    r"(?:请(?:你)?\s*)?(?:帮我\s*)?(?:(?:只(?:能)?|仅(?:可|限)?)\s*(?:允许\s*)?)?"
    r"(?:修改|修复|改动|改)\s*(.+)",
)
_ROLES = {"前端": "frontend", "后端": "backend", "frontend": "frontend", "backend": "backend"}

_REPLY_SCOPE = re.compile(
    r"只改|仅改|仅限|仅前端|仅后端|只看|只查|只读|只排查|"
    r"授权|批准|允许|同意|范围|限制修改|写权限|写入权限|"
    r"(?:先|暂时|先不|暂不|暂缓|不必|无需|不许|不准|不要|不再|不可以|"
    r"不允许|不能|不得|别|勿|禁止|停止|只|仅|避免|不)[\s\w]{0,6}"
    r"(?:动|改|碰|写|修|推送|建树|创建工作区|操作|处理|执行|排查|分析|调查)|"
    r"等(?:我|用户|确认|通知)|放一放|先放着|保持原样|"
    r"\b(?:read.only|only|do not|don't|must not|forbid|permission|restrict)\b",
    re.IGNORECASE,
)


def allows_repository(instructions: list[str], repo_id: str, role: str) -> bool:
    """A narrow positive decision; unknown language requires a repository-specific answer.

    Callers must pass only authenticated owner instructions for this task. A later
    general request does not silently release an earlier explicit restriction.
    """
    authorized = False
    role = _ROLES.get(role.casefold(), role.casefold())
    for instruction in instructions:
        text = re.sub(r"^@SA(?=\s|$)", "", instruction.strip(), flags=re.IGNORECASE)
        text = text.strip().rstrip("。.!！").rstrip()
        for clause in re.split(r"[,，;；。\n]+", text):
            clause = clause.strip()
            if not clause:
                continue
            if _REPAIR.fullmatch(clause):
                authorized = True
                continue
            symptom = _REPAIR_SYMPTOM.fullmatch(clause)
            if symptom and not _SCOPE_OR_CONDITION.search(symptom["subject"]):
                authorized = True
                continue
            match = _TARGET.fullmatch(clause)
            if not match:
                return False
            target = match[1].strip()
            if target.startswith("`") and target.endswith("`"):
                target = target[1:-1]
            if target != repo_id and _ROLES.get(target.casefold()) != role:
                return False
            authorized = True
    return authorized


def reply_allows_repository(text: str, repo_id: str, role: str) -> bool:
    """Veto a write narrowed by an owner reply; True can never grant a new write.

    Facts such as chapter numbers, logs and reproduction details leave the task
    scope intact. Apply explicit scope clauses separately from neighboring facts.
    """
    for fragment in re.split(r"[,，;；。\n]+", text):
        clause = fragment.strip().rstrip("。.！!").strip()
        if _TARGET.fullmatch(clause) or _REPLY_SCOPE.search(clause):
            if not allows_repository([clause], repo_id, role):
                return False
    return True
