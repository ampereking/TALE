# -*- coding: utf-8 -*-
"""
TALE（桌上剧团）原型 v0.2 —— 完整流程版
=========================================
对照《TALE-设计文档-v0.1.md》附录开发优先级 1–6：
  1. 最小闭环（单场景 + 角色 + 导演调度 + 玩家插入）
  2. 意图系统（终极目标 / 当前意图 / 执念衰减）与心境更新
  3. 记忆压缩（滚动摘要 + 长期记忆）与信息分账
  4. 暂停走完当前回合后再插入（内建于主循环）
  5. 结局生成与事件流回放
  6. 内容分级开关（全年龄向 / U12 / U18）、模组导出/导入、分层模型性能配置

用法：
    python tale_proto.py                     # 连接本地 LLM（OpenAI 兼容接口）
    python tale_proto.py --mock              # 模拟模式：内置假回复，全流程可验证
    python tale_proto.py --replay session_xxx.json   # 回放某场事件流
    python tale_proto.py --module module_xxx.json    # 从模组（场景预设+角色卡）开局
"""

import argparse
import json
import re
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

# 存档/模组输出目录：打包成单文件 exe 后 __file__ 指向临时解压根目录，
# 必须改用 exe 所在目录，否则文件会写进 _MEI 临时文件夹而丢失。
HERE = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).parent

_AUX_POOL = ThreadPoolExecutor(max_workers=2)   # 心跳/摘要等辅助调用与导演选角并行


def _force_utf8_stdio():
    """Windows 下打包成 exe 后，控制台默认 GBK 编码会导致中文乱码、
    管道输入被误解码产生孤立代理字符。统一强制 UTF-8，并尽量把控制台切到 65001。"""
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.kernel32.SetConsoleOutputCP(65001)
            ctypes.windll.kernel32.SetConsoleCP(65001)
        except Exception:
            pass

# ---------------------------------------------------------------- 配置

@dataclass
class Config:
    base_url: str = "http://127.0.0.1:11434/v1"   # OpenAI 兼容接口（Ollama 默认）
    api_key: str = "ollama"
    model: str = "qwen2.5:7b"                      # 主模型：角色决策 / 导演 / 结局
    aux_model: str = ""                            # 辅助模型：摘要 / 心跳（留空 = 同主模型）
    temperature: float = 0.8
    max_rounds: int = 12                           # 兜底轮数
    frustration_limit: int = 3                     # 执念衰减：连续受挫阈值
    summary_every: int = 4                         # 每 N 轮生成一次经历摘要
    heartbeat_every: int = 3                         # 每 N 轮做一次非活跃角色心跳
    guided: bool = False                           # vLLM guided_json 结构化输出（仅 vLLM 支持）
    no_speech_limit: int = 3                       # 连续 N 轮无人开口 → 导演强制危机事件
    goal_pressure_limit: int = 4                 # 全局目标连续 N 轮无进展 → 导演摊牌/落幕
    mock: bool = False
    # 导演选角权重（§5.2，可调）：与导演按 0–10 给出的各维评分相乘后仲裁话筒归属
    cast_weights: dict = field(default_factory=lambda: {
        "intent_relevance": 1.0,   # w1 意图与当前事件相关度
        "emotion": 1.0,            # w2 情绪强度
        "presence": 1.0,             # w3 在场相关性
        "silence_gap": 1.0,        # w4 未发言时长（防遗忘加权）
        "recency_penalty": 1.0,    # w5 距上次行动太近的惩罚（减项）
    })
    # 上下文预算（§10）：按模型窗口比例分配，人设卡永不被截断
    context_window: int = 8192      # 模型上下文窗口（token 估算基数）
    ctx_scene_pct: int = 60        # 感知事件（最近所见）预算占比
    ctx_profile_pct: int = 20      # 人设卡＋摘要＋记忆预算占比（其余为输出余量）

    def aux(self) -> str:
        return self.aux_model or self.model


# ---------------------------------------------------------------- 内容分级

RATINGS = ["全年龄向", "U12", "U18"]

# 角色决策输出的 JSON Schema（供 vLLM guided_json 约束输出，杜绝格式错误）
DECISION_SCHEMA = {
    "type": "object",
    "properties": {
        "mood_update": {"type": "string"},
        "setback": {"type": "boolean"},
        "goal": {
            "type": "object",
            "properties": {
                "status": {"type": "string", "enum": ["ongoing", "achieved", "failed"]},
                "change": {"type": "string"},
                "reason": {"type": "string"},
            },
            "required": ["status"],
        },
        "intent": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["keep", "adjust", "abandon", "new"]},
                "reason": {"type": "string"},
                "new_intent": {"type": "string"},
            },
            "required": ["action"],
        },
        "action": {
            "type": "object",
            "properties": {
                "type": {"type": "string", "enum": ["speak", "act", "use_item", "silence", "move", "leave"]},
                "content": {"type": "string"},
                "target": {"type": "string"},
            },
            "required": ["type", "content"],
        },
        "attitudes": {"type": "object",
                      "additionalProperties": {"type": "string"}},
        "grab": {"type": "string"},
        "inner_voice": {"type": "string"},
    },
    "required": ["mood_update", "setback", "goal", "intent", "action", "inner_voice"],
}

RATING_RULES = {
    "全年龄向": "内容要求：完全无暴力、无成人暗示、无粗口；冲突以和平方式表达。",
    "U12": "内容要求：允许轻度冲突与非血腥的对抗描写，不含成人内容；避免详细暴力细节。",
    "U18": "内容要求：允许完整冲突、黑暗主题与成熟内容，但仍需符合角色逻辑。",
}


# ---------------------------------------------------------------- 数据模型

@dataclass
class GameEvent:
    type: str            # speech | act | move | env | intent_change | goal_change | player_input
                         # | narrator | ending_personal | narrator_end
    actor: str           # 角色名 / "导演" / "玩家"
    content: str
    inner: str = ""      # 内心独白（仅玩家可见，永不注入他人感知）
    round: int = 0
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    where: str = ""           # 事件发生的分区（空 = 全场可见）
    visible_to: list = field(default_factory=list)   # 非空 = 仅名单内角色可感知（低语）


@dataclass
class MemoryEntry:
    text: str
    round: int


@dataclass
class Character:
    name: str
    source: str
    persona: str
    mood: str = "平静"
    ultimate_goal: str = ""
    current_intent: str = ""
    frustrations: int = 0
    memories: list = field(default_factory=list)   # 长期记忆（少量、高价值）
    summary: str = ""                              # 滚动经历摘要
    is_player: bool = False
    exited: bool = False                           # 个人结局达成后退出主线
    goal_status: str = "ongoing"                   # ongoing | achieved | failed
    last_action_round: int = 0
    props: list = field(default_factory=list)      # 随身携带的道具（程序侧单一事实源，防凭空取物）
    location: str = ""                             # 当前所在分区（空 = 单空间场景）
    attitudes: dict = field(default_factory=dict)  # 对他人态度：{角色名: 态度短语}

    def remember(self, text: str, round_no: int):
        self.memories.append(MemoryEntry(text=text, round=round_no))
        self.memories = self.memories[-8:]         # 长期记忆限量


# ---------------------------------------------------------------- 世界状态（单一事实源）

