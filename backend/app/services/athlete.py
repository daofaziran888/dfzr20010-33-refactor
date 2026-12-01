"""运动员登记领域服务：登记时校验代表队名册已审核。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.roster_support import refresh_roster_count
from app.store import store


class AthleteService(BaseModuleService):
    MODULE = "athlete"
    ENTITY = "运动员"
    OPERATION_TERM = "登记运动员"
    ACTION_HOLD = None
    LIST_FIELDS = ["姓名", "所属队伍", "参赛号码", "报名项目", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["姓名", "所属队伍", "参赛号码"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"登记运动员": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    @staticmethod
    def _roster_id_from(values: dict[str, Any]) -> int | None:
        raw = values.get("名册编号")
        if raw is None or str(raw).strip() == "":
            return None
        try:
            return int(str(raw).strip())
        except ValueError:
            return -1

    def _resolve_roster(
        self, team_name: str, roster_id: int | None
    ) -> tuple[dict[str, Any] | None, str | None]:
        """定位源队并沿用既有「名册尚未审核」反馈；同名队按名册编号区分。"""
        if roster_id == -1:
            return None, "名册编号格式无效"
        roster, error = store.resolve_team_roster(team_name, roster_id)
        if error:
            return None, error
        if roster.get("status") != "已确认":
            return None, f"代表队「{team_name}」名册尚未审核"
        return roster, None

    def _cross_create_validate(self, values: dict[str, Any]) -> str | None:
        team_name = (values.get("所属队伍") or "").strip()
        if team_name:
            roster, msg = self._resolve_roster(team_name, self._roster_id_from(values))
            if msg:
                return f"代表队校验失败：{msg}"
            # 固化源队归属，后续同名队不再混淆
            values["名册编号"] = int(roster.get("id", 0))

        # 校验显示项目是否在赛项列表中
        event_name = (values.get("报名项目") or "").strip()
        if event_name:
            events = store.cross_read("sport_event")
            event = next((e for e in events if e.get("项目名称") == event_name), None)
            if event is None:
                return f"报名项目「{event_name}」不在比赛项目列表中"

            # 验证赛项已确认
            if event.get("status") != "已确认":
                return f"赛项「{event_name}」尚未确认，无法报名"

        # 校验参赛号码唯一性
        bib_number = (values.get("参赛号码") or "").strip()
        if bib_number:
            athletes = store.cross_read("athlete")
            duplicates = [a for a in athletes if (a.get("参赛号码") or "").strip() == bib_number]
            if duplicates:
                return f"参赛号码「{bib_number}」已被运动员「{duplicates[0].get('姓名')}」使用"

        return None

    def _cross_create_post(self, entry: dict[str, Any], values: dict[str, Any]) -> None:
        """登记时把解析出的源队编号写到运动员记录，作为归队依据。"""
        roster_id = values.get("名册编号")
        if roster_id is not None:
            entry["名册编号"] = int(roster_id)

    def _check_roster_membership(self, entry: dict[str, Any], roster: dict[str, Any]) -> str | None:
        """确认阶段用关联审核记录核对本人是否进入当前有效名册。"""
        roster_id = int(roster.get("id", 0))
        receipt = store.active_roster_review(roster_id)
        if receipt is None:
            # 历史已确认但尚无回执的名册：兼容保留，不阻断有历史依据的确认
            return None
        athlete_id = int(entry.get("id", 0))
        if athlete_id in [int(mid) for mid in receipt.get("成员编号", [])]:
            return None
        team_name = (roster.get("代表队名称") or "").strip()
        return (
            f"代表队校验失败：运动员「{entry.get('姓名')}」不在代表队「{team_name}」"
            f"当前有效名册内（审核回执 {receipt.get('id')}，审核时间 "
            f"{receipt.get('审核时间')}，回执参赛人数 {receipt.get('参赛人数')} 人）；"
            "待该名册重新审核并将其纳入后，方可登记确认"
        )

    def _cross_action_validate(self, entry_id: int, action: str, entry: dict[str, Any]) -> str | None:
        if action == "登记运动员":
            # 有历史依据的已确认项照常保留，不再重复核对
            if entry.get("status") != "已确认":
                team_name = (entry.get("所属队伍") or "").strip()
                if team_name:
                    roster_id = entry.get("名册编号")
                    if roster_id is None:
                        roster_id = self._roster_id_from(entry)
                    roster, msg = self._resolve_roster(team_name, roster_id)
                    if msg:
                        return f"代表队校验失败：{msg}"
                    entry["名册编号"] = int(roster.get("id", 0))
                    membership_error = self._check_roster_membership(entry, roster)
                    if membership_error:
                        return membership_error

            # 再次校验参赛号码唯一性
            bib_number = (entry.get("参赛号码") or "").strip()
            if bib_number:
                athletes = store.cross_read("athlete")
                duplicates = [
                    a for a in athletes
                    if (a.get("参赛号码") or "").strip() == bib_number
                    and a.get("id") != entry.get("id")
                ]
                if duplicates:
                    return f"参赛号码「{bib_number}」已被其他运动员使用"
        return None

    def _cross_action_post(self, entry_id: int, action: str, entry: dict[str, Any],
                           old_status: str) -> None:
        """运动员登记确认后按共享规则更新所属名册的当前队员人数。

        只刷新名册当前统计，不改写任何已固化审核回执的参赛人数；嵌套事务确保
        对名册模块的更新与运动员登记在同一事务内落库。
        """
        if action != "登记运动员":
            return
        team_name = (entry.get("所属队伍") or "").strip()
        if not team_name:
            return
        with store.edit("team_roster"):
            rosters = store.rows("team_roster")
            roster_id = entry.get("名册编号")
            if roster_id is not None:
                target = next(
                    (r for r in rosters if int(r.get("id", 0)) == int(roster_id)),
                    None,
                )
            else:
                target = next(
                    (r for r in rosters if (r.get("代表队名称") or "").strip() == team_name),
                    None,
                )
            if target is not None:
                refresh_roster_count(target)
