"""代表队人数核对的共享规则：名册审核与运动员登记共用同一套取数与反馈。

两个入口（代表队名册「审核名册」、运动员「登记运动员」）此前各自实现了一遍
取数与人数回写，现收拢到本模块：
- 计数取数统一走 store.team_member_rows（含草稿成员、显式源队优先、历史
  仅含队名的记录按名称追溯）；
- 申报人数不足的反馈沿用既有口径；
- 当前名册人数按当前取数刷新，审核回执的参赛人数不在此改动，保持回执固化。
"""
from __future__ import annotations

from typing import Any

from app.store import store


def roster_member_count(roster: dict[str, Any]) -> int:
    """按共享规则统计名册当前队员人数。"""
    return len(store.team_member_rows(roster))


def insufficient_members_message(team_name: str, claimed: int, actual: int) -> str:
    """沿用各入口既有的不足人数反馈文案。"""
    return f"代表队「{team_name}」申报 {claimed} 名队员，当前仅登记 {actual} 人"


def validate_claimed_count(roster: dict[str, Any]) -> str | None:
    """审核名册前的人数核对：申报人数超过当前在册人数即拒绝。"""
    team_name = (roster.get("代表队名称") or "").strip()
    claimed_raw = (roster.get("队员人数") or "").strip()
    try:
        claimed = int(claimed_raw)
    except ValueError:
        return None
    actual = roster_member_count(roster)
    if actual < claimed:
        return insufficient_members_message(team_name, claimed, actual)
    return None


def refresh_roster_count(roster: dict[str, Any]) -> int:
    """按共享取数刷新名册当前队员人数字段，返回刷新后的人数。

    仅改动名册上的当前统计字段，不触碰任何已固化审核回执的参赛人数。
    """
    actual = roster_member_count(roster)
    roster["队员人数"] = str(actual)
    return actual
