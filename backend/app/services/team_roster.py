"""代表队名册领域服务：审核名册后汇总运动员信息。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.roster_support import (
    refresh_roster_count,
    roster_member_count,
    validate_claimed_count,
)
from app.store import store


class TeamRosterService(BaseModuleService):
    MODULE = "team_roster"
    ENTITY = "代表队"
    OPERATION_TERM = "审核名册"
    ACTION_HOLD = None
    LIST_FIELDS = ["代表队名称", "领队姓名", "队员人数", "参赛项目", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["代表队名称", "领队姓名", "队员人数"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"审核名册": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def _cross_action_validate(self, entry_id: int, action: str, entry: dict[str, Any]) -> str | None:
        if action == "审核名册":
            team_name = (entry.get("代表队名称") or "").strip()
            if team_name:
                # 共用人数核对规则：申报人数超过当前在册人数则拒绝
                count_error = validate_claimed_count(entry)
                if count_error:
                    return count_error

                # 检查参赛项目是否在赛项列表中
                events_text = (entry.get("参赛项目") or "").strip()
                if events_text:
                    events = store.cross_read("sport_event")
                    event_names = [e.get("项目名称") for e in events]
                    for evt in events_text.split("、"):
                        evt = evt.strip()
                        if evt and evt not in event_names:
                            return f"参赛项目「{evt}」不在比赛项目列表中"
        return None

    def _cross_action_post(self, entry_id: int, action: str, entry: dict[str, Any],
                           old_status: str) -> None:
        """审核名册后按共享规则刷新当前人数，并固化本次审核回执。"""
        if action == "审核名册":
            refresh_roster_count(entry)
            # 回执固化本次实际统计过的成员集合与参赛人数，之后登记不改写它
            store.record_roster_review(entry)

    def domain_snapshot(self) -> dict[str, Any]:
        """额外提供队员详细信息。"""
        base = super().domain_snapshot()
        rows = store.rows(self.MODULE)
        teams_detail = []
        for row in rows:
            team_id = int(row.get("id", 0))
            athlete_count = roster_member_count(row)
            teams_detail.append({
                "id": team_id,
                "name": row.get("代表队名称"),
                "status": row.get("status"),
                "athlete_count": athlete_count,
            })
        base["teams"] = teams_detail
        return base
