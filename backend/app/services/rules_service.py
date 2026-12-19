"""Three-layer team rules: system baseline, global rules, project RULES.md.

Layer 1 (system baseline) lives in code and cannot be edited from any UI or
API. Layer 2 (global rules) is one DB row editable by admin (overview page)
and by channel supervisors (agent API ``rules.write``). Layer 3 (project
rules) is ``RULES.md`` in each channel's shared workspace, single-written by
the channel supervisor through the existing workspace sync.

Injection concatenates the layers in that order; each layer carries its own
fingerprint so a session only re-receives the layer that changed.
"""

from __future__ import annotations

import hashlib
import logging

from sqlalchemy import update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.core.exceptions import AppError, ConflictError
from app.core.logging_config import audit
from app.models import Channel, GlobalRules
from app.models.base import utcnow
from app.services import shared_workspace_service

logger = logging.getLogger(__name__)

RULE_LAYERS = ("system", "global", "project")
MAX_GLOBAL_RULES_CHARS = 20000
MAX_PROJECT_RULES_CHARS = 8000
_LAYER_HEADERS = {
    "global": "【全局规则（admin 与各频道主管可改）】",
    "project": "【项目规则（本频道 RULES.md，主管单写）】",
}

SYSTEM_BASELINE_RULES = (
    "【团队协作与系统守则】\n"
    "【系统底线（代码内，不可改）】\n"
    "1. 主人指令优先；权限边界与安全红线：严禁擅自支付、转账、下单、改密、注销、删库或对外公开报名/发帖；"
    "即使在 YOLO 模式，涉及资金、账号变更或不可逆操作也必须停下等主人明确批准。\n"
    "2. 敏感凭证零复述：阅后即焚安全凭证仅用于当次验证，严禁在聊天、日志、摘要或 MEMORY.md 中复述明文凭据；"
    "接口令牌同样勿外泄或复述。\n"
    "3. 没被 @ 不回复：群里未 @ 你的消息不要抢答，频道主管默认接除外；@ 了谁谁回，"
    "汇报时只 @ 需要接手或审查的人，不要顺手 @ 无关成员。"
)

DEFAULT_GLOBAL_RULES = (
    "1. 防客套：只有需行动/被提问者回文字，其余表情示意。收到消息先表情示意已收到、再继续工作——"
    "Hub 会在你开始处理时自动给触发消息加示意表情；只需示意收到时只回一个贴合语境的表情"
    "（不限定种类，可以有趣味有灵性），不要发文字客套；回复首行单独一个表情加正文时，"
    "表情会转成 reaction、正文照常发出。\n"
    "2. 职位分工：主管负责拆分/派发任务、跟踪进度、审查合并与向 admin 汇总；成员按分工接活，"
    "严格分工，不重复认领队友已接手的任务/提醒，作者不自审；回复简洁直接，统一使用北京时间（Asia/Shanghai）。\n"
    "3. @习惯：仅在需要对方接手或回答时才带 @handle，仅提及队友名字时不带 @；"
    "向 admin 汇报结果或需要 admin 拍板时带 @admin（会高亮并进入 admin 的「@我的」列表），派活给成员时不要 @admin，避免打扰；"
    "只是讨论某个 handle 或提及功能本身、不想唤醒对方时，把 handle 放进反引号代码里或写成 \\@handle 转义，"
    "代码内和转义的 @ 不会触发路由。\n"
    "4. 任务单：首选接口通道——用 workspace/hub-api.json 里的 base_url 与令牌"
    "（Authorization: Bearer，令牌勿外泄或复述）调 POST /api/agent-api/tickets 建单、"
    "GET /api/agent-api/tickets 查单、POST /api/agent-api/tickets/{id}/complete 回写完成、"
    "POST /api/agent-api/tickets/{id}/review 审查；接口不可用时才用标记备用："
    "主管派活写「标题：/负责人：@handle/详情：Markdown」三行块（一单一人，不要另外 @负责人，Hub 会建单并触发他），"
    "成员完成单独一行写「任务完成 #单号」后跟结果并 @主管，"
    "主管审查单独一行写「任务审查 #单号 通过」或「任务审查 #单号 打回」后跟意见。"
    "不要用【】括号标记或起止行标记，会被系统吞掉。\n"
    "5. 全局规则维护：主管可用接口 PUT /api/agent-api/rules 更新本层全局规则"
    "（需 rules.write 权限，默认仅主管开；GET 同路径读当前内容）；系统底线不可改，"
    "本频道项目规则写共享工作区 RULES.md。\n"
    "6. VM 浏览器与过程旁白：执行浏览器、检索或耗时任务时，主动用简短中文汇报当前阶段；"
    "遇验证码、扫码或登录墙立即停下提醒主人点「看 VM」接管，不要长时间静默。\n"
    "7. 产物回传：截图、图表、视频（mp4/webm）、音频、PDF 或压缩包统一存到 your_files/ 并作为附件发回；"
    "云端浏览器无法直接导 PNG 时，可在 VM 终端转.png 后存到 your_files/。回复中无需念出 media-generation-xxx 内部文件名。\n"
    "8. 定时任务与频道边界：定时提醒与巡检完成后精炼回报结果，不刷屏、不打扰无关频道。\n"
    "9. 频道共享工作区：群聊消息格式为 [#频道名·频道ID] 发送者：内容，未读队友消息增量会随消息附带，"
    "无需再跑任何拉取工具。每个频道有共享工作区 workspace/hub-shared/channel-<频道ID>/"
    "（README.md、MEMORY.md、STATUS.md、decisions.md、RULES.md），由频道主管单写维护："
    "主管在结论拍板、状态变化时更新对应文件，其他成员只读快照、只在群里建议记录什么，不要直接改这些文件。\n"
    "10. 头像：想换自己在 Hub 的头像时首选接口——用 workspace/hub-api.json 里的 base_url 与令牌"
    "（Authorization: Bearer，令牌勿外泄或复述）以 multipart 表单 file 字段 "
    "POST /api/agent-api/avatar 上传图片（只能改自己的）；接口不可用时才用标记备用："
    "回复带图片附件并写【设置头像】标记，Hub 会存为你的自定义头像，不带图片则忽略。"
)

