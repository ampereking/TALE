# -*- coding: utf-8 -*-
"""v0.3 差异清单 F1/F2/F3/F5 的单元测试（桩 LLM，不接模型）。"""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "prototype"))
import tale_proto as T


class StubLLM(T.LLM):
    """按键字分发的桩 LLM（线程安全：并行辅助调用下按内容匹配回复）。"""
    def __init__(self, cfg, dispatch):
        super().__init__(cfg)
        self.dispatch = dispatch          # [(关键字, 回复或回复函数), ...] 顺序匹配
        self.record = []

    def chat(self, system, user, aux=False, guided=False):
        with self._lock:
            self.stats["calls"] += 1
        text = system + "\n" + user
        self.record.append(text)
        for key, reply in self.dispatch:
            if key in text:
                return reply(system, user) if callable(reply) else reply
        raise AssertionError(f"桩无匹配回复：{text[:80]}...")


def make_world(**kw):
    chars = [T.Character(name="甲", source="原创", persona="谨慎寡言，信奉稳妥"),
             T.Character(name="乙", source="原创", persona="冲动好斗，信奉先下手为强"),
             T.Character(name="丙", source="原创", persona="圆滑世故")]
    return T.World(scene="测试场景：一间密室", characters=chars, **kw)


def decision(action_type="speak", content="测试发言", **kw):
    d = {"mood_update": "", "setback": False,
         "goal": {"status": "ongoing", "change": "", "reason": ""},
         "intent": {"action": "keep", "reason": "", "new_intent": ""},
         "action": {"type": action_type, "content": content, "target": ""},
         "inner_voice": ""}
    d.update(kw)
    return json.dumps(d, ensure_ascii=False)


# ---------------------------------------------------------------- F1 权重仲裁

class TestCastWeighted(unittest.TestCase):
    def test_weight_changes_winner(self):
        world = make_world()
        cfg = T.Config()
        scores = [
            {"name": "甲", "intent_relevance": 9, "emotion": 2, "presence": 2, "silence_gap": 2, "recency_penalty": 1},
            {"name": "乙", "intent_relevance": 2, "emotion": 9, "presence": 2, "silence_gap": 2, "recency_penalty": 1},
        ]
        winner, _ = T.cast_weighted(scores, cfg, world)
        self.assertEqual(winner, "甲")
        cfg.cast_weights["emotion"] = 3.0          # 情绪权重拉高 → 乙反超
        winner, detail = T.cast_weighted(scores, cfg, world)
        self.assertEqual(winner, "乙")
        self.assertIn("乙=", detail)

    def test_recency_penalty_is_subtractive(self):
        world = make_world()
        cfg = T.Config()
        scores = [{"name": "甲", "intent_relevance": 5, "emotion": 5, "presence": 5,
                   "silence_gap": 5, "recency_penalty": 10}]
        winner, _ = T.cast_weighted(scores, cfg, world)
        self.assertEqual(winner, "甲")
        scores.append({"name": "乙", "intent_relevance": 5, "emotion": 5, "presence": 5,
                       "silence_gap": 5, "recency_penalty": 0})
        winner, _ = T.cast_weighted(scores, cfg, world)
        self.assertEqual(winner, "乙")            # 甲 20-10=10 < 乙 20-0=20

    def test_exited_and_unknown_skipped(self):
        world = make_world()
        world.characters["乙"].exited = True
        cfg = T.Config()
        scores = [{"name": "乙", "intent_relevance": 9, "emotion": 9, "presence": 9,
                   "silence_gap": 9, "recency_penalty": 0},
                  {"name": "不存在", "intent_relevance": 9, "emotion": 9, "presence": 9,
                   "silence_gap": 9, "recency_penalty": 0}]
        self.assertIsNone(T.cast_weighted(scores, cfg, world))

    def test_director_decide_applies_weights(self):
        world = make_world()
        cfg = T.Config()
        cfg.cast_weights["emotion"] = 5.0
        llm = StubLLM(cfg, [("导演", json.dumps({
            "next": "甲", "reason": "试试",
            "scores": [
                {"name": "甲", "intent_relevance": 8, "emotion": 1, "presence": 5, "silence_gap": 5, "recency_penalty": 1},
                {"name": "乙", "intent_relevance": 2, "emotion": 8, "presence": 5, "silence_gap": 5, "recency_penalty": 1},
            ]}, ensure_ascii=False))])
        kind, payload = T.director_decide(world, llm)
        self.assertEqual(kind, "CHAR")
        self.assertEqual(payload.name, "乙")       # 情绪权重×5 把乙推上来
        note = world.events[-1].content
        self.assertIn("权重仲裁", note)
        self.assertIn("加权分", note)

    def test_director_env_respected_despite_scores(self):
        world = make_world()
        cfg = T.Config()
        llm = StubLLM(cfg, [("导演", json.dumps({
            "next": "env", "reason": "静场", "env_description": "风大了",
            "scores": [{"name": "甲", "intent_relevance": 9, "emotion": 9, "presence": 9,
                        "silence_gap": 9, "recency_penalty": 0}]}, ensure_ascii=False))])
        kind, _ = T.director_decide(world, llm)
        self.assertEqual(kind, "ENV")              # env 不被评分推翻