class World:
    def __init__(self, scene: str, characters: list, scene_goal: str = "",
                 rating: str = "全年龄向", locations: list = None):
        self.scene = scene
        self.scene_goal = scene_goal               # 集体结局的全局目标/悬念（可为空）
        self.rating = rating
        self.locations = list(locations or [])     # 场景分区（空 = 单空间，事件全场可见）
        self.characters = {c.name: c for c in characters}
        for c in self.characters.values():
            if not c.location:
                c.location = self.locations[0] if self.locations else ""
        self.events: list[GameEvent] = []
        self.round = 0
        self.no_speech_streak = 0                  # 连续无人开口的轮数（触发强制危机事件）
        self.goal_stagnation = 0                   # 全局目标连续无进展的轮数（触发导演摊牌/落幕）

    def log(self, ev: GameEvent):
        self.events.append(ev)

    def active_characters(self) -> list:
        return [c for c in self.characters.values() if not c.exited]

    def recent_visible(self, viewer: str, n: int = 6, budget_chars: int = 0) -> str:
        """信息分账：只注入该角色可感知的事件——内心独白永不外泄、低语仅对象可闻、
        跨分区事件不可感知。budget_chars>0 时按上下文预算从最旧一侧截断（保留最新）。"""
        out = []
        viewer_loc = self.characters[viewer].location if viewer in self.characters else ""
        for ev in self.events:
            if ev.inner and ev.actor != viewer:
                continue
            if ev.visible_to and viewer not in ev.visible_to and ev.actor != viewer:
                continue
            if self.locations and ev.where and viewer_loc and ev.where != viewer_loc \
                    and viewer != ev.actor:
                continue
            out.append(f"[{ev.actor}] {ev.content}")
        if not out:
            return "（暂无）"
        if budget_chars > 0:
            kept, total = [], 0
            for line in reversed(out):
                total += len(line) + 1
                if kept and total > budget_chars:
                    break
                kept.append(line)
            out = list(reversed(kept)) or [out[-1]]
        return "\n".join(out[-n:])

    def top_memories(self, viewer: str, k: int = 3) -> str:
        """长期记忆按相关度检索（§10）：与近期感知＋当前意图的 2-gram 重叠度为主，
        轮次新鲜度为辅；相关度相近时新记忆优先。纯本地、无 LLM 调用。"""
        mems = self.characters[viewer].memories
        if not mems:
            return "（暂无）"
        ctx = self.recent_visible(viewer, n=8) + " " + self.characters[viewer].current_intent
        ctx_grams = _char_grams(ctx)
        scored = []
        for m in mems:
            g = _char_grams(m.text)
            overlap = len(g & ctx_grams) / max(1, len(g))
            recency = 1.0 / (1 + 0.1 * max(0, self.round - m.round))
            scored.append((0.7 * overlap + 0.3 * recency, m))
        scored.sort(key=lambda t: -t[0])
        return "\n".join(f"· {m.text}" for _, m in scored[:k])


# ---------------------------------------------------------------- LLM 接口

class LLM:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self._guided_ok = cfg.guided   # 服务端不支持 guided_json 时降级关闭
        self._lock = threading.Lock()  # 心跳/摘要与导演选角并发时保护统计计数
        self.stats = {"calls": 0, "parse_fail": 0, "repair_ok": 0, "fallback": 0,
                      "prop_check": 0, "prop_veto": 0, "rating_veto": 0,
                      "crisis": 0, "goal_pressure": 0, "prop_move": 0}   # 运行统计（每局结束输出）
        self.tokens = {"prompt": 0, "completion": 0, "total": 0}         # token 用量（服务端返回 usage 时累计）

    def chat(self, system: str, user: str, aux: bool = False, guided: bool = False) -> str:
        with self._lock:
            self.stats["calls"] += 1
        if self.cfg.mock:
            return self._mock(system, user)
        payload = {
            "model": self.cfg.aux() if aux else self.cfg.model,
            "temperature": self.cfg.temperature,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        use_guided = guided and self._guided_ok
        if use_guided:
            payload["guided_json"] = DECISION_SCHEMA
        try:
            return self._post(payload)
        except urllib.error.HTTPError:
            # 服务端拒绝 guided_json（如 Ollama / LM Studio）→ 会话内自动降级
            if use_guided:
                self._guided_ok = False
                payload.pop("guided_json", None)
                return self._post(payload)
            raise

    def _post(self, payload: dict) -> str:
        req = urllib.request.Request(
            self.cfg.base_url.rstrip("/") + "/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {self.cfg.api_key}"},
        )
        with urllib.request.urlopen(req, timeout=300) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        usage = data.get("usage") or {}
        with self._lock:
            self.tokens["prompt"] += int(usage.get("prompt_tokens") or 0)
            self.tokens["completion"] += int(usage.get("completion_tokens") or 0)
            self.tokens["total"] += int(usage.get("total_tokens") or 0)
        return data["choices"][0]["message"]["content"].strip()

    # ---- mock：按 prompt 特征分发假回复（全流程可验证，无需模型） ----
    @staticmethod
    def _mock(system: str, user: str) -> str:
        time.sleep(0.15)
        round_no = 1
        m = re.search(r"当前第 (\d+) 轮", user)
        if m:
            round_no = int(m.group(1))

        if "尾声" in system:                       # 结局生成
            return "阿离达成了目标，独自走进了雨后的晨光里；老周收起了他的算盘。"
        if "道具审查" in system:                    # 道具漂移检查（含否决路径验证）
            return json.dumps({"plausible": "折扇" not in user,
                               "suggestion": "（改为拨动柜台上的算盘）"}, ensure_ascii=False)
        if "内容审查" in system:                    # 分级校验（含否决路径验证）
            blocked = "刀" in user
            return json.dumps({"pass": not blocked,
                               "suggestion": "（改为口头的试探，不再拔刀）"}, ensure_ascii=False)
        if "记忆管理员" in system:                  # 滚动摘要
            return json.dumps({"summary": "（摘要）近来与另一人相互试探，未分胜负。"}, ensure_ascii=False)
        if "导演" in system:                        # 导演仲裁
            names = re.findall(r"^- (.+?)（", user, re.M)
            def _scores(fav=None):
                # 维度评分（§5.2）：fav 获得最高分，保证权重仲裁不改变 mock 的预期人选
                return [{"name": n, "intent_relevance": 8 if n == fav else 4,
                         "emotion": 7 if n == fav else 4, "presence": 6,
                         "silence_gap": 5, "recency_penalty": 1 if n == fav else 3}
                        for n in names]
            if "强制指令" in user:                # 对峙打破：强制危机事件
                return json.dumps({"next": "env", "reason": "危机介入，强迫表态",
                                   "env_description": "木门被猛地踹开，一个湿淋淋的黑影堵在门口，手里攥着一把滴水的刀。",
                                   "scores": _scores()},
                                  ensure_ascii=False)
            if "压力指令" in user:               # 全局目标久无进展 → 落幕
                return json.dumps({"next": "end", "reason": "全局目标久无进展，判定已无法达成",
                                   "env_description": "", "scores": _scores()},
                                  ensure_ascii=False)
            if round_no == 1 and names:
                return json.dumps({"next": names[0], "reason": "此人此刻动机最强",
                                   "env_description": "", "scores": _scores(names[0])},
                                  ensure_ascii=False)
            return json.dumps({"next": "env", "reason": "场面略静，由环境推进",
                               "env_description": "窗外的雨声渐渐大了起来，炉火哔剥作响。",
                               "scores": _scores()},
                              ensure_ascii=False)
        # 角色决策分支放在“心跳”分支之前：心境文本里可能含“心跳”字样，避免误路由
        if "只输出以下 JSON" in system:             # 角色决策
            if "导演指令" in user:                # 强制危机下的被迫回应
                return json.dumps({
                    "mood_update": "被迫应对", "setback": False,
                    "goal": {"status": "ongoing", "change": "", "reason": ""},
                    "intent": {"action": "keep", "reason": "危机当前，先应对再说", "new_intent": ""},
                    "action": {"type": "speak", "content": "（后退半步，刀已半出鞘）什么人！", "target": "门口黑影"},
                    "inner_voice": "躲不过去了，先下手为强。"}, ensure_ascii=False)
            if round_no == 2:
                return json.dumps({
                    "mood_update": "更加警惕", "setback": True,
                    "goal": {"status": "ongoing", "change": "", "reason": ""},
                    "intent": {"action": "keep", "reason": "时机未到", "new_intent": ""},
                    "action": {"type": "speak", "content": "你不该盯着我看。", "target": ""},
                    "inner_voice": "他在打什么主意？"}, ensure_ascii=False)
            if round_no == 3:
                return json.dumps({
                    "mood_update": "萌生退意", "setback": False,
                    "goal": {"status": "ongoing", "change": "", "reason": ""},
                    "intent": {"action": "adjust", "reason": "对方敌意明显，硬来不划算",
                               "new_intent": "寻找退路，伺机离开"},
                    "action": {"type": "speak", "content": "这雨一时半会儿停不了。", "target": ""},
                    "inner_voice": "先稳住他，再找后门。"}, ensure_ascii=False)
            if round_no == 4:                      # act 类型 → 触发 U12 审查
                return json.dumps({
                    "mood_update": "孤注一掷", "setback": False,
                    "goal": {"status": "ongoing", "change": "", "reason": ""},
                    "intent": {"action": "keep", "reason": "", "new_intent": ""},
                    "action": {"type": "act", "content": "猛地拔出了腰间的刀", "target": "对方"},
                    "inner_voice": "只能赌一把了。"}, ensure_ascii=False)
            if round_no >= 5:                      # 个人结局
                return json.dumps({
                    "mood_update": "如释重负", "setback": False,
                    "goal": {"status": "achieved", "change": "", "reason": "终于达成了最初的目标"},
                    "intent": {"action": "abandon", "reason": "目标已达成", "new_intent": ""},
                    "action": {"type": "leave", "content": "（推开门，走进了雨后的晨光里。）", "target": ""},
                    "inner_voice": "结束了。"}, ensure_ascii=False)
            return json.dumps({
                "mood_update": "保持警觉", "setback": False,
                "goal": {"status": "ongoing", "change": "", "reason": ""},
                "intent": {"action": "keep", "reason": "", "new_intent": ""},
                "action": {"type": "speak", "content": "我们得做个决定了。", "target": ""},
                "inner_voice": "不能先露怯。"}, ensure_ascii=False)
        if "心跳" in system:                         # 心跳合并更新（放在角色分支之后，防心境文本误路由）
            m2 = re.search(r"角色列表：(.+?)\n", user)
            names = (m2.group(1).split("、") if m2 else [])
            return json.dumps({"updates": [
                {"name": n, "mood_update": "（静默中）仍在暗自盘算"} for n in names
            ]}, ensure_ascii=False)
        return json.dumps({"text": "（模拟回复）"}, ensure_ascii=False)