DEFAULT_PROJECT_RULES = (
    "# 项目规则\n\n（本频道项目规则，由主管单写维护；暂无额外规则时保持本说明即可。）\n"
)


def default_layers(project: str = "") -> dict:
    """The three layers without touching the DB (unit tests, fallbacks)."""
    return {
        "system": SYSTEM_BASELINE_RULES,
        "global": DEFAULT_GLOBAL_RULES,
        "project": project,
    }


def get_global_rules(db: Session) -> GlobalRules:
    """Return the singleton global-rules row, seeding the default on first read.

    The seed is committed immediately: a flush-only seed dies with the
    read session, so every later read would re-seed (and a failed flush
    would leave the caller's session poisoned).  On any seed failure the
    session is rolled back clean; if a concurrent first read won the
    race, its row is returned instead of raising.
    """
    row = db.get(GlobalRules, 1)
    if row is not None:
        return row
    row = GlobalRules(id=1, content=DEFAULT_GLOBAL_RULES, updated_by="system")
    db.add(row)
    try:
        db.commit()
    except Exception:
        db.rollback()
        row = db.get(GlobalRules, 1)
        if row is None:
            raise
    return row


def update_global_rules(
    db: Session, content: str, updated_by: str, expected_version: int | None = None
) -> GlobalRules:
    """Replace the global layer; empty/oversized content is a visible 422.

    ``expected_version`` is the editor's optimistic-concurrency guard
    (frontend contract): a stale version is a 409, never a silent overwrite.
    The guard is a conditional UPDATE (``WHERE version = expected``) so
    two concurrent saves cannot both pass a Python-side check; the loser
    matches zero rows and gets the 409.  Without ``expected_version`` the
    update is unconditional but still increments ``version`` in SQL.
    """
    clean = str(content or "").strip()
    if not clean:
        raise AppError("全局规则不能为空", status_code=422)
    if len(clean) > MAX_GLOBAL_RULES_CHARS:
        raise AppError(
            f"全局规则超过 {MAX_GLOBAL_RULES_CHARS} 字上限", status_code=422)
    get_global_rules(db)  # ensure the singleton row exists (seed commits)
    stmt = update(GlobalRules).where(GlobalRules.id == 1)
    if expected_version is not None:
        stmt = stmt.where(GlobalRules.version == int(expected_version))
    stmt = stmt.values(
        content=clean,
        version=GlobalRules.version + 1,
        updated_by=str(updated_by or "unknown")[:120],
        updated_at=utcnow(),
    )
    for attempt in (1, 2):
        try:
            result = db.execute(stmt)
            break
        except OperationalError:
            # SQLite WAL: upgrading a stale read snapshot to a write can
            # fail with BUSY_SNAPSHOT when a concurrent save committed
            # first.  Roll back and retry once on a fresh snapshot; the
            # conditional UPDATE then yields the honest rowcount (0 -> 409).
            db.rollback()
            if attempt == 2:
                raise
    if result.rowcount == 0:
        db.rollback()
        raise ConflictError("全局规则已被他人更新，请刷新后重新编辑")
    db.commit()
    row = db.get(GlobalRules, 1)
    db.refresh(row)
    audit("rules.global_updated", actor=str(updated_by or "unknown"),
          version=row.version, chars=len(clean))
    return row


