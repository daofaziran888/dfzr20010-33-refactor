"""业务逻辑测试：赛项→场次→成绩→排名链、场地/裁判冲突检测、申诉→成绩变更、运动员校验。"""
from __future__ import annotations

import importlib
import os
import sys
from unittest.mock import patch

import pytest


@pytest.fixture
def fresh_store(tmp_path):
    """为每个测试创建独立的临时数据库。"""
    db_path = str(tmp_path / "test.sqlite3")

    for key in list(sys.modules):
        if key.startswith("app.") or key == "app":
            del sys.modules[key]

    with patch.dict(os.environ, {"WORKBENCH_DB": db_path}):
        import app.store as mod_store
        mod_store.store = mod_store.Store()

        import app.services.base
        import app.services

        names = [
            "athlete", "award", "certificate", "contingency", "equipment",
            "legacy", "match_slot", "media_broadcast", "protest", "ranking",
            "referee", "score_entry", "sport_event", "summary", "team_roster",
            "timeline", "venue_plan", "volunteer",
        ]
        for n in names:
            importlib.reload(importlib.import_module(f"app.services.{n}"))
        importlib.reload(importlib.import_module("app.services"))

        yield mod_store.store


class TestSportEventChain:

    def test_01_create_event_with_venue_check(self, fresh_store):
        from app.services.sport_event import SportEventService
        svc = SportEventService()

        entry, missing = svc.create_entry({
            "项目名称": "女子100米",
            "组别分类": "成年组",
            "场地需求": "不存在的场地",
        })
        assert entry is None
        assert "不存在的场地" in missing[0]

        entry, missing = svc.create_entry({
            "项目名称": "女子100米",
            "组别分类": "成年组",
            "场地需求": "主体育场",
        })
        assert entry is not None
        assert missing == []
        assert entry["项目名称"] == "女子100米"

    def test_02_register_event_invalid_referee_count(self, fresh_store):
        """测试 2：登记赛项时裁判人数格式无效。"""
        from app.services.sport_event import SportEventService
        svc = SportEventService()

        entry, missing = svc.create_entry({
            "项目名称": "男子200米",
            "组别分类": "成年组",
            "场地需求": "主体育场",
            "裁判人数": "零",
        })
        assert entry is None
        assert "不是有效数字" in missing[0]

        entry2, missing2 = svc.create_entry({
            "项目名称": "男子200米",
            "组别分类": "成年组",
            "场地需求": "主体育场",
            "裁判人数": "3",
        })
        assert entry2 is not None
        assert missing2 == []

    def test_03_match_slot_venue_conflict(self, fresh_store):
        """测试 3：场次编排 - 同场地同时段冲突检测。"""
        from app.services.match_slot import MatchSlotService
        from app.store import store

        # 先确认裁判：创建新裁判确保可执裁时段匹配
        with store.edit("referee"):
            referees = store.rows("referee")
            new_id = max((int(r.get("id", 0)) for r in referees), default=0) + 1
            referees.append({
                "id": new_id, "status": "已确认", "pending": False, "abnormal": False,
                "裁判姓名": "何裁判", "执裁项目": "男子100米",
                "资格等级": "国家级", "可执裁时段": "2026-09-05",
                "登记编号": f"REFE-{new_id:04d}", "负责人": "测试",
                "生效版本": "v1.0", "备注说明": "测试裁判",
            })

        svc = MatchSlotService()
        entry, _ = svc.create_entry({
            "所属赛项": "男子100米",
            "比赛时间": "2026-09-05",
            "对阵双方": "E组 vs F组",
            "场地名称": "主体育场",
            "裁判安排": "何裁判",
        })
        assert entry is not None
        result, msg = svc.run_action(entry["id"], "发布赛程")
        assert result is not None, msg
        assert result["status"] == "已确认"

        # 同一时段同一场地重复编排 - 应失败
        entry2, missing = svc.create_entry({
            "所属赛项": "男子100米",
            "比赛时间": "2026-09-05",
            "对阵双方": "G组 vs H组",
            "场地名称": "主体育场",
        })
        assert entry2 is None
        assert "已被场次" in missing[0]

    def test_04_match_slot_referee_conflict(self, fresh_store):
        """测试 4：场次编排 - 裁判同时段冲突检测。"""
        from app.services.match_slot import MatchSlotService
        svc = MatchSlotService()

        # 孙裁判可执裁时段 2026-09-02
        entry, _ = svc.create_entry({
            "所属赛项": "男子100米",
            "比赛时间": "2026-09-02",
            "对阵双方": "A组 vs B组",
            "场地名称": "主体育场",
            "裁判安排": "孙裁判",
        })
        assert entry is not None
        result, msg = svc.run_action(entry["id"], "发布赛程")
        assert result is not None, msg
        assert result["status"] == "已确认"

        entry2, _ = svc.create_entry({
            "所属赛项": "男子100米",
            "比赛时间": "2026-09-02",
            "对阵双方": "C组 vs D组",
            "场地名称": "田径场沙坑",
            "裁判安排": "孙裁判",
        })
        assert entry2 is not None
        result2, msg2 = svc.run_action(entry2["id"], "发布赛程")
        assert result2 is None
        assert "裁判冲突" in msg2

    def test_05_score_entry_triggers_ranking(self, fresh_store):
        """测试 5：成绩录入后自动触发排名重算。"""
        from app.services.match_slot import MatchSlotService
        from app.services.score_entry import ScoreEntryService
        from app.store import store

        match_svc = MatchSlotService()
        match, _ = match_svc.create_entry({
            "所属赛项": "男子100米",
            "比赛时间": "2026-09-02",
            "对阵双方": "排名测试",
            "场地名称": "田径场沙坑",
            "裁判安排": "孙裁判",
        })
        assert match is not None
        mr, msg = match_svc.run_action(match["id"], "发布赛程")
        assert mr is not None, msg

        # 检查种子成绩
        rankings_before = store.cross_read("ranking")
        before_count = len([r for r in rankings_before
                            if (r.get("计算依据") or "").strip() == "男子100米"
                            and r.get("status") == "已确认"])

        score_svc = ScoreEntryService()
        s1, _ = score_svc.create_entry({
            "对应场次": "男子100米",
            "参赛方": "王飞人",
            "得分": "9.85",
        })
        assert s1 is not None
        r1, m1 = score_svc.run_action(s1["id"], "录入成绩")
        assert r1 is not None, m1

        s2, _ = score_svc.create_entry({
            "对应场次": "男子100米",
            "参赛方": "李快跑",
            "得分": "10.05",
        })
        assert s2 is not None
        r2, m2 = score_svc.run_action(s2["id"], "录入成绩")
        assert r2 is not None, m2

        # 验证排名已生成（新录入的两条有排名值）
        rankings = store.cross_read("ranking")
        rfe = [r for r in rankings
               if (r.get("计算依据") or "").strip() == "男子100米"
               and r.get("status") == "已确认"]
        assert len(rfe) >= 2, f"期望至少 2 条排名，实际 {len(rfe)} 条"
        # 验证每个排名记录有当前排名值
        for r in rfe:
            assert (r.get("当前排名") or "").strip() != ""
        # 验证 seed 排名和 new 排名存在
        assert any((rr.get("排名规则") or "").strip() == "王飞人" for rr in rfe)
        assert any((rr.get("排名规则") or "").strip() == "李快跑" for rr in rfe)
        # 新录入的两条应该有连续排名

    def test_06_athlete_team_roster_check(self, fresh_store):
        from app.services.athlete import AthleteService
        svc = AthleteService()

        entry, missing = svc.create_entry({
            "姓名": "张三",
            "所属队伍": "广州队",
            "参赛号码": "ATH-301",
            "报名项目": "男子100米",
        })
        assert entry is None
        assert "名册尚未审核" in missing[0]

        entry, missing = svc.create_entry({
            "姓名": "张三",
            "所属队伍": "北京队",
            "参赛号码": "ATH-301",
            "报名项目": "男子100米",
        })
        assert entry is not None
        assert missing == []

    def test_07_athlete_duplicate_bib(self, fresh_store):
        from app.services.athlete import AthleteService
        svc = AthleteService()

        entry, missing = svc.create_entry({
            "姓名": "李四",
            "所属队伍": "北京队",
            "参赛号码": "ATH-101",
            "报名项目": "男子100米",
        })
        assert entry is None
        assert "已被运动员" in missing[0]

    def test_08_athlete_event_not_confirmed(self, fresh_store):
        from app.services.athlete import AthleteService
        svc = AthleteService()

        entry, missing = svc.create_entry({
            "姓名": "王五",
            "所属队伍": "北京队",
            "参赛号码": "ATH-500",
            "报名项目": "男子铅球",
        })
        assert entry is None
        assert "尚未确认" in missing[0]

    def test_09_protest_freeze_scores(self, fresh_store):
        """测试 9：申诉成立后冻结成绩。创建时传入仲裁结果。"""
        from app.services.match_slot import MatchSlotService
        from app.services.protest import ProtestService
        from app.store import store

        ms = MatchSlotService()
        m, _ = ms.create_entry({
            "所属赛项": "男子100米",
            "比赛时间": "2026-09-01",
            "对阵双方": "申诉测试组",
            "场地名称": "主体育场",
            "裁判安排": "周裁判",
        })
        assert m is not None
        mr, _ = ms.run_action(m["id"], "发布赛程")
        assert mr is not None

        svc = ProtestService()
        # 创建时直接传入仲裁结果，因为 LIST_FIELDS 包含"仲裁结果"
        entry, _ = svc.create_entry({
            "申诉方": "北京队",
            "争议场次": "男子100米",
            "申诉理由": "对手违例",
            "仲裁结果": "申诉成立，成绩无效",
        })
        assert entry is not None
        result, msg = svc.run_action(entry["id"], "仲裁申诉")
        assert result is not None, msg

        scores = store.cross_read("score_entry")
        frozen = [s for s in scores if s.get("frozen_by_protest") == str(entry["id"])]
        assert len(frozen) > 0
        for s in frozen:
            assert s["status"] == "已撤回"
            assert s["abnormal"] is True

    def test_10_protest_dismiss_unfreeze(self, fresh_store):
        """测试 10：申诉驳回后解冻成绩。创建时设置仲裁结果。"""
        from app.services.match_slot import MatchSlotService
        from app.services.protest import ProtestService
        from app.store import store

        ms = MatchSlotService()
        m, _ = ms.create_entry({
            "所属赛项": "男子100米",
            "比赛时间": "2026-09-01",
            "对阵双方": "解冻测试组",
            "场地名称": "主体育场",
            "裁判安排": "周裁判",
        })
        assert m is not None
        mr, _ = ms.run_action(m["id"], "发布赛程")
        assert mr is not None

        svc = ProtestService()

        e1, _ = svc.create_entry({
            "申诉方": "上海队",
            "争议场次": "男子100米",
            "申诉理由": "计时器误差",
            "仲裁结果": "申诉成立，成绩无效",
        })
        assert e1 is not None
        svc.run_action(e1["id"], "仲裁申诉")

        e2, _ = svc.create_entry({
            "申诉方": "北京队",
            "争议场次": "男子100米",
            "申诉理由": "申诉复核",
            "仲裁结果": "申诉驳回，维持原判",
        })
        assert e2 is not None
        result, msg = svc.run_action(e2["id"], "仲裁申诉")
        assert result is not None, msg

        scores = store.cross_read("score_entry")
        frozen_by_2 = [s for s in scores if s.get("frozen_by_protest") == str(e2["id"])]
        assert len(frozen_by_2) == 0

    def test_11_referee_event_qualification_check(self, fresh_store):
        from app.services.referee import RefereeService
        svc = RefereeService()

        entry, missing = svc.create_entry({
            "裁判姓名": "刘裁判",
            "执裁项目": "男子100米",
            "资格等级": "国家级",
            "可执裁时段": "2026-09-01",
        })
        assert entry is not None
        assert missing == []

        entry2, missing2 = svc.create_entry({
            "裁判姓名": "马裁判",
            "执裁项目": "不存在的赛项",
            "资格等级": "一级",
        })
        assert entry2 is None
        assert "不存在" in missing2[0]

    def test_12_ranking_calculation_integration(self, fresh_store):
        from app.store import store
        result = store.recalculate_ranking(1)
        assert result["ok"] is True
        stats = result["data"]
        assert stats["event_name"] == "男子100米"
        rankings = stats["rankings"]
        if len(rankings) >= 2:
            assert rankings[0]["rank"] == 1
            assert rankings[1]["rank"] == 2

    def test_13_store_count_athletes_by_team(self, fresh_store):
        from app.store import store
        assert store.count_athletes_by_team(1) >= 2
        assert store.count_athletes_by_team(999) == 0

    def test_14_store_find_slots_by_time(self, fresh_store):
        from app.store import store
        assert len(store.find_slots_by_time(None, "2026-09-01")) >= 1
        assert store.find_slots_by_time(None, "") == []

    def test_15_store_get_scores_for_match(self, fresh_store):
        from app.store import store
        scores = store.get_scores_for_match(1)
        assert len(scores) >= 2
        for s in scores:
            assert s["status"] == "已确认"
            assert (s.get("对应场次") or "").strip() == "男子100米"

    def test_16_protest_affects_match_slot_status(self, fresh_store):
        """测试 16：申诉成立后对应场次状态废档。"""
        from app.services.match_slot import MatchSlotService
        from app.services.protest import ProtestService
        from app.store import store

        ms = MatchSlotService()
        match, _ = ms.create_entry({
            "所属赛项": "男子100米",
            "比赛时间": "2026-09-01",
            "对阵双方": "决赛组",
            "场地名称": "主体育场",
            "裁判安排": "周裁判",
        })
        assert match is not None
        mr, msg = ms.run_action(match["id"], "发布赛程")
        assert mr is not None, msg
        assert mr["status"] == "已确认"

        ps = ProtestService()
        protest, _ = ps.create_entry({
            "申诉方": "北京队",
            "争议场次": "男子100米",
            "申诉理由": "裁判判罚争议",
            "仲裁结果": "申诉成立，改判重赛",
        })
        assert protest is not None
        ps.run_action(protest["id"], "仲裁申诉")

        # 从数据库重新读取场次状态
        slot = store.find("match_slot", match["id"])
        assert slot is not None
        assert slot.get("status") == "已撤回"
        assert slot.get("abnormal") is True