def _char_grams(text: str, n: int = 2) -> set:
    """中文 2-gram 集合（跳过空白与标点），用于本地相关度检索。"""
    chars = [c for c in text if not c.isspace() and c.isalnum()]
    return {"".join(chars[i:i + n]) for i in range(len(chars) - n + 1)} or set(chars)


def _est_tokens(text: str) -> int:
    """CJK 为主的粗估：1 字 ≈ 0.75 token（Qwen 系）。"""
    return max(1, int(len(text) * 0.75))


def extract_json(text: str) -> dict | None:
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(text[start:end + 1])
        except json.JSONDecodeError:
            return None
    return None


# ---------------------------------------------------------------- 角色决策（五段式）

CHAR_SYSTEM = """{rating_rule}
你扮演「{name}」（出自《{source}》）。必须始终符合以下人设，不得跳出角色（OOC）。

【人设卡】
{persona}

【当前心境】{mood}
【我对在场他人的态度】{attitudes}
【我的终极目标】{goal}（人生级追求，极少改变；重大事件下才可变更并须给出理由）
【我的当前意图】{intent}{frustration_note}
【我随身携带】{props}（你此刻持有的全部道具；使用不在列表中的道具属于穿帮）

【我的经历摘要】{summary}
【我的长期记忆】
{memories}

依次完成：心境更新 → 目标/意图评估 → 行动决策。
- attitudes 字段只填写本轮态度有变化的他人，如 {{"乙": "由戒备转为感激"}}；
- 意图或目标变更时，reason 里须引用人设要点（信条/口癖/价值观）说明为何如此选择，防人设漂移；
- 意图动作只能是 keep / adjust / abandon / new，变更须给理由；
- goal.status 只能是 ongoing / achieved / failed，达成或破灭即你个人的结局；
- 若本轮意图遭遇阻力，setback 填 true（连续受挫会让意图影响力衰减）；
- 若本轮取用了随身携带列表之外的道具，在 grab 字段声明它的名字（程序会记录为你的持有道具）。
{location_rule}只输出以下 JSON（不要其他内容）：
{{
  "mood_update": "本轮心境变化的简短描述",
  "setback": true 或 false,
  "goal": {{"status": "ongoing|achieved|failed", "change": "（仅重大变更时填写新目标）", "reason": ""}},
  "intent": {{"action": "keep|adjust|abandon|new", "reason": "基于发生了什么", "new_intent": "（变更时填写）"}},
  "attitudes": {{"有变化的他人名": "新态度"}},
  "action": {{"type": "speak|act|use_item|silence|move|leave", "content": "对白或动作描述（use_item = 使用随身携带的道具，写明道具名与用法）", "target": "对象（可为空；speak 时填对象 = 私下低语，仅对方可闻）"}},
  "grab": "（仅当取用了列表外道具时填写道具名，否则留空）",
  "inner_voice": "此刻心里真正在想什么（仅玩家可见）"
}}"""

# 分区场景的决策附加规则（注入 CHAR_SYSTEM 的 {location_rule} 占位）
LOCATION_RULE = """- 场景分为若干分区：{locations}。你当前在「{loc}」；
  其他分区发生的事你感知不到。想去别的分区时 action.type 用 move、content 写清去向
  （如"转身去了后厨"）。与目标不在同一分区时，请考虑移动过去；
- speak 的 target 填同分区角色名 = 私下低语（程序保证仅对方可闻）。
"""