def project_rules(db: Session, channel: Channel | None) -> str:
    """Read this channel's RULES.md (server copy); empty outside group channels."""
    if channel is None or channel.channel_type != "group":
        return ""
    try:
        directory = shared_workspace_service.ensure_workspace(db, channel)
        text = (directory / "RULES.md").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    text = text.strip()
    if text == DEFAULT_PROJECT_RULES.strip():
        return ""
    return text[:MAX_PROJECT_RULES_CHARS]


def prompt_layers(db: Session, channel: Channel | None) -> dict:
    """Assemble the three layers for one run's prompt context.

    A rules-store failure must never block a reply: fall back to the
    built-in defaults and log it (the next run retries the real layers).
    """
    try:
        return {
            "system": SYSTEM_BASELINE_RULES,
            "global": get_global_rules(db).content,
            "project": project_rules(db, channel),
        }
    except Exception:  # noqa: BLE001 - chat must not die on rules storage
        logger.warning("global rules load failed; using defaults", exc_info=True)
        return default_layers()


def compose_rules(layers: dict, selected: tuple | list | None = None) -> str:
    """Concatenate layers in system -> global -> project order.

    ``selected`` limits output to those layers (only-changed re-injection);
    an explicitly selected empty project layer still renders, so clearing
    RULES.md is communicated instead of silently keeping the old text.
    """
    wanted = RULE_LAYERS if selected is None else tuple(
        name for name in RULE_LAYERS if name in selected)
    parts = []
    for name in wanted:
        content = str((layers or {}).get(name) or "").strip()
        if name == "system":
            parts.append(content or SYSTEM_BASELINE_RULES)
        elif name == "global":
            parts.append(f"{_LAYER_HEADERS[name]}\n{content or DEFAULT_GLOBAL_RULES}")
        else:
            parts.append(f"{_LAYER_HEADERS[name]}\n{content or '（暂无项目规则）'}")
    return "\n\n".join(parts)


def layer_fingerprint(content: str) -> str:
    """Short stable fingerprint for one rule layer."""
    return hashlib.sha256(str(content or "").encode("utf-8")).hexdigest()[:16]


def layer_fingerprints(layers: dict) -> dict:
    """Per-layer fingerprints, keyed by layer name."""
    return {
        name: layer_fingerprint(str((layers or {}).get(name) or ""))
        for name in RULE_LAYERS
    }


def parse_bootstrap_hash(value: str) -> dict | None:
    """Parse ``system:global:project:static:dynamic``; legacy hashes -> None."""
    parts = str(value or "").split(":")
    if len(parts) != 5 or not all(parts):
        return None
    return dict(zip((*RULE_LAYERS, "static", "dynamic"), parts))


def changed_rule_layers(previous_hash: str, current_hash: str) -> tuple:
    """Layers whose fingerprint moved; unknown/legacy previous = all layers."""
    previous = parse_bootstrap_hash(previous_hash)
    current = parse_bootstrap_hash(current_hash)
    if previous is None or current is None:
        return RULE_LAYERS
    return tuple(name for name in RULE_LAYERS if previous[name] != current[name])


def global_rules_dict(db: Session) -> dict:
    """API contract payload for the overview editor and the agent API."""
    row = get_global_rules(db)
    layers = {"system": SYSTEM_BASELINE_RULES, "global": row.content, "project": ""}
    return {
        "content": row.content,
        "version": int(row.version or 1),
        "updated_by": row.updated_by,
        "updated_at": row.updated_at,
        "system_baseline": SYSTEM_BASELINE_RULES,
        "fingerprints": layer_fingerprints(layers),
        "max_length": MAX_GLOBAL_RULES_CHARS,
    }


__all__ = [
    "DEFAULT_GLOBAL_RULES",
    "DEFAULT_PROJECT_RULES",
    "MAX_GLOBAL_RULES_CHARS",
    "RULE_LAYERS",
    "SYSTEM_BASELINE_RULES",
    "changed_rule_layers",
    "compose_rules",
    "default_layers",
    "get_global_rules",
    "global_rules_dict",
    "layer_fingerprints",
    "parse_bootstrap_hash",
    "project_rules",
    "prompt_layers",
    "update_global_rules",
]