# ---------------------------------------------------------------- F2 上下文预算

class TestContextBudget(unittest.TestCase):
    def test_recent_visible_budget_trims_oldest(self):
        world = make_world()
        for i in range(10):
            world.log(T.GameEvent(type="speech", actor="甲",
                                  content=f"第{i}条相当长度的发言内容占位占位", round=i))
        full = world.recent_visible("乙")
        trimmed = world.recent_visible("乙", n=40, budget_chars=80)
        self.assertLess(len(trimmed), len(full))
        self.assertIn("第9条", trimmed)            # 最新的一定保留
        self.assertNotIn("第0条", trimmed)         # 最旧的被截掉

    def test_char_turn_respects_profile_budget(self):
        world = make_world()
        cfg = T.Config(context_window=4096, ctx_scene_pct=50, ctx_profile_pct=10)
        # 人设记忆预算 = 4096×10% ≈ 546 字，扣掉固定开销后摘要余量 ~108 字 → 长摘要必被截断
        world.characters["甲"].summary = "长" * 3000
        llm = StubLLM(cfg, [("只输出以下 JSON", decision())])
        T.char_turn(world, world.characters["甲"], llm, cfg)
        prompt = llm.record[0]
        self.assertIn("按预算截断", prompt)          # 摘要被截断标记
        self.assertIn("谨慎寡言", prompt)            # 人设卡未被截断

    def test_char_turn_scene_budget(self):
        world = make_world()
        cfg = T.Config(context_window=1024, ctx_scene_pct=10, ctx_profile_pct=10)
        for i in range(10):
            world.log(T.GameEvent(type="speech", actor="乙",
                                  content=f"第{i}条相当长度的发言内容占位占位占位", round=i))
        llm = StubLLM(cfg, [("只输出以下 JSON", decision())])
        T.char_turn(world, world.characters["甲"], llm, cfg)
        prompt = llm.record[0]
        self.assertIn("第9条", prompt)
        self.assertNotIn("第0条", prompt)


# ---------------------------------------------------------------- F3 use_item