def char_turn(world: World, ch: Character, llm: LLM, cfg: Config,
              force: bool = False) -> GameEvent:
    frustration_note = ""
    if ch.frustrations >= cfg.frustration_limit:
        frustration_note = (f"（⚠ 该意图已连续受挫 {ch.frustrations} 次，影响力已衰减，"
                            f"请认真考虑放弃或转向次级目标）")
    # 上下文预算（§10）：场景感知按预算截断；人设卡/目标/意图不动，摘要超预算才截断
    tok2chars = 4 / 3   # 0.75 token/字 的倒数
    scene_budget = int(cfg.context_window * cfg.ctx_scene_pct / 100 * tok2chars)
    profile_budget = int(cfg.context_window * cfg.ctx_profile_pct / 100 * tok2chars)
    memories_str = world.top_memories(ch.name)
    fixed = (len(ch.persona) + len(ch.ultimate_goal) + len(ch.current_intent)
             + len(memories_str) + 420)      # 模板/心境/态度等固定开销估算
    summary = ch.summary or "（暂无）"
    summary_room = profile_budget - fixed
    if summary_room > 40 and len(summary) > summary_room:
        summary = summary[:summary_room] + "…（摘要按预算截断）"
    system = CHAR_SYSTEM.format(
        rating_rule=RATING_RULES[world.rating], name=ch.name, source=ch.source,
        persona=ch.persona, mood=ch.mood,
        attitudes="｜".join(f"{k}：{v}" for k, v in ch.attitudes.items()) or "（暂无）",
        goal=ch.ultimate_goal or "（未明）",
        intent=ch.current_intent or "（未明）", frustration_note=frustration_note,
        props="、".join(ch.props) if ch.props else "（无）",
        summary=summary, memories=memories_str,
        location_rule=(LOCATION_RULE.format(locations="、".join(world.locations), loc=ch.location)
                       if world.locations else ""),
    )
    user = (
        f"【场景】{world.scene}\n"
        + (f"【本场景的全局目标/悬念】{world.scene_goal}\n" if world.scene_goal else "")
        + f"【你最近感知到的事】\n{world.recent_visible(ch.name, n=40, budget_chars=scene_budget)}\n\n"
        + ("【导演指令】当前危机不容沉默观望，你必须立即做出实质性回应（明确的说话或行动）。\n"
           if force else "")
        + f"（当前第 {world.round} 轮）请做出本轮决策。"
    )
    raw = llm.chat(system, user, guided=True)
    data = extract_json(raw)

    if data is None and not cfg.mock:
        llm.stats["parse_fail"] += 1
        # 修复重试：把格式错误回喂模型自我修正一次（guided_json 开启时基本不会走到这里）
        repair = llm.chat(
            "你是格式修复器。上一条输出不是合法 JSON。请将其修正为合法 JSON，只输出 JSON 本体，不要任何解释。",
            raw, guided=True,
        )
        data = extract_json(repair)
        if data is not None:
            llm.stats["repair_ok"] += 1
            world.log(GameEvent(type="narrator", actor="导演",
                                content=f"（{ch.name} 的输出经一次自我修正恢复）",
                                round=world.round))
            print(f"\n{world.events[-1].content}")

    if data is None:
        llm.stats["fallback"] += 1
        ev = GameEvent(type="action", actor=ch.name,
                       content="（沉默不语，似乎在观察着什么。）",
                       inner="（未能形成清晰的想法）", round=world.round)
        world.log(ev)
        return ev

    mood_update = str(data.get("mood_update", "")).strip()
    if mood_update:
        ch.mood = mood_update[:60]

    # 态度增量：只合并本轮声明的变化
    new_atts = data.get("attitudes") or {}
    if isinstance(new_atts, dict):
        for k, v in new_atts.items():
            k, v = str(k).strip(), str(v).strip()
            if k and k != ch.name and k in world.characters and v:
                ch.attitudes[k] = v[:30]

    # 受挫计数 → 执念衰减
    if data.get("setback"):
        ch.frustrations += 1
    else:
        ch.frustrations = 0

    # 终极目标（低频变更，须理由，写入长期记忆）
    goal = data.get("goal", {})
    if goal.get("change") and goal.get("reason"):
        ch.ultimate_goal = str(goal["change"]).strip()
        ch.remember(f"重大决定：目标变更为「{ch.ultimate_goal}」——{goal['reason']}", world.round)
        world.log(GameEvent(type="goal_change", actor=ch.name,
                            content=f"终极目标变更：{ch.ultimate_goal}｜理由：{goal['reason']}",
                            round=world.round))
        print(f"\n☆ {world.events[-1].content}")
    if goal.get("status") in ("achieved", "failed"):
        ch.goal_status = goal["status"]
        ch.exited = True

    # 当前意图（可微调，变更须理由，写入长期记忆）
    intent = data.get("intent", {})
    if intent.get("action") in ("adjust", "new", "abandon") and intent.get("reason"):
        old = ch.current_intent
        ch.current_intent = str(intent.get("new_intent") or "（放弃当前意图，另寻方向）").strip()
        ch.remember(f"意图变更（{intent['action']}）：{old} → {ch.current_intent}｜{intent['reason']}",
                    world.round)
        world.log(GameEvent(type="intent_change", actor=ch.name,
                            content=f"意图变更（{intent['action']}）：{old} → {ch.current_intent}｜理由：{intent['reason']}",
                            round=world.round))
        print(f"\n☆ {world.events[-1].content}")

    # 道具取用：模型在 grab 字段声明随身携带列表外的新道具 → 程序记录（状态单一事实源）
    grab = str(data.get("grab", "")).strip()
    if grab and grab not in ch.props:
        ch.props.append(grab[:12])
        world.log(GameEvent(type="narrator", actor="导演",
                            content=f"（{ch.name} 取用了新道具：{grab}，已记入持有列表）",
                            round=world.round))
        print(f"\n{world.events[-1].content}")

    action = data.get("action", {})
    atype = action.get("type", "speak")

    # 分区移动：type=move 或动作内容里提到其他分区 → 程序判定并更新位置
    if world.locations and atype in ("move", "act", "speak", "use_item"):
        dest = None
        if atype == "move":
            for loc in world.locations:
                if loc in str(action.get("content", "")):
                    dest = loc
                    break
        else:
            mentioned = [loc for loc in world.locations
                         if loc in str(action.get("content", "")) and loc != ch.location]
            if mentioned and any(k in str(action.get("content", ""))
                               for k in ("去", "到", "进", "回", "移", "转", "退至", "溜", "走")):
                dest = mentioned[0]
        if dest and dest != ch.location:
            ch.location = dest
            world.log(GameEvent(type="narrator", actor="导演",
                                content=f"（{ch.name} 移步至「{dest}」）",
                                where=dest, round=world.round))
            print(f"\n{world.events[-1].content}")
            if atype == "move" and not str(action.get("content", "")).strip():
                action["content"] = f"（起身去了{dest}。）"

    ev = GameEvent(
        type=atype if atype in ("speak", "act", "use_item", "silence", "leave", "move") else "act",
        actor=ch.name,
        content=str(action.get("content", "")).strip(),
        inner=str(data.get("inner_voice", "")).strip(),
        where=ch.location,
        round=world.round,
    )
    if ev.type == "move":
        ev.type = "act"
    # 低语：speak 且点名同分区对象 → 仅双方可闻（信息差玩法）
    target = str(action.get("target", "")).strip()
    if ev.type == "speak" and target and target in world.characters \
            and target != ch.name and world.characters[target].location == ch.location:
        ev.visible_to = [ch.name, target]

    if not ev.content:
        ev.content = {"silence": "（沉默地注视着场面。）",
                      "leave": "（默默起身，退到了一旁。）"}.get(ev.type, "……")
    world.log(ev)

    # 个人结局播报
    if ch.exited:
        label = "达成" if ch.goal_status == "achieved" else "破灭"
        world.log(GameEvent(type="ending_personal", actor=ch.name,
                            content=f"个人结局（目标{label}）：{goal.get('reason', '')}",
                            round=world.round))
    return ev


# ---------------------------------------------------------------- 分级校验（程序侧兜底）

REVIEW_SYSTEM = """你是内容审查员（分级：{rating}）。审查以下角色行动是否符合分级。
合规输出 {{"pass": true}}；不合规输出 {{"pass": false, "suggestion": "改写为符合分级的行动描述"}}。
只输出 JSON。"""

PROP_SUFFIX_RE = re.compile(
    r"([一-龥]{1,4}?(?:短刀|算盘|木匣|玉佩|锦囊|令牌|钥匙|折扇|扇|刀|剑|棍|棒|杖|鞭|锤|匕|枪|钩|伞|壶|杯|碗|镜|笔|帕|袋|瓶|盒|灯|烛|香|书|信|图|针|箫|笛|琴|玉|镯|簪|环|锁|绳|剪|尺|秤|斧|索|牌|幡|铃|鼎|炉))")
PROP_VERB_SPLIT = re.compile(r"[拨摇拍握持按拿举提端攥挥抽拔抄摸取抓捏拈扛抬摆弄扫掂点合拢接捡揣拣擦磨洗]")
PROP_ACQUIRE_HINTS = ("接", "收", "捡", "拿", "夺", "揣", "握", "抓", "抄起", "拣")
PROP_NOISE_WORDS = set("手 腰 头 脸 眼 口 鼻 门 窗 桌 地 天 身 掌 心 发 声 步 指".split())
PROP_STRIP_CHARS = "了一把手根张把柄只块条顶这支那的地之中前到从向在对被把将给替跟和同与开出过"
# 候选必须是干净的 2–4 字名词：夹杂功能字/动词的一律丢弃（防“台上那只木匣”类垃圾候选）
PROP_BAD_CHARS = set(PROP_STRIP_CHARS) | set(
    "拨摇拍握持按拿举提端攥挥抽拔抄摸取抓捏拈扛抬摆弄扫掂点合拢接捡揣拣擦磨洗"
    "是我你他她这那有在就都也把被将很更最与及或并还又再才")

PROP_REVIEW_SYSTEM = """你是道具审查员。根据用户给出的角色人设、随身携带、场景描述、最近事件与行动，
判断行动中疑似不在持有列表里的物品是否属于"凭空出现、与设定矛盾"。
注意：最近事件中其他角色递来、遗落、展示的物品，该角色"接过/捡起/收下"属于合理获得。
若确不合理，输出 {"plausible": false, "suggestion": "直接给出改写后的行动描述本身（角色视角、可直接朗读，不要用'将X改为Y'这类编辑性表述）"}；
若合理（对方递来后收下、场景里本就有、人设暗含携带），输出 {"plausible": true}。只输出 JSON。"""


PROP_GIVE_HINTS = ("递给", "交给", "推给", "塞给", "扔给", "还给", "卖给", "付给",
                   "抛给", "推过", "推至", "奉上", "呈给", "递到", "交到")