def _add_athlete(store, name: str, team_name: str, bib: str, status: str = "草稿",
                 roster_id: int | None = None):
    """直接写入运动员记录，便于构造草稿等任意状态。"""
    with store.edit("athlete"):
        athletes = store.rows("athlete")
        new_id = max((int(a.get("id", 0)) for a in athletes), default=0) + 1
        record = {
            "id": new_id, "status": status,
            "pending": status != "已确认", "abnormal": False,
            "姓名": name, "所属队伍": team_name, "参赛号码": bib,
            "报名项目": "男子100米", "登记编号": f"ATHL-X{new_id:04d}",
            "负责人": "测试", "生效版本": "v1.0", "备注说明": "测试运动员",
        }
        if roster_id is not None:
            record["名册编号"] = roster_id
        athletes.append(record)
        return record


class TestRosterReviewReceipt:
    """名册审核回执与共享人数核对规则。"""

    def _make_roster(self, name: str, claimed: str = "3"):
        from app.services.team_roster import TeamRosterService
        svc = TeamRosterService()
        roster, missing = svc.create_entry({
            "代表队名称": name,
            "领队姓名": "测试领队",
            "队员人数": claimed,
        })
        assert roster is not None, missing
        return roster

    def test_01_review_snapshots_members_and_count(self, fresh_store):
        """审核回执固化当时统计过的成员集合，人数与集合一致；草稿成员计入。"""
        from app.services.team_roster import TeamRosterService
        from app.store import store

        roster = self._make_roster("成都队")
        rid = roster["id"]
        a1 = _add_athlete(store, "队员甲", "成都队", "ATH-C01", "已确认")
        a2 = _add_athlete(store, "队员乙", "成都队", "ATH-C02", "待确认")
        a3 = _add_athlete(store, "队员丙", "成都队", "ATH-C03", "草稿")  # 草稿仍计入

        svc = TeamRosterService()
        result, msg = svc.run_action(rid, "审核名册")
        assert result is not None, msg
        assert result["status"] == "已确认"

        receipt = store.active_roster_review(rid)
        assert receipt is not None
        assert receipt["参赛人数"] == 3
        assert sorted(receipt["成员编号"]) == sorted([a1["id"], a2["id"], a3["id"]])
        assert len(receipt["成员编号"]) == receipt["参赛人数"]
        assert result["队员人数"] == "3"

    def test_02_insufficient_count_feedback_unchanged(self, fresh_store):
        """申报人数超过当前在册人数时，沿用原不足人数反馈并拒绝审核。"""
        from app.services.team_roster import TeamRosterService
        from app.store import store

        roster = self._make_roster("武汉队")
        _add_athlete(store, "队员甲", "武汉队", "ATH-W01", "已确认")
        _add_athlete(store, "队员乙", "武汉队", "ATH-W02", "已确认")
        with store.edit("team_roster"):
            target = store.find("team_roster", roster["id"])
            target["队员人数"] = "3"  # 申报 3 人，实际 2 人

        svc = TeamRosterService()
        result, msg = svc.run_action(roster["id"], "审核名册")
        assert result is None
        assert msg == "代表队「武汉队」申报 3 名队员，当前仅登记 2 人"
        assert store.active_roster_review(roster["id"]) is None

    def test_03_fourth_athlete_confirm_blocked_then_rereview(self, fresh_store):
        """核心场景：第四人不在原三人回执内时无法确认，重新审核接续后方可。"""
        from app.services.athlete import AthleteService
        from app.services.team_roster import TeamRosterService
        from app.store import store

        roster = self._make_roster("南京队")
        rid = roster["id"]
        ids = [
            _add_athlete(store, f"南京{i}", "南京队", f"ATH-N0{i}", "已确认")["id"]
            for i in range(1, 4)
        ]

        roster_svc = TeamRosterService()
        reviewed, msg = roster_svc.run_action(rid, "审核名册")
        assert reviewed is not None, msg
        first_receipt = store.active_roster_review(rid)
        assert first_receipt["参赛人数"] == 3
        assert sorted(first_receipt["成员编号"]) == sorted(ids)

        # 运动员席通过登记入口加入第四个从未在册的人（名册已审核，可登记）
        athlete_svc = AthleteService()
        fourth, missing = athlete_svc.create_entry({
            "姓名": "南京4",
            "所属队伍": "南京队",
            "参赛号码": "ATH-N04",
            "报名项目": "男子100米",
        })
        assert fourth is not None, missing
        assert fourth["名册编号"] == rid
        assert fourth["status"] == "草稿"

        # 随后确认他：本次审核（原三人回执）不包括他
        blocked, block_msg = athlete_svc.run_action(fourth["id"], "登记运动员")
        assert blocked is None
        assert "不在代表队「南京队」当前有效名册内" in block_msg
        assert str(first_receipt["id"]) in block_msg
        assert first_receipt["审核时间"] in block_msg

        # 原三人回执人数与成员集合保持不变
        untouched = store.find("roster_review", first_receipt["id"])
        assert untouched["参赛人数"] == 3
        assert sorted(untouched["成员编号"]) == sorted(ids)

        # 重新审核：用更新后的审核接续，旧回执标记已接续但内容不变
        re_reviewed, msg = roster_svc.run_action(rid, "审核名册")
        assert re_reviewed is not None, msg
        new_receipt = store.active_roster_review(rid)
        assert new_receipt["id"] != first_receipt["id"]
        assert new_receipt["参赛人数"] == 4
        assert fourth["id"] in new_receipt["成员编号"]
        old = store.find("roster_review", first_receipt["id"])
        assert old["回执状态"] == "已接续"
        assert old["参赛人数"] == 3
        assert sorted(old["成员编号"]) == sorted(ids)
        assert re_reviewed["队员人数"] == "4"  # 当前名册反映新增者

        # 此时第四人可确认
        confirmed, confirm_msg = athlete_svc.run_action(fourth["id"], "登记运动员")
        assert confirmed is not None, confirm_msg
        assert confirmed["status"] == "已确认"

    def test_04_later_registration_does_not_mutate_old_receipt(self, fresh_store):
        """再次登记反映在当前名册人数，但不改写原审核参赛人数。"""
        from app.services.athlete import AthleteService
        from app.services.team_roster import TeamRosterService
        from app.store import store

        roster = self._make_roster("西安队", claimed="2")
        rid = roster["id"]
        _add_athlete(store, "西安1", "西安队", "ATH-X01", "已确认")
        _add_athlete(store, "西安2", "西安队", "ATH-X02", "已确认")
        roster_svc = TeamRosterService()
        roster_svc.run_action(rid, "审核名册")
        receipt = store.active_roster_review(rid)
        assert receipt["参赛人数"] == 2

        # 新增第三人并直接确认（已在重新审核后的名册内的场景）
        third = _add_athlete(store, "西安3", "西安队", "ATH-X03", "已确认", roster_id=rid)
        roster_svc.run_action(rid, "审核名册")
        latest = store.active_roster_review(rid)
        assert latest["参赛人数"] == 3
        assert third["id"] in latest["成员编号"]

        # 原回执仍是 2 人
        old = store.find("roster_review", receipt["id"])
        assert old["参赛人数"] == 2
        current_roster = store.find("team_roster", rid)
        assert current_roster["队员人数"] == "3"

        # 运动员端据名册人数得到当前队员人数
        assert store.count_athletes_by_team(rid) == 3

    def test_05_same_named_teams_distinguished_and_legacy_traceable(self, fresh_store):
        """两个组别同名代表队按名册编号区分；仅含队名的历史记录仍可追溯。"""
        from app.services.athlete import AthleteService
        from app.services.team_roster import TeamRosterService
        from app.store import store

        roster_a = self._make_roster("联队", claimed="1")
        roster_b = self._make_roster("联队", claimed="1")
        assert roster_a["id"] != roster_b["id"]

        # 历史记录：只有队名、没有名册编号，无法仅凭名称归队
        legacy = _add_athlete(store, "历史队员", "联队", "ATH-L01", "已确认")
        assert "名册编号" not in legacy

        roster_svc = TeamRosterService()
        roster_svc.run_action(roster_a["id"], "审核名册")
        roster_svc.run_action(roster_b["id"], "审核名册")

        # 同名记录在两支源队都可追溯到
        ra = store.find("team_roster", roster_a["id"])
        rb = store.find("team_roster", roster_b["id"])
        assert legacy["id"] in [m["id"] for m in store.team_member_rows(ra)]
        assert legacy["id"] in [m["id"] for m in store.team_member_rows(rb)]

        # 不提供名册编号时同名歧义被拒绝
        athlete_svc = AthleteService()
        ambiguous, errors = athlete_svc.create_entry({
            "姓名": "歧义队员", "所属队伍": "联队",
            "参赛号码": "ATH-L02", "报名项目": "男子100米",
        })
        assert ambiguous is None
        assert "请提供名册编号区分源队" in errors[0]

        # 提供名册编号后明确归到 A 队，B 队人数照旧
        joined, errors = athlete_svc.create_entry({
            "姓名": "A队新人", "所属队伍": "联队",
            "参赛号码": "ATH-L03", "报名项目": "男子100米",
            "名册编号": roster_a["id"],
        })
        assert joined is not None, errors
        assert joined["名册编号"] == roster_a["id"]

        a_members = [m["id"] for m in store.team_member_rows(ra)]
        b_members = [m["id"] for m in store.team_member_rows(rb)]
        assert joined["id"] in a_members
        assert joined["id"] not in b_members  # 另一队人数照旧、成员不串

        # 有效回执按源队区分
        receipt_a = store.active_roster_review(roster_a["id"])
        receipt_b = store.active_roster_review(roster_b["id"])
        assert receipt_a["id"] != receipt_b["id"]
        assert receipt_a["名册编号"] == roster_a["id"]
        assert receipt_b["名册编号"] == roster_b["id"]

    def test_06_historical_confirmed_athlete_preserved(self, fresh_store):
        """有历史依据的已确认项在重复执行确认时照常保留，不被回执核对拦截。"""
        from app.services.team_roster import TeamRosterService
        from app.services.athlete import AthleteService
        from app.store import store

        roster = self._make_roster("长沙队")
        rid = roster["id"]
        member = _add_athlete(store, "长沙1", "长沙队", "ATH-CS1", "已确认", roster_id=rid)
        TeamRosterService().run_action(rid, "审核名册")

        # 再加入一名队员并重新审核，旧成员仍在新回执内；对旧成员重复执行动作
        _add_athlete(store, "长沙2", "长沙队", "ATH-CS2", "已确认", roster_id=rid)
        TeamRosterService().run_action(rid, "审核名册")

        again, msg = AthleteService().run_action(member["id"], "登记运动员")
        assert again is not None, msg
        assert again["status"] == "已确认"

    def test_07_counting_rule_shared_between_two_entries(self, fresh_store):
        """两个入口共用同一取数：服务辅助函数与 store 计数结果一致。"""
        from app.services.roster_support import roster_member_count
        from app.services.team_roster import TeamRosterService
        from app.store import store

        roster = self._make_roster("苏州队", claimed="2")
        rid = roster["id"]
        _add_athlete(store, "苏州1", "苏州队", "ATH-S01", "草稿")
        _add_athlete(store, "苏州2", "苏州队", "ATH-S02", "已确认")
        roster_row = store.find("team_roster", rid)

        assert roster_member_count(roster_row) == store.count_athletes_by_team(rid) == 2
        result, msg = TeamRosterService().run_action(rid, "审核名册")
        assert result is not None, msg
        assert store.active_roster_review(rid)["参赛人数"] == 2