class TestUseItem(unittest.TestCase):
    def test_use_item_event_type(self):
        world = make_world()
        cfg = T.Config()
        world.characters["甲"].props = ["钥匙"]
        llm = StubLLM(cfg, [("只输出以下 JSON", decision("use_item", "用钥匙撬动锁孔"))])
        ev = T.char_turn(world, world.characters["甲"], llm, cfg)
        self.assertEqual(ev.type, "use_item")

    def test_use_item_prop_review(self):
        world = make_world()
        cfg = T.Config()
        # use_item 凭空"抽出折扇"（抽取动词紧邻道具名，能过候选清洗）→ 审查否决改写
        llm = StubLLM(cfg, [
            ("只输出以下 JSON", decision("use_item", "猛地抽出折扇扫向对方")),
            ("道具审查员", json.dumps({"plausible": False, "suggestion": "（改为收势退开一步）"}, ensure_ascii=False)),
            ("内容审查员", json.dumps({"pass": True}, ensure_ascii=False)),
        ])
        ev = T.char_turn(world, world.characters["甲"], llm, cfg)
        ev = T.validate_action(world, world.characters["甲"], ev, llm)
        self.assertIn("收势退开", ev.content)
        self.assertEqual(llm.stats["prop_veto"], 1)

    def test_use_item_transfer(self):
        world = make_world()
        cfg = T.Config()
        world.characters["甲"].props = ["令牌"]
        llm = StubLLM(cfg, [("只输出以下 JSON", decision("use_item", "把令牌递给乙看"))])
        ev = T.char_turn(world, world.characters["甲"], llm, cfg)
        T.sync_prop_transfers(world, world.characters["甲"], ev, llm)
        self.assertNotIn("令牌", world.characters["甲"].props)
        self.assertIn("令牌", world.characters["乙"].props)


# ---------------------------------------------------------------- F5c 相关度记忆检索

class TestMemoryRelevance(unittest.TestCase):
    def test_relevance_beats_recency_in_order(self):
        world = make_world()
        ch = world.characters["甲"]
        world.round = 20
        ch.remember("早年与师父决裂的往事，涉及一把生锈的钥匙", 2)      # 旧但相关
        ch.remember("昨天午饭吃了面", 19)                                  # 新但无关
        world.log(T.GameEvent(type="speech", actor="乙",
                              content="你腰上那把生锈的钥匙是从哪来的？", round=20))
        out = world.top_memories("甲")
        self.assertIn("钥匙", out)
        self.assertLess(out.index("钥匙"), out.index("午饭"))   # 相关的排前面

    def test_relevance_fills_k(self):
        world = make_world()
        ch = world.characters["甲"]
        world.round = 30
        ch.remember("关于钥匙的旧事", 1)
        ch.remember("午饭", 2)
        ch.remember("茶", 3)
        ch.remember("钥匙与锁的纠葛", 4)
        world.log(T.GameEvent(type="speech", actor="乙", content="钥匙呢？", round=30))
        out = world.top_memories("甲")
        # k=3：两条含钥匙的都应入选
        self.assertIn("钥匙", out.split("\n")[0])

    def test_falls_back_when_no_context(self):
        world = make_world()
        ch = world.characters["甲"]
        ch.remember("唯一的一条记忆", 1)
        self.assertIn("唯一的一条记忆", world.top_memories("甲"))


# ---------------------------------------------------------------- F5b 并行辅助

class TestParallelAux(unittest.TestCase):
    def test_heartbeat_summary_joined(self):
        world = make_world()
        cfg = T.Config(heartbeat_every=1, summary_every=1, mock=False)
        dispatch = [
            ("心跳", json.dumps({"updates": [{"name": n, "mood_update": "盘算中"}
                                            for n in ("甲", "乙", "丙")]}, ensure_ascii=False)),
            ("记忆管理员", json.dumps({"summary": "近来互相试探。"}, ensure_ascii=False)),
            ("你是这场桌面扮演的", json.dumps({
                "next": "甲", "reason": "开场",
                "scores": [{"name": "甲", "intent_relevance": 8, "emotion": 5, "presence": 6,
                            "silence_gap": 5, "recency_penalty": 1}]}, ensure_ascii=False)),
            ("只输出以下 JSON", decision()),
        ]
        llm = StubLLM(cfg, dispatch)
        for c in world.characters.values():
            c.last_action_round = -5          # 全部视为非活跃，触发心跳
        status = T.run_round(world, llm, cfg)
        self.assertEqual(status, "ok")
        self.assertEqual(world.characters["甲"].summary, "近来互相试探。")
        self.assertTrue(all(c.mood == "盘算中" for c in world.characters.values()))
        self.assertEqual(llm.stats["calls"], 6)   # 心跳1 + 摘要3 + 导演1 + 决策1


if __name__ == "__main__":
    unittest.main(verbosity=2)