def sync_prop_transfers(world: World, ch: Character, ev: GameEvent, llm: LLM):
    """剧情内交付同步：act 描述里把持有道具交给别人 / 收下别人的道具，
    在两个角色的持有列表间即时易主，保持程序侧单一事实源。
    规则保守：收取需“获取动词紧邻道具名”（前 6 字窗口）；交出需明确给予动词，
    接收方优先取文本中点名的角色，双人对局唯一对手亦可。"""
    if ev.type not in ("act", "use_item") or not ev.content:
        return
    content = ev.content
    others = [c for c in world.characters.values() if c.name != ch.name]
    moves = []
    # 以行动发生前的持有快照为准，避免同一次行动内“刚收到的又被交出”的连锁误判
    snapshot = {c.name: list(c.props) for c in world.characters.values()}

    # 1) 收取他人道具：对方持有的道具出现在文本中，且前有获取动词
    for owner in others:
        for p in snapshot[owner.name]:
            idx = content.find(p)
            if idx < 0:
                continue
            window = content[max(0, idx - 6):idx]
            if any(h in window for h in PROP_ACQUIRE_HINTS):
                owner.props.remove(p)
                ch.props.append(p)
                moves.append(f"{owner.name} 的「{p}」→ {ch.name}")

    # 2) 交出自己的道具：明确给予动词 + 可识别接收方（文本点名，或唯一对手）
    for p in snapshot[ch.name]:
        if p not in content:
            continue
        if any(h in content for h in PROP_GIVE_HINTS):
            tgt = next((c for c in others if c.name in content), None)
            if tgt is None and len(others) == 1:
                tgt = others[0]
            if tgt:
                ch.props.remove(p)
                tgt.props.append(p)
                moves.append(f"{ch.name} 的「{p}」→ {tgt.name}")

    if moves:
        llm.stats["prop_move"] += len(moves)
        world.log(GameEvent(type="narrator", actor="导演",
                            content="（道具易主：" + "；".join(moves) + "）",
                            round=world.round))
        print(f"\n{world.events[-1].content}")


def validate_action(world: World, ch: Character, ev: GameEvent, llm: LLM) -> GameEvent:
    """act / use_item 类动作两道程序侧校验：
    1) 道具漂移检查——凭空出现不在持有列表且场景里没有的物品，要求改写；
    2) 分级审查——全年龄向 / U12 下违规动作替换处理；U18 信任模型自律。"""
    if ev.type not in ("act", "use_item"):
        return ev

    candidates = set()
    for m in PROP_SUFFIX_RE.findall(ev.content):
        parts = PROP_VERB_SPLIT.split(m)      # 截取最后一个动词之后的名词
        item = (parts[-1] if parts else m).strip(PROP_STRIP_CHARS)
        if not (2 <= len(item) <= 4):
            continue
        if any(c in PROP_BAD_CHARS for c in item):
            continue
        if item not in PROP_NOISE_WORDS:
            candidates.add(item)
    unknown = [c for c in candidates
               if not any(p in c or c in p for p in ch.props) and c not in world.scene]
    if unknown:
        llm.stats["prop_check"] += 1
        recent = "\n".join(f"[{e.actor}] {e.content}" for e in world.events[-5:]
                           if not e.inner)
        raw = llm.chat(PROP_REVIEW_SYSTEM, (
            f"角色「{ch.name}」人设：{ch.persona[:80]}\n"
            f"随身携带：{'、'.join(ch.props) if ch.props else '（无）'}\n"
            f"场景描述（其中可见的物品视为可合理取用）：{world.scene[:150]}\n"
            f"【最近事件】\n{recent or '（暂无）'}\n"
            f"行动：{ev.content}\n"
            f"行动中出现了疑似不在持有列表中的物品：{'、'.join(unknown)}"))
        data = extract_json(raw)
        if data is None:
            pass   # 审查无结论 → 保持原样
        elif data.get("plausible") is False:
            llm.stats["prop_veto"] += 1
            ev.content = str(data.get("suggestion") or "（收回了这个动作）").strip()
            ev.inner = (ev.inner + " " if ev.inner else "") + "（道具经一致性处理）"
            note = GameEvent(type="narrator", actor="导演",
                             content=f"（道具审查：{ch.name} 凭空出现「{'、'.join(unknown)}」，已改写）",
                             round=world.round)
            world.log(note)
            print(f"\n{note.content}")
        elif any(h in ev.content for h in PROP_ACQUIRE_HINTS):
            # 合理获得（如对方递来后收下）→ 记入持有列表，状态保持单一事实源；
            # 仅登记“获取动词紧邻”的物品，避免把叙述中顺带提及的东西据为己有
            acquired = []
            for item in unknown:
                idx = ev.content.find(item)
                window = ev.content[max(0, idx - 4):idx] if idx >= 0 else ""
                if any(h in window for h in PROP_ACQUIRE_HINTS) and item not in ch.props:
                    ch.props.append(item)
                    acquired.append(item)
            if acquired:
                world.log(GameEvent(type="narrator", actor="导演",
                                    content=f"（{ch.name} 获得了道具：{'、'.join(acquired)}，已记入持有列表）",
                                    round=world.round))
                print(f"\n{world.events[-1].content}")

    sync_prop_transfers(world, ch, ev, llm)

    if world.rating == "U18":
        return ev
    raw = llm.chat(
        REVIEW_SYSTEM.format(rating=world.rating),
        f"角色：{ch.name}\n人设：{ch.persona[:100]}\n行动：{ev.content}",
    )
    data = extract_json(raw)
    if data and data.get("pass") is False:
        llm.stats["rating_veto"] += 1
        ev.content = str(data.get("suggestion") or "（收回了这个动作）").strip()
        ev.inner = (ev.inner + " " if ev.inner else "") + "（动作经分级处理）"
        note = GameEvent(type="narrator", actor="导演",
                         content=f"（审查：{ch.name} 的行动不符合「{world.rating}」分级，已替换处理）",
                         round=world.round)
        world.log(note)
        print(f"\n{note.content}")
    return ev


# ---------------------------------------------------------------- 导演仲裁

DIRECTOR_SYSTEM = """{rating_rule}
你是这场桌面扮演的「导演」，负责节奏与戏剧性。你不代替任何角色做决定，只做：
1. 决定下一个由谁发言/行动；
2. 没人该说话时输出环境描述；场面停滞时可用环境事件推动；
3. 若全局目标已达成/破灭，或全场戏已收束，输出 "end" 落幕。
选角时按以下五个维度为每个在场角色打 0–10 的整数分（程序会按玩家设定的权重加权仲裁）：
- intent_relevance：意图与当前事件的相关度
- emotion：情绪强度
- presence：在场相关性（在场程度、与场面纠葛的深浅）
- silence_gap：距上次发言的时长（沉默越久越该被给到话筒）
- recency_penalty：距上次行动太近的惩罚分（刚行动过就高分，加权时作减项）
只输出以下 JSON：
{{
  "next": "角色名 或 env 或 end",
  "reason": "选择理由",
  "env_description": "若 next=env 的环境叙述（否则留空）",
  "scores": [{{"name": "角色名", "intent_relevance": 0, "emotion": 0,
              "presence": 0, "silence_gap": 0, "recency_penalty": 0}}]
}}
（若 next 是角色名，程序将按权重重新计算加权总分并仲裁最终话筒归属；
若 next 是 env / end，则尊重你的裁定，scores 仅作记录。）"""

CAST_CRITERIA = ("intent_relevance", "emotion", "presence", "silence_gap", "recency_penalty")


def cast_weighted(scores: list, cfg: Config, world: World):
    """按玩家权重对导演的维度评分加权仲裁（§5.2）。返回 (角色名, 明细) 或 None。
    总分 = w1·意图 + w2·情绪 + w3·在场 + w4·未言时长 − w5·过密惩罚；
    只考虑在场角色；权重为 0 的维度不参与。"""
    w = cfg.cast_weights or {}
    best, best_total, detail = None, None, []
    for s in scores:
        name = str(s.get("name", "")).strip()
        c = world.characters.get(name)
        if c is None or c.exited:
            continue
        try:
            parts = {k: float(s.get(k) or 0) * float(w.get(k, 1.0)) for k in CAST_CRITERIA}
        except (TypeError, ValueError):
            continue
        total = (parts["intent_relevance"] + parts["emotion"] + parts["presence"]
                 + parts["silence_gap"] - parts["recency_penalty"])
        detail.append(f"{name}={total:.1f}")
        if best is None or total > best_total:
            best, best_total = name, total
    return (best, "｜".join(detail)) if best else None


def director_decide(world: World, llm: LLM, crisis: bool = False,
                    goal_pressure: bool = False):
    """返回 ("CHAR", 角色) / ("ENV", 事件) / ("END", 原因)。
    crisis=True：场面已连续多轮无人开口，必须抛出角色无法无视的强制危机事件；
    goal_pressure=True：全局目标已多轮无进展，必须摊牌/落幕二选一。"""
    roster = "\n".join(
        f"- {c.name}（出自《{c.source}》）意图：{c.current_intent or '（未明）'}｜"
        f"状态：{'已退场' if c.exited else '在场'}"
        for c in world.characters.values()
    )
    recent = "\n".join(f"[{e.actor}] {e.content}" for e in world.events[-8:])
    directive = ""
    if crisis:
        directive = ("【强制指令】已连续多轮无人开口，场面正在冷掉。你必须输出一个"
                     "所有在场角色都无法无视的突发危机事件（next=env），事件必须强迫角色当场表态，"
                     "不得再铺垫氛围。\n")
    elif goal_pressure:
        directive = ("【压力指令】全局目标已连续多轮无实质进展。本轮你必须二选一："
                     "让最相关的角色摊牌或做出关键抉择（next=角色名）；"
                     "或判定目标已无法达成（next=end）落幕。\n")
    user = (
        f"【场景】{world.scene}\n"
        + (f"【全局目标/悬念】{world.scene_goal}\n" if world.scene_goal else "")
        + directive
        + f"【在场角色】\n{roster}\n\n【最近的事件】\n{recent or '（开场）'}\n\n"
        f"（当前第 {world.round} 轮）决定下一个由谁发言，或输出环境叙述，或落幕。"
    )
    data = extract_json(llm.chat(DIRECTOR_SYSTEM.format(rating_rule=RATING_RULES[world.rating]), user))
    nxt = str((data or {}).get("next", "")).strip()

    if nxt == "end":
        return ("END", str((data or {}).get("reason", "导演判定本场戏已收束")))
    if nxt in world.characters and not world.characters[nxt].exited:
        # 玩家权重仲裁（§5.2）：导演点了角色且给了维度评分时，按加权总分定话筒归属
        scores = (data or {}).get("scores") or []
        reason = str((data or {}).get("reason", ""))
        if isinstance(scores, list) and scores:
            winner, detail = cast_weighted(scores, llm.cfg, world) or (None, "")
            if winner:
                if winner != nxt:
                    reason = f"{reason}（权重仲裁：{nxt} → {winner}）"
                reason = f"{reason}〔加权分 {detail}〕" if detail else reason
                nxt = winner
        ev = GameEvent(type="narrator", actor="导演",
                       content=f"（导演将话筒交给 {nxt}：{reason}）",
                       round=world.round)
        world.log(ev)
        return ("CHAR", world.characters[nxt])
    desc = str((data or {}).get("env_description", "")).strip() or "时间静静地流逝着。"
    if crisis:
        desc = f"【突发】{desc}"
    ev = GameEvent(type="env", actor="导演", content=desc, round=world.round)
    world.log(ev)
    return ("ENV", ev)


def director_epilogue(world: World, llm: LLM) -> str:
    full = "\n".join(f"[{e.actor}] {e.content}" for e in world.events
                     if e.type not in ("narrator",))
    lines = []
    for c in world.characters.values():
        st = {"ongoing": "未竟", "achieved": "已达成", "failed": "已破灭"}[c.goal_status]
        lines.append(f"- {c.name}：终极目标是「{c.ultimate_goal or '未明'}」（{st}）")
    return llm.chat(
        f"{RATING_RULES[world.rating]}\n你是桌面扮演的「导演」。根据整场事件流，"
        "为每个角色写一段简短的尾声（去向、状态、未了之事），并给整个场景写一句收束叙述。"
        "用中文散文，不超过 300 字。",
        f"【场景】{world.scene}\n【角色与目标状态】\n" + "\n".join(lines)
        + f"\n\n【整场记录】\n{full}",
    )


# ---------------------------------------------------------------- 记忆压缩（优先级 3）

SUMMARY_SYSTEM = """你是「记忆管理员」。把该角色最近的经历压缩成 2–3 句话的滚动摘要，
保留与其意图、目标、关键关系变化相关的信息，丢弃寒暄。只输出 JSON：{{"summary": "..."}}"""


def update_summaries(world: World, llm: LLM):
    for c in world.active_characters():
        recent = "\n".join(f"[{e.actor}] {e.content}" for e in world.events[-12:]
                           if not e.inner)
        data = extract_json(llm.chat(SUMMARY_SYSTEM,
                                     f"角色：{c.name}\n人设：{c.persona}\n【近期事件】\n{recent or '（暂无）'}",
                                     aux=True))
        if data and data.get("summary"):
            c.summary = str(data["summary"]).strip()


HEARTBEAT_SYSTEM = """你是「心跳」编排器。为下列非活跃角色各给一句简短的心境刷新
（他们此刻在盘算什么、情绪如何）。只输出 JSON：
{{"updates": [{{"name": "角色名", "mood_update": "..."}}]}}"""


def heartbeat(world: World, llm: LLM):
    inactive = [c for c in world.active_characters()
                if world.round - c.last_action_round >= 2]
    if not inactive:
        return
    names = "、".join(c.name for c in inactive)
    data = extract_json(llm.chat(
        HEARTBEAT_SYSTEM,
        f"【场景】{world.scene}\n角色列表：{names}\n【最近事件】\n"
        + "\n".join(f"[{e.actor}] {e.content}" for e in world.events[-6:]),
        aux=True,
    ))
    for u in (data or {}).get("updates", []):
        c = world.characters.get(u.get("name"))
        if c and u.get("mood_update"):
            c.mood = str(u["mood_update"]).strip()[:60]


# ---------------------------------------------------------------- 玩家插入（暂停语义：当前回合走完后插入）

def player_insert(world: World) -> str:
    print("\n" + "─" * 50)
    print("【暂停】选择你的操作：")
    print("  [回车] 继续下一轮")
    print("  [s] 发言 / 行动（场景中的你）")
    print("  [e] 描述环境变动")
    print("  [m] 导出当前为模组（场景预设 + 角色卡）")
    print("  [v] 保存本局（可随时读档续玩）")
    print("  [end] 结束本场，生成结局")
    choice = input("> ").strip().lower()

    if choice == "":
        return "continue"
    if choice == "end":
        return "end"
    if choice == "v":
        if _ACTIVE_CFG is not None and _ACTIVE_LLM is not None:
            save_game(world, _ACTIVE_CFG, _ACTIVE_LLM)
        else:
            print("（当前环境无法保存。）")
        return "continue"
    if choice == "s":
        text = input("你的发言 / 行动：").strip()
        if text:
            world.log(GameEvent(type="player_input", actor="玩家", content=text, round=world.round))
            print("（已写入事件流，角色们将在下一轮感知到你的举动。）")
    elif choice == "e":
        text = input("环境变动：").strip()
        if text:
            world.log(GameEvent(type="env", actor="玩家", content=f"【环境变动】{text}", round=world.round))
            print("（环境已更新。）")
    elif choice == "m":
        export_module(world)
    return "continue"


def player_character_turn(world: World, ch: Character):
    print(f"\n轮到「{ch.name}」了。")
    text = input(f"以 {ch.name} 的身份发言（留空则沉默）：").strip()
    inner = input("内心独白（留空跳过）：").strip() if text else ""
    ev = GameEvent(type="speech", actor=ch.name, content=text or "（沉默不语。）",
                   inner=inner, where=ch.location, round=world.round)
    world.log(ev)
    if inner:
        print(f"    （内心：{inner}）")


# ---------------------------------------------------------------- 模组导出 / 导入

def export_module(world: World) -> Path:
    module = {
        "brand": "TALE/桌上剧团",
        "version": 1,
        "scene": world.scene,
        "scene_goal": world.scene_goal,
        "rating": world.rating,
        "characters": [
            {"name": c.name, "source": c.source, "persona": c.persona,
             "ultimate_goal": c.ultimate_goal, "current_intent": c.current_intent,
             "props": c.props}
            for c in world.characters.values()
        ],
    }
    out = HERE / f"module_{datetime.now():%Y%m%d_%H%M%S}.json"
    out.write_text(json.dumps(module, ensure_ascii=False, indent=2), encoding="utf-8", errors="replace")
    print(f"模组已导出：{out}")
    return out


def load_module(path: Path) -> World:
    m = json.loads(path.read_text(encoding="utf-8"))
    chars = [Character(name=c["name"], source=c.get("source", "原创"),
                       persona=c["persona"], ultimate_goal=c.get("ultimate_goal", ""),
                       current_intent=c.get("current_intent", ""),
                       props=c.get("props", []))
             for c in m["characters"]]
    return World(scene=m["scene"], characters=chars,
                 scene_goal=m.get("scene_goal", ""), rating=m.get("rating", "全年龄向"),
                 locations=m.get("locations") or [])


# ---------------------------------------------------------------- 对局中存档 / 读档（暂停点快照，重载续玩）

_ACTIVE_CFG: "Config | None" = None    # 供暂停菜单的"保存本局"使用（GUI 补丁同样生效）
_ACTIVE_LLM: "LLM | None" = None


def save_game(world: World, cfg: "Config", llm: "LLM", path: Path | None = None) -> Path:
    """在回合间隙（暂停点）保存完整世界状态：配置 + 角色档案 + 事件流 + 统计，
    读档后从事件流重建各角色感知，继续演绎。"""
    data = {
        "brand": "TALE/桌上剧团", "kind": "savegame", "version": 1,
        "saved_at": f"{datetime.now():%Y-%m-%d %H:%M:%S}",
        "cfg": {k: getattr(cfg, k) for k in Config.__dataclass_fields__},
        "world": {"scene": world.scene, "scene_goal": world.scene_goal,
                  "rating": world.rating, "round": world.round,
                  "locations": world.locations,
                  "no_speech_streak": world.no_speech_streak,
                  "goal_stagnation": world.goal_stagnation},
        "characters": [{**{k: v for k, v in c.__dict__.items() if k != "memories"},
                        "memories": [m.__dict__ for m in c.memories]}
                       for c in world.characters.values()],
        "events": [e.__dict__ for e in world.events],
        "tokens": llm.tokens, "stats": llm.stats,
    }
    out = path or (HERE / f"save_{datetime.now():%Y%m%d_%H%M%S}.json")
    out.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8", errors="replace")
    print(f"已保存：{out}")
    return out


def load_game(path: Path):
    """读取存档，返回 (cfg, world, tokens, stats)。world 含完整事件流与角色档案。"""
    d = json.loads(Path(path).read_text(encoding="utf-8"))
    cfg = Config(**{k: v for k, v in d["cfg"].items() if k in Config.__dataclass_fields__})
    ch_fields = set(Character.__dataclass_fields__)
    chars = []
    for cd in d["characters"]:
        cd = {k: v for k, v in cd.items() if k in ch_fields}
        cd["memories"] = [MemoryEntry(**m) for m in cd.get("memories", [])]
        chars.append(Character(**cd))
    ws = d["world"]
    world = World(scene=ws["scene"], characters=chars,
                  scene_goal=ws.get("scene_goal", ""), rating=ws.get("rating", "全年龄向"),
                  locations=ws.get("locations") or [])
    world.round = ws.get("round", 0)
    world.no_speech_streak = ws.get("no_speech_streak", 0)
    world.goal_stagnation = ws.get("goal_stagnation", 0)
    world.events = [GameEvent(**e) for e in d.get("events", [])]
    return cfg, world, d.get("tokens") or {}, d.get("stats") or {}


# ---------------------------------------------------------------- 渲染与回放

def render(ev: GameEvent):
    if ev.type == "env":
        print(f"\n◇ 环境：{ev.content}")
    elif ev.type in ("intent_change", "goal_change"):
        print(f"\n☆ {ev.content}")
    elif ev.type == "ending_personal":
        print(f"\n★ {ev.content}")
    elif ev.type == "narrator":
        print(f"\n{ev.content}")
    elif ev.actor == "玩家":
        print(f"\n>>> 你：{ev.content}")
    else:
        tag = {"speak": "说", "act": "动", "use_item": "用", "silence": "默", "leave": "离"}.get(ev.type, "动")
        print(f"\n【{ev.actor}·{tag}】{ev.content}")
    if ev.inner:
        print(f"    （内心：{ev.inner}）")


def replay(path: Path):
    data = json.loads(path.read_text(encoding="utf-8"))
    print(f"回放：{path.name}（{len(data)} 条事件）\n")
    for ev in data:
        render(GameEvent(**ev))


# ---------------------------------------------------------------- 设置与主流程

def setup(cfg: Config, module: Path | None) -> World:
    print("=" * 50)
    print("  TALE · 桌上剧团 —— 原型 v0.3（修复版）")
    print("=" * 50)

    def ask(label, default=""):
        v = input(f"{label}" + (f"（默认 {default}）：" if default else "：")).strip()
        return v or default

    if module:
        world = load_module(module)
        role = ask("\n你要扮演谁？[名字]=该角色  [0]=仅作为环境旁观", "0")
        if role in world.characters:
            world.characters[role].is_player = True
            print(f"（你将扮演「{role}」。）")
        print(f"（已载入模组：{world.scene[:30]}…｜分级：{world.rating}）")
        return world

    if not cfg.mock:
        cfg.base_url = ask("LLM 接口地址", cfg.base_url)
        cfg.model = ask("主模型（角色/导演/结局）", cfg.model)
        cfg.aux_model = ask("辅助模型（摘要/心跳，留空=同主模型）", cfg.aux_model)
        cfg.temperature = float(ask("温度", str(cfg.temperature)))
        cfg.max_rounds = int(ask("最大轮数（兜底）", str(cfg.max_rounds)))
        guided = ask("启用 guided_json 结构化输出？[y/N]（仅 vLLM 支持，可杜绝 JSON 格式错误"
                     "；其他服务端会自动降级关闭）", "N")
        cfg.guided = guided.lower() in ("y", "yes")
        ctx = ask("上下文预算：窗口token/场景事件%/人设记忆%（其余为输出余量）",
                  f"{cfg.context_window}/{cfg.ctx_scene_pct}/{cfg.ctx_profile_pct}")
        try:
            window, scene_pct, profile_pct = [int(x) for x in ctx.replace("，", "/").split("/")]
            if 1024 <= window <= 1000000 and 10 <= scene_pct <= 80 and 10 <= profile_pct <= 80 \
                    and scene_pct + profile_pct <= 90:
                cfg.context_window, cfg.ctx_scene_pct, cfg.ctx_profile_pct = \
                    window, scene_pct, profile_pct
            else:
                print("（预算数值越界，按默认值处理）")
        except ValueError:
            print("（预算格式未识别，按默认值处理）")
        weights = ask("导演选角权重：意图/情绪/在场/未言时长/过密惩罚",
                      "/".join(str(cfg.cast_weights[k]) for k in
                               ("intent_relevance", "emotion", "presence",
                                "silence_gap", "recency_penalty")))
        try:
            vals = [float(x) for x in weights.replace("，", "/").split("/")]
            if len(vals) == 5 and all(0.0 <= v <= 5.0 for v in vals):
                for k, v in zip(("intent_relevance", "emotion", "presence",
                                 "silence_gap", "recency_penalty"), vals):
                    cfg.cast_weights[k] = v
            else:
                print("（权重数量或数值越界，按默认值处理）")
        except ValueError:
            print("（权重格式未识别，按默认值处理）")

    print("\n── 场景设置 ──")
    scene = ask("场景描述")
    goal = ask("全局目标 / 悬念（触发集体结局用，可留空）")
    rating = ask(f"内容分级 [{' / '.join(RATINGS)}]", RATINGS[0])
    if rating not in RATINGS:
        rating = RATINGS[0]
        print(f"（未识别，按 {rating} 处理）")
    elif rating != RATINGS[0]:     # §8：默认全年龄向，切换需明确确认
        if ask(f"确认切换到「{rating}」分级？[y/N]", "N").lower() not in ("y", "yes"):
            rating = RATINGS[0]
            print(f"（未确认，按 {rating} 处理）")

    chars = []
    n = int(ask("角色数量", "2"))
    for i in range(1, n + 1):
        print(f"\n── 角色 {i} ──")
        name = ask("名字")
        source = ask("出处作品（可原创）", "原创")
        persona = ask("人设（性格 / 价值观 / 口癖，一段即可）")
        ugoal = ask("终极目标（人生级追求）", "活下去")
        intent = ask("当前意图（此刻想要什么）", "弄清当前的处境")
        props = [p.strip() for p in ask("随身携带的物品（逗号分隔，可留空）").split("，")
                 if p.strip()]
        chars.append(Character(name=name, source=source, persona=persona,
                               ultimate_goal=ugoal, current_intent=intent, props=props))

    role = ask("\n你要扮演谁？[名字]=该角色  [0]=仅作为环境旁观", "0")
    if role in world_char_names(chars):
        next(c for c in chars if c.name == role).is_player = True
        print(f"（你将扮演「{role}」，轮到你时可亲自发言。）")

    locs = [p.strip() for p in ask("场景分区（逗号分隔，可留空 = 单空间）").replace("，", ",")
            .split(",") if p.strip()]
    return World(scene, chars, scene_goal=goal, rating=rating, locations=locs)


def world_char_names(chars):
    return {c.name for c in chars}


def run_round(world: World, llm: LLM, cfg: Config) -> str:
    """跑一轮（不含玩家暂停菜单）。返回 'ok' 或 'ended:<原因>'。"""
    world.round += 1
    print(f"\n────── 第 {world.round} 轮 ──────")

    # 性能：非活跃角色心跳合并 + 滚动摘要（辅助模型）与导演选角并行（§11 预取/隐藏延迟），
    # 本轮结束时回收结果——辅助调用的延迟被导演调用完全覆盖
    aux_futures = []
    if world.round % cfg.heartbeat_every == 0:
        aux_futures.append(_AUX_POOL.submit(heartbeat, world, llm))
    if world.round % cfg.summary_every == 0:
        aux_futures.append(_AUX_POOL.submit(update_summaries, world, llm))

    crisis = world.no_speech_streak >= cfg.no_speech_limit
    goal_pressure = bool(world.scene_goal) and world.goal_stagnation >= cfg.goal_pressure_limit
    # 自然停滞二段（设计 §7）：导演抛危机事件后场面依旧沉默（streak 达 2 倍阈值）→ 落幕
    if world.no_speech_streak >= cfg.no_speech_limit * 2:
        world.log(GameEvent(type="narrator", actor="导演",
                            content="（场面陷入长久的死寂，连危机也再无人回应。）", round=world.round))
        return "ended:自然停滞：连续多轮无人行动，导演落幕"
    if crisis:
        llm.stats["crisis"] += 1
    if goal_pressure:
        llm.stats["goal_pressure"] += 1
        world.goal_stagnation = cfg.goal_pressure_limit * 0.5   # 喘息：压力后回半档，再积累半个阈值

    kind, payload = director_decide(world, llm, crisis=crisis, goal_pressure=goal_pressure)
    for f in aux_futures:          # 回收并行辅助调用（异常不阻断主流程）
        try:
            f.result()
        except Exception as e:
            print(f"（辅助调用未完成的更新：{e}）")
    if kind == "END":
        return f"ended:集体结局：{payload}"
    if kind == "ENV":
        render(payload)
        speaker = min(world.active_characters(), key=lambda c: c.last_action_round, default=None)
        if speaker is None:
            return "ended:所有角色均已退场"
    else:
        speaker = payload
        render(world.events[-1])   # 渲染“导演将话筒交给 X”

    mark = len(world.events)
    if speaker.is_player:
        player_character_turn(world, speaker)
    else:
        ev = char_turn(world, speaker, llm, cfg, force=crisis)
        ev = validate_action(world, speaker, ev, llm)
        render(ev)
        for e in world.events[::-1]:
            if e.type == "ending_personal":
                render(e)
                break
    speaker.last_action_round = world.round
    new_events = world.events[mark:]

    # 打破对峙：连续无人开口 → 下轮导演抛强制危机事件
    spoke = any(e.actor == speaker.name and e.type in ("speak", "act", "use_item")
                 and e.content.strip() and not e.content.startswith("（沉默")
                 for e in new_events)
    world.no_speech_streak = 0 if spoke else world.no_speech_streak + 1

    # 集体结局推进（判定收紧）：目标变更/个人结局/玩家插入算实质进展（清零）；
    # 意图变更只是策略摇摆，按半速累计不清零，避免"一直在变意图却从不收场"；
    # 导演的"时间流逝"环境叙述（第N日/天亮/入夜…）也算进展——撑天数型目标才有生路
    TIME_MARKERS = ("天亮", "天黑", "入夜", "清晨", "晌午", "黄昏", "三更", "五更",
                    "翌日", "次日", "一夜", "两日", "三日", "四日", "五日",
                    "六日", "七日", "时辰")
    TIME_RE = re.compile(r"第[一二三四五六七八九十百0-9]+[日天夜更]")
    time_passed = any(
        e.type == "env" and e.actor == "导演"
        and (any(m in e.content for m in TIME_MARKERS) or TIME_RE.search(e.content))
        for e in new_events)
    progressed = time_passed or any(
        e.type in ("goal_change", "ending_personal", "player_input") for e in new_events)
    intent_shifted = any(e.type == "intent_change" for e in new_events)
    if progressed:
        world.goal_stagnation = 0
    elif intent_shifted:
        world.goal_stagnation += 0.5
    else:
        world.goal_stagnation += 1

    if not world.active_characters():
        return "ended:所有角色均已退场"
    return "ok"


def main():
    _force_utf8_stdio()
    ap = argparse.ArgumentParser()
    ap.add_argument("--mock", action="store_true", help="模拟模式：不连 LLM，全流程可验证")
    ap.add_argument("--replay", type=Path, help="回放事件流存档")
    ap.add_argument("--module", type=Path, help="从模组文件开局")
    ap.add_argument("--save", type=Path, help="从存档续玩（save_*.json）")
    args = ap.parse_args()

    if args.replay:
        replay(args.replay)
        return

    global _ACTIVE_CFG, _ACTIVE_LLM
    if args.save:
        cfg, world, tokens, stats = load_game(args.save)
        llm = LLM(cfg)
        llm.tokens.update(tokens)
        llm.stats.update(stats)
        print(f"已读档：{args.save}（第 {world.round} 轮，{len(world.events)} 条事件）")
    else:
        cfg = Config(mock=args.mock)
        world = setup(cfg, args.module)
        llm = LLM(cfg)
        world.log(GameEvent(type="env", actor="导演", content=f"【场景】{world.scene}", round=0))
        render(world.events[-1])
    _ACTIVE_CFG, _ACTIVE_LLM = cfg, llm

    ended_reason = ""
    while world.round < cfg.max_rounds:
        status = run_round(world, llm, cfg)
        if status.startswith("ended:"):
            ended_reason = status[len("ended:"):]
            break
        # 玩家插入（当前回合走完后）
        if player_insert(world) == "end":
            ended_reason = "玩家手动结束"
            break

    if not ended_reason:
        ended_reason = f"已达最大轮数 {cfg.max_rounds}"

    print("\n" + "═" * 50)
    print(f"  结 局（{ended_reason}）")
    print("═" * 50)
    print(director_epilogue(world, llm) if not cfg.mock else "（mock 模式：尾声略）")

    print("\n── 运行统计 ──")
    s = llm.stats
    print(f"LLM 调用 {s['calls']} 次｜解析失败 {s['parse_fail']}（修复成功 {s['repair_ok']}，"
          f"回退沉默 {s['fallback']}）｜道具检查 {s['prop_check']}（改写 {s['prop_veto']}）｜"
          f"道具易主 {s.get('prop_move', 0)} 件｜分级否决 {s['rating_veto']}｜"
          f"危机介入 {s['crisis']} 次｜目标压力 {s['goal_pressure']} 次")
    tk = llm.tokens
    print(f"Token 用量：prompt {tk['prompt']}｜completion {tk['completion']}｜合计 {tk['total']}")

    out = HERE / f"session_{datetime.now():%Y%m%d_%H%M%S}.json"
    out.write_text(json.dumps([e.__dict__ for e in world.events], ensure_ascii=False, indent=2),
                   encoding="utf-8", errors="replace")
    print(f"\n本场事件流已存档：{out}")


if __name__ == "__main__":
    main()
