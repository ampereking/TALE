# -*- coding: utf-8 -*-
"""
桌上剧团 TALE · v0.5.0
PySide6 原生窗口（无浏览器、无后台服务），接入 v0.3 导演引擎可开真局。
- 主菜单：开演（设置向导）/ 观看回放（本地全部回放）/ 载入存档 /
  设置 / 玩法说明 / 退出游戏
- 设置向导：模型服务（连接测试 + 结构化输出 + 思考模式）→ 载入模组（可选，
  一键载入「场景 + 角色阵容」直达确认开演）→ 角色卡（上限 10 人 + 联网搜索人设 +
  「玩家」勾选项（唯一）+ 旁观选项 + 角色导入导出）→ 场景规则（含参数说明、
  场景导入导出）→ 确认开演（可把本场配置保存为模组）
- 游玩屏：两版式角色栏（未高亮=头像+名字+AI+目前状态；高亮才展开终极目标/当前
  意图；金色=当前回合角色，浅蓝=点选事件框联动；每页 5 人分页、退场灰度）、
  分类事件卡片（环境/角色/旁白/细项，统一 18px；角色卡左头像右内容，话语💬/
  行动⚡/目标🎯/思考💡 按时间顺序排列；意图变更只显示标识与新意图，理由留存不展示；
  点选联动角色栏，点环境回落当前角色）、玩家回合、插入发言/环境后当前回合走完
  自动暂停、暂停菜单（立即弹出，当前回合走完引擎才真正停住；回放模式为纯浏览菜单）、
  回合间隙存档、落幕界面（含「保存游戏」按钮）
- 角色卡页：默认「✓ 仅作为环境旁观」；勾「✓ 玩家」扮演该角色（唯一，
  与其余选项 ✕ 互斥）
- 模组：*.talemodule.json（场景规则 + 角色阵容），向导第 2 步一键载入
- 全局字号较 v0.4.1 调大 1~2 号
"""
import base64
import json
import re
import shutil
import socket
import ssl              # 显式导入：PyInstaller 需静态看到 ssl，否则冻结 exe 中 https 请求报 unknown url type
import sys
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QBuffer, QEvent, QIODevice, QObject, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QCheckBox, QDialog, QDoubleSpinBox, QFileDialog,
    QFrame, QGraphicsOpacityEffect, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
    QListWidget,
    QListWidgetItem, QMainWindow, QMessageBox, QPlainTextEdit, QProgressBar,
    QPushButton, QScrollArea, QSizePolicy, QSpinBox, QStackedWidget,
    QVBoxLayout, QWidget,
)

C = dict(
    # 取自品牌标 TALE.png：深海军蓝夜幕 + 帷幕金 + 书页米白
    bg="#0B1430", surface="#131E42", surface2="#1B2852",
    primary="#D9A84E", accent="#E8C87E", danger="#C0504A",
    text="#F2EAD2", dim="#8A90B0", line="#2B3860", ink="#0B0F26",
)

def _app_dir():
    """程序所在目录：源码运行 = app.py 所在目录；PyInstaller 打包后 = exe 所在目录。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def _res(name):
    """打包资源路径：onefile 解包目录（_MEIPASS）或源码目录。"""
    return Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent)) / name


APP_DIR = _app_dir()
CONFIG_PATH = APP_DIR / "config.json"
_DATA_CANDIDATES = (
    APP_DIR / "测试日志" / "v0.3终验局_雪夜听雪居_200轮.json",
    APP_DIR / "releases" / "v0.3" / "测试日志" / "v0.3终验局_雪夜听雪居_200轮.json",
    Path(__file__).resolve().parent.parent / "releases" / "v0.3" / "测试日志"
        / "v0.3终验局_雪夜听雪居_200轮.json",
)
DATA_PATH = next((p for p in _DATA_CANDIDATES if p.exists()), _DATA_CANDIDATES[-1])

FONT_UI = "MiSans, 'Microsoft YaHei', sans-serif"
FONT_SERIF = "'Source Han Serif SC', '思源宋体', 'SimSun', serif"

MAX_CHARACTERS = 10  # 单局角色硬上限
PAGE_SIZE = 5        # 角色栏每页人数

# ---------------------------------------------------------------- v0.3 导演引擎
_ENGINE_DIR = Path(__file__).resolve().parent / "engine"
if str(_ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(_ENGINE_DIR))
try:
    import tale_proto as eng
except Exception:
    eng = None  # 引擎缺失时 GUI 仍可浏览回放

ENG_RATING = {"全年龄": "全年龄向", "U12": "U12", "U18": "U18"}
APP_VERSION = "0.5.1"

FALLBACK = {
    "title": "雪夜听雪居", "round": 87, "max_round": 200,
    "tokens": {"total": 2162336}, "player": "闻人雪",
    "characters": [
        {"name": "闻人雪", "location": "大堂", "ultimate_goal": "守住客栈与枯井的秘密",
         "goal_status": "ongoing", "attitudes": {"铁算盘": "随时折断的筹码"}},
        {"name": "账房先生", "location": "后廊", "ultimate_goal": "取回应属于灾民的银子",
         "goal_status": "failed", "attitudes": {"闻人雪": "生死关头的依赖"}},
        {"name": "小炉子", "location": "大堂", "ultimate_goal": "攒够赎身钱离开客栈",
         "goal_status": "ongoing", "attitudes": {"账房先生": "差点推我下去的疯狗"}},
        {"name": "铁算盘", "location": "柴房", "ultimate_goal": "雪停前独吞井中银锭",
         "goal_status": "ongoing", "attitudes": {"小炉子": "活体路障"}},
    ],
    "events": [
        {"type": "env", "actor": "导演", "round": 1, "content": "（未找到事件流存档，仅显示占位内容。）"},
    ],
}


def load_game():
    try:
        with open(DATA_PATH, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return FALLBACK


def fmt_int(n):
    return f"{n:,}"


def el(text):
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# ---------------------------------------------------------------- 配置持久化
def load_config():
    defaults = {
        "base_url": "http://127.0.0.1:11434/v1",
        "api_key": "",
        "main_model": "Qwen3.8-27B",
        "aux_model": "",
        "temperature": 0.8,
        "structured": True,
        "thinking": True,
        "rating": "U12",
        "title": "",
        "scenario": "",
        "zones": [],
        "max_rounds": 200,
    }
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            defaults.update(json.load(f))
    except Exception:
        pass
    return defaults


def adaptive_rules(max_rounds=200, cast=0):
    """节奏参数的推荐百分数（2026-11-25 百分数模型）：停滞 12%｜压力 25%｜心跳 4%。
    百分数与局长解耦：改目标轮数时折算轮数自动跟随；参数不随局长变化，所谓「联动」
    只是把被玩家改过的值重置回推荐值。心跳另有 min(折算轮数, 在场人数) 的人数因子。"""
    return {"stagnation": 12, "pressure": 25, "heartbeat": 4}


_PCT_KEYS = (("stagnation_pct", "stagnation", 12),
             ("pressure_pct", "pressure", 25),
             ("heartbeat_pct", "heartbeat", 4))


def cfg_pct(cfg, key, old_key, default):
    """读百分数配置；兼容旧版绝对轮数存档（按该局目标轮数反推百分数）。"""
    v = cfg.get(key)
    if isinstance(v, (int, float)) and v > 0:
        return int(v)
    m = max(2, int(cfg.get("max_rounds", 200) or 200))
    old = cfg.get(old_key)
    if isinstance(old, (int, float)) and old > 0:
        return max(1, round(old * 100 / m))
    return default


def rule_rounds(cfg, cast=0):
    """把百分数节奏参数折算成引擎用的绝对轮数（含下限 2 轮；心跳另有在场人数上限）。"""
    m = max(2, int(cfg.get("max_rounds", 200) or 200))
    out = {}
    for key, old_key, dft in _PCT_KEYS:
        pct = cfg_pct(cfg, key, old_key, dft)
        out[key[:-4]] = max(2, round(m * pct / 100))     # stagnation_pct → stagnation
    if cast >= 2:
        out["heartbeat"] = min(out["heartbeat"], cast)
    return out


def save_config(cfg):
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


# ---------------------------------------------------------------- 网络与 LLM
def http_json(url, payload=None, headers=None, timeout=15):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data)
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "ignore")), (time.time() - t0) * 1000


def _auth_headers(cfg):
    h = {"Content-Type": "application/json"}
    if cfg.get("api_key"):
        h["Authorization"] = f"Bearer {cfg['api_key']}"
    return h


def test_connection(cfg):
    """返回 (延迟ms, 模型id列表)。失败抛异常。"""
    base = cfg["base_url"].rstrip("/")
    headers = {"Authorization": f"Bearer {cfg['api_key']}"} if cfg.get("api_key") else {}
    resp, ms = http_json(base + "/models", headers=headers, timeout=8)
    models = [m.get("id", "") for m in resp.get("data", [])]
    return ms, models


def chat_completion(cfg, prompt, system=None, temperature=0.6, timeout=120):
    base = cfg["base_url"].rstrip("/")
    msgs = []
    if system:
        msgs.append({"role": "system", "content": system})
    msgs.append({"role": "user", "content": prompt})
    payload = {"model": cfg["main_model"], "messages": msgs, "temperature": temperature}
    resp, _ = http_json(base + "/chat/completions", payload, _auth_headers(cfg), timeout)
    return resp["choices"][0]["message"]["content"]


def _fetch(url, timeout=15):
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"})
    return urllib.request.urlopen(req, timeout=timeout).read().decode("utf-8", "ignore")


def _clean_snip(s):
    import html as html_mod
    s = html_mod.unescape(re.sub(r"<[^>]+>", "", s))
    s = re.sub(r"\s+", " ", s).strip()
    for suf in ("…阅读更多", "阅读更多", "…"):
        if s.endswith(suf):
            s = s[: -len(suf)].strip()
    return s


def web_search(query, limit=6):
    """多引擎 HTML 检索（360 优先、必应兜底），返回摘要列表；全部失败才抛异常。"""
    q = urllib.parse.quote(query)
    out, errors = [], []
    try:    # 360（国内引擎，中文检索质量好）
        page = _fetch("https://www.so.com/s?q=" + q)
        for s in re.findall(r'<p class="res-desc[^"]*">(.*?)</p>', page, re.S):
            s = _clean_snip(s)
            if s:
                out.append(s)
    except Exception as e:          # noqa: BLE001
        errors.append(f"360: {e}")
    try:    # 必应兜底（可能因风控降级为不相关结果，仍可合并使用）
        page = _fetch("https://www.bing.com/search?q=" + q)
        for block in re.findall(r'<li class="b_algo".*?</li>', page, re.S):
            m = re.search(r"<p[^>]*>(.*?)</p>", block, re.S)
            if m:
                s = _clean_snip(m.group(1))
                if s:
                    out.append(s)
    except Exception as e:          # noqa: BLE001
        errors.append(f"必应: {e}")
    seen, uniq = set(), []
    for s in out:
        if s[:30] not in seen:
            seen.add(s[:30])
            uniq.append(s)
    if not uniq:
        raise RuntimeError("网络检索不可用：" + "；".join(errors))
    return uniq[:limit]


def extract_json(raw):
    m = re.search(r"\{.*\}", raw, re.S)
    if not m:
        raise ValueError("模型未返回 JSON")
    return json.loads(m.group(0))


PERSONA_SYSTEM = "你是「桌上剧团」的人设设计师，熟悉各类影视、动漫、游戏角色。"

PERSONA_PROMPT = """请为桌游剧场的角色生成人设卡。

出处（作品）：{work}
角色名：{name}
{extra_line}{search_block}

请严格只输出一个 JSON 对象，字段如下：
{{"persona": "角色的认知、性格、价值观、语言习惯（200~400字，第二人称或第三人称均可）",
  "goal": "该角色在封闭场景戏中合理的终极目标（一句话）",
  "intent": "开局时的初始意图（一句话）",
  "props": ["随身道具1", "随身道具2", "随身道具3"]}}"""


def search_persona(cfg, work, name, extra):
    """联网搜索 + LLM 生成人设。返回 (data, searched_flag)。"""
    results = []
    searched = False
    try:
        results = web_search(f'"{name}" {work} 角色 人设 介绍')
        searched = bool(results)
    except Exception:
        searched = False
    if results:
        search_block = "网络检索到的资料：\n" + "\n".join(f"- {s}" for s in results)
    else:
        search_block = "（未能获取网络资料，请依据你自身的知识生成，尽量贴合该作品的普遍设定。）"
    extra_line = f"补充说明：{extra}\n" if extra.strip() else ""
    prompt = PERSONA_PROMPT.format(work=work, name=name, extra_line=extra_line,
                                     search_block=search_block)
    raw = chat_completion(cfg, prompt, system=PERSONA_SYSTEM, temperature=0.6, timeout=150)
    return extract_json(raw), searched


# ---------------------------------------------------------------- 角色导入导出（标准接口）
# 单角色文件：{"format":"tale-character","version":1,"character":{...}}
# 台本（多人）文件：{"format":"tale-roster","version":1,"characters":[...]}
CHAR_FORMAT = "tale-character"
ROSTER_FORMAT = "tale-roster"
CHAR_SCHEMA_VERSION = 1
CHAR_FILE_SUFFIX = ".talechar.json"
ROSTER_FILE_SUFFIX = ".taleroster.json"
CHAR_EXPORT_KEYS = ("name", "source", "location", "persona", "goal",
                    "intent", "props", "avatar")

# 场景文件：{"format":"tale-scene","version":1,"title","scenario","zones","rating",
#           "max_rounds","stagnation","pressure","heartbeat"}
SCENE_FORMAT = "tale-scene"
SCENE_FILE_SUFFIX = ".talescene.json"
# 模组文件：{"format":"tale-module","version":1, 场景字段同上, "characters":[...]}
MODULE_FORMAT = "tale-module"
MODULE_FILE_SUFFIX = ".talemodule.json"


def parse_props(value):
    """道具统一为去空、去重的字符串列表（最多 8 件）。"""
    items = value if isinstance(value, list) else re.split(r"[,，、;；]", str(value or ""))
    out, seen = [], set()
    for s in items:
        s = str(s).strip()
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out[:8]


def normalize_character(d, warnings=None, tag=""):
    """校验并规范化一个角色 dict；不合格返回 None。"""
    if not isinstance(d, dict):
        return None
    name = str(d.get("name", "")).strip()
    if not name:
        if warnings is not None:
            warnings.append(f"{tag}「未命名」缺少名字，已跳过。")
        return None
    ch = {}
    for k in CHAR_EXPORT_KEYS:
        v = d.get(k, "")
        if k == "props":
            ch[k] = parse_props(v)
        elif k == "avatar":
            ch[k] = str(v or "")
        else:
            ch[k] = str(v or "").strip()
    return ch


def export_character(ch):
    return {"format": CHAR_FORMAT, "version": CHAR_SCHEMA_VERSION,
            "character": {k: ch.get(k, [] if k == "props" else "") for k in CHAR_EXPORT_KEYS}}


def export_roster(chars):
    return {"format": ROSTER_FORMAT, "version": CHAR_SCHEMA_VERSION,
            "characters": [export_character(c)["character"] for c in chars]}


def import_characters(path):
    """导入单角色或台本文件。返回 (chars, warnings)。文件损坏 / 格式不符抛 ValueError。"""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except UnicodeDecodeError:
        raise ValueError("文件不是 UTF-8 编码的 JSON。")
    except json.JSONDecodeError as e:
        raise ValueError(f"JSON 解析失败：{e}")
    if not isinstance(data, dict):
        raise ValueError("不是有效的 TALE 角色文件。")
    fmt = data.get("format")
    if fmt not in (CHAR_FORMAT, ROSTER_FORMAT):
        raise ValueError(f"无法识别的文件格式：{fmt!r}（应为 {CHAR_FORMAT} 或 {ROSTER_FORMAT}）。")
    ver = data.get("version", 0)
    if not isinstance(ver, int) or ver > CHAR_SCHEMA_VERSION:
        raise ValueError(f"文件版本 v{ver} 高于本程序支持的 v{CHAR_SCHEMA_VERSION}，请升级程序。")
    warnings, out = [], []
    if fmt == CHAR_FORMAT:
        c = normalize_character(data.get("character"), warnings, "")
        if c:
            out.append(c)
    else:
        chars = data.get("characters") or []
        if not isinstance(chars, list):
            raise ValueError("台本文件的 characters 字段应为列表。")
        for i, d in enumerate(chars, 1):
            c = normalize_character(d, warnings, f"第 {i} 位")
            if c:
                out.append(c)
    return out, warnings


def image_to_datauri(path, max_px=128):
    """图片文件 → data:image/png;base64（最长边压缩到 max_px，内嵌进角色文件便于单文件携带）。"""
    pix = QPixmap(str(path))
    if pix.isNull():
        raise ValueError(f"无法读取图片：{path}")
    if max(pix.width(), pix.height()) > max_px:
        pix = pix.scaled(max_px, max_px, Qt.AspectRatioMode.KeepAspectRatio,
                         Qt.TransformationMode.SmoothTransformation)
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    pix.save(buf, "PNG")
    return "data:image/png;base64," + base64.b64encode(bytes(buf.data())).decode("ascii")


def pixmap_from_avatar(avatar):
    """ch['avatar']（data URI 或图片路径）→ QPixmap；无效返回 None。"""
    if not avatar:
        return None
    try:
        if str(avatar).startswith("data:image"):
            b64 = str(avatar).split(",", 1)[1]
            pix = QPixmap()
            pix.loadFromData(base64.b64decode(b64))
            return None if pix.isNull() else pix
        pix = QPixmap(str(avatar))
        return None if pix.isNull() else pix
    except Exception:
        return None


def safe_filename(name):
    return re.sub(r'[\\/:*?"<>|\s]+', "_", str(name)).strip("_") or "角色"


class Worker(QThread):
    ok = Signal(object)
    fail = Signal(str)

    def __init__(self, fn, *args):
        super().__init__()
        self._fn, self._args = fn, args

    def run(self):
        try:
            self.ok.emit(self._fn(*self._args))
        except Exception as e:
            self.fail.emit(str(e))


# ---------------------------------------------------------------- 引擎控制器（GUI ↔ v0.3 导演引擎）
def ev_to_gui(e):
    """引擎 GameEvent（对象或存档 dict）→ GUI 事件 dict。"""
    if isinstance(e, dict):
        t0, actor = e.get("type", ""), e.get("actor", "")
        rnd = e.get("round", 0)
        content, inner = e.get("content", "") or "", e.get("inner", "") or ""
    else:
        t0, actor, rnd = e.type, e.actor, e.round
        content, inner = e.content, getattr(e, "inner", "") or ""
    t = {"speech": "speak", "player_input": "speak", "action": "act"}.get(t0, t0)
    if actor == "导演":                    # 旧存档兼容：导演已改称主持人
        actor = "主持人"
    return {"type": t, "actor": actor, "round": rnd,
            "content": content, "inner": inner}


class EngineController(QObject):
    """在后台线程驱动 tale_proto 引擎一轮一轮跑；把事件流转成 GUI 信号。
    暂停语义：点暂停后当前回合走完，再停住等待玩家。"""

    new_events = Signal(list)           # [gui event dict]
    round_changed = Signal(int, dict)   # round, tokens
    player_prompt = Signal(str)         # 轮到玩家扮演的角色名
    review_rejected = Signal(str)       # 玩家动作被主持人驳回的理由
    player_timeout = Signal(str)        # 玩家回合等待超时，已自动沉默（角色名）
    thinking = Signal(str)              # "" = 导演思考中；否则 = 该角色思考中
    paused = Signal(bool)
    finished = Signal(str, dict)        # 结束原因, info{epilogue,tokens,stats,save}
    error = Signal(str)                 # 引擎异常（已尽力自动保存），不触发落幕

    def __init__(self, cfg, chars, player, start_paused=False):
        super().__init__()
        self._start_paused = start_paused
        self._gui_cfg = dict(cfg)          # 随档记录的开局配置（百分数参数 / 剧名 / 玩家选择）
        self._player_choice = player
        self._observer = (player == "玩家")   # 旁观对局（player 占位符为「玩家」）
        ecfg = eng.Config()
        ecfg.base_url = cfg.get("base_url") or ecfg.base_url
        ecfg.api_key = cfg.get("api_key") or "ollama"
        ecfg.model = cfg.get("main_model") or ecfg.model
        ecfg.aux_model = cfg.get("aux_model") or ""
        ecfg.temperature = float(cfg.get("temperature", 0.8))
        ecfg.thinking = bool(cfg.get("thinking", True))
        ecfg.max_rounds = max(2, int(cfg.get("max_rounds", 20)))
        ecfg.guided = bool(cfg.get("structured", True))
        _rr = rule_rounds(cfg, len(chars) if isinstance(chars, list) else 0)
        ecfg.heartbeat_every = _rr["heartbeat"]
        ecfg.no_speech_limit = _rr["stagnation"]
        ecfg.goal_pressure_limit = _rr["pressure"]
        ecfg.context_window = 32768
        ecfg.mock = bool(cfg.get("mock", False))
        ecfg.player_review = int(cfg.get("player_review", 2))
        ecfg.player_timeout = int(cfg.get("player_timeout", 30))
        self.cfg = ecfg

        rating = ENG_RATING.get(cfg.get("rating", "U12"), "U12")
        echars = [eng.Character(
            name=c["name"], source=c.get("source") or "原创",
            persona=c.get("persona") or "（未填写人设）",
            ultimate_goal=c.get("goal") or "活下去",
            current_intent=c.get("intent") or "弄清当前的处境",
            props=list(c.get("props") or []),
            location=c.get("location") or "",
            is_player=(c["name"] == player)) for c in chars]
        self.world = eng.World(cfg.get("scenario") or "（未命名场景）", echars,
                               scene_goal="", rating=rating,
                               locations=list(cfg.get("zones") or []))
        self.llm = eng.LLM(ecfg)
        eng._ACTIVE_CFG, eng._ACTIVE_LLM = ecfg, self.llm
        self.world.log(eng.GameEvent(type="env", actor="主持人",
                                     content=f"【场景】{self.world.scene}", round=0))
        self._stop = False
        self._pause_req = False
        self._pause_waiting = False
        self._waiting_player = False
        self._recast_pending = False  # 玩家插入输入后：恢复时中止本轮，让导演重新选角
        self._director_decided = False  # 本回合导演是否已选角（决定插入是否需要重选）
        self._pending_handoff = None  # 本轮「导演将话筒交给 X」在 world.events 中的下标
        self._error_waiting = False   # LLM 异常停住等处置（改设置/保存/重试继续）
        self._resume_evt = threading.Event()
        self._player_evt = threading.Event()
        self._player_text = ("", "")
        self._save_path = None
        self._script_path = None    # 一局只对应一个剧集文件：首次导出定路径，之后覆盖
        self._drain = 0
        eng.player_character_turn = self._player_turn  # 接管玩家回合（原版用 input 阻塞）
        eng._TURN_HOOK = self._turn_hook               # 「谁在思考」标识
        eng._PAUSE_CHECK = self._pause_checkpoint      # 回合内暂停检查点

    def _turn_hook(self, name):
        """引擎线程回调 → Qt 信号（queued 到 GUI 线程）。"""
        try:
            self.thinking.emit(name or "")
        except Exception:
            pass

    def _pause_checkpoint(self):
        """回合内检查点（导演选角结束、角色生成未开始）：
        若这段时间里请求了暂停，在这里停住——正在进行的导演调用算「当前回合」，
        停住后不会再多推理一个角色回合。
        恢复时若玩家插入过输入/环境变动且导演本轮已选角，返回 True：本轮角色阶段
        作废（弹掉话筒事件），由下一轮导演基于新局面重新选角。"""
        world = self.world
        # 记录本轮话筒事件下标；它现在必是最后一条（insert 尚未发生）
        self._pending_handoff = (len(world.events) - 1
                                 if world.events and world.events[-1].type == "narrator"
                                 else None)
        self._director_decided = True
        if not self._pause_req and not self._recast_pending:
            return False
        if self._pause_req:
            self._pause_req = False
            self._drain_events()       # 先把「导演将话筒交给 X」等已发生事件推给 GUI
            self._resume_evt.clear()   # 清掉可能被 cancel_pause 遗留的恢复信号
            self._pause_waiting = True
            self.paused.emit(True)
            self._resume_evt.wait()
            self._pause_waiting = False
            self.paused.emit(False)
        # 恢复后重新读取：插入可能发生在等待期间
        recast = self._recast_pending
        self._recast_pending = False
        if recast:
            self._director_decided = False
            # 弹掉本轮「导演将话筒交给 X」事件（insert 已追加在其后，用记录下标弹）。
            # ENV 分支没有 narrator，保留已渲染的环境事件——世界变化是真实的。
            idx = self._pending_handoff
            self._pending_handoff = None
            if idx is not None and idx < len(world.events) \
                    and world.events[idx].type == "narrator" \
                    and world.events[idx].round == world.round:
                world.events.pop(idx)
            return True
        self._pending_handoff = None
        return False

    # ---- 线程 ----
    def start(self):
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        world, llm, ecfg = self.world, self.llm, self.cfg
        reason = ""
        if self._start_paused:   # 读档后默认暂停，点「▶ 继续」才开始
            self._start_paused = False
            self._pause_waiting = True
            self.paused.emit(True)
            self._resume_evt.wait()
            self._pause_waiting = False
            self.paused.emit(False)
        # 目标轮数（软）：90% 起进入终幕，导演推动收束；硬上限 = 目标 + 20%（clamp +10~+30）
        hard = ecfg.hard_rounds or ecfg.max_rounds + min(max(ecfg.max_rounds // 5, 10), 30)
        while world.round < hard and not self._stop:
            try:
                status = eng.run_round(world, llm, ecfg)
            except Exception as e:
                # LLM 返回/连接异常：不结束游戏——自动保存 + 报错 + 停住等玩家处置
                # （更新设置 / 保存 / 重试继续 / 回主菜单）
                self._drain_events()
                saved = ""
                try:
                    saved = str(self.save_now())
                except Exception:
                    pass
                msg = (f"引擎异常：{e}"
                       + (f"\n\n当前进度已自动保存：\n{saved}" if saved
                          else "\n\n自动保存未成功，请点「保存本局」。")
                       + "\n\n" + self._net_diag())
                self._error_waiting = True
                self.error.emit(msg)
                self._resume_evt.clear()
                self._resume_evt.wait()
                self._error_waiting = False
                if self._stop:
                    return
                continue            # 重试：本轮重新推理（导演重新选角）
            self._director_decided = False   # 本轮导演决策已消费，间隙插入无需重选
            self._drain_events()
            self.round_changed.emit(world.round, dict(llm.tokens))
            if status.startswith("ended:"):
                reason = status[len("ended:"):]
                break
            if self._pause_req:      # 当前回合已走完 → 停住等玩家
                self._pause_req = False
                self._resume_evt.clear()
                self._pause_waiting = True
                self.paused.emit(True)
                self._resume_evt.wait()
                self._pause_waiting = False
                self.paused.emit(False)
        if self._stop:
            return
        info = {}
        try:
            info["epilogue"] = "" if ecfg.mock else eng.director_epilogue(world, llm)
        except Exception as e:
            info["epilogue"] = f"（尾声生成失败：{e}）"
        info["tokens"] = dict(llm.tokens)
        info["stats"] = dict(llm.stats)
        info["save"] = self._save()
        if not reason:
            reason = (f"已达强制上限 {hard} 轮"
                      f"（目标 {ecfg.max_rounds} 轮的 90% 起进入终幕，导演未能收束）")
        self.finished.emit(reason, info)

    def stop(self):
        self._stop = True
        self._player_evt.set()
        self._resume_evt.set()

    def _save(self):
        """落幕时的事件流快照：除事件外同步记录对局参数（目标轮数、分级、百分数节奏
        参数与折算值、token/统计）——纯 list 旧格式不含这些信息，回放与检视都无从查起。"""
        try:
            save_dir = APP_DIR / "saves"
            save_dir.mkdir(exist_ok=True)
            out = save_dir / f"session_{datetime.now():%Y%m%d_%H%M%S}.json"
            data = {
                "format": "tale-session", "version": 1,
                "saved_at": f"{datetime.now():%Y-%m-%d %H:%M:%S}",
                "title": (self._gui_cfg or {}).get("title", ""),
                "round": self.world.round,
                "max_round": self.cfg.max_rounds,
                "rating": self.world.rating,
                "player": "玩家" if getattr(self, "_observer", False)
                          else (self._player_choice or ""),
                "rules_pct": {k: (self._gui_cfg or {}).get(k)
                              for k in ("stagnation_pct", "pressure_pct", "heartbeat_pct")},
            }
            # gui_cfg 本体即平铺参数（与 save_*.json 的 gui_cfg 同构），回灌无损
            data["gui_cfg"] = self._save_extra()
            data["rules_rounds"] = data["gui_cfg"]["rules_rounds"]
            data["tokens"] = dict(self.llm.tokens)
            data["stats"] = dict(self.llm.stats)
            data["events"] = [e.__dict__ for e in self.world.events]
            payload = None
            for _ in range(8):      # 并发改写重试，与引擎 save_game 同一策略
                try:
                    payload = json.dumps(data, ensure_ascii=False, indent=1)
                    break
                except (RuntimeError, TypeError):
                    time.sleep(0.05)
            if payload is None:
                return ""
            tmp = out.with_name(out.name + ".tmp")
            tmp.write_text(payload, encoding="utf-8", errors="replace")
            tmp.replace(out)
            return str(out)
        except Exception:
            return ""

    # ---- 玩家 ----
    def _player_turn(self, world, ch):
        """引擎点名玩家角色：发信号等 GUI 输入（阻塞的是后台线程）。
        动作审查（第 1/2 档）：玩家提交后由主持人 LLM 判定，不合规则
        播报主持人裁定并继续等待玩家重新输入，直至通过。"""
        self.player_prompt.emit(ch.name)
        first_wait = True          # 只有首次等待有超时；驳回重输后不限时
        while True:
            self._player_text = ("", "")
            self._player_evt.clear()
            self._waiting_player = True
            timeout = self.cfg.player_timeout if first_wait else 0
            got_input = self._player_evt.wait(timeout or None)
            self._waiting_player = False
            first_wait = False
            if not got_input:
                # 超时未响应：自动落「没有说话，也没有动作」事件，继续推演
                world.log(eng.GameEvent(type="speech", actor=ch.name,
                                        content=f"（{ch.name} 没有说话，也没有动作。）",
                                        round=world.round))
                self._drain_events()
                self.player_timeout.emit(ch.name)
                return
            text, inner = self._player_text
            text = text.strip()
            if not text:
                continue
            if self.cfg.player_review < 3:
                allow, reason = eng.review_player_action(
                    world, ch, text, self.llm, self.cfg.player_review)
                if not allow:
                    note = (f"（主持人判定：这个动作不能做"
                            + (f"——{reason}" if reason else "。") + "）")
                    world.log(eng.GameEvent(type="narrator", actor="主持人",
                                            content=note, round=world.round))
                    self._drain_events()
                    self.review_rejected.emit(reason)
                    continue
            world.log(eng.GameEvent(type="speech", actor=ch.name,
                                    content=eng.normalize_speech_marks(text)
                                    or "（沉默不语。）",
                                    inner=inner.strip(), where=ch.location,
                                    round=world.round))
            break

    @property
    def is_waiting_player(self):
        return bool(getattr(self, "_waiting_player", False))

    def submit_player(self, text, inner=""):
        self._player_text = (text, inner)
        self._player_evt.set()

    def insert_player_input(self, text):
        """玩家以旁观身份随时插入的发言 / 行动。"""
        self.world.log(eng.GameEvent(type="player_input", actor="玩家",
                                     content=eng.normalize_speech_marks(text),
                                     round=self.world.round))
        self._drain_events()
        if self._director_decided:
            self._recast_pending = True   # 导演本轮已选角 → 恢复后重选

    def insert_env(self, text):
        self.world.log(eng.GameEvent(type="env", actor="玩家",
                                     content=f"【环境变动】{text}",
                                     round=self.world.round))
        self._drain_events()
        if self._director_decided:
            self._recast_pending = True   # 导演本轮已选角 → 恢复后重选

    # ---- 暂停 ----
    def request_pause(self):
        self._pause_req = True

    def cancel_pause(self):
        """回合尚未走完时撤销暂停请求（菜单已弹出但引擎还在跑的情况）。"""
        self._pause_req = False
        self._resume_evt.set()

    @property
    def is_pause_waiting(self):
        """引擎是否已真正停在回合间隙等待恢复。"""
        return bool(getattr(self, "_pause_waiting", False))

    def resume(self):
        self._resume_evt.set()

    @property
    def is_error_waiting(self):
        """引擎是否因 LLM 异常停在错误处置点（可改设置后重试继续）。"""
        return bool(getattr(self, "_error_waiting", False))

    def apply_config(self, cfg: dict):
        """出错后玩家改了模型设置：热更新连接参数，下次请求即生效。"""
        ecfg = self.cfg
        ecfg.base_url = cfg.get("base_url") or ecfg.base_url
        ecfg.api_key = cfg.get("api_key", ecfg.api_key)
        ecfg.model = cfg.get("main_model") or ecfg.model
        ecfg.aux_model = cfg.get("aux_model") or ""
        ecfg.temperature = float(cfg.get("temperature", ecfg.temperature))
        ecfg.thinking = bool(cfg.get("thinking", ecfg.thinking))
        ecfg.guided = bool(cfg.get("structured", ecfg.guided))
        self.llm._guided_ok = ecfg.guided

    def _net_diag(self):
        """出错瞬间的连通性自检：区分「服务不可达」与「服务在线但请求被拒」。"""
        from urllib.parse import urlparse
        try:
            u = urlparse(self.cfg.base_url)
            host = u.hostname or ""
            port = u.port or (443 if u.scheme == "https" else 80)
            s = socket.create_connection((host, port), timeout=4)
            s.close()
            return (f"[连通性自检] {host}:{port} 端口可连接——服务在线，"
                    f"问题可能在模型名 / API Key / 请求参数，请检查设置。")
        except Exception as e:
            return (f"[连通性自检] {self.cfg.base_url} 连接失败（{e}）——"
                    f"服务不可达，请检查模型服务地址与网络后重试。")

    # ---- 事件转换 ----
    def _drain_events(self):
        evs = self.world.events[self._drain:]
        self._drain = len(self.world.events)
        if evs:
            self.new_events.emit([self._ev_gui(e) for e in evs])

    _ev_gui = staticmethod(ev_to_gui)

    # ---- 读档 ----
    @classmethod
    def from_save(cls, path):
        """从存档文件构建控制器：完整恢复世界状态，历史事件由界面直接渲染。"""
        cfg, world, tokens, stats = eng.load_game(Path(path))
        obj = cls.__new__(cls)
        QObject.__init__(obj)
        # 续玩继承随档记录的 GUI 配置（剧名 / 百分数参数 / 玩家选择）；旧档无此字段则退化
        try:
            raw = json.loads(Path(path).read_text(encoding="utf-8"))
            g = raw.get("gui_cfg") or {}
            obj._gui_cfg = g
            obj._observer = bool(g.get("observer"))
            obj._player_choice = "玩家" if obj._observer else (g.get("player") or "")
        except Exception:
            obj._gui_cfg, obj._player_choice = {}, ""
        obj.cfg = cfg
        obj.world = world
        obj.llm = eng.LLM(cfg)
        obj.llm.tokens.update(tokens)
        obj.llm.stats.update(stats)
        eng._ACTIVE_CFG, eng._ACTIVE_LLM = cfg, obj.llm
        obj._stop = False
        obj._pause_req = False
        obj._pause_waiting = False
        obj._waiting_player = False
        obj._recast_pending = False
        obj._director_decided = False
        obj._pending_handoff = None
        obj._error_waiting = False
        obj._resume_evt = threading.Event()
        obj._player_evt = threading.Event()
        obj._player_text = ("", "")
        obj._save_path = Path(path)      # 续玩沿用原存档文件，保存即覆盖
        obj._script_path = None          # 惰性派生：首次导出时沿用存档名定剧集文件名
        obj._start_paused = True         # 读档后默认暂停，点「▶ 继续」才开始
        obj._drain = len(world.events)   # 已发生的事件不重复推送
        eng.player_character_turn = obj._player_turn
        eng._TURN_HOOK = obj._turn_hook
        eng._PAUSE_CHECK = obj._pause_checkpoint
        return obj

    def save_now(self):
        """立即在回合间隙保存完整世界状态。
        一局只对应一个存档文件：首次保存时确定路径，之后每次保存覆盖同一文件，
        避免反复点保存产生一堆新存档。"""
        save_dir = APP_DIR / "saves"
        save_dir.mkdir(exist_ok=True)
        if self._save_path is None:
            self._save_path = save_dir / f"save_{datetime.now():%Y%m%d_%H%M%S}.json"
        eng.save_game(self.world, self.cfg, self.llm, self._save_path,
                      extra=self._save_extra())
        return str(self._save_path)

    def _save_extra(self):
        """随档记录的 GUI 元数据：剧名、节奏参数（百分数 + 折算）、玩家/旁观选择。"""
        g = self._gui_cfg or {}
        rr = rule_rounds(g, len(self.world.characters))
        flat = {"title": g.get("title", ""), "rating": self.world.rating,
                "observer": bool(getattr(self, "_observer", self._player_choice == "玩家")),
                "player": "" if getattr(self, "_observer", False) else (self._player_choice or ""),
                "max_rounds": self.cfg.max_rounds}
        for k in ("stagnation_pct", "pressure_pct", "heartbeat_pct"):
            flat[k] = g.get(k)          # 平铺存储：gui_cfg 整体可无损回灌 _gui_cfg
        flat["rules_rounds"] = rr
        return flat


# ---------------------------------------------------------------- 通用小组件
class Avatar(QLabel):
    """正方形头像位：有图为居中裁剪的方图，无图为描边方块 + 首字。行动时按比例放大。"""

    def __init__(self, name, color, size=36, pixmap=None):
        super().__init__()
        self._name = name or "?"
        self._color = color
        self._pix_orig = pixmap if (pixmap is not None and not pixmap.isNull()) else None
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.set_size(size)

    def set_size(self, size):
        self.setFixedSize(size, size)
        if self._pix_orig is not None:
            pix = self._pix_orig.scaled(size, size,
                                        Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                        Qt.TransformationMode.SmoothTransformation)
            x, y = (pix.width() - size) // 2, (pix.height() - size) // 2
            self.setPixmap(pix.copy(max(0, x), max(0, y), min(size, pix.width()),
                                    min(size, pix.height())))
            self.setStyleSheet(
                f"background:{C['surface2']}; border:1.5px solid {self._color};"
            )
        else:
            self.setText(self._name[0])
            self.setStyleSheet(
                f"background:{C['surface2']}; border:1.5px solid {self._color};"
                f" color:{self._color};"
                f" font-size:{max(12, int(size * 0.44))}px;"
                f" font-family:{FONT_SERIF};"
            )


class Chip(QLabel):
    def __init__(self, text, color=None, fill=False, bold=False):
        super().__init__(text)
        color = color or C["dim"]
        bg = f"background:{C['primary']}22;" if fill else f"background:{C['surface']};"
        weight = "bold" if bold else "normal"
        self.setStyleSheet(
            f"{bg} color:{color}; border:1px solid {color};"
            f" border-radius:3px; padding:2px 8px; font-size:13px; font-weight:{weight};"
        )
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)


QSS = f"""
QMainWindow, QWidget {{ background:{C['bg']}; color:{C['text']};
    font-family:{FONT_UI}; font-size:15px; }}
QLabel {{ background:transparent; }}
QPushButton {{ background:{C['surface']}; color:{C['text']}; border:1px solid {C['line']};
    padding:8px 16px; font-size:16px; }}
QPushButton:hover {{ background:{C['surface2']}; }}
QPushButton[primary="true"] {{ background:{C['primary']}; color:{C['ink']};
    border:none; font-weight:bold; }}
QPushButton[primary="true"]:hover {{ background:#EBC276; }}
QPushButton[primary="true"]:disabled {{ background:#2A3454; color:{C['dim']}; }}
QPushButton[pill="true"] {{ border:1px solid {C['line']}; background:{C['surface']};
    padding:6px 18px; }}
QPushButton[pill="true"]:checked {{ border:1px solid {C['primary']}; color:{C['primary']};
    font-weight:bold; background:{C['primary']}22; }}
QLineEdit, QPlainTextEdit, QSpinBox, QDoubleSpinBox {{
    background:{C['surface']}; border:1px solid {C['line']}; color:{C['text']};
    padding:8px 10px; font-size:15px; selection-background-color:{C['primary']};
    selection-color:{C['ink']}; }}
QLineEdit:focus, QPlainTextEdit:focus {{ border:1px solid {C['primary']}; }}
QScrollArea {{ border:none; }}
QScrollBar:vertical {{ background:transparent; width:8px; margin:2px; }}
QScrollBar::handle:vertical {{ background:#3A4770; min-height:40px; border-radius:4px; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height:0; }}
QProgressBar {{ border:none; background:{C['surface2']}; max-height:3px; min-height:3px; }}
QProgressBar::chunk {{ background:{C['primary']}; }}
QToolTip {{ background:{C['surface2']}; color:{C['text']}; border:1px solid {C['line']}; }}
"""


# ---------------------------------------------------------------- 事件卡片
NARRATOR_MIC_RE = re.compile(r"将话筒交给\s*(.+?)\s*[：:]")
NARRATOR_SCORE_RE = re.compile(r"〔加权分[^〕]*〕")
NARRATOR_ARB_RE = re.compile(r"（权重仲裁：[^）]*）")


def clean_narrator(content: str) -> str:
    """旁白去掉「话筒 / 加权分 / 权重仲裁」等实现细节，只留可读信息。"""
    m = NARRATOR_MIC_RE.search(content)
    if m:
        return f"（导演示意：轮到 {m.group(1)}）"
    text = NARRATOR_SCORE_RE.sub("", content)
    text = NARRATOR_ARB_RE.sub("", text)
    return text or content


def type_chip(text, color):
    """事件类型小标签。"""
    chip = QLabel(text)
    chip.setStyleSheet(
        f"color:{color}; border:1px solid {color}; border-radius:3px;"
        f" background:{C['surface']}; padding:1px 8px; font-size:12px;")
    chip.setAlignment(Qt.AlignmentFlag.AlignCenter)
    return chip


class EventCard(QFrame):
    """一条回合事件。按类别排版——环境变化 / 角色动作·发言 / 导演旁白 /
    细项（意图·目标变更）；整条可点选，选中后高亮并联动角色栏。"""

    selected = Signal(object)          # emits self

    def __init__(self, ev, colors, avatars=None):
        super().__init__()
        self.ev = ev
        self.events = ev if isinstance(ev, list) else [ev]
        self.actor = self.events[0].get("actor", "")
        self.ev_type = self.events[0].get("type", "env")
        self._sel = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 3, 0, 3)
        self._box = QFrame()
        lay.addWidget(self._box)
        self._bg = "transparent"
        self._border = "transparent"
        self._build(ev, colors, avatars or {})
        self._apply_style()

    # ---- 选中 ----
    def set_selected(self, on):
        self._sel = on
        self._apply_style()

    def _apply_style(self):
        bg = C["surface2"] if self._sel else self._bg
        self._box.setObjectName("cardBox")
        # 注意：选择器必须限定 objectName——QFrame 规则会级联命中子 QLabel（QLabel 继承 QFrame）
        self._box.setStyleSheet(
            f"#cardBox {{ background:{bg}; border:1px solid {self._border};"
            f" border-radius:4px; }}")

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.selected.emit(self)
        super().mousePressEvent(e)

    # ---- 排版 ----
    QUOTE_RE = re.compile(r"[“”「」『』‘’\"']")           # 话语判定（含单引号）
    SPLIT_RE = re.compile(r'(“[^”]*”|"[^"]*"|「[^」]*」|『[^』]*』)')  # 仅双引号切段
    #: 可并入同一「回合大框」的事件类型
    MERGE_TYPES = frozenset({"speak", "act", "use_item", "player_input",
                             "intent_change"})
    TYPE_LABEL = {"speak": "说", "act": "行动", "silence": "沉默",
                  "use_item": "道具", "ending_personal": "结局",
                  "player_input": "插入", "intent_change": "意图"}

    @classmethod
    def _para_kinds(cls, content, default="action"):
        """段落拆分分类。含双引号（“”「」『』\"）的段落按引号切段：
        引号内 = 话语（保留引号），引号外 = 动作；单引号‘’不算话语标记
        （避免「那个'嗯'」这类动作描述被整段误判为说话）；
        （…）开头的段落 = 舞台指示（动作）；无引号段落按 default 归类。"""
        blocks = []
        for para in re.split(r"\n+", (content or "").strip()):
            para = para.strip()
            if not para:
                continue
            if para[0] in "（(":
                blocks.append(("action", para))
                continue
            if cls.SPLIT_RE.search(para):
                for j, seg in enumerate(cls.SPLIT_RE.split(para)):
                    seg = seg.strip()
                    if not seg:
                        continue
                    if j % 2 == 1:
                        blocks.append(("speech", seg))
                    else:
                        blocks.append(("action", seg))
            else:
                blocks.append((default, para))
        return blocks

    def can_merge(self, ev) -> bool:
        """同一角色同一回合的后续行动事件可并入本卡。"""
        if ev.get("type") not in self.MERGE_TYPES \
                or self.ev_type not in self.MERGE_TYPES:
            return False
        return (ev.get("actor") == self.actor
                and ev.get("round") == self.events[0].get("round"))

    def try_extend(self, ev, colors=None, avatars=None) -> bool:
        """同角色同回合的事件并入本卡，按时间顺序追加小框。成功返回 True。"""
        if not self.can_merge(ev):
            return False
        self.events.append(ev)
        self.ev = self.events
        if getattr(self, "_chip", None) is not None:   # 合并后去掉类型标签
            self._chip.hide()
            self._chip = None
        self._add_turn_frames(self._right, ev)
        return True

    is_host = False          # 主持人条：居中窄框，与角色大卡区分

    def _build(self, ev, colors, avatars):
        if isinstance(ev, list):
            self._build_char(ev, colors, avatars)
            return
        t = ev.get("type", "env")
        if t == "env":
            self._build_env(ev)
        elif t == "narrator":
            self._build_host(ev)
        elif t in ("speak", "act", "silence", "use_item", "ending_personal",
                   "player_input", "intent_change"):
            self._build_char(ev, colors, avatars)
        else:                      # goal_change / 其他细项
            self._build_slim(ev)

    def _build_env(self, ev):
        """环境变化：通栏细框、浅色文字（与角色大卡同宽），不带标签与图标。"""
        self._bg, self._border = C["surface2"], C["line"]
        bl = QHBoxLayout(self._box)
        bl.setContentsMargins(12, 7, 12, 7)
        bl.setSpacing(10)
        txt = QLabel(el(ev.get("content", "")))
        txt.setWordWrap(True)
        txt.setStyleSheet(f"color:{C['dim']}; font-size:18px;")
        bl.addWidget(txt, 1)

    def _build_host(self, ev):
        """主持人旁白（裁定 / 尾声）：独立居中窄条，细金边小字——
        不占用角色大卡那一列的通栏宽度，动作单一故体量也小。"""
        self.is_host = True
        self._bg, self._border = C["surface2"], C["primary"]
        bl = QHBoxLayout(self._box)
        bl.setContentsMargins(12, 6, 12, 6)
        bl.setSpacing(8)
        tag = QLabel("🎙")
        tag.setStyleSheet(f"font-size:14px;")
        bl.addWidget(tag)
        txt = QLabel(el(clean_narrator(ev.get("content", ""))))
        txt.setWordWrap(True)
        txt.setStyleSheet(
            f"color:{C['dim']}; font-size:15px; font-style:italic;")
        bl.addWidget(txt, 1)

    def _build_char(self, ev, colors, avatars):
        """第二类：角色动作 / 发言（同角色同回合的多条事件合并为一个回合大框）。
        左侧大头像 + 名字；右侧按实际时间顺序排列 💬 话语 / 🎭 行动 /
        🎯 意图 / 💭 内心的小框。"""
        evs = ev if isinstance(ev, list) else [ev]
        actor = evs[0].get("actor", "")
        ac = colors.get(actor, C["dim"])
        is_player = ac == C["primary"]
        self._bg, self._border = C["surface"], (C["primary"] if is_player else C["line"])
        bl = QHBoxLayout(self._box)
        bl.setContentsMargins(14, 10, 14, 10)
        bl.setSpacing(12)

        # 左：大头像 + 紧贴其下的名字（名字不画框）
        left = QVBoxLayout()
        left.setSpacing(2)
        self._ava = QFrame()
        self._ava.setFixedSize(72, 72)
        al = QVBoxLayout(self._ava)
        al.setContentsMargins(3, 3, 3, 3)
        al.addWidget(Avatar(actor, ac, 64, avatars.get(actor)),
                     0, Qt.AlignmentFlag.AlignCenter)
        left.addWidget(self._ava, 0, Qt.AlignmentFlag.AlignHCenter)
        name_lbl = QLabel(
            f"<span style='font-size:14px; font-weight:bold; color:{ac};'>"
            f"{el(actor)}</span>")
        name_lbl.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        name_lbl.setStyleSheet("background:transparent; border:none;")
        left.addWidget(name_lbl)
        bl.addLayout(left)

        # 右：按实际时间顺序排列的内容小框（emoji 即类型，不再画类型标签）
        self._right = right = QVBoxLayout()
        right.setSpacing(6)
        self._chip = None
        for e in evs:
            self._add_turn_frames(right, e)
        bl.addLayout(right, 1)

    def _add_turn_frames(self, right, ev):
        """一条行动事件 → 按实际内容追加小框：💬 话语 / 🎭 行动 / 🎯 意图 / 💭 内心。"""
        t = ev.get("type", "speak")
        content = (ev.get("content") or "").strip()
        inner = (ev.get("inner") or "").strip()
        if t == "silence":
            # 沉默归入 ⚡ 行动（设计文档 §12：每段必须是四类之一且以 emoji 开头）
            right.addWidget(self._action_lbl(
                content or "（沉默不语。）"))
        elif t == "intent_change":
            # 只显示「意图变更」标识与新意图；理由保留在数据里但不展示
            body = re.sub(r"^意图变更（[^）]*）：", "", content)
            body = body.split("｜")[0]                     # 丢掉「｜理由：…」
            new = body.split("→")[-1].strip() or body.strip()
            lb = QLabel(f"🎯 意图变更（{el(new)}）")
            lb.setWordWrap(True)
            lb.setStyleSheet(f"color:{EventCard.LIGHT}; font-size:18px;")
            right.addWidget(lb)
        elif t == "ending_personal":
            lb = QLabel(el(content))
            lb.setWordWrap(True)
            lb.setStyleSheet(f"color:{C['text']}; font-size:18px;")
            right.addWidget(lb)
        else:
            # speak / act / use_item / player_input：分段判定话语 / 动作；
            # 连续行动按原文换行合并为一个框（保留模型自己的断行，不再整段糊成一行）
            default = "action"
            if t in ("speak", "player_input") \
                    and not self.QUOTE_RE.search(content):
                default = "speech"   # 整段无引号：视为说话（补引号、保留标点）
            merged = []
            for kind, para in self._para_kinds(content, default):
                if kind == "action" and merged and merged[-1][0] == "action":
                    # 连续行动合并为一段连续文字，不留模型断行（顺序目标/动作一气呵成）
                    merged[-1] = ("action", merged[-1][1] + para)
                else:
                    merged.append((kind, para))
            for kind, para in merged:
                right.addWidget(self._speech_lbl(para) if kind == "speech"
                                else self._action_lbl(para))
        if inner:
            right.addWidget(self._inner_box(inner))

    LIGHT = "#B9BFd9"     # 目标 / 思考的浅色

    @classmethod
    def _ensure_quotes(cls, text):
        """话语段：统一用「」包裹（设计文档 §12 事件流格式）。"""
        t = eng.normalize_speech_marks(text.strip())
        if cls.QUOTE_RE.search(t):
            return t
        return f"「{t}」"

    @staticmethod
    def _speech_lbl(text):
        """话语段：💬 + 引号，正常颜色。"""
        lb = QLabel(f"💬 {el(EventCard._ensure_quotes(text))}")
        lb.setWordWrap(True)
        lb.setStyleSheet(
            f"color:{C['text']}; font-size:18px; font-family:{FONT_SERIF};")
        return lb

    @classmethod
    def _action_lbl(cls, text):
        """行动段：⚡ 正常颜色，保留原文标点（可读性优先）。"""
        lb = QLabel(f"⚡ {el(text)}")
        lb.setWordWrap(True)
        lb.setStyleSheet(f"color:{C['text']}; font-size:18px;")
        return lb

    @staticmethod
    def _inner_box(text):
        """思考：💡 浅色字体，虚线上隔开的暗色块。"""
        box = QFrame()
        box.setObjectName("innerBox")
        box.setStyleSheet(
            f"#innerBox {{ background:transparent; border:none;"
            f" border-top:1px dashed {C['line']}; }}")
        bl = QVBoxLayout(box)
        bl.setContentsMargins(2, 6, 2, 0)
        bl.setSpacing(3)
        lb = QLabel(f"💡（{el(text)}）")
        lb.setWordWrap(True)
        lb.setStyleSheet(
            f"color:{EventCard.LIGHT}; font-size:18px; font-family:{FONT_SERIF};")
        bl.addWidget(lb)
        return box

    def _build_slim(self, ev):
        """细项：目标等变更，小字一行。"""
        t = ev.get("type", "")
        if t == "goal_change":
            mark, color = "◎ 目标", C["primary"]
        else:
            mark, color = "·", C["dim"]
        bl = QHBoxLayout(self._box)
        bl.setContentsMargins(12, 3, 12, 3)
        bl.setSpacing(8)
        tag = QLabel(mark)
        tag.setStyleSheet(f"color:{color}; font-size:18px; font-weight:bold;")
        bl.addWidget(tag)
        txt = QLabel(el(ev.get("content", "")))
        txt.setWordWrap(True)
        txt.setStyleSheet(f"color:{C['dim']}; font-size:18px;")
        bl.addWidget(txt, 1)


def is_director_handoff(ev) -> bool:
    """「导演示意：轮到 X」这类选角旁白：不进入事件流显示。"""
    return ev.get("type") == "narrator" and "将话筒交给" in (ev.get("content") or "")


def export_script(events, chars, title, path) -> int:
    """导出纯文本剧集（与存档的区别：不含任何 JSON 结构，供人直接阅读）。
    保留每位角色的意图变更、内心想法、动作与话语；按回合分节、按角色分段。
    返回写入的事件条数。"""
    names = {c.get("name") for c in chars if c.get("name")}
    lines = [f"《{title}》",
             "桌上剧团 TALE · 剧集导出",
             f"导出时间：{datetime.now():%Y-%m-%d %H:%M}　"
             f"共 {max((e.get('round') or 0 for e in events if isinstance(e.get('round'), int)), default=0)} 回合"
             f"　{len(names)} 位角色", ""]
    cur_round = None
    n = 0
    for item in group_turn_events([e for e in events if not is_director_handoff(e)]):
        evs = item if isinstance(item, list) else [item]
        head = evs[0]
        rnd = head.get("round")
        if rnd != cur_round and isinstance(rnd, int):
            cur_round = rnd
            lines.append(f"──────── 第 {rnd} 回合 ────────")
        actor = head.get("actor", "")
        if actor in names:
            lines.append("")
            lines.append(f"【{actor}】")
        for ev in evs:
            t = ev.get("type", "")
            content = (ev.get("content") or "").strip()
            inner = (ev.get("inner") or "").strip()
            if not content and not inner:
                continue
            n += 1
            if actor not in names:            # 环境 / 旁白 / 主持人
                tag = "环境" if t == "env" else "主持人"
                if content:
                    lines.append(f"〔{tag}〕{content}")
                continue
            if t == "intent_change":
                body = re.sub(r"^意图变更（[^）]*）：", "", content)
                body = body.split("｜")[0]
                new = body.split("→")[-1].strip() or body.strip()
                lines.append(f"🎯 意图变更：{new}")
                continue
            if t == "ending_personal":
                lines.append(content)
                continue
            if t == "silence":
                body = content or "沉默不语"
                lines.append(f"⚡{body}")
            elif t in ("speak", "act", "use_item", "player_input"):
                for para in (eng.normalize_speech_marks(content).split("\n")
                             if content else []):
                    para = para.strip()
                    if not para:
                        continue
                    if re.match(r"^[「『“\"]", para):
                        lines.append(para)               # 话语：保留引号
                    elif para[0] in "（(":
                        lines.append(para)               # 舞台指示：保留原样
                    else:
                        lines.append(f"⚡{para}")        # 动作：⚡ 前缀（§12 格式）
            if inner:
                lines.append(f"💡（{inner}）")
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return n


def group_turn_events(events):
    """同角色同回合相邻的 speak / act / use_item / player_input / intent_change
    合并为一个「回合大框」（list）；其余事件原样单发（dict）。"""
    out = []
    cur = None
    for ev in events:
        if ev.get("type") in EventCard.MERGE_TYPES and not is_director_handoff(ev):
            if (cur and cur[0].get("actor") == ev.get("actor")
                    and cur[0].get("round") == ev.get("round")):
                cur.append(ev)
                continue
            cur = [ev]
            out.append(cur)
        else:
            cur = None
            out.append(ev)
    return [g[0] if len(g) == 1 else g for g in out]


def event_widget(ev, colors, avatars=None):
    return EventCard(ev, colors, avatars)


# ---------------------------------------------------------------- 角色面板
EXIT_LABELS = {"dead": ("已死亡", C["danger"]), "left": ("已离开", C["dim"])}


class RosterPanel(QFrame):
    """两版式角色卡：未高亮 = 头像 + 名字 + 是否 AI + 目前状态；
    高亮时才展开终极目标与当前意图。退场角色灰度 + 状态标记。
    高亮两色：金 = 当前回合角色；浅蓝 = 点选事件框联动。"""

    AVATAR_NORMAL = 92
    AVATAR_ACTIVE = 122
    TURN_COLOR = None              # 运行时取 C['accent']（金）
    SELECT_COLOR = "#9FB6E8"       # 点选联动：浅蓝

    def __init__(self, ch, intent, is_player, colors):
        super().__init__()
        self.ch_name = ch["name"]
        self.exit_state = ch.get("exit")
        if self.exit_state:
            ac = "#5E6890"
        else:
            ac = colors[ch["name"]]
        self.is_player = is_player and not self.exit_state
        self._base_border = C["primary"] if self.is_player else C["line"]
        self._base_width = 2 if self.is_player else 1
        self._focus = None         # None | "turn" | "select"
        self._current = False
        self._border(self._base_border, self._base_width)
        self._build(ch, intent, ac)
        if self.exit_state:
            eff = QGraphicsOpacityEffect(self)
            eff.setOpacity(0.62)
            self.setGraphicsEffect(eff)

    def _border(self, color, width):
        self.setObjectName("rosterPanel")
        # 选择器限定 objectName，防止 QFrame 规则级联到子 QLabel
        self.setStyleSheet(
            f"#rosterPanel {{ background:{C['surface']};"
            f" border:{width}px solid {color}; }}"
        )

    # ---- 对外状态：focus = 高亮方式；current = 是否是当前回合角色 ----
    def set_state(self, focus=None, current=False):
        self._focus = focus
        self._current = current
        self._render_state()

    def _render_state(self):
        active = self._focus is not None and not self.exit_state
        self.avatar.set_size(self.AVATAR_ACTIVE if active else self.AVATAR_NORMAL)
        # 高亮两色：点选浅蓝优先，其次当前回合金色
        if active:
            color = self.SELECT_COLOR if self._focus == "select" else C["accent"]
            self._border(color, 2)
        else:
            self._border(self._base_border, self._base_width)
        self._expanded.setVisible(active)
        self._status_render()

    def _status_render(self):
        """状态栏：当前活动 = 行动中；非活动 = 思考中；退场 = 已死亡 / 已离开。"""
        if self.exit_state:
            label, color = EXIT_LABELS.get(self.exit_state, ("已退场", C["dim"]))
        elif self._current:
            label, color = "行动中", C["accent"]
        else:
            label, color = "思考中", C["dim"]
        self.status_lbl.setText(
            f"<span style='color:{C['dim']}; font-size:12px;'>目前状态 · </span>"
            f"<span style='color:{color}; font-size:12px; font-weight:bold;'>"
            f"{el(label)}</span>")

    def _build(self, ch, intent, ac):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(4)

        top = QHBoxLayout()
        top.setSpacing(10)
        self.avatar = Avatar(ch["name"], ac, self.AVATAR_NORMAL,
                             pixmap_from_avatar(ch.get("avatar")))
        top.addWidget(self.avatar)
        mid = QVBoxLayout()
        mid.setSpacing(3)
        name_row = QHBoxLayout()
        name_row.setSpacing(8)
        name_lbl = QLabel(el(ch["name"]))
        name_lbl.setStyleSheet(
            f"color:{ac if self.is_player else C['text']}; font-size:15px; font-weight:bold;"
        )
        name_row.addWidget(name_lbl)
        name_row.addStretch(1)
        if self.exit_state:
            label, color = EXIT_LABELS.get(self.exit_state, ("已退场", C["dim"]))
            chip = QLabel(label)
            chip.setAlignment(Qt.AlignmentFlag.AlignCenter)
            chip.setStyleSheet(
                f"color:{color}; border:1px solid {color}; font-size:11.5px;"
                f" padding:1px 8px; border-radius:2px;"
            )
            name_row.addWidget(chip)
        else:
            tag = QLabel("玩家" if self.is_player else "AI")
            tag.setStyleSheet(f"color:#5E6890; font-size:12px;")
            name_row.addWidget(tag)
        mid.addLayout(name_row)

        self.status_lbl = QLabel()
        mid.addWidget(self.status_lbl)
        top.addLayout(mid, 1)
        lay.addLayout(top)

        # 高亮时才展开：终极目标 / 当前意图 / 位置 / 关系
        self._expanded = QFrame()
        self._expanded.setStyleSheet("background:transparent; border:none;")
        elay = QVBoxLayout(self._expanded)
        elay.setContentsMargins(0, 2, 0, 0)
        elay.setSpacing(6)

        goal = ch.get("ultimate_goal", "")
        g_status = ch.get("goal_status", "ongoing")
        g_mark = {"achieved": "（已达成）", "failed": "（已破灭）"}.get(g_status, "")
        goal_lbl = QLabel(
            f"<span style='color:{C['dim']}; font-size:11.5px; letter-spacing:2px;'>终极目标</span>"
            f"<br><span style='font-size:13px;'>"
            f"{el(goal) if goal else '（无明确目标）'}</span>"
            f"<span style='color:{C['dim']}; font-size:12px;'>{g_mark}</span>"
        )
        goal_lbl.setWordWrap(True)
        elay.addWidget(goal_lbl)

        if self.exit_state:
            intent = ""
        if intent:
            il = QLabel(
                f"<span style='color:{ac}; font-size:11.5px; letter-spacing:2px;'>当前意图</span>"
                f"<br><span style='font-size:13px;'>{el(intent)}</span>"
            )
            il.setWordWrap(True)
            elay.addWidget(il)

        loc = (ch.get("location") or "").strip()
        if loc:
            ll = QLabel(f"<span style='color:{C['dim']}; font-size:12px;'>位置 · "
                        f"{el(loc)}</span>")
            elay.addWidget(ll)

        atts = ch.get("attitudes") or {}
        if atts:
            k, v = next(iter(atts.items()))
            short = str(v)
            if len(short) > 18:
                short = short[:18] + "…"
            al = QLabel(
                f"<span style='color:{C['dim']}; font-size:12px;'>"
                f"对{el(k)} · {el(short)}</span>"
            )
            al.setWordWrap(True)
            elay.addWidget(al)
        self._expanded.setVisible(False)
        lay.addWidget(self._expanded)
        lay.addStretch(1)
        self._status_render()


# ---------------------------------------------------------------- 角色分页（顺序固定）
class RosterPages(QWidget):
    """每页 5 人；行动时自动翻到行动者所在页。"""

    def __init__(self, chars, intents, player, colors):
        super().__init__()
        self._panels = {}
        self._page_of = {}
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        self.stack = QStackedWidget()
        lay.addWidget(self.stack, 1)

        for pi in range(0, len(chars), PAGE_SIZE):
            page = QWidget()
            pl = QVBoxLayout(page)
            pl.setContentsMargins(0, 0, 0, 0)
            pl.setSpacing(10)
            for ch in chars[pi:pi + PAGE_SIZE]:
                panel = RosterPanel(ch, intents.get(ch["name"], ""),
                                    ch["name"] == player, colors)
                self._panels[ch["name"]] = panel
                self._page_of[ch["name"]] = self.stack.count()
                pl.addWidget(panel)
            pl.addStretch(1)
            self.stack.addWidget(page)

        npages = max(1, self.stack.count())
        pager = QHBoxLayout()
        pager.setSpacing(6)
        self.prev_btn = QPushButton("‹")
        self.next_btn = QPushButton("›")
        for b, delta in ((self.prev_btn, -1), (self.next_btn, 1)):
            b.setFixedSize(26, 24)
            b.clicked.connect(lambda _=False, d=delta: self._turn(d))
            pager.addWidget(b)
        self.dots = QLabel()
        self.dots.setStyleSheet(f"color:{C['dim']}; font-size:13px;")
        pager.addWidget(self.dots)
        pager.addStretch(1)
        if npages > 1:
            hint = QLabel("顺序固定 · 行动时自动翻页")
            hint.setStyleSheet(f"color:{C['dim']}; font-size:12px;")
            pager.addWidget(hint)
        lay.addLayout(pager)
        self._sync_dots()

    def _sync_dots(self):
        n = self.stack.count()
        cur = self.stack.currentIndex()
        dots = " ".join("●" if i == cur else "○" for i in range(n))
        self.dots.setText(f"{dots}　{cur + 1} / {n}")

    def _turn(self, delta):
        n = self.stack.count()
        self.stack.setCurrentIndex((self.stack.currentIndex() + delta) % n)
        self._sync_dots()

    def focus(self, name, kind="turn", current=None):
        """高亮某角色并翻页：kind = turn（金，当前回合）/ select（浅蓝，点选联动）。
        current = 当前回合角色名（默认 = name）；状态栏据此显示 行动中 / 思考中。"""
        panel = self._panels.get(name)
        if panel is None:
            return
        if current is None:
            current = name
        for n, p in self._panels.items():
            if n == name:
                p.set_state(kind, current=(n == current))
            else:
                p.set_state(None, current=(n == current))
        idx = self._page_of[name]
        if self.stack.currentIndex() != idx:
            self.stack.setCurrentIndex(idx)
        self._sync_dots()

    def clear_all(self):
        """无高亮目标：全部紧凑版式（保留 current 状态显示）。"""
        for n, p in self._panels.items():
            p.set_state(None, current=False)


# ---------------------------------------------------------------- 游玩屏
class GameScreen(QWidget):
    def __init__(self, data, back_to_launch, engine=None):
        super().__init__()
        self.data = data
        self.back_to_launch = back_to_launch
        self.engine = engine
        chars = data.get("characters", [])
        self.player = data.get("player") or (chars[0]["name"] if chars else "旁白")
        self.is_observer = (self.player == "玩家")
        self._finished = False
        self._sel_card = None          # 当前选中（高亮）的事件卡片
        self._current_actor = None     # 当前回合角色（无点选时角色栏金色高亮目标）
        self._auto_pause = False       # True = 因玩家开始输入而请求的暂停（发送后自动继续）
        self.max_round = data.get("max_round") or 200
        cur_round = int(data.get("round", 0) or 0)
        self._avatar_uri = {ch["name"]: ch.get("avatar", "") for ch in chars}
        self.colors = {}
        self.avatars = {}
        for ch in chars:
            self.colors[ch["name"]] = (
                C["primary"] if ch["name"] == self.player else C["accent"]
            )
            self.avatars[ch["name"]] = pixmap_from_avatar(ch.get("avatar"))
        if engine is not None:
            self.colors["玩家"] = C["primary"]

        self.intents = {}
        for ev in reversed(data.get("events", [])):
            if ev.get("type") == "intent_change" and ev.get("actor") not in self.intents:
                m = re.search(r"→\s*(.+?)(?:｜|$)", ev.get("content", ""))
                self.intents[ev["actor"]] = (m.group(1).strip() if m else "")

        root_lay = QVBoxLayout(self)
        root_lay.setContentsMargins(0, 0, 0, 0)
        root_lay.setSpacing(0)

        # 顶栏
        top = QHBoxLayout()
        top.setContentsMargins(24, 10, 24, 8)
        title = QLabel(f"「{el(str(data.get('title', '未命名')).split('_')[0])}」")
        title.setStyleSheet(f"font-family:{FONT_SERIF}; font-size:19px;")
        top.addWidget(title)
        dot = QLabel()
        dot.setFixedSize(8, 8)
        dot.setStyleSheet(f"background:{C['primary']}; border-radius:4px;")
        top.addWidget(dot)
        top.addSpacing(6)
        sub = QLabel("演绎中 · 本地对局")
        self.status_lbl = sub
        sub.setStyleSheet(f"color:{C['dim']}; font-size:13.5px;")
        top.addWidget(sub)
        top.addStretch(1)
        self.round_lbl = QLabel(
            f"第 {cur_round} 轮 <span style='color:{C['dim']}'>/ 目标 {self.max_round} 轮</span>")
        self.round_lbl.setStyleSheet("font-size:16px; font-weight:bold;")
        top.addWidget(self.round_lbl)
        top.addSpacing(18)
        top.addWidget(Chip(str(data.get("_cfg", {}).get("rating", "U12")), C["primary"]))
        top.addSpacing(12)
        total = data.get("tokens", {}).get("total", 0)
        self.tok_lbl = QLabel(f"{fmt_int(total)} tok")
        self.tok_lbl.setStyleSheet(f"color:{C['dim']}; font-size:13.5px;")
        top.addWidget(self.tok_lbl)
        top.addSpacing(16)
        self.pause_btn = QPushButton("⏸ 暂停")
        self.pause_btn.setFixedWidth(110)
        self.pause_btn.setStyleSheet(
            f"background:{C['primary']}; color:{C['ink']}; border:none;"
            f" font-weight:bold; padding:5px 14px;"
        )
        self.pause_btn.clicked.connect(self._toggle_pause)
        self.menu_btn = QPushButton("☰ 菜单")
        self.menu_btn.setStyleSheet(
            f"color:{C['primary']}; border:1px solid {C['primary']};"
            f" background:transparent; font-weight:bold; padding:5px 14px;"
        )
        self.menu_btn.clicked.connect(self._menu_clicked)
        if engine is not None:
            top.addWidget(self.pause_btn)
            top.addSpacing(8)
        top.addWidget(self.menu_btn)
        self._pause_pending = False
        self._engine_dead = False
        self._err_waiting = False
        self._replay_mode = engine is None
        root_lay.addLayout(top)

        self.prog = QProgressBar()
        self.prog.setRange(0, self.max_round)
        self.prog.setValue(cur_round)
        self.prog.setTextVisible(False)
        self.prog.setFixedHeight(3)
        root_lay.addWidget(self.prog)

        # 主体
        body = QHBoxLayout()
        body.setContentsMargins(24, 14, 24, 0)
        body.setSpacing(20)

        roster_w = QWidget()
        roster_w.setFixedWidth(300)
        roster = QVBoxLayout(roster_w)
        roster.setContentsMargins(0, 0, 0, 0)
        roster.setSpacing(10)
        n_exit = sum(1 for ch in chars if ch.get("exit"))
        header = QLabel(
            f"<span style='color:{C['dim']}; font-size:12.5px; letter-spacing:2px;'>"
            f"角色 · {len(chars)} 位</span>"
            + (f"<span style='color:{C['dim']}; font-size:12px;'>（顺序固定 · 每页 {PAGE_SIZE} 人）</span>"
               if len(chars) > PAGE_SIZE else "")
            + (f"<span style='color:{C['dim']}; font-size:12px;'>&emsp;已退场 {n_exit} 位</span>"
               if n_exit else "")
        )
        roster.addWidget(header)
        self.roster_header = header
        self._roster_lay = roster
        self._roster_chars = chars
        self.roster_pages = RosterPages(chars, self.intents, self.player, self.colors)
        roster.addWidget(self.roster_pages, 1)
        body.addWidget(roster_w)

        stage = QVBoxLayout()
        stage.setSpacing(8)
        st_head = QLabel(
            f"<span style='color:{C['dim']}; font-size:12.5px; letter-spacing:2px;'>舞台 · 事件流</span>"
            f"<span style='color:{C['dim']}; font-size:13px;'>&emsp;{'旁观中 · 环境' if self.is_observer else '扮演中：'}</span>"
            f"<span style='color:{C['accent']}; font-size:13px;'>{'' if self.is_observer else el(self.player)}</span>"
        )
        stage.addWidget(st_head)

        self.stream = QVBoxLayout()
        self.stream.setSpacing(10)
        self.stream.setContentsMargins(2, 2, 6, 2)
        stream_w = QWidget()
        stream_w.setLayout(self.stream)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setWidget(stream_w)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        stage.addWidget(self.scroll, 1)
        self._render_events(data.get("events", []))

        dock = QFrame()
        dock.setStyleSheet(
            f"QFrame {{ background:{C['surface2']}; border:1px solid {C['line']}; }}"
            f" QPushButton {{ background:transparent; border:none; color:{C['dim']};"
            f" padding:8px 14px; font-size:15px; }}"
            f" QPushButton:checked {{ background:{C['primary']}; color:{C['ink']}; font-weight:bold; }}"
            f" QPushButton[primary=\"true\"] {{ background:{C['primary']}; color:{C['ink']};"
            f" font-weight:bold; border:none; padding:8px 18px; }}"
            f" QLineEdit {{ background:{C['surface']}; border:1px solid {C['line']};"
            f" padding:9px 12px; font-size:15px; }}"
        )
        dl = QHBoxLayout(dock)
        dl.setContentsMargins(12, 10, 12, 10)
        dl.setSpacing(6)
        self.mode_btns = []
        for i, name in enumerate(("发言·行动", "环境")):
            b = QPushButton(name)
            b.setCheckable(True)
            b.setChecked(i == 0)
            b.clicked.connect(lambda _=False, idx=i: self._set_mode(idx))
            self.mode_btns.append(b)
            dl.addWidget(b)
        self.input = QLineEdit()
        self.input.returnPressed.connect(self._send)
        self.input.textChanged.connect(self._on_input_changed)
        dl.addWidget(self.input, 1)
        self.send_btn = QPushButton("插入")
        self.send_btn.setProperty("primary", True)
        self.send_btn.setFixedWidth(92)
        self.send_btn.clicked.connect(self._send)
        dl.addWidget(self.send_btn)
        # 旁观（仅作为环境）：发言·行动不可用，默认环境模式
        if self.is_observer:
            self.mode_btns[0].setEnabled(False)
            self.mode = "env"
            self._set_mode(1)
        else:
            self.mode = "speak"
            self._set_mode(0)
        stage.addWidget(dock)
        self.dock = dock
        if engine is None:          # 回放模式：无输入坞（不可互动）
            dock.setVisible(False)
        body.addLayout(stage, 1)
        root_lay.addLayout(body, 1)

        # 暂停覆盖层（回放模式下为纯浏览菜单）
        replay = engine is None
        ov = QFrame(self)
        ov.setStyleSheet("background:rgba(12,15,21,205);")
        ovl = QVBoxLayout(ov)
        ovl.addStretch(1)
        box = QFrame()
        box.setFixedWidth(460)
        box.setObjectName("ovBox")
        box.setStyleSheet(
            f"#ovBox {{ background:{C['surface']}; border:1px solid {C['line']}; }}"
        )
        bl = QVBoxLayout(box)
        bl.setContentsMargins(36, 30, 36, 30)
        bl.setSpacing(14)
        t = QLabel("菜单" if replay else "演绎已暂停")
        t.setStyleSheet("font-size:22px; font-weight:bold;")
        t.setAlignment(Qt.AlignmentFlag.AlignCenter)
        bl.addWidget(t)
        d = QLabel(
            "回放模式：本局为历史对局的事件流回放，不可互动。\n"
            " Space / Esc 可关闭本菜单。"
            if replay else
            "当前回合由 AI 走完后自动停住；\n"
            "也可点「继续演绎」取消暂停。\n"
            "你的发言或环境变动，将从下一轮开始插入。")
        d.setStyleSheet(f"color:{C['dim']}; font-size:14px;")
        d.setAlignment(Qt.AlignmentFlag.AlignCenter)
        bl.addWidget(d)
        btn_primary_qss = (
            f"QPushButton {{ background:{C['primary']}; color:{C['ink']};"
            f" border:none; font-weight:bold; padding:10px; font-size:16px; }}"
            f" QPushButton:hover {{ background:#EBC276; }}"
            f" QPushButton:pressed {{ background:#C99B45; }}"
            f" QPushButton:disabled {{ background:#2A3454; color:{C['dim']}; }}")
        btn_plain_qss = (
            f"QPushButton {{ background:{C['surface']}; color:{C['text']};"
            f" border:1px solid {C['line']}; padding:10px; font-size:16px; }}"
            f" QPushButton:hover {{ background:{C['surface2']}; }}"
            f" QPushButton:pressed {{ background:#232E52; }}")
        b1 = QPushButton("关闭" if replay else "继续演绎")
        b1.setStyleSheet(btn_primary_qss)
        b1.clicked.connect(self.hide_pause)
        bl.addWidget(b1)
        self.save_btn = QPushButton("保存本局（回合间隙快照）")
        self.save_btn.setStyleSheet(btn_primary_qss)
        self.save_btn.clicked.connect(self._save_game)
        self.save_btn.setVisible(engine is not None)
        bl.addWidget(self.save_btn)
        self.script_btn = QPushButton("导出剧集（纯文本）")
        self.script_btn.setStyleSheet(btn_plain_qss)
        self.script_btn.clicked.connect(self._export_script)
        bl.addWidget(self.script_btn)
        b2 = QPushButton("回主菜单")
        b2.setStyleSheet(btn_plain_qss)
        b2.clicked.connect(self.back_to_launch)
        bl.addWidget(b2)
        bl.addWidget(QLabel(
            f"<span style='color:{C['dim']}; font-size:13px;'>"
            f"{'Space / Esc 关闭菜单' if replay else 'Space / Esc 继续演绎'}</span>"
        ))
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(box)
        row.addStretch(1)
        ovl.addLayout(row)
        ovl.addStretch(1)
        ov.setGeometry(self.rect())
        ov.hide()
        self._ov = ov

        # 实时引擎对接
        if self.engine is not None:
            self.engine.new_events.connect(self._on_engine_events)
            self.engine.round_changed.connect(self._on_round)
            self.engine.player_prompt.connect(self._on_player_prompt)
            self.engine.player_timeout.connect(self._on_player_timeout)
            self.engine.review_rejected.connect(
                lambda reason: self.notify(
                    f"主持人判定：这个动作不能做" + (f"——{reason}" if reason else "。"),
                    danger=True))
            self.engine.thinking.connect(self._on_thinking)
            self.engine.paused.connect(self._on_paused)
            self.engine.finished.connect(self._on_finished)
            self.engine.error.connect(self._on_error)
            self.status_lbl.setText("演绎中 · 引擎对局")
            self.engine.start()

    # ---- 事件卡片 ----
    def _make_card(self, ev):
        if isinstance(ev, dict) and is_director_handoff(ev):   # 「导演示意：轮到 X」不显示
            return None
        card = event_widget(ev, self.colors, self.avatars)
        card.selected.connect(self._on_card_selected)
        if getattr(card, "is_host", False):
            # 主持人条：居中限宽，不占角色大卡通栏
            wrap = QWidget()
            h = QHBoxLayout(wrap)
            h.setContentsMargins(0, 0, 0, 0)
            h.setSpacing(0)
            h.addStretch(1)
            card.setMaximumWidth(640)
            h.addWidget(card)
            h.addStretch(1)
            wrap._card = card
            return wrap
        return card

    def _extend_last_card(self, ev):
        """同角色同回合的后续事件并入事件流末尾的回合大框。"""
        n = self.stream.count()
        if n < 2:
            return False
        w = self.stream.itemAt(n - 2).widget()
        w = getattr(w, "_card", w)          # 解包主持人条的外层居中容器
        return isinstance(w, EventCard) and \
            w.try_extend(ev, self.colors, self.avatars)

    def _last_stream_actor(self):
        for i in range(self.stream.count() - 1, -1, -1):
            w = self.stream.itemAt(i).widget()
            if isinstance(w, EventCard) and w.actor in self.colors:
                return w.actor
        return None

    def _on_card_selected(self, card):
        """点选事件框：角色栏高亮跟随选中的框（浅蓝）；
        点环境 / 旁白或取消点选时，回落到当前回合角色（金）。"""
        if card.actor not in self.colors:
            if self._sel_card is not None:
                self._sel_card.set_selected(False)
                self._sel_card = None
            self._sync_highlight()
            return
        if self._sel_card is card:
            card.set_selected(False)
            self._sel_card = None
            self._sync_highlight()
            return
        if self._sel_card is not None:
            self._sel_card.set_selected(False)
        self._sel_card = card
        card.set_selected(True)
        self._sync_highlight()

    def _sync_highlight(self):
        """高亮仲裁：有选中框 → 选中框角色（浅蓝）；否则 → 当前回合角色（金）。"""
        sel = self._sel_card.actor \
            if (self._sel_card is not None
                and self._sel_card.actor in self.colors) else None
        if sel:
            self.roster_pages.focus(sel, "select", current=self._current_actor)
        elif self._current_actor:
            self.roster_pages.focus(self._current_actor, "turn")
        else:
            self.roster_pages.clear_all()

    # ---- 引擎信号处理 ----
    def _on_engine_events(self, evs):
        for ev in evs:
            if not self._extend_last_card(ev):
                card = self._make_card(ev)
                if card is not None:
                    self.stream.insertWidget(self.stream.count() - 1, card)
        last_actor = next((e["actor"] for e in reversed(evs)
                           if e["actor"] in self.colors), None)
        if not self._finished:
            self.status_lbl.setText("演绎中 · 引擎对局")
        self._refresh_roster_state()
        if last_actor:
            self._current_actor = last_actor
        self._sync_highlight()

    def _on_thinking(self, name):
        if self._finished:
            return
        if name:
            self._current_actor = name
            self.status_lbl.setText(f"演绎中 · {name} 行动中…")
        else:
            self.status_lbl.setText("演绎中 · 主持人思考中…")
        self._sync_highlight()
        sb = self.scroll.verticalScrollBar()
        sb.setValue(sb.maximum())

    def _on_round(self, rnd, tokens):
        self.data["round"] = rnd
        self.round_lbl.setText(
            f"第 {rnd} 轮 <span style='color:{C['dim']}'>/ 目标 {self.max_round} 轮</span>")
        self.prog.setValue(rnd)
        self.tok_lbl.setText(f"{fmt_int(tokens.get('total', 0))} tok")

    def _on_player_prompt(self, name):
        self._current_actor = name
        self._sync_highlight()
        self.input.setPlaceholderText(
            f"轮到你了——以 {name} 的身份发言（留空点「暂时不动」= 本轮沉默）")
        self.input.setFocus()
        self._update_send_btn()
        # 等待玩家输入倒计时（0 = 不限时，只显示静态提示）
        secs = int(getattr(self.engine.cfg, "player_timeout", 0) or 0)
        self._pt_secs = secs
        if not hasattr(self, "_pt_timer"):
            self._pt_timer = QTimer(self)
            self._pt_timer.setInterval(1000)
            self._pt_timer.timeout.connect(self._pt_tick)
        if secs > 0:
            self._pt_timer.start()
        self._pt_tick()

    def _pt_tick(self):
        """每秒刷新一次等待提示；引擎已不在等玩家（已发送/超时/暂停）则停表。"""
        eng = self.engine
        if eng is None or not getattr(eng, "is_waiting_player", False) \
                or self._finished:
            self._pt_timer.stop()
            return
        left = getattr(self, "_pt_secs", 0)
        if left > 0:
            self._pt_secs = left - 1
            if self.input.hasFocus() or self.input.text():
                return            # 玩家正在输入时不打扰状态行
            self.status_lbl.setText(
                f"等待你的行动 · {self._current_actor} · {left}s 后自动沉默")
        else:
            self.status_lbl.setText(f"等待你的行动 · {self._current_actor}")

    def _on_player_timeout(self, name):
        self._pt_timer.stop()
        self.notify(f"{name} 超时未响应，已自动沉默，游戏继续。")
        self.status_lbl.setText("演绎中 · 引擎对局")
        self._update_send_btn()

    def _on_finished(self, reason, info):
        self._finished = True
        if hasattr(self, "_pt_timer"):
            self._pt_timer.stop()
        epi = (info.get("epilogue") or "").strip()
        if epi:
            self.stream.insertWidget(
                self.stream.count() - 1,
                self._make_card({"type": "narrator", "actor": "主持人", "round": "终",
                                 "content": f"【尾声】{epi}", "inner": ""}))
        self.status_lbl.setText(f"已落幕 · {reason}")
        self._refresh_roster_state()
        self._sync_highlight()
        sb = self.scroll.verticalScrollBar()
        sb.setValue(sb.maximum())
        self._show_end_overlay(reason, info)

    def _on_error(self, msg):
        """LLM 返回/连接异常：自动保存已做，游戏停在错误处置点——
        可更新模型设置后「重试继续」（不结束游戏），也可保存后回主菜单。"""
        self._engine_dead = False
        self._pause_pending = False
        self._err_waiting = True
        self.pause_btn.setEnabled(False)
        self.input.setEnabled(False)
        self.send_btn.setEnabled(False)
        self.mode_btns[0].setEnabled(False)
        self.mode_btns[1].setEnabled(False)
        self.status_lbl.setText("已出错暂停 · 处置后可重试继续")
        self._sync_highlight()
        old = getattr(self, "_err_ov", None)
        if old is not None:
            old.deleteLater()
        ov = QFrame(self)
        ov.setStyleSheet("background:rgba(12,15,21,215);")
        ovl = QVBoxLayout(ov)
        ovl.addStretch(1)
        box = QFrame()
        box.setFixedWidth(600)
        box.setObjectName("ovBox")
        box.setStyleSheet(
            f"#ovBox {{ background:{C['surface']}; border:1px solid {C['danger']}; }}")
        bl = QVBoxLayout(box)
        bl.setContentsMargins(36, 30, 36, 30)
        bl.setSpacing(12)
        t = QLabel("LLM 请求出错，已为你暂停本局")
        t.setStyleSheet(f"font-size:22px; font-weight:bold; color:{C['danger']};")
        t.setAlignment(Qt.AlignmentFlag.AlignCenter)
        bl.addWidget(t)
        d = QLabel(el(msg))
        d.setWordWrap(True)
        d.setStyleSheet(f"color:{C['text']}; font-size:14px;")
        bl.addWidget(d)
        hint = QLabel("游戏没有结束：可更新模型设置后直接重试继续；建议先保存本局。")
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color:{C['dim']}; font-size:13px;")
        bl.addWidget(hint)
        b_retry = QPushButton("重试继续")
        b_retry.setProperty("primary", True)
        b_retry.setStyleSheet(
            f"QPushButton {{ background:{C['primary']}; color:{C['ink']};"
            f" border:none; font-weight:bold; padding:10px; font-size:16px; }}")
        bl.addWidget(b_retry)
        b_settings = QPushButton("更新模型设置…")
        b_settings.setStyleSheet(
            f"QPushButton {{ background:{C['surface']}; color:{C['text']};"
            f" border:1px solid {C['line']}; padding:10px; font-size:16px; }}")
        bl.addWidget(b_settings)
        b_save = QPushButton("保存本局")
        b_save.setStyleSheet(
            f"QPushButton {{ background:{C['surface']}; color:{C['text']};"
            f" border:1px solid {C['line']}; padding:10px; font-size:16px; }}")
        bl.addWidget(b_save)
        b_menu = QPushButton("回主菜单")
        b_menu.setStyleSheet(
            f"QPushButton {{ background:{C['surface']}; color:{C['text']};"
            f" border:1px solid {C['line']}; padding:10px; font-size:16px; }}")
        bl.addWidget(b_menu)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(box)
        row.addStretch(1)
        ovl.addLayout(row)
        ovl.addStretch(1)
        ov.setGeometry(self.rect())
        ov.show()
        ov.raise_()
        self._err_ov = ov

        def _retry():
            if self.engine is None:
                return
            ov.deleteLater()
            self._err_ov = None
            self._err_waiting = False
            self.pause_btn.setEnabled(True)
            self.input.setEnabled(True)
            self.send_btn.setEnabled(True)
            self.mode_btns[0].setEnabled(True)
            self.mode_btns[1].setEnabled(True)
            self._update_send_btn()
            self.status_lbl.setText("演绎中 · 引擎对局")
            self.engine.resume()          # 引擎线程继续：本轮重新推理
        b_retry.clicked.connect(_retry)

        def _settings():
            dlg = SettingsDialog(self)
            if dlg.exec() and self.engine is not None:
                self.engine.apply_config(load_config())
                self.notify("模型设置已更新，点「重试继续」恢复演绎", ms=5000)
        b_settings.clicked.connect(_settings)
        b_save.clicked.connect(self._save_game)
        b_menu.clicked.connect(self.back_to_launch)

    def _export_script(self):
        """导出纯文本剧集（不含 JSON 结构，供人阅读）：意图 / 思考 / 动作 / 话语。"""
        events = self.data.get("events", [])
        if self.engine is not None:
            events = [EngineController._ev_gui(e) for e in self.engine.world.events]
        if not events:
            self.notify("还没有可导出的事件。", danger=True)
            return
        out_dir = APP_DIR / "剧集"
        out_dir.mkdir(exist_ok=True)
        title = re.sub(r"^save_|^session_", "", str(self.data.get("title", "未命名")))
        eng = self.engine
        if eng is not None:
            # 进行中的对局：一局一个剧集文件（与存档同一思路）
            path = getattr(eng, "_script_path", None)
            if path is None:
                base = ""
                sp = getattr(eng, "_save_path", None)   # 已保存过 → 剧集名跟随存档名
                if sp is not None:
                    base = re.sub(r"^save_|^session_", "", Path(sp).stem)
                if not base:
                    base = f"{datetime.now():%Y%m%d_%H%M%S}"   # 未保存过 → 首次导出时刻定名
                path = out_dir / f"剧集_{safe_filename(title)}_{base}.txt"
                eng._script_path = path
        else:
            # 回放模式：回放源文件名即对局标识，同名回放反复导出覆盖同一文件
            path = out_dir / f"剧集_{safe_filename(title)}.txt"
        existed = path.exists()
        try:
            n = export_script(events, self.data.get("characters", []),
                              str(self.data.get("title", "未命名对局")), path)
        except OSError as e:
            self.notify(f"导出失败：{e}", danger=True)
            return
        verb = "已覆盖导出" if existed else "剧集已导出"
        self.notify(f"{verb}（{n} 条事件）：{path}", ms=6000)

    def _show_end_overlay(self, reason, info):
        """落幕界面：结束原因 / 统计 / 保存游戏 / 回主菜单 / 留在本页。"""
        old = getattr(self, "_end_ov", None)
        if old is not None:
            old.deleteLater()
        tk, st = info.get("tokens", {}), info.get("stats", {})
        ov = QFrame(self)
        ov.setStyleSheet("background:rgba(12,15,21,205);")
        ovl = QVBoxLayout(ov)
        ovl.addStretch(1)
        box = QFrame()
        box.setFixedWidth(520)
        box.setObjectName("ovBox")
        box.setStyleSheet(
            f"#ovBox {{ background:{C['surface']}; border:1px solid {C['line']}; }}")
        bl = QVBoxLayout(box)
        bl.setContentsMargins(36, 30, 36, 30)
        bl.setSpacing(14)
        t = QLabel("本场落幕")
        t.setStyleSheet(f"font-size:22px; font-weight:bold; color:{C['accent']};")
        t.setAlignment(Qt.AlignmentFlag.AlignCenter)
        bl.addWidget(t)
        d = QLabel(
            f"结束原因：{reason}\n\n"
            f"Token 用量：prompt {fmt_int(tk.get('prompt', 0))} · "
            f"completion {fmt_int(tk.get('completion', 0))} · "
            f"合计 {fmt_int(tk.get('total', 0))}\n"
            f"LLM 调用 {st.get('calls', 0)} 次｜解析失败 {st.get('parse_fail', 0)}"
            f"（修复 {st.get('repair_ok', 0)}）｜危机介入 {st.get('crisis', 0)} 次\n\n"
            f"事件流已存档：\n{info.get('save', '（存档失败）')}")
        d.setStyleSheet(f"color:{C['text']}; font-size:14px;")
        d.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        d.setWordWrap(True)
        bl.addWidget(d)
        btn_primary_qss = (
            f"QPushButton {{ background:{C['primary']}; color:{C['ink']};"
            f" border:none; font-weight:bold; padding:10px; font-size:16px; }}"
            f" QPushButton:hover {{ background:#EBC276; }}"
            f" QPushButton:pressed {{ background:#C99B45; }}")
        btn_plain_qss = (
            f"QPushButton {{ background:{C['surface']}; color:{C['text']};"
            f" border:1px solid {C['line']}; padding:10px; font-size:16px; }}"
            f" QPushButton:hover {{ background:{C['surface2']}; }}")
        b_save = QPushButton("保存游戏（可载入续玩 / 回放）")
        b_save.setStyleSheet(btn_primary_qss)
        b_save.clicked.connect(self._save_game)
        bl.addWidget(b_save)
        b_script = QPushButton("导出剧集（纯文本阅读版）")
        b_script.setStyleSheet(btn_primary_qss)
        b_script.clicked.connect(self._export_script)
        bl.addWidget(b_script)
        b_menu = QPushButton("回主菜单")
        b_menu.setStyleSheet(btn_plain_qss)
        b_menu.clicked.connect(self.back_to_launch)
        bl.addWidget(b_menu)
        b_stay = QPushButton("留在本页（可上下滚动回顾整场）")
        b_stay.setStyleSheet(btn_plain_qss)
        b_stay.clicked.connect(ov.hide)
        bl.addWidget(b_stay)
        bl.addWidget(QLabel(
            f"<span style='color:{C['dim']}; font-size:13px;'>"
            "已落幕的对局保存后可在「载入存档」中回看终局；"
            "想中途续玩请在演绎中用暂停菜单保存。</span>"))
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(box)
        row.addStretch(1)
        ovl.addLayout(row)
        ovl.addStretch(1)
        ov.setGeometry(self.rect())
        self._end_ov = ov
        ov.show()
        ov.raise_()

    def _refresh_roster_state(self):
        """按引擎世界状态重建角色栏（意图 / 目标状态 / 退场 / 位置）。"""
        world = getattr(self.engine, "world", None)
        if world is None:
            return
        chars = [{
            "name": c.name, "location": c.location,
            "ultimate_goal": c.ultimate_goal, "goal_status": c.goal_status,
            "attitudes": dict(c.attitudes),
            "avatar": self._avatar_uri.get(c.name, ""),
            "exit": "left" if c.exited else None,
        } for c in world.characters.values()]
        self.intents = {c["name"]: w.current_intent
                        for c, w in zip(chars, world.characters.values())}
        new_pages = RosterPages(chars, self.intents, self.player, self.colors)
        self._roster_lay.replaceWidget(self.roster_pages, new_pages)
        self.roster_pages.deleteLater()
        self.roster_pages = new_pages
        self._roster_chars = chars
        n_exit = sum(1 for c in chars if c.get("exit"))
        self.roster_header.setText(
            f"<span style='color:{C['dim']}; font-size:12.5px; letter-spacing:2px;'>"
            f"角色 · {len(chars)} 位</span>"
            + (f"<span style='color:{C['dim']}; font-size:12px;'>（顺序固定 · 每页 {PAGE_SIZE} 人）</span>"
               if len(chars) > PAGE_SIZE else "")
            + (f"<span style='color:{C['dim']}; font-size:12px;'>&emsp;已退场 {n_exit} 位</span>"
               if n_exit else ""))

    # ---- 暂停：独立的全局暂停/继续按钮；菜单由「☰ 菜单」单独弹出 ----
    def _toggle_pause(self):
        if self.engine is None or self._engine_dead or self._err_waiting:
            return
        if self.engine.is_pause_waiting:
            self._auto_pause = False      # 手动恢复
            self.engine.resume()
        elif self._pause_pending:
            self.engine.cancel_pause()
            self._pause_pending = False
            self._auto_pause = False
            self.pause_btn.setText("⏸ 暂停")
            self.status_lbl.setText("演绎中 · 引擎对局")
        else:
            self.engine.request_pause()
            self._pause_pending = True
            self._auto_pause = False      # 手动暂停（发送后不自动继续）
            self.pause_btn.setText("⏸ 暂停中…")
            self.status_lbl.setText("暂停中 · 正在完成当前回合…")

    def _menu_clicked(self):
        if self.engine is not None and not self._engine_dead \
                and not self._err_waiting \
                and not self.engine.is_pause_waiting and not self._pause_pending:
            self.engine.request_pause()
            self._pause_pending = True
            self._auto_pause = False      # 手动暂停（发送后不自动继续）
            self.status_lbl.setText("暂停中 · 正在完成当前回合…")
        self.show_pause()

    def _on_paused(self, on):
        """引擎真正停住 / 恢复：同步全局暂停按钮与状态栏（不自动弹菜单）。"""
        self._pause_pending = False
        self.pause_btn.setText("▶ 继续" if on else "⏸ 暂停")
        if on:
            self.status_lbl.setText("已暂停 · 点「▶ 继续」恢复演绎")
        elif not self._finished and not self._engine_dead:
            self.status_lbl.setText("演绎中 · 引擎对局")

    def _save_game(self):
        if self.engine is None:
            return
        try:
            p = self.engine.save_now()
        except Exception as e:
            self.notify(f"保存失败：{e}", danger=True)
            return
        self.notify(f"已保存（再次保存覆盖同一文件）：{p}")

    # ---- 窗内通知（非模态，不阻塞移动窗口）----
    def notify(self, text, danger=False, ms=4200):
        """本窗口内浮出提示，几秒后自动消失；不弹独立对话框。"""
        old = getattr(self, "_toast", None)
        if old is not None:
            self._toast = None
            try:
                old.deleteLater()     # 旧提示可能已被定时器销毁（C++ 对象失效）
            except RuntimeError:
                pass
        toast = QFrame(self)
        toast.setObjectName("toast")
        toast.setStyleSheet(
            f"#toast {{ background:{C['surface']};"
            f" border:1px solid {C['danger'] if danger else C['line']}; }}")
        tl = QHBoxLayout(toast)
        tl.setContentsMargins(14, 8, 14, 8)
        lbl = QLabel(el(text))
        lbl.setWordWrap(True)
        lbl.setStyleSheet(
            f"color:{C['danger'] if danger else C['text']}; font-size:14px;"
            f" background:transparent;")
        tl.addWidget(lbl)
        toast.adjustSize()
        toast.move(24, self.height() - toast.height() - 70)
        toast.show()
        toast.raise_()
        self._toast = toast
        QTimer.singleShot(ms, toast.deleteLater)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._ov.setGeometry(self.rect())
        end = getattr(self, "_end_ov", None)
        if end is not None:
            end.setGeometry(self.rect())

    def _render_events(self, events):
        for item in group_turn_events(events):
            card = self._make_card(item)
            if card is not None:
                self.stream.addWidget(card)
        self.stream.addStretch(1)
        last_actor = next(
            (e.get("actor") for e in reversed(events)
             if e.get("actor") in self.colors), None)
        if last_actor:
            self._current_actor = last_actor
        self._sync_highlight()
        QApplication.processEvents()
        sb = self.scroll.verticalScrollBar()
        sb.setValue(sb.maximum())

    def _set_mode(self, idx):
        for i, b in enumerate(self.mode_btns):
            b.setChecked(i == idx)
        self.mode = ("play", "env")[idx]
        if self.is_observer:
            hint = {"play": "以旁观者身份插入发言或行动……（角色们下一轮会感知）",
                    "env": "描述一处环境变动……"}[self.mode]
        else:
            hint = {"play": f"以 {self.player} 的身份发言或行动……（Enter 或按钮送出）",
                    "env": "描述一处环境变动……（Enter 或按钮送出）"}[self.mode]
        self.input.setPlaceholderText(hint)
        self._update_send_btn()

    def _update_send_btn(self):
        """玩家回合：空输入 → 「暂时不动」（点击=本轮沉默）；有输入 → 「发送」。"""
        if self.engine is not None and self.engine.is_waiting_player:
            self.send_btn.setText("发送" if self.input.text().strip() else "暂时不动")
        else:
            self.send_btn.setText("插入")

    # ---- 输入即暂停：玩家开始输入 → 当前回合走完自动暂停；发送后自动继续 ----
    def _on_input_changed(self, text):
        if self.engine is None or self._engine_dead or self._finished \
                or self._err_waiting or self.engine.is_waiting_player:
            self._update_send_btn()
            return
        if text.strip():
            if not self.engine.is_pause_waiting and not self._pause_pending:
                # 开始输入：请求暂停，等当前角色走完本回合
                self.engine.request_pause()
                self._pause_pending = True
                self._auto_pause = True
                self.pause_btn.setText("⏸ 暂停中…")
                self.status_lbl.setText("输入中 · 当前回合走完后暂停")
        elif self._pause_pending and self._auto_pause \
                and not self.engine.is_pause_waiting:
            # 输入全部撤回且暂停尚未生效：撤销本次自动暂停
            self.engine.cancel_pause()
            self._pause_pending = False
            self._auto_pause = False
            self.pause_btn.setText("⏸ 暂停")
            self.status_lbl.setText("演绎中 · 引擎对局")
        self._update_send_btn()

    def _send(self):
        text = self.input.text().strip()
        if self.engine is not None:
            if self._engine_dead or self._err_waiting:
                return
            if not text and not self.engine.is_waiting_player:
                return
            interjected = False
            if self.mode == "env":
                self.engine.insert_env(text)
                interjected = True
            elif self.engine.is_waiting_player:
                self.engine.submit_player(text)     # 轮到玩家：空 = 本轮沉默
                self._set_mode(("play", "env").index(self.mode))
                if hasattr(self, "_pt_timer"):
                    self._pt_timer.stop()
            else:
                self.engine.insert_player_input(text)
                interjected = True
            if interjected:
                # 发送后自动继续：已停住 → 恢复演绎；暂停未生效 → 撤销
                was_auto = self._auto_pause
                if self.engine.is_pause_waiting:
                    if was_auto:
                        self.engine.resume()
                        self.status_lbl.setText("演绎中 · 引擎对局")
                elif self._pause_pending and was_auto:
                    self.engine.cancel_pause()
                    self._pause_pending = False
                    self.pause_btn.setText("⏸ 暂停")
                    self.status_lbl.setText("演绎中 · 引擎对局")
                self._auto_pause = False
            self.input.clear()
            self._update_send_btn()
            sb = self.scroll.verticalScrollBar()
            sb.setValue(sb.maximum())
            return
        if not text:
            return
        if self.mode == "env":
            ev = {"type": "env", "actor": "导演", "round": "—", "content": f"（玩家）{text}"}
        else:
            ev = {"type": "speak", "actor": self.player, "round": "你",
                  "content": text, "inner": ""}
        self.stream.insertWidget(self.stream.count() - 1, self._make_card(ev))
        self.input.clear()
        self._current_actor = self.player
        self._sync_highlight()
        sb = self.scroll.verticalScrollBar()
        sb.setValue(sb.maximum())

    def show_pause(self):
        self._ov.setVisible(True)
        self._ov.raise_()

    def hide_pause(self):
        self._ov.setVisible(False)
        if self.engine is None:
            return
        if self.engine.is_pause_waiting:
            self.engine.resume()          # 已停住 → 恢复演绎
        else:
            self.engine.cancel_pause()    # 还在跑 → 撤销本次暂停
        self.status_lbl.setText("演绎中 · 引擎对局")

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key.Key_Escape, Qt.Key.Key_Space) and self._ov.isVisible():
            self.hide_pause()
        else:
            super().keyPressEvent(e)


# ================================================================ 设置向导
class StepLabel(QLabel):
    """可点击的步骤标签。"""
    clicked = Signal(int)

    def __init__(self, idx):
        super().__init__()
        self._idx = idx
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self._idx)
        super().mousePressEvent(e)


class StepBar(QWidget):
    STEPS = ("模型服务", "载入模组", "角色卡", "场景规则", "确认开演")
    jump = Signal(int)                 # 点击某一步 → 直接跳转

    def __init__(self):
        super().__init__()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        self._labels = []
        for i, s in enumerate(self.STEPS):
            lbl = StepLabel(i)
            lbl.clicked.connect(self.jump.emit)
            lay.addWidget(lbl)
            self._labels.append(lbl)
            if i < len(self.STEPS) - 1:
                sep = QLabel("→")
                sep.setStyleSheet(f"color:{C['line']};")
                lay.addWidget(sep)
        lay.addStretch(1)
        self.set_step(0)

    def set_step(self, cur):
        for i, lbl in enumerate(self._labels):
            if i < cur:
                lbl.setText(f"✓ · {self.STEPS[i]}")
                lbl.setStyleSheet(f"color:{C['dim']}; font-size:15px;")
            elif i == cur:
                lbl.setText(f"{i + 1} · {self.STEPS[i]}")
                lbl.setStyleSheet(f"color:{C['primary']}; font-size:15px; font-weight:bold;")
            else:
                lbl.setText(f"{i + 1} · {self.STEPS[i]}")
                lbl.setStyleSheet(f"color:#5E6890; font-size:15px;")


class ModelServicePage(QWidget):
    def __init__(self, cfg):
        super().__init__()
        self.cfg = cfg
        lay = QVBoxLayout(self)
        lay.setContentsMargins(40, 24, 40, 24)
        lay.setSpacing(14)
        title = QLabel("模型服务")
        title.setStyleSheet("font-size:22px; font-weight:bold;")
        lay.addWidget(title)
        cap = QLabel("所有 LLM 请求都发往这里 —— 本地 vLLM 或任意 OpenAI 兼容服务。设置自动保存。")
        cap.setStyleSheet(f"color:{C['dim']}; font-size:14px;")
        lay.addWidget(cap)

        form = QVBoxLayout()
        form.setSpacing(10)
        self.edits = {}
        fields = (
            ("base_url", "服务地址", "http://127.0.0.1:11434/v1"),
            ("api_key", "API Key（本地可留空）", "sk-…"),
            ("main_model", "主模型", "Qwen3.8-27B"),
            ("aux_model", "辅助模型（摘要 · 审查，可留空 = 同主模型）", ""),
        )
        for key, label, ph in fields:
            form.addWidget(self._labeled(label, key, ph))
        lay.addLayout(form)

        row = QHBoxLayout()
        row.setSpacing(10)
        temp_lbl = QLabel("温度")
        temp_lbl.setStyleSheet(f"color:{C['dim']}; font-size:14px;")
        row.addWidget(temp_lbl)
        self.temp = QDoubleSpinBox()
        self.temp.setRange(0.0, 2.0)
        self.temp.setSingleStep(0.05)
        self.temp.setValue(float(cfg.get("temperature", 0.8)))
        self.temp.setFixedWidth(90)
        row.addWidget(self.temp)
        self.structured = QCheckBox("结构化输出（JSON Schema）")
        self.structured.setChecked(bool(cfg.get("structured", True)))
        row.addWidget(self.structured)
        self.thinking = QCheckBox("思考模式（思维链，Qwen 系模型）")
        self.thinking.setChecked(bool(cfg.get("thinking", True)))
        row.addWidget(self.thinking)
        row.addStretch(1)
        lay.addLayout(row)

        test_row = QHBoxLayout()
        self.test_btn = QPushButton("连接测试")
        self.test_btn.setFixedWidth(120)
        self.test_btn.clicked.connect(self._test)
        test_row.addWidget(self.test_btn)
        self.test_result = QLabel("尚未测试")
        self.test_result.setStyleSheet(f"color:{C['dim']}; font-size:14px;")
        test_row.addWidget(self.test_result, 1)
        lay.addLayout(test_row)
        lay.addStretch(1)

    def _labeled(self, label, key, placeholder):
        box = QVBoxLayout()
        box.setSpacing(4)
        lbl = QLabel(label)
        lbl.setStyleSheet(f"color:{C['dim']}; font-size:13.5px;")
        box.addWidget(lbl)
        ed = QLineEdit(str(self.cfg.get(key, "")))
        ed.setPlaceholderText(placeholder)
        box.addWidget(ed)
        self.edits[key] = ed
        w = QWidget()
        w.setLayout(box)
        return w

    def _test(self):
        self.collect()
        self.test_btn.setEnabled(False)
        self.test_result.setStyleSheet(f"color:{C['dim']}; font-size:14px;")
        self.test_result.setText("测试中……")
        self._worker = Worker(test_connection, dict(self.cfg))
        self._worker.ok.connect(self._test_ok)
        self._worker.fail.connect(self._test_fail)
        self._worker.start()

    def _test_ok(self, res):
        ms, models = res
        self.test_btn.setEnabled(True)
        hit = "（主模型在列）" if self.cfg["main_model"] in models else \
              f"（未找到 {self.cfg['main_model']}，可用：{', '.join(models[:3])}{'…' if len(models) > 3 else ''}）"
        self.test_result.setStyleSheet(f"color:{C['ok'] if hasattr(C, 'ok') else '#7FB894'}; font-size:14px;")
        self.test_result.setText(f"已连接 · {ms:.0f} ms · 可用模型 {len(models)} 个{hit}")

    def _test_fail(self, err):
        self.test_btn.setEnabled(True)
        self.test_result.setStyleSheet(f"color:{C['danger']}; font-size:14px;")
        self.test_result.setText(f"连接失败：{err}")

    def collect(self):
        for k, ed in self.edits.items():
            self.cfg[k] = ed.text().strip()
        self.cfg["temperature"] = round(self.temp.value(), 2)
        self.cfg["structured"] = self.structured.isChecked()
        self.cfg["thinking"] = self.thinking.isChecked()
        return self.cfg

    def reload(self, cfg):
        """用最新配置刷新界面（首页「设置」保存后重进向导时调用）。"""
        self.cfg = cfg
        for k, ed in self.edits.items():
            ed.setText(str(cfg.get(k, "")))
        self.temp.setValue(float(cfg.get("temperature", 0.8)))
        self.structured.setChecked(bool(cfg.get("structured", True)))
        self.thinking.setChecked(bool(cfg.get("thinking", True)))
        self.test_result.setText("尚未测试")
        self.test_result.setStyleSheet(f"color:{C['dim']}; font-size:14px;")


RATING_CHOICES = ("全年龄", "U12", "U18")


class SceneRulesPage(QWidget):
    def __init__(self, cfg, wizard=None):
        super().__init__()
        self.cfg = cfg
        self.wizard = wizard     # 场景导出需带上角色阵容，导入需回写角色卡
        # 整页滚动：窗口矮 / 内容高时上下滚，输入控件只设最小高度不设固定压缩
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        content = QWidget()
        self.scroll.setWidget(content)
        outer.addWidget(self.scroll)
        lay = QVBoxLayout(content)
        lay.setContentsMargins(40, 24, 40, 24)
        lay.setSpacing(14)
        title = QLabel("场景规则")
        title.setStyleSheet("font-size:22px; font-weight:bold;")
        lay.addWidget(title)

        t_lbl = QLabel("剧名")
        t_lbl.setStyleSheet(f"color:{C['dim']}; font-size:13.5px;")
        lay.addWidget(t_lbl)
        self.title = QLineEdit(cfg.get("title", ""))
        self.title.setPlaceholderText("例如：雨夜小馆")
        lay.addWidget(self.title)

        s_lbl = QLabel("场景描述（开局时由导演宣读）")
        s_lbl.setStyleSheet(f"color:{C['dim']}; font-size:13.5px;")
        lay.addWidget(s_lbl)
        self.scenario = QPlainTextEdit(cfg.get("scenario", ""))
        self.scenario.setPlaceholderText(
            "例如：凛冬，大雪封山。山神庙改了客栈，名「听雪居」。传闻庙后的枯井里沉着前朝赈灾银锭……")
        # 固定为 3 行高度，超出内容在框内滚动（页面整体仍可滚动）
        fm = self.scenario.fontMetrics()
        doc_margin = self.scenario.document().documentMargin()
        frame = self.scenario.frameWidth()
        self.scenario.setFixedHeight(int(fm.lineSpacing() * 3 + doc_margin * 2 + frame * 2 + 4))
        lay.addWidget(self.scenario)

        r_lbl = QLabel("内容分级")
        r_lbl.setStyleSheet(f"color:{C['dim']}; font-size:13.5px;")
        lay.addWidget(r_lbl)
        rate_row = QHBoxLayout()
        rate_row.setSpacing(8)
        self.rating_group = QButtonGroup(self)
        self.rating_btns = {}
        for r in RATING_CHOICES:
            b = QPushButton(r)
            b.setCheckable(True)
            b.setProperty("pill", True)
            self.rating_group.addButton(b)
            self.rating_btns[r] = b
            rate_row.addWidget(b)
        cur = cfg.get("rating", "U12")
        if cur not in self.rating_btns:
            cur = "U12"
        self.rating_btns[cur].setChecked(True)
        rate_row.addStretch(1)
        lay.addLayout(rate_row)

        pr_lbl = QLabel("玩家动作审查（仅当玩家扮演角色时生效）")
        pr_lbl.setStyleSheet(f"color:{C['dim']}; font-size:13.5px;")
        lay.addWidget(pr_lbl)
        pr_row = QHBoxLayout()
        pr_row.setSpacing(8)
        self.review_group = QButtonGroup(self)
        self.review_btns = {}
        for lv, desc in (("1", "一档 · 严格（只许人设与已有道具内的动作）"),
                         ("2", "二档 · 常理（世界观允许即可，超常理才禁）"),
                         ("3", "三档 · 无限制")):
            b = QPushButton(desc)
            b.setCheckable(True)
            b.setProperty("pill", True)
            b.setProperty("review_level", lv)
            self.review_group.addButton(b)
            self.review_btns[lv] = b
            pr_row.addWidget(b)
        cur = str(cfg.get("player_review", 2))
        if cur not in self.review_btns:
            cur = "2"
        self.review_btns[cur].setChecked(True)
        pr_row.addStretch(1)
        lay.addLayout(pr_row)

        pt_lbl = QLabel("玩家回合等待（秒，0 = 不限时一直等；超时自动「没有说话，也没有动作」继续推演）")
        pt_lbl.setStyleSheet(f"color:{C['dim']}; font-size:13.5px;")
        lay.addWidget(pt_lbl)
        self.player_timeout_spin = QSpinBox()
        self.player_timeout_spin.setRange(0, 600)
        self.player_timeout_spin.setSuffix(" 秒")
        self.player_timeout_spin.setValue(int(cfg.get("player_timeout", 30)))
        # 滚轮不直接调节：必须先用鼠标点选（获得焦点）后滚轮才生效，避免页面滚动时误改
        self.player_timeout_spin.installEventFilter(self)
        lay.addWidget(self.player_timeout_spin)

        z_lbl = QLabel("场景分区")
        z_lbl.setStyleSheet(f"color:{C['dim']}; font-size:13.5px;")
        lay.addWidget(z_lbl)
        zone_row = QHBoxLayout()
        self.zone_edit = QLineEdit()
        self.zone_edit.setPlaceholderText("添加分区，如：大堂")
        zone_row.addWidget(self.zone_edit, 1)
        add_zone = QPushButton("添加")
        add_zone.setFixedWidth(70)
        add_zone.clicked.connect(self._add_zone)
        zone_row.addWidget(add_zone)
        lay.addLayout(zone_row)
        self.zone_chips = QHBoxLayout()
        self.zone_chips.setSpacing(6)
        lay.addLayout(self.zone_chips)
        self._zones = list(cfg.get("zones", []))
        self._refresh_zones()

        num_grid = QGridLayout()
        num_grid.setHorizontalSpacing(20)
        num_grid.setVerticalSpacing(6)
        self.spins = {}
        self._round_lbls = {}
        for col, (key, label, lo, hi, old_key, dft) in enumerate((
            ("max_rounds", "目标轮数", 10, 1000, None, 200),
            ("stagnation_pct", "停滞阈值", 2, 50, "stagnation", 12),
            ("pressure_pct", "压力间隔", 5, 100, "pressure", 25),
            ("heartbeat_pct", "心跳间隔", 1, 25, "heartbeat", 4),
        )):
            lbl = QLabel(label)
            lbl.setStyleSheet(f"color:{C['dim']}; font-size:13.5px;")
            num_grid.addWidget(lbl, 0, col)   # 标签同一行 → 高度一致
            sp = QSpinBox()
            sp.setRange(lo, hi)
            sp.setValue(int(cfg.get(key)) if cfg.get(key) else
                        (cfg_pct(cfg, key, old_key, dft) if old_key else dft))
            if old_key:
                sp.setSuffix(" %")
            sp.setFixedWidth(110)      # 四个调节框统一固定宽度（与目标轮数一致）
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(8)
            row.addWidget(sp)
            if key and key.endswith("_pct"):
                conv = QLabel("≈ 每 – 轮")
                conv.setStyleSheet(f"color:{C['primary']}; font-size:12px;")
                conv.setWordWrap(True)
                # 心跳说明最长，宽度加倍，保证两行内显示完
                conv.setFixedWidth(320 if key == "heartbeat_pct" else 140)
                row.addWidget(conv)
                self._round_lbls[key] = conv
            row.addStretch(1)
            rw = QWidget()
            rw.setLayout(row)
            num_grid.addWidget(rw, 1, col)    # 调节行同一行 → 高度一致
            self.spins[key] = sp
        num_grid.setColumnStretch(4, 1)
        lay.addLayout(num_grid)

        # 折算轮数标签：随百分数 / 目标轮数实时刷新（心跳另受在场人数约束）
        self._upd_round_lbls()

        def _upd(_v=None):
            self._upd_round_lbls()

        self.spins["max_rounds"].valueChanged.connect(_upd)
        for k in ("stagnation_pct", "pressure_pct", "heartbeat_pct"):
            self.spins[k].valueChanged.connect(_upd)

        # 联动逻辑：改目标轮数 → 三项重置为推荐百分数（除非该项被手动设置过）。
        # 百分数本身不随局长变化，这里的「联动」= 恢复推荐值。
        self._linking = False
        self._auto_spin = {k: True for k in ("stagnation_pct", "pressure_pct", "heartbeat_pct")}

        def _mark_manual(key):
            def _f(value):
                if not self._linking:
                    self._auto_spin[key] = False
            return _f

        def _link(value):
            if self._linking:
                return
            self._linking = True
            try:
                for k, v in adaptive_rules().items():
                    if self._auto_spin.get(k):
                        self.spins[k].setValue(v)
            finally:
                self._linking = False

        self.spins["max_rounds"].valueChanged.connect(_link)
        for k in ("stagnation_pct", "pressure_pct", "heartbeat_pct"):
            self.spins[k].valueChanged.connect(_mark_manual(k))

        tip = QLabel(
            "<b>参数说明</b>（三个节奏参数按<b>目标轮数的百分数</b>设置，轮数随局长自动折算；"
            "改目标轮数时三项重置为推荐值，手动设置过的项保持不动）<br>"
            "· <b>目标轮数</b>：一场演绎的预期局长（软上限）。达到 <b>90%</b> 时进入终幕——"
            "导演每轮推动角色做出收束性关键抉择，或由导演判定落幕，故事落幕点落在目标附近；"
            "硬上限 = 目标 + 20%（最多 +30 轮），保险，正常不会到。调大 = 剧情更长，"
            "token 消耗与存档体积相应增加。<br>"
            "· <b>停滞阈值</b>：连续 N 轮无人开口 / 行动时，导演强制抛出危机事件推动剧情；"
            "达到 2 倍阈值仍无人响应，判定「自然停滞」直接落幕。它管的是整个场面冷没冷，"
            "与下面的进展压力是两回事。推荐 12%。<br>"
            "· <b>压力间隔</b>：连续 N 轮没有实质剧情进展（无目标变更 / 个人结局 / 玩家插入 /"
            " 时间流逝）时，导演对最相关的角色施压——逼其摊牌、做出打破现状的关键行动，"
            "或判定无法推进直接落幕。意图变更算半速累计（平时）/ 全速（终幕）。"
            "没有设全局目标的局同样生效。推荐 25%——终幕期间触发后只回四分之一档，"
            "导演会越来越急着收场。<br>"
            "· <b>心跳间隔</b>：每隔 N 轮，所有未上场的角色在<b>一次合并调用</b>里做「内心心跳」——"
            "更新心境与对局势的判断（成本与人数无关）。推荐 4%，且不超过在场人数——"
            "人越多每人等话筒越久，按饥饿周期保证每轮等待中至少刷新一次心境。")
        tip.setWordWrap(True)
        tip.setStyleSheet(
            f"color:{C['dim']}; font-size:13.5px; line-height:165%;"
            f" background:{C['surface']}; border:1px solid {C['line']};"
            f" padding:12px 16px;")
        lay.addWidget(tip)

        io_row = QHBoxLayout()
        io_row.setSpacing(8)
        self.import_scene_btn = QPushButton("导入场景…")
        self.export_scene_btn = QPushButton("导出场景…")
        for b in (self.import_scene_btn, self.export_scene_btn):
            b.setStyleSheet(
                f"border:1px solid {C['line']}; background:{C['surface']};"
                f" padding:6px 14px; font-size:14px;")
        self.import_scene_btn.clicked.connect(self._import_scene)
        self.export_scene_btn.clicked.connect(self._export_scene)
        io_row.addWidget(self.import_scene_btn)
        io_row.addWidget(self.export_scene_btn)
        io_row.addStretch(1)
        lay.addLayout(io_row)
        lay.addStretch(1)

    def showEvent(self, event):
        super().showEvent(event)
        # 百分数模型下推荐值不随局长/人数变化，无需进场刷新；保留钩子以更新折算显示。
        if hasattr(self, "spins"):
            self._upd_round_lbls()

    def eventFilter(self, obj, event):
        # 玩家回合等待 spinbox：无焦点时吞掉滚轮事件（页面滚动常误改数值）
        if obj is getattr(self, "player_timeout_spin", None) \
                and event.type() == QEvent.Type.Wheel \
                and not self.player_timeout_spin.hasFocus():
            return True
        return super().eventFilter(obj, event)

    def _upd_round_lbls(self):
        """刷新三个百分数参数的「≈ N 轮」折算显示（心跳另受在场人数约束）。"""
        if not hasattr(self, "_round_lbls"):
            return
        cast = len(getattr(self.wizard, "chars", None) or [])
        m = max(2, self.spins["max_rounds"].value())
        for k, lbl in self._round_lbls.items():
            n = max(2, round(m * self.spins[k].value() / 100))
            if k == "heartbeat_pct" and cast >= 2:
                capped = min(n, cast)
                lbl.setText(f"≈ 每 {n} 轮（在场 {cast} 人，取密至每 {capped} 轮）")
            else:
                lbl.setText(f"≈ 每 {n} 轮")

    def _add_zone(self):
        name = self.zone_edit.text().strip()
        if name and name not in self._zones:
            self._zones.append(name)
            self.zone_edit.clear()
            self._refresh_zones()

    def _remove_zone(self, name):
        if name in self._zones:
            self._zones.remove(name)
            self._refresh_zones()

    def _refresh_zones(self):
        while self.zone_chips.count():
            item = self.zone_chips.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        for z in self._zones:
            chip = QFrame()
            chip.setStyleSheet(
                f"QFrame {{ background:{C['surface']}; border:1px solid {C['line']}; }}"
                f" QLabel {{ color:{C['dim']}; font-size:13px; }}"
                f" QPushButton {{ background:transparent; border:none; color:{C['dim']};"
                f" font-size:13px; padding:0 4px; }}"
                f" QPushButton:hover {{ color:{C['danger']}; }}"
            )
            hl = QHBoxLayout(chip)
            hl.setContentsMargins(8, 3, 4, 3)
            hl.setSpacing(2)
            hl.addWidget(QLabel(el(z)))
            x = QPushButton("×")
            x.setFixedWidth(18)
            x.clicked.connect(lambda _=False, n=z: self._remove_zone(n))
            hl.addWidget(x)
            self.zone_chips.addWidget(chip)
        self.zone_chips.addStretch(1)

    SCENE_KEYS = ("title", "scenario", "zones", "rating",
                  "max_rounds", "stagnation_pct", "pressure_pct", "heartbeat_pct",
                  "player_review", "player_timeout")

    def _export_scene(self):
        self.collect()
        title = self.cfg.get("title") or "场景"
        path, _ = QFileDialog.getSaveFileName(
            self, "导出场景", f"{safe_filename(title)}{SCENE_FILE_SUFFIX}",
            f"TALE 场景文件 (*{SCENE_FILE_SUFFIX} *.json)")
        if not path:
            return
        wiz = self.wizard
        data = {"format": SCENE_FORMAT, "version": 2,
                **{k: self.cfg.get(k) for k in self.SCENE_KEYS},
                "characters": [export_character(c)["character"]
                               for c in (wiz.chars if wiz else [])],
                "observer": bool(wiz.observer) if wiz else True,
                "player": (wiz.player_name or "") if wiz else ""}
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except OSError as e:
            QMessageBox.warning(self, "导出失败", f"写入文件失败：{e}")
            return
        QMessageBox.information(self, "导出成功", f"场景已导出：\n{path}")

    def _import_scene(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "导入场景", "", f"TALE 场景文件 (*{SCENE_FILE_SUFFIX} *.json)")
        if not path:
            return
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except Exception as e:
            QMessageBox.warning(self, "导入失败", f"文件读取失败：{e}")
            return
        if not isinstance(data, dict) or data.get("format") != SCENE_FORMAT:
            QMessageBox.warning(self, "导入失败",
                                "不是有效的 TALE 场景文件（format 应为 tale-scene）。")
            return
        ver = data.get("version", 0)
        if not isinstance(ver, int) or ver > 2:
            QMessageBox.warning(self, "导入失败",
                                f"文件版本 v{ver} 高于本程序支持的 v2，请升级程序。")
            return
        self.title.setText(str(data.get("title", "")))
        self.scenario.setPlainText(str(data.get("scenario", "")))
        rating = data.get("rating", "U12")
        if rating in self.rating_btns:
            for r, b in self.rating_btns.items():
                b.setChecked(r == rating)
        rv = str(data.get("player_review", 2))
        if rv in self.review_btns:
            for lv, b in self.review_btns.items():
                b.setChecked(lv == rv)
        self.player_timeout_spin.setValue(int(data.get("player_timeout", 30)))
        zones = data.get("zones")
        self._zones = [str(z) for z in zones] if isinstance(zones, list) else []
        self._refresh_zones()
        # v1 旧场景文件用绝对轮数：按文件内目标轮数折算为百分数后导入
        m = max(2, int(data.get("max_rounds", 200) or 200))
        legacy = {}
        for nk, ok_ in (("stagnation_pct", "stagnation"),
                        ("pressure_pct", "pressure"), ("heartbeat_pct", "heartbeat")):
            if nk not in data and ok_ in data:
                try:
                    legacy[nk] = max(1, round(float(data[ok_]) * 100 / m))
                except (TypeError, ValueError):
                    pass
        for k, sp in self.spins.items():
            if k in data or k in legacy:
                sp.setValue(int(data.get(k, legacy.get(k))))
        # v2 起场景文件内嵌角色阵容：一并载入角色卡与玩家/旁观选择
        n_chars, extra = 0, ""
        if self.wizard and isinstance(data.get("characters"), list):
            chars, warns = [], []
            for i, cd in enumerate(data["characters"], 1):
                c = normalize_character(cd, warns, f"第 {i} 位")
                if c:
                    chars.append(c)
            if len(chars) > MAX_CHARACTERS:
                warns.append(f"角色共 {len(chars)} 位，超出上限，仅取前 {MAX_CHARACTERS} 位。")
                chars = chars[:MAX_CHARACTERS]
            if chars:
                self.wizard.chars = chars
                n_chars = len(chars)
                pl = str(data.get("player") or "")
                if pl and any(c["name"] == pl for c in chars):
                    self.wizard.set_player(pl)
                else:
                    self.wizard.set_observer(bool(data.get("observer", True)))
                self.wizard.refresh_chars()
            if warns:
                extra = "\n" + "\n".join(warns)
        self.collect()
        msg = f"场景「{data.get('title') or path}」已载入本页，可继续调整后开演。"
        if n_chars:
            msg += f"\n已一并载入 {n_chars} 位角色。"
        QMessageBox.information(self, "导入成功", msg + extra)

    def collect(self):
        self.cfg["title"] = self.title.text().strip()
        self.cfg["scenario"] = self.scenario.toPlainText().strip()
        for r, b in self.rating_btns.items():
            if b.isChecked():
                self.cfg["rating"] = r
        self.cfg["zones"] = list(self._zones)
        for k, sp in self.spins.items():
            self.cfg[k] = sp.value()
        for lv, b in self.review_btns.items():
            if b.isChecked():
                self.cfg["player_review"] = int(lv)
        self.cfg["player_timeout"] = int(self.player_timeout_spin.value())
        return self.cfg


class CharacterEditDialog(QDialog):
    """新建 / 编辑角色卡。"""

    def __init__(self, ch, parent=None):
        super().__init__(parent)
        self.ch = ch
        self.setWindowTitle("角色卡")
        self.setMinimumSize(880, 600)
        lay = QVBoxLayout(self)
        lay.setSpacing(10)
        self.edits = {}

        # 顶行：名字 + 头像
        top_row = QHBoxLayout()
        top_row.setSpacing(10)
        name_col = QVBoxLayout()
        name_col.setSpacing(3)
        name_col.addWidget(self._row_label("名字 *"))
        self.edits["name"] = QLineEdit(str(ch.get("name", "")))
        self.edits["name"].setPlaceholderText("角色名")
        name_col.addWidget(self.edits["name"])
        top_row.addLayout(name_col, 1)
        top_row.addSpacing(10)
        self.avatar_w = Avatar(ch.get("name", "?"), C["accent"], 56,
                             pixmap_from_avatar(ch.get("avatar")))
        top_row.addWidget(self.avatar_w, 0, Qt.AlignmentFlag.AlignTop)
        av_btns = QVBoxLayout()
        av_btns.setSpacing(6)
        av_pick = QPushButton("选择头像图片…")
        av_pick.setStyleSheet(f"border:1px solid {C['line']}; background:{C['surface']};"
                              f" padding:6px 12px; font-size:14px;")
        av_pick.clicked.connect(self._pick_avatar)
        av_clear = QPushButton("清除")
        av_clear.setStyleSheet(f"color:{C['danger']}; border:1px solid {C['line']};"
                               f" background:{C['surface']}; padding:6px 12px; font-size:14px;")
        av_clear.clicked.connect(self._clear_avatar)
        av_btns.addWidget(av_pick)
        av_btns.addWidget(av_clear)
        top_row.addLayout(av_btns)
        lay.addLayout(top_row)
        self.avatar_status = QLabel("未设置（默认显示首字头像）")
        self.avatar_status.setStyleSheet(f"color:{C['dim']}; font-size:13px;")
        lay.addWidget(self.avatar_status)

        # 中部左右分栏：左列短字段（固定窄列），右列人设（大面积）
        mid = QHBoxLayout()
        mid.setSpacing(18)
        left_col = QVBoxLayout()
        left_col.setSpacing(6)
        for key, label in (("source", "出处（作品 / 原创）"),
                           ("location", "初始位置（分区名）"),
                           ("goal", "终极目标（可留空）"),
                           ("intent", "初始意图"),
                           ("props", "随身道具（逗号分隔）")):
            left_col.addWidget(self._row_label(label))
            if key == "props":
                ed = QLineEdit("、".join(parse_props(ch.get("props"))))
            else:
                ed = QLineEdit(str(ch.get(key, "")))
            left_col.addWidget(ed)
            self.edits[key] = ed
        left_col.addStretch(1)
        left_wrap = QWidget()
        left_wrap.setLayout(left_col)
        left_wrap.setFixedWidth(280)
        mid.addWidget(left_wrap)
        right_col = QVBoxLayout()
        right_col.setSpacing(4)
        right_col.addWidget(self._row_label("人设认知（性格 / 价值观 / 语言习惯）——主要内容"))
        self.persona = QPlainTextEdit(str(ch.get("persona", "")))
        self.persona.setMinimumHeight(300)   # 人设是最长内容，给足显示空间
        right_col.addWidget(self.persona, 1)
        mid.addLayout(right_col, 1)
        lay.addLayout(mid, 1)
        self.warn = QLabel("")
        self.warn.setStyleSheet(f"color:{C['danger']}; font-size:14px;")
        lay.addWidget(self.warn)
        btns = QHBoxLayout()
        search_b = QPushButton("🔍 在线搜索人设…")
        search_b.setStyleSheet(f"border:1px solid {C['line']}; background:{C['surface']};"
                               f" padding:6px 12px; font-size:14px;")
        search_b.clicked.connect(self._persona_search)
        btns.addWidget(search_b)
        btns.addStretch(1)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        ok = QPushButton("保存")
        ok.setProperty("primary", True)
        ok.clicked.connect(self._ok)
        btns.addWidget(cancel)
        btns.addWidget(ok)
        lay.addLayout(btns)

    def _persona_search(self):
        """打开在线搜索对话框，生成结果直接回填到本窗口的编辑控件。"""
        tmp = dict(self.ch)
        tmp["name"] = self.edits["name"].text().strip()
        tmp["source"] = self.edits["source"].text().strip()
        dlg = PersonaSearchDialog(load_config(), tmp, self)
        if not dlg.exec() or not dlg._data:
            return
        d = dlg._data
        self.persona.setPlainText(str(d.get("persona", "")))
        if d.get("goal"):
            self.edits["goal"].setText(str(d["goal"]))
        if d.get("intent"):
            self.edits["intent"].setText(str(d["intent"]))
        if d.get("props"):
            self.edits["props"].setText("、".join(parse_props(d["props"])))
        self.warn.setText("已回填搜索结果，确认后点「保存」。")

    def _row_label(self, text):
        lbl = QLabel(text)
        lbl.setStyleSheet(f"color:{C['dim']}; font-size:13.5px;")
        return lbl

    def _pick_avatar(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "选择头像图片", "", "图片文件 (*.png *.jpg *.jpeg *.webp *.bmp)")
        if not path:
            return
        try:
            self.ch["avatar"] = image_to_datauri(path)
        except ValueError as e:
            self.warn.setText(str(e))
            return
        self.avatar_w = self._refresh_avatar()
        self.avatar_status.setText("已设置（随角色文件导出）")

    def _clear_avatar(self):
        self.ch["avatar"] = ""
        self.avatar_w = self._refresh_avatar()
        self.avatar_status.setText("未设置（默认显示首字圆形头像）")

    def _refresh_avatar(self):
        """用最新 ch['avatar'] / 名字重建预览图，替换旧组件。"""
        new = Avatar(self.edits["name"].text().strip() or "?", C["accent"], 56,
                     pixmap_from_avatar(self.ch.get("avatar")))
        layout = self.avatar_w.parentWidget().layout().itemAt(0).layout()
        layout.replaceWidget(self.avatar_w, new)
        self.avatar_w.deleteLater()
        return new

    def _ok(self):
        name = self.edits["name"].text().strip()
        if not name:
            self.warn.setText("名字为必填项（终极目标可留空 = 无明确目标）。")
            return
        for k, ed in self.edits.items():
            if k == "props":
                self.ch["props"] = parse_props(ed.text())
            else:
                self.ch[k] = ed.text().strip()
        self.ch["persona"] = self.persona.toPlainText().strip()
        self.accept()


class PersonaSearchDialog(QDialog):
    """联网搜索人设：多引擎检索（360/必应）+ LLM 生成；搜索失败自动降级为模型知识。"""

    def __init__(self, cfg, ch, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self.ch = ch
        self.setWindowTitle("联网搜索人设")
        self.setMinimumWidth(560)
        lay = QVBoxLayout(self)
        lay.setSpacing(10)
        row1 = QHBoxLayout()
        self.work = QLineEdit(ch.get("source", ""))
        self.work.setPlaceholderText("出处 / 作品名，如：武林外传")
        row1.addWidget(self._wrap("出处（作品）", self.work), 1)
        self.name = QLineEdit(ch.get("name", ""))
        self.name.setPlaceholderText("角色名，如：白展堂")
        row1.addWidget(self._wrap("角色名", self.name), 1)
        lay.addLayout(row1)
        self.extra = QLineEdit()
        self.extra.setPlaceholderText("补充说明（可选）：想突出什么性格 / 哪个时期")
        lay.addWidget(self._wrap("补充说明（可选）", self.extra))
        self.go_btn = QPushButton("🔍 搜索并生成人设")
        self.go_btn.setProperty("primary", True)
        self.go_btn.clicked.connect(self._go)
        lay.addWidget(self.go_btn)
        self.status = QLabel("将从网络检索角色资料，并由模型整理成人设卡。")
        self.status.setStyleSheet(f"color:{C['dim']}; font-size:13.5px;")
        lay.addWidget(self.status)
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setPlaceholderText("生成结果预览……")
        lay.addWidget(self.preview, 1)
        btns = QHBoxLayout()
        btns.addStretch(1)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        self.apply_btn = QPushButton("应用到角色卡")
        self.apply_btn.setProperty("primary", True)
        self.apply_btn.setEnabled(False)
        self.apply_btn.clicked.connect(self._apply)
        btns.addWidget(cancel)
        btns.addWidget(self.apply_btn)
        lay.addLayout(btns)
        self._data = None

    def _wrap(self, label, w):
        v = QVBoxLayout()
        v.setSpacing(4)
        lbl = QLabel(label)
        lbl.setStyleSheet(f"color:{C['dim']}; font-size:13.5px;")
        v.addWidget(lbl)
        v.addWidget(w)
        box = QWidget()
        box.setLayout(v)
        return box

    def _go(self):
        work = self.work.text().strip()
        name = self.name.text().strip()
        if not work or not name:
            self.status.setStyleSheet(f"color:{C['danger']}; font-size:13.5px;")
            self.status.setText("请填写出处与角色名。")
            return
        self.cfg["_search_work"] = work
        self.cfg["_search_name"] = name
        self.go_btn.setEnabled(False)
        self.apply_btn.setEnabled(False)
        self.status.setStyleSheet(f"color:{C['dim']}; font-size:13.5px;")
        self.status.setText("检索与生成中……（模型整理需要几十秒）")
        self._worker = Worker(search_persona, dict(self.cfg), work, name,
                              self.extra.text().strip())
        self._worker.ok.connect(self._ok)
        self._worker.fail.connect(self._fail)
        self._worker.start()

    def _ok(self, res):
        data, searched = res
        self._data = data
        self.go_btn.setEnabled(True)
        src = "网络资料 + 模型整理" if searched else "模型知识生成（网络检索不可用）"
        self.status.setStyleSheet(f"color:{C['accent']}; font-size:13.5px;")
        self.status.setText(f"已生成（{src}），确认后应用到角色卡。")
        props = "、".join(data.get("props") or [])
        self.preview.setPlainText(
            f"【人设认知】\n{data.get('persona', '')}\n\n"
            f"【终极目标】{data.get('goal', '')}\n\n"
            f"【初始意图】{data.get('intent', '')}\n\n"
            f"【随身道具】{props}")
        self.apply_btn.setEnabled(True)

    def _fail(self, err):
        self.go_btn.setEnabled(True)
        self.status.setStyleSheet(f"color:{C['danger']}; font-size:13.5px;")
        self.status.setText(f"生成失败：{err}")

    def _apply(self):
        if not self._data:
            return
        self.ch["source"] = self.cfg.get("_search_work", self.work.text().strip())
        self.ch["name"] = self.cfg.get("_search_name", self.name.text().strip())
        self.ch["persona"] = self._data.get("persona", "")
        self.ch["goal"] = self._data.get("goal", "")
        self.ch["intent"] = self._data.get("intent", "")
        props = self._data.get("props") or []
        self.ch["props"] = [str(p).strip() for p in props if str(p).strip()][:4]
        self.accept()


OBSERVER_LABEL = "仅作为环境旁观（不扮演角色；可随时插入发言与环境变动）"


def mark_box(box, label):
    """勾选框文字带 ✓ / ✕ 状态标识。"""
    box.setText(("✓ " if box.isChecked() else "✕ ") + label)


class CharacterCard(QFrame):
    def __init__(self, ch, wizard):
        super().__init__()
        self.ch = ch
        self.wizard = wizard
        self.setObjectName("charCard")
        self.setStyleSheet(
            f"#charCard {{ background:{C['surface']}; border:1px solid {C['line']}; }}"
        )
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(12)
        self.avatar = Avatar(ch.get("name", "?"), C["accent"], 40,
                             pixmap_from_avatar(ch.get("avatar")))
        lay.addWidget(self.avatar)
        mid = QVBoxLayout()
        mid.setSpacing(3)
        self.title_lbl = QLabel()
        mid.addWidget(self.title_lbl)
        self.info_lbl = QLabel()
        self.info_lbl.setWordWrap(True)
        mid.addWidget(self.info_lbl)
        lay.addLayout(mid, 1)
        btns = QVBoxLayout()
        btns.setSpacing(4)
        self.player_box = QCheckBox()
        self.player_box.setFixedWidth(84)
        self.player_box.setStyleSheet(
            f"color:{C['accent']}; font-size:14px; font-weight:bold;")
        self.player_box.blockSignals(True)
        self.player_box.setChecked(self.wizard.player_name == ch.get("name"))
        self.player_box.setText("✦ 玩家" if self.player_box.isChecked() else "AI")
        self.player_box.blockSignals(False)
        self.player_box.toggled.connect(
            lambda on, ch=ch: self.wizard.set_player(ch["name"] if on else None))
        btns.addWidget(self.player_box)
        # 次要操作两排小按钮，压缩卡片高度
        for rowtexts in (("编辑", "在线搜索", "导出"),
                         ("↑", "↓", "删除")):
            r = QHBoxLayout()
            r.setSpacing(4)
            for text in rowtexts:
                fn = {"编辑": self._edit, "在线搜索": self._persona,
                      "导出": self._export,
                      "↑": lambda: self.wizard.move_char(self.ch, -1),
                      "↓": lambda: self.wizard.move_char(self.ch, 1),
                      "删除": self._remove}[text]
                b = QPushButton(text)
                b.setFixedWidth(64)
                if text == "删除":
                    b.setStyleSheet(f"color:{C['danger']}; border:1px solid {C['line']};"
                                    f" background:{C['surface']}; padding:4px 8px; font-size:13px;")
                else:
                    b.setStyleSheet(f"border:1px solid {C['line']}; background:{C['surface']};"
                                    f" padding:4px 8px; font-size:13px;")
                b.clicked.connect(fn)
                r.addWidget(b)
            btns.addLayout(r)
        lay.addLayout(btns)
        self.refresh()

    def _export(self):
        ch = self.ch
        name = ch.get("name", "角色")
        path, _ = QFileDialog.getSaveFileName(
            self, "导出角色", f"{safe_filename(name)}{CHAR_FILE_SUFFIX}",
            f"TALE 角色文件 (*{CHAR_FILE_SUFFIX} *.json)")
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(export_character(ch), f, ensure_ascii=False, indent=2)
        except OSError as e:
            QMessageBox.warning(self, "导出失败", f"写入文件失败：{e}")
            return
        QMessageBox.information(self, "导出成功",
                                f"角色「{name}」已导出：\n{path}\n\n"
                                "包含：头像、人设、目标、意图、道具，可跨设备导入。")

    def refresh(self):
        ch = self.ch
        name = el(ch.get("name", "未命名"))
        src = el(ch.get("source", ""))
        self.title_lbl.setText(
            f"<span style='font-size:17px; font-weight:bold;'>{name}</span>"
            f"<span style='color:{C['dim']}; font-size:13px;'>&ensp;{src}</span>")
        props = "、".join(parse_props(ch.get("props")))
        lines = [f"目标：{el(ch.get('goal', ''))}"]
        if ch.get("intent"):
            lines.append(f"意图：{el(ch['intent'])}")
        if ch.get("location"):
            lines.append(f"位置：{el(ch['location'])}")
        if props:
            lines.append(f"道具：{el(props)}")
        if ch.get("persona"):
            p = ch["persona"].replace("\n", " ")
            if len(p) > 110:
                p = p[:110] + "…"
            lines.append(f"人设：{el(p)}")
        self.info_lbl.setText(
            f"<span style='color:{C['dim']}; font-size:13.5px;'>" +
            "<br>".join(lines) + "</span>")

    def _edit(self):
        dlg = CharacterEditDialog(self.ch, self)
        if dlg.exec():
            self.wizard.refresh_chars()

    def _persona(self):
        dlg = PersonaSearchDialog(self.wizard.cfg, self.ch, self)
        if dlg.exec():
            self.wizard.refresh_chars()

    def _remove(self):
        self.wizard.remove_char(self.ch)


class CharactersPage(QWidget):
    def __init__(self, wizard):
        super().__init__()
        self.wizard = wizard
        lay = QVBoxLayout(self)
        lay.setContentsMargins(40, 24, 40, 24)
        lay.setSpacing(12)
        head = QHBoxLayout()
        title = QLabel("角色卡")
        title.setStyleSheet("font-size:22px; font-weight:bold;")
        head.addWidget(title)
        head.addStretch(1)
        self.count_lbl = QLabel()
        head.addWidget(self.count_lbl)
        lay.addLayout(head)
        cap = QLabel("顺序即对局中的固定顺序（可用 ↑↓ 调整）；超过 10 位将无法添加。"
                     "默认「✓ 仅作为环境旁观」；在卡片上把某一位勾成「✓ 玩家」即扮演该角色"
                     "——只能勾一位，其余选项会自动变为「✕」。点「联网人设」可按作品名搜索并自动生成人设。")
        cap.setStyleSheet(f"color:{C['dim']}; font-size:14px;")
        cap.setWordWrap(True)
        lay.addWidget(cap)

        self.observer_box = QCheckBox()
        self.observer_box.setStyleSheet(f"color:{C['accent']}; font-size:14px;")
        self.observer_box.toggled.connect(self.wizard.set_observer)
        self.observer_box.setChecked(self.wizard.observer)   # 默认旁观
        mark_box(self.observer_box, OBSERVER_LABEL)

        self.cards_area = QVBoxLayout()
        self.cards_area.setSpacing(8)
        cards_w = QWidget()
        cards_w.setLayout(self.cards_area)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(cards_w)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setMinimumHeight(360)
        lay.addWidget(scroll, 1)

        foot = QHBoxLayout()
        foot.setSpacing(8)
        foot.addWidget(self.observer_box)
        foot.addSpacing(12)
        self.add_btn = QPushButton("＋ 添加角色")
        self.add_btn.setProperty("primary", True)
        self.add_btn.clicked.connect(self.wizard.add_char)
        foot.addWidget(self.add_btn)
        self.import_btn = QPushButton("导入角色…")
        self.import_btn.setStyleSheet(f"border:1px solid {C['line']}; background:{C['surface']};")
        self.import_btn.clicked.connect(self._import)
        foot.addWidget(self.import_btn)
        self.export_btn = QPushButton("导出全部角色…")
        self.export_btn.setStyleSheet(f"border:1px solid {C['line']}; background:{C['surface']};")
        self.export_btn.clicked.connect(self._export_all)
        foot.addWidget(self.export_btn)
        foot.addStretch(1)
        lay.addLayout(foot)
        self.refresh()

    def _import(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "导入角色",
            "", f"TALE 角色文件 (*{CHAR_FILE_SUFFIX} *{ROSTER_FILE_SUFFIX} *.json)")
        if not path:
            return
        try:
            added, skipped, warns = self.wizard.import_chars_from(path)
        except ValueError as e:
            QMessageBox.warning(self, "导入失败", str(e))
            return
        lines = [f"成功导入 {len(added)} 位：" + "、".join(added) if added else "没有可导入的角色。"]
        if skipped:
            lines.append(f"因达到 {MAX_CHARACTERS} 人上限而跳过：" + "、".join(skipped))
        if warns:
            lines.append("\n".join(warns))
        QMessageBox.information(self, "导入完成", "\n".join(lines))

    def _export_all(self):
        """逐角色导出为单人文件（*.talechar.json），便于分享与复用。"""
        chars = self.wizard.chars
        if not chars:
            QMessageBox.information(self, "导出角色", "当前还没有角色可导出。")
            return
        directory = QFileDialog.getExistingDirectory(self, "选择导出目录（每位角色一个文件）")
        if not directory:
            return
        outdir = Path(directory)
        names = []
        for ch in chars:
            base = safe_filename(ch.get("name") or f"角色{len(names) + 1}")
            p = outdir / f"{base}{CHAR_FILE_SUFFIX}"
            i = 2
            while p.exists():
                p = outdir / f"{base}_{i}{CHAR_FILE_SUFFIX}"
                i += 1
            try:
                with open(p, "w", encoding="utf-8") as f:
                    json.dump(export_character(ch), f, ensure_ascii=False, indent=2)
            except OSError as e:
                QMessageBox.warning(self, "导出失败", f"写入文件失败：{e}")
                return
            names.append(p.name)
        msg = f"已导出 {len(names)} 位角色到：\n{outdir}\n\n" + "\n".join(names[:10])
        if len(names) > 10:
            msg += f"\n…等共 {len(names)} 个文件"
        QMessageBox.information(self, "导出成功", msg)

    def refresh(self):
        while self.cards_area.count():
            item = self.cards_area.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        chars = self.wizard.chars
        for ch in chars:
            self.cards_area.addWidget(CharacterCard(ch, self.wizard))
        self.cards_area.addStretch(1)
        self.count_lbl.setText(f"{len(chars)} / {MAX_CHARACTERS}")
        self.count_lbl.setStyleSheet(
            f"color:{C['primary'] if len(chars) < MAX_CHARACTERS else C['danger']};"
            f" font-size:15px; font-weight:bold;")
        full = len(chars) >= MAX_CHARACTERS
        self.add_btn.setEnabled(not full)
        self.add_btn.setText("＋ 添加角色" if not full else f"已达上限 {MAX_CHARACTERS} 人")


class ConfirmPage(QWidget):
    def __init__(self, wizard):
        super().__init__()
        self.wizard = wizard
        lay = QVBoxLayout(self)
        lay.setContentsMargins(40, 24, 40, 24)
        lay.setSpacing(12)
        title = QLabel("确认开演")
        title.setStyleSheet("font-size:22px; font-weight:bold;")
        lay.addWidget(title)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.summary.setStyleSheet(
            f"color:{C['text']}; font-size:15px; line-height:170%;"
            f" background:{C['surface']}; border:1px solid {C['line']};"
            f" padding:16px 20px;")
        lay.addWidget(self.summary)
        note = QLabel("点击底部「开演」开始演绎。想把本场配置留到下次直接用？"
                      "可保存为模组，下次开局在「载入模组」一步一键载入。")
        note.setStyleSheet(f"color:{C['dim']}; font-size:13.5px;")
        lay.addWidget(note)
        mod_row = QHBoxLayout()
        mod_row.setSpacing(10)
        self.mod_save_btn = QPushButton("把当前配置保存为模组…")
        self.mod_save_btn.setStyleSheet(
            f"border:1px solid {C['line']}; background:{C['surface']};")
        self.mod_save_btn.clicked.connect(lambda: self.wizard.save_as_module())
        mod_row.addWidget(self.mod_save_btn)
        mod_row.addStretch(1)
        lay.addLayout(mod_row)
        lay.addStretch(1)

    def refresh(self):
        cfg, chars = self.wizard.cfg, self.wizard.chars
        scenario = cfg.get("scenario", "").replace("\n", " ")
        if len(scenario) > 120:
            scenario = scenario[:120] + "…"
        zones = "、".join(cfg.get("zones", [])) or "无"
        names = "、".join(c.get("name", "?") for c in chars) or "（无）"
        if self.wizard.observer:
            role_txt = "仅作为环境旁观"
        elif self.wizard.player_name:
            role_txt = f"「{el(self.wizard.player_name)}」（已勾选玩家）"
        else:
            role_txt = f"「{el(chars[0]['name'])}」（列表第一位）" if chars else "—"
        rr = rule_rounds(cfg, len(chars))
        self.summary.setText(
            f"<b>剧名</b>　{el(cfg.get('title') or '未命名对局')}<br>"
            f"<b>模型</b>　{el(cfg.get('main_model', ''))} @ {el(cfg.get('base_url', ''))}"
            f"　温度 {cfg.get('temperature', 0.8)}<br>"
            f"<b>分级</b>　{el(cfg.get('rating', 'U12'))}　<b>分区</b>　{el(zones)}<br>"
            f"<b>规则</b>　目标 {cfg.get('max_rounds', 200)} 轮 · 停滞 {rr['stagnation']} 轮 · "
            f"压力每 {rr['pressure']} 轮 · 心跳 {rr['heartbeat']} 轮<br>"
            f"<b>场景</b>　{el(scenario)}<br>"
            f"<b>角色</b>　{len(chars)} 位（上限 {MAX_CHARACTERS}）：{el(names)}<br>"
            f"<span style='color:{C['dim']}; font-size:13.5px;'>你将扮演：{role_txt}</span>")


class ModuleStepPage(QWidget):
    """向导第 2 步（可选）：从模组库一键载入「场景 + 角色阵容」，或跳过自行创建。"""

    def __init__(self, wizard):
        super().__init__()
        self.wizard = wizard
        lay = QVBoxLayout(self)
        lay.setContentsMargins(40, 24, 40, 24)
        lay.setSpacing(12)
        title = QLabel("载入模组（可选）")
        title.setStyleSheet("font-size:22px; font-weight:bold;")
        lay.addWidget(title)
        note = QLabel(
            "模组是「场景规则 + 角色阵容」的打包文件，存放在程序目录的「模组」文件夹内。"
            "载入后会预填场景与角色，并直接跳到「确认开演」。<br>"
            "点「下一步」= 跳过本步，从头创建角色与场景。")
        note.setWordWrap(True)
        note.setStyleSheet(f"color:{C['dim']}; font-size:14px;")
        lay.addWidget(note)
        self.list = QListWidget()
        lay.addWidget(self.list, 1)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.load_btn = QPushButton("载入所选模组")
        self.load_btn.setProperty("primary", True)
        self.load_btn.clicked.connect(self._load)
        imp = QPushButton("导入模组文件…")
        imp.clicked.connect(self._import)
        dele = QPushButton("删除所选")
        dele.clicked.connect(self._delete)
        for b in (self.load_btn, imp, dele):
            b.setStyleSheet(
                f"border:1px solid {C['line']}; background:{C['surface']};"
                f" padding:6px 14px; font-size:14px;")
        self.load_btn.setStyleSheet("")
        self.load_btn.setProperty("primary", True)
        row.addWidget(self.load_btn)
        row.addWidget(imp)
        row.addWidget(dele)
        row.addStretch(1)
        lay.addLayout(row)
        self.refresh()

    def refresh(self):
        self.list.clear()
        self._items = iter_modules()
        for t, n, _p, _d in self._items:
            QListWidgetItem(f"{t} — {n} 位角色", self.list)
        if not self._items:
            QListWidgetItem("（模组文件夹暂无模组；在「确认开演」页可把配置保存为模组）",
                            self.list)

    def _load(self):
        row = self.list.currentRow()
        if row < 0 or row >= len(self._items):
            QMessageBox.information(self, "载入模组", "请先选择一个模组。")
            return
        t, _n, _p, d = self._items[row]
        warns = self.wizard.load_module(d)
        msg = f"模组「{t}」已预填场景与角色，已跳到「确认开演」。"
        if warns:
            msg += "\n\n" + "\n".join(warns)
        QMessageBox.information(self, "已载入", msg)
        self.wizard.jump_to(4)          # 载入完成 → 直达确认开演

    def _import(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "导入模组", "", f"TALE 模组 (*{MODULE_FILE_SUFFIX} *.json)")
        if not path:
            return
        try:
            with open(path, encoding="utf-8") as f:
                d = json.load(f)
            if not isinstance(d, dict) or d.get("format") != MODULE_FORMAT:
                raise ValueError("不是有效的 TALE 模组文件（format 应为 tale-module）。")
        except Exception as e:
            QMessageBox.warning(self, "导入失败", str(e))
            return
        dst = module_dir() / Path(path).name
        i = 2
        while dst.exists():
            dst = module_dir() / f"{Path(path).stem}_{i}{MODULE_FILE_SUFFIX}"
            i += 1
        shutil.copyfile(path, dst)
        self.refresh()

    def _delete(self):
        row = self.list.currentRow()
        if row < 0 or row >= len(self._items):
            return
        _t, _n, p, _d = self._items[row]
        if QMessageBox.question(self, "删除模组", f"确定删除模组？\n{p.name}") \
                != QMessageBox.StandardButton.Yes:
            return
        try:
            p.unlink()
        except OSError as e:
            QMessageBox.warning(self, "删除失败", str(e))
            return
        self.refresh()


class WizardScreen(QWidget):
    start_game = Signal(dict)
    cancelled = Signal()

    def __init__(self):
        super().__init__()
        self.cfg = load_config()
        self.chars = []
        self.observer = True       # True = 仅作为环境旁观（默认勾选）
        self.player_name = None    # 被勾选为「玩家」的角色名（唯一）
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        top = QHBoxLayout()
        top.setContentsMargins(36, 16, 36, 10)
        back = QPushButton("← 取消")
        back.setStyleSheet("border:none; background:transparent; color:#8A90B0;")
        back.clicked.connect(self.cancelled)
        top.addWidget(back)
        self.step_bar = StepBar()
        self.step_bar.jump.connect(self.jump_to)
        top.addWidget(self.step_bar, 1)
        lay.addLayout(top)
        line = QLabel()
        line.setStyleSheet(f"border-top:1px solid {C['line']};")
        line.setFixedHeight(1)
        lay.addWidget(line)

        self.stack = QStackedWidget()
        self.page_model = ModelServicePage(self.cfg)
        self.page_module = ModuleStepPage(self)
        self.page_chars = CharactersPage(self)
        self.page_scene = SceneRulesPage(self.cfg, self)
        self.page_confirm = ConfirmPage(self)
        for p in (self.page_model, self.page_module, self.page_chars,
                  self.page_scene, self.page_confirm):
            self.stack.addWidget(p)
        lay.addWidget(self.stack, 1)

        bottom = QHBoxLayout()
        bottom.setContentsMargins(36, 12, 36, 18)
        self.hint = QLabel("")
        self.hint.setStyleSheet(f"color:{C['danger']}; font-size:14px;")
        bottom.addWidget(self.hint, 1)
        self.prev_btn = QPushButton("上一步")
        self.prev_btn.clicked.connect(self._prev)
        bottom.addWidget(self.prev_btn)
        self.next_btn = QPushButton("下一步")
        self.next_btn.setProperty("primary", True)
        self.next_btn.setFixedWidth(180)
        self.next_btn.clicked.connect(self._next)
        bottom.addWidget(self.next_btn)
        lay.addLayout(bottom)
        # 起步步序：模型服务从未配置/确认过 → 从模型页开始；已配置 → 直达载入模组
        self.step = 0 if not load_config().get("model_ok") else 1
        self._sync()

    def reload_config(self):
        """每次从主菜单进入向导时调用：重载 config.json（首页「设置」可能已改模型），
        并按模型是否已配置决定起步步序。"""
        fresh = load_config()
        self.cfg.clear()
        self.cfg.update(fresh)
        self.page_model.reload(self.cfg)
        self.step = 0 if not fresh.get("model_ok") else 1
        self._sync()

    def jump_to(self, i):
        """点击步骤条直接跳转到对应设置页（先收集当前页输入）。"""
        if i == self.step or not (0 <= i < 5):
            return
        self._collect()
        self.step = i
        self._sync()

    def _sync(self):
        self.stack.setCurrentIndex(self.step)
        self.step_bar.set_step(self.step)
        self.prev_btn.setText("取消" if self.step == 0 else "上一步")
        self.next_btn.setText("开演" if self.step == 4 else "下一步")
        self.hint.setText("")
        if self.step == 1:
            self.page_module.refresh()
        if self.step == 4:
            self.page_confirm.refresh()

    def _collect(self):
        self.page_model.collect()
        self.page_scene.collect()

    def _validate(self):
        if self.step == 2:   # 角色卡
            if not self.chars:
                self.hint.setText("至少添加 1 位角色。")
                return False
            for c in self.chars:
                if not c.get("name"):
                    self.hint.setText(f"角色「{c.get('name') or '未命名'}」缺少名字"
                                      "（终极目标可留空 = 无明确目标）。")
                    return False
        if self.step == 3:   # 场景规则
            if not self.cfg.get("scenario"):
                self.hint.setText("请填写场景描述。")
                return False
        return True

    def _next(self):
        self._collect()
        if not self._validate():
            return
        if self.step == 0:
            # 从模型服务页前进 = 已确认模型设置：记标记并落盘，
            # 此后主菜单「开演」跳过模型页直达载入模组
            self.cfg["model_ok"] = True
            save_config(self.cfg)
        if self.step < 4:
            self.step += 1
            self._sync()
        else:
            if not self.chars:                 # 开演前总校验（可经步骤条跳转过）
                self.hint.setText("至少添加 1 位角色。")
                return
            for c in self.chars:
                if not c.get("name"):
                    self.hint.setText(f"角色「{c.get('name') or '未命名'}」缺少名字。")
                    return
            if not self.cfg.get("scenario"):
                self.hint.setText("请填写场景描述。")
                return
            self.cfg["onboarded"] = True    # 完成过一次开演，此后直达角色卡
            save_config(self.cfg)
            session = build_session(self.cfg, self.chars, observer=self.observer,
                                    player=self.player_name)
            self.start_game.emit(session)

    def _prev(self):
        if self.step == 0:
            self.cancelled.emit()
        else:
            self.step -= 1
            self._sync()

    # ---- 角色管理 ----
    def add_char(self):
        if len(self.chars) >= MAX_CHARACTERS:
            return
        ch = {"name": "", "source": "", "location": "", "goal": "",
              "intent": "", "persona": "", "props": []}
        dlg = CharacterEditDialog(ch, self)
        if dlg.exec():
            self.chars.append(ch)
            self.refresh_chars()

    def remove_char(self, ch):
        if ch in self.chars:
            self.chars.remove(ch)
            self.refresh_chars()

    def move_char(self, ch, delta):
        i = self.chars.index(ch)
        j = i + delta
        if 0 <= j < len(self.chars):
            self.chars[i], self.chars[j] = self.chars[j], self.chars[i]
            self.refresh_chars()

    def refresh_chars(self):
        page = getattr(self, "page_chars", None)   # 构造期回调可能早于赋值
        if page is not None:
            page.refresh()

    # ---- 玩家 / 旁观（互斥；玩家全剧唯一；默认旁观）----
    def set_player(self, name):
        """勾选唯一「玩家」角色；name=None 表示清除勾选（恢复默认旁观）。
        勾选态全程带 ✓ / ✕ 标识，其余选项自动变为 ✕。"""
        self.player_name = name
        self.observer = name is None
        page = getattr(self, "page_chars", None)
        if page is not None:
            box = page.observer_box
            box.blockSignals(True)
            box.setChecked(self.observer)
            mark_box(box, OBSERVER_LABEL)
            box.blockSignals(False)
        self.refresh_chars()

    def set_observer(self, on):
        self.observer = on
        if on:
            self.player_name = None
        page = getattr(self, "page_chars", None)
        if page is not None:
            box = page.observer_box
            box.blockSignals(True)
            box.setChecked(on)
            mark_box(box, OBSERVER_LABEL)
            box.blockSignals(False)
        self.refresh_chars()

    def import_chars_from(self, path):
        """从标准角色 / 台本文件导入，受 10 人上限约束。
        返回 (added, skipped, warnings)。"""
        chars, warns = import_characters(path)
        added, skipped = [], []
        for c in chars:
            if len(self.chars) >= MAX_CHARACTERS:
                skipped.append(c["name"])
                continue
            self.chars.append(c)
            added.append(c["name"])
        self.refresh_chars()
        return added, skipped, warns

    def load_module(self, mod):
        """把模组内容预填进向导：更新配置、重建场景页、载入角色，跳到场景步。
        返回 warnings 列表。"""
        for k in ("title", "scenario", "zones", "rating", "max_rounds"):
            if k in mod and mod[k] is not None:
                self.cfg[k] = mod[k]
        # 节奏参数：新版模组存百分数；旧版绝对轮数按模组目标轮数折算
        _m = max(2, int(mod.get("max_rounds") or self.cfg.get("max_rounds") or 200))
        for nk, ok_ in (("stagnation_pct", "stagnation"),
                        ("pressure_pct", "pressure"), ("heartbeat_pct", "heartbeat")):
            v = mod.get(nk)
            if v is None and mod.get(ok_) is not None:
                try:
                    v = max(1, round(float(mod[ok_]) * 100 / _m))
                except (TypeError, ValueError):
                    v = None
            if v is not None:
                self.cfg[nk] = v
        chars, warns = [], []
        for i, d in enumerate(mod.get("characters") or [], 1):
            c = normalize_character(d, warns, f"第 {i} 位")
            if c:
                chars.append(c)
        self.chars = chars[:MAX_CHARACTERS]
        idx = self.stack.indexOf(self.page_scene)
        self.stack.removeWidget(self.page_scene)
        self.page_scene.deleteLater()
        self.page_scene = SceneRulesPage(self.cfg, self)
        self.stack.insertWidget(idx, self.page_scene)
        self.observer = True
        self.player_name = None
        box = self.page_chars.observer_box
        box.blockSignals(True)
        box.setChecked(True)
        mark_box(box, OBSERVER_LABEL)
        box.blockSignals(False)
        self.page_chars.refresh()
        self.step = 4   # 载入完成 → 直达确认开演
        self._sync()
        return warns

    def save_as_module(self):
        """把当前向导的「场景规则 + 角色阵容」打包保存为模组。"""
        self._collect()
        if not self.chars:
            QMessageBox.information(self, "保存模组", "当前向导里还没有角色，无法保存模组。")
            return
        title = self.cfg.get("title") or "未命名模组"
        data = {"format": MODULE_FORMAT, "version": 1, "title": title,
                "scenario": self.cfg.get("scenario", ""),
                "zones": self.cfg.get("zones", []),
                "rating": self.cfg.get("rating", "U12"),
                "max_rounds": self.cfg.get("max_rounds", 200),
                "stagnation_pct": self.cfg.get("stagnation_pct", 12),
                "pressure_pct": self.cfg.get("pressure_pct", 25),
                "heartbeat_pct": self.cfg.get("heartbeat_pct", 4),
                "characters": [export_character(c)["character"] for c in self.chars]}
        p = module_dir() / f"{safe_filename(title)}{MODULE_FILE_SUFFIX}"
        i = 2
        while p.exists():
            p = module_dir() / f"{safe_filename(title)}_{i}{MODULE_FILE_SUFFIX}"
            i += 1
        try:
            with open(p, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except OSError as e:
            QMessageBox.warning(self, "保存失败", str(e))
            return
        QMessageBox.information(self, "已保存", f"模组已保存：\n{p}\n\n"
                                "下次开局时，在「载入模组」一步可直接载入。")


def build_session(cfg, chars, observer=False, player=None):
    """由向导配置生成游玩屏会话数据。observer=True 时玩家仅作为环境旁观；
    player 为勾选的玩家角色名，None 时默认扮演列表第一位。"""
    zones = "、".join(cfg.get("zones", []))
    rr = rule_rounds(cfg, len(chars))
    env = (f"【场景】{cfg['scenario']}\n"
           + (f"【分区】{zones}\n" if zones else "")
           + f"【规则】目标 {cfg['max_rounds']} 轮 · 内容分级 {cfg['rating']} · "
             f"玩家动作审查 {eng.PLAYER_REVIEW_LEVELS.get(int(cfg.get('player_review', 2)), '常理')} · "
             f"玩家等待 {int(cfg.get('player_timeout', 30))} 秒" + ("（不限时）" if not int(cfg.get('player_timeout', 30)) else "") + " · "
             f"停滞阈值 {rr['stagnation']} 轮 · 目标压力每 {rr['pressure']} 轮 · "
             f"心跳 {rr['heartbeat']} 轮\n"
           + f"【角色】" + "、".join(c["name"] for c in chars))
    if observer:
        player = "玩家"
    elif not player:
        player = chars[0]["name"] if chars else "旁白"
    env += f"\n【玩家】{'仅旁观' if observer else '扮演「' + player + '」'}"
    return {
        "title": cfg.get("title") or "未命名对局",
        "round": 0,
        "max_round": cfg["max_rounds"],
        "tokens": {"total": 0},
        "player": player,
        "characters": [{
            "name": c["name"],
            "location": c.get("location", ""),
            "ultimate_goal": c.get("goal", ""),
            "avatar": c.get("avatar", ""),
            "goal_status": "ongoing",
            "attitudes": {},
        } for c in chars],
        "events": [{"type": "env", "actor": "导演", "round": 0, "content": env}],
        "_cfg": cfg,
        "_chars_full": chars,
    }


# ---------------------------------------------------------------- 主菜单对话框
class HelpDialog(QDialog):
    """游戏说明：根据 README.md 重写（概述 / 特性 / 配置说明 / 版本许可 / 支持作者 / 版本号）。"""
    TEXT = (
        "<b>概述</b><br>"
        "桌上剧团 TALE（Tabletop AI Live Ensemble）—— 本地运行的多智能体角色扮演引擎。"
        "预设几位来自游戏 / 动画 / 影视作品的角色，他们各自拥有独立的认知、人设与价值观。"
        "你给出一场戏的布景，他们便会基于自己的人设自主确定意图、发言与行动，"
        "并根据彼此的表现持续推进剧情，直至意图达成或场景落幕。"
        "你可以亲自扮演其中一个角色，也可以只当「环境」旁观，随时暂停、插话、改写世界。<br><br>"
        "<b>特性</b><br>"
        "· 本地运行，模型自选：通过 OpenAI 兼容接口接入任意本地或远程 LLM"
        "（Ollama、vLLM、LM Studio 等），模型与采样参数全部可自行配置。<br>"
        "· 程序侧权威的世界状态：场景、角色位置、物品、事件流由程序维护（单一事实源），"
        "LLM 只负责「想」和「说」，不负责「记」和「管」。<br>"
        "· 主持人仲裁回合节奏：主持人决定谁该开口、环境如何变化，避免多智能体对话失控或冷场。<br>"
        "· 五段式角色决策流水线：每个角色按「感知 → 意图 → 行动 → 表达 → 反思」完整链路决策，人设前后一致。<br>"
        "· 玩家随时介入：暂停进程、以角色身份发言、或直接设置环境变动，剧情接着新状态继续。<br>"
        "· 完整对局体验：开演向导、回合推进、终局复盘、回放观看、存档载入，单局可跑数百轮。<br><br>"
        "<b>配置说明</b><br>"
        "在「模型设置」或开演向导的「模型服务」页中配置（存于 config.json）：<br>"
        "· 接口地址 base_url：LLM 接口地址，如 http://127.0.0.1:11434/v1<br>"
        "· API Key：本地服务可留空<br>"
        "· 主模型 main_model：角色推理与表达　· 辅助模型 aux_model：摘要与审查，留空则同主模型<br>"
        "· 采样温度 temperature　· 结构化输出 structured（需模型支持）　· 思考模式 thinking<br>"
        "· 单局最大回合数 max_rounds　· 内容分级 rating（全年龄 / U12 / U18）<br><br>"
        "<b>版本与许可</b><br>"
        "版本：v" + APP_VERSION + "　·　本项目代码以 MIT License 开源。<br>"
        "预设角色来自各类游戏 / 动画 / 影视作品，其名称与人设的版权归原作者所有；"
        "本项目仅提供引擎与玩法框架，不包含任何官方素材。"
        "内置的演示场景与角色为原创示例，欢迎以此为基础创作你自己的剧目。<br><br>"
        "<b>下阶段计划</b><br>"
        "· 角色语音：TTS 朗读对白与主持人环境叙述，配合氛围音效<br>"
        "· 头像自动生成：按角色人设文生图生成头像，一键填入角色卡<br>"
        "· 长局记忆升级：向量检索替代按预算截断，长局人设与旧事不失忆<br>"
        "· 社区模组库：一键导入他人分享的模组与剧本<br>"
        "· 跨平台打包：macOS / Linux 版本<br><br>"
        "<b>支持作者</b><br>"
        "TALE 是业余时间做的开源项目，不设付费功能，也没有广告。"
        "如果它给你带来了快乐，欢迎请作者喝一杯咖啡 ☕"
    )

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("游戏说明")
        self.resize(640, 560)
        lay = QVBoxLayout(self)
        lbl = QLabel(self.TEXT)
        lbl.setWordWrap(True)
        lbl.setStyleSheet("font-size:15px; line-height:165%;")
        lbl.setTextFormat(Qt.TextFormat.RichText)
        content = QWidget()
        v = QVBoxLayout(content)
        v.setContentsMargins(0, 0, 0, 0)
        v.addWidget(lbl)
        # 支持作者：支付宝收款码（打包资源；源码运行回退到仓库 docs/）
        img_path = _res("BMC.jpg")
        if not img_path.exists():
            alt = Path(__file__).resolve().parent.parent / "docs" / "BMC.jpg"
            if alt.exists():
                img_path = alt
        if img_path.exists():
            pm = QPixmap(str(img_path))
            if not pm.isNull():
                img = QLabel()
                img.setPixmap(pm.scaledToWidth(
                    180, Qt.TransformationMode.SmoothTransformation))
                img.setAlignment(Qt.AlignmentFlag.AlignHCenter)
                v.addWidget(img)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(content)
        lay.addWidget(scroll, 1)
        b = QPushButton("关闭")
        b.setFixedWidth(120)
        b.clicked.connect(self.accept)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(b)
        lay.addLayout(row)


class SettingsDialog(QDialog):
    """程序级设置：LLM 服务参数（与设置向导第一步同一套配置，存 config.json）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("模型设置")
        self.resize(660, 580)
        self.cfg = load_config()
        lay = QVBoxLayout(self)
        self.page = ModelServicePage(self.cfg)
        lay.addWidget(self.page, 1)
        row = QHBoxLayout()
        row.addStretch(1)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        row.addWidget(cancel)
        ok = QPushButton("保存")
        ok.setProperty("primary", True)
        ok.setFixedWidth(120)
        ok.clicked.connect(self._save)
        row.addWidget(ok)
        lay.addLayout(row)

    def _save(self):
        self.page.collect()
        self.cfg["model_ok"] = True    # 首页设置保存过模型 = 已配置，开演不再强制进模型页
        save_config(self.cfg)
        self.accept()


def module_dir():
    d = APP_DIR / "模组"
    d.mkdir(parents=True, exist_ok=True)
    return d


def iter_modules():
    """模组文件夹内的全部有效模组 → [(标题, 角色数, 路径, 数据)]。"""
    out, seen = [], set()
    for p in sorted(module_dir().glob(f"*{MODULE_FILE_SUFFIX}")) + \
             sorted(module_dir().glob("*.json")):
        if p in seen:
            continue
        try:
            with open(p, encoding="utf-8") as f:
                d = json.load(f)
        except Exception:
            continue
        if isinstance(d, dict) and d.get("format") == MODULE_FORMAT:
            out.append((d.get("title") or p.name,
                        len(d.get("characters") or []), p, d))
            seen.add(p)
    return out



# ---------------------------------------------------------------- 回放浏览器
def _replay_candidates():
    """本地所有回放数据：saves 与 测试日志中的事件流存档（排除 save_*.json 存档）。"""
    dirs = (APP_DIR / "saves", APP_DIR / "测试日志", APP_DIR.parent / "测试日志")
    out = []
    for d in dirs:
        if not d.is_dir():
            continue
        for p in sorted(d.glob("*.json")):
            if p.name.startswith("save_"):
                continue
            out.append(p)
    return out


def _event_round(e):
    r = e.get("round") if isinstance(e, dict) else getattr(e, "round", None)
    return r if isinstance(r, int) else None


def _replay_meta(p):
    with open(p, encoding="utf-8") as f:
        data = json.load(f)
    events = (data.get("events") or []) if isinstance(data, dict) else \
             (data if isinstance(data, list) else [])
    rounds = [r for r in (_event_round(e) for e in events) if r is not None]
    return len(events), (max(rounds) if rounds else 0)


def session_from_replay(path):
    """回放文件 → GameScreen 会话数据。兼容两种格式：
    完整 dict（characters + events）与纯事件 list（session 存档）。"""
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    is_dict = isinstance(data, dict)
    raw_events = (data.get("events") or []) if is_dict else \
                 (data if isinstance(data, list) else None)
    if raw_events is None:
        raise ValueError("无法识别的回放数据。")
    events = [ev_to_gui(e) for e in raw_events]
    chars = []
    if is_dict:
        for ch in data.get("characters") or []:
            if not isinstance(ch, dict) or not ch.get("name"):
                continue
            chars.append({
                "name": ch["name"],
                "location": ch.get("location", ""),
                "ultimate_goal": ch.get("ultimate_goal", ""),
                "goal_status": ch.get("goal_status", "ongoing"),
                "attitudes": ch.get("attitudes") or {},
                "avatar": ch.get("avatar", ""),
                "exit": ch.get("exit"),
            })
    if not chars:
        actors = []
        for e in events:
            a = e.get("actor")
            if a and a not in ("导演", "玩家") and a not in actors:
                actors.append(a)
        chars = [{"name": a, "location": "", "ultimate_goal": "",
                  "goal_status": "ongoing", "attitudes": {}, "avatar": ""}
                 for a in actors]
    rounds = [r for r in (_event_round(e) for e in events) if r is not None]
    round_ = data.get("round") if is_dict else None
    if not isinstance(round_, int):
        round_ = max(rounds) if rounds else 0
    max_round = data.get("max_round") if is_dict else None
    if not isinstance(max_round, int) or max_round <= 0:
        max_round = max(rounds or [0]) or 200
    rating = "U12"
    if is_dict:
        rating = (data.get("_cfg") or {}).get("rating") \
                 or data.get("rating") or "U12"
    return {
        "title": Path(path).stem,
        "round": round_,
        "max_round": max_round,
        "tokens": (data.get("tokens") or {}) if is_dict else {},
        "player": data.get("player") if is_dict else None,
        "characters": chars,
        "events": events,
        "_cfg": {"rating": rating},
    }


class ReplayBrowserDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("观看回放")
        self.resize(560, 420)
        self.selected_path = None
        lay = QVBoxLayout(self)
        cap = QLabel("选择一份本地回放数据（saves 与 测试日志中的事件流存档）：")
        cap.setStyleSheet(f"color:{C['dim']}; font-size:14px;")
        lay.addWidget(cap)
        self.list = QListWidget()
        lay.addWidget(self.list, 1)
        btns = QHBoxLayout()
        open_b = QPushButton("打开回放")
        open_b.setProperty("primary", True)
        open_b.clicked.connect(self._open)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        btns.addStretch(1)
        btns.addWidget(cancel)
        btns.addWidget(open_b)
        lay.addLayout(btns)
        self._paths = []
        for p in _replay_candidates():
            try:
                n, r = _replay_meta(p)
            except Exception:
                continue
            QListWidgetItem(f"{p.name} — {n} 事件 · 至第 {r} 轮", self.list)
            self._paths.append(p)
        self.list.itemDoubleClicked.connect(lambda _it: self._open())

    def _open(self):
        row = self.list.currentRow()
        if row < 0:
            QMessageBox.information(self, "观看回放", "请先选择一份回放。")
            return
        self.selected_path = self._paths[row]
        self.accept()


# ---------------------------------------------------------------- 主菜单
class LaunchScreen(QWidget):
    def __init__(self, on_start, on_replay, on_load, data, get_wizard=None):
        super().__init__()
        self.get_wizard = get_wizard
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)

        top = QHBoxLayout()
        top.setContentsMargins(36, 26, 36, 0)
        brand = QLabel("🎭 <span style='font-family:%s; font-size:22px;'>桌上剧团</span>"
                       "<span style='color:%s; font-size:15px;'>  TALE</span>" % (FONT_SERIF, C["dim"]))
        top.addWidget(brand)
        top.addStretch(1)
        ver = QLabel(f"v{APP_VERSION} · 本地运行 · 不依赖浏览器")
        ver.setStyleSheet(f"color:{C['dim']}; font-size:13px;")
        top.addWidget(ver)
        lay.addLayout(top)

        lay.addStretch(2)
        center = QVBoxLayout()
        center.setSpacing(0)
        logo_path = _res("tale_logo.png")
        if logo_path.exists():
            logo = QLabel()
            logo.setPixmap(QPixmap(str(logo_path)).scaled(
                150, 150, Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation))
            logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
            center.addWidget(logo)
            center.addSpacing(8)
        kick = QLabel("本地 AI 剧场 · 一场戏，多个灵魂")
        kick.setStyleSheet(f"color:{C['primary']}; font-size:14px; letter-spacing:4px;")
        kick.setAlignment(Qt.AlignmentFlag.AlignCenter)
        center.addWidget(kick)
        center.addSpacing(10)
        big = QLabel("「桌上剧团」")
        big.setStyleSheet(f"font-family:{FONT_SERIF}; font-size:78px; color:{C['text']};")
        big.setAlignment(Qt.AlignmentFlag.AlignCenter)
        center.addWidget(big)
        sub = QLabel("TABLETOP AI LIVE ENSEMBLE")
        sub.setStyleSheet(f"color:{C['dim']}; font-size:15px; letter-spacing:8px;")
        sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        center.addWidget(sub)
        center.addSpacing(28)

        btns = QVBoxLayout()
        btns.setSpacing(12)
        btns_w = QWidget()
        btns_w.setLayout(btns)
        btns_w.setFixedWidth(340)
        btns_w.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        b1 = QPushButton("▶  开演（新对局）")
        b1.setProperty("primary", True)
        b1.setMinimumHeight(46)
        b1.clicked.connect(on_start)
        btns.addWidget(b1)
        b2 = QPushButton("🎬  观看回放")
        b2.setMinimumHeight(46)
        b2.clicked.connect(on_replay)
        btns.addWidget(b2)
        b3 = QPushButton("📂  载入存档")
        b3.setMinimumHeight(46)
        b3.clicked.connect(on_load)
        btns.addWidget(b3)
        for name, slot in (("⚙  模型设置", self._open_settings),
                           ("❔  游戏说明", self._open_help),
                           ("⏻  退出游戏", self._quit)):
            b = QPushButton(name)
            b.setMinimumHeight(46)
            b.clicked.connect(slot)
            btns.addWidget(b)
        center.addWidget(btns_w, alignment=Qt.AlignmentFlag.AlignHCenter)
        lay.addLayout(center)
        lay.addStretch(3)

        bottom = QHBoxLayout()
        bottom.setContentsMargins(36, 0, 36, 18)
        line = QLabel()
        line.setStyleSheet(f"border-top:1px solid {C['line']};")
        bottom.addWidget(line, 1)
        lay.addLayout(bottom)
        status = QHBoxLayout()
        status.setContentsMargins(36, 0, 36, 16)
        total = data.get("tokens", {}).get("total", 0)
        title = data.get("title") or "未命名剧目"
        s1 = QLabel(
            f"<span style='color:{C['primary']}; font-size:13px;'>上次对局</span>"
            f"<span style='color:{C['dim']}; font-size:13px;'>　{el(title)} · 第 {data.get('round', 200)} 轮落幕 · "
            f"{fmt_int(total)} tokens</span>"
        )
        status.addWidget(s1)
        status.addStretch(1)
        _mcfg = load_config()
        s2 = QLabel(
            "<span style='color:%s; font-size:13px;'>模型 %s · %s</span>"
            % (C["dim"], el(str(_mcfg.get("main_model", ""))), el(str(_mcfg.get("base_url", ""))))
        )
        status.addWidget(s2)
        lay.addLayout(status)

    def _open_settings(self):
        SettingsDialog(self).exec()

    def _open_help(self):
        HelpDialog(self).exec()

    def _quit(self):
        QApplication.instance().quit()


# ---------------------------------------------------------------- 主窗口
class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"桌上剧团 TALE · v{APP_VERSION}")
        self.resize(1600, 1000)
        self.setMinimumSize(1280, 800)
        self.data = load_game()

        self.stack = QStackedWidget()
        self.launch = LaunchScreen(self.show_wizard, self.start_replay, self.load_save,
                                   self.data, get_wizard=lambda: self.wizard)
        self.wizard = WizardScreen()
        self.wizard.start_game.connect(self.on_wizard_start)
        self.wizard.cancelled.connect(self.back_to_launch)
        self.stack.addWidget(self.launch)
        self.stack.addWidget(self.wizard)
        self.setCentralWidget(self.stack)
        self._games = []

    def show_wizard(self):
        self.wizard.reload_config()   # 重载 config.json：首页「设置」改的模型立即生效
        self.stack.setCurrentWidget(self.wizard)

    def notify(self, text, danger=False, ms=5000):
        """主窗口内浮出提示（非模态）；游玩屏在前时借用游玩屏的提示层。"""
        cur = self.stack.currentWidget()
        if isinstance(cur, GameScreen):
            cur.notify(text, danger=danger, ms=ms)
            return
        old = getattr(self, "_toast", None)
        if old is not None:
            self._toast = None
            try:
                old.deleteLater()     # 旧提示可能已被定时器销毁（C++ 对象失效）
            except RuntimeError:
                pass
        toast = QFrame(self)
        toast.setObjectName("toast")
        toast.setStyleSheet(
            f"#toast {{ background:{C['surface']};"
            f" border:1px solid {C['danger'] if danger else C['line']}; }}")
        tl = QHBoxLayout(toast)
        tl.setContentsMargins(14, 8, 14, 8)
        lbl = QLabel(el(text))
        lbl.setWordWrap(True)
        lbl.setStyleSheet(
            f"color:{C['danger'] if danger else C['text']}; font-size:14px;"
            f" background:transparent;")
        tl.addWidget(lbl)
        toast.adjustSize()
        toast.move(24, self.height() - toast.height() - 40)
        toast.show()
        toast.raise_()
        self._toast = toast
        QTimer.singleShot(ms, toast.deleteLater)

    def start_replay(self):
        """回放浏览器：打开本地任意一份事件流存档（纯浏览，不可互动）。"""
        dlg = ReplayBrowserDialog(self)
        if dlg.exec() != QDialog.DialogCode.Accepted or not dlg.selected_path:
            return
        try:
            session = session_from_replay(dlg.selected_path)
        except Exception as e:
            self.notify(f"回放载入失败：{e}", danger=True)
            return
        game = GameScreen(session, self.back_to_launch)
        self._games.append(game)
        self.stack.addWidget(game)
        self.stack.setCurrentWidget(game)
        self.notify(f"已打开回放：{Path(dlg.selected_path).name}")

    def load_save(self):
        """载入存档：恢复完整世界状态，历史事件直接渲染，从当前轮继续演绎。"""
        if eng is None:
            self.notify("未找到导演引擎（engine/tale_proto.py），无法载入存档。", danger=True)
            return
        start_dir = str(Path(__file__).resolve().parent / "saves")
        path, _ = QFileDialog.getOpenFileName(self, "载入存档", start_dir,
                                              "TALE 存档 (*.json)")
        if not path:
            return
        try:
            engine = EngineController.from_save(path)
        except Exception as e:
            try:    # 事件流回放文件（session_*.json）走「观看回放」
                with open(path, encoding="utf-8") as f:
                    if isinstance(json.load(f), list):
                        self.notify("该文件是事件流回放数据，请从主菜单「观看回放」打开。",
                                    danger=True)
                        return
            except Exception:
                pass
            self.notify(f"载入失败：{e}", danger=True)
            return
        world = engine.world
        player = next((c.name for c in world.characters.values() if c.is_player), "玩家")
        rating = next((k for k, v in ENG_RATING.items() if v == world.rating), "U12")
        characters = [{"name": c.name, "location": c.location,
                       "ultimate_goal": c.ultimate_goal, "goal_status": c.goal_status,
                       "attitudes": dict(c.attitudes), "avatar": "",
                       "exit": "left" if c.exited else None}
                      for c in world.characters.values()]
        events = [EngineController._ev_gui(e) for e in world.events]
        session = {
            "title": Path(path).stem, "round": world.round,
            "max_round": engine.cfg.max_rounds,
            "tokens": {"total": engine.llm.tokens.get("total", 0)},
            "player": player, "characters": characters, "events": events,
            "_cfg": {"rating": rating},
        }
        game = GameScreen(session, self.back_to_launch, engine=engine)
        self._games.append(game)
        self.stack.addWidget(game)
        self.stack.setCurrentWidget(game)
        self.notify("存档已载入 · 默认暂停中，点「▶ 继续」恢复演绎", ms=6000)

    def on_wizard_start(self, session):
        engine = None
        if eng is not None:
            try:
                engine = EngineController(session["_cfg"], session["_chars_full"],
                                          session["player"])
            except Exception as e:
                QMessageBox.warning(self, "引擎启动失败",
                                    f"导演引擎初始化失败：{e}\n\n本局将以纯浏览模式打开。")
        session = dict(session)
        session["events"] = []   # 开场事件由引擎自己发出
        game = GameScreen(session, self.back_to_launch, engine=engine)
        self._games.append(game)
        self.stack.addWidget(game)
        self.stack.setCurrentWidget(game)

    def back_to_launch(self):
        for gs in self._games:
            try:
                if gs.engine is not None:
                    gs.engine.stop()
                gs.hide_pause()
            except RuntimeError:
                pass
        self.stack.setCurrentWidget(self.launch)


def main():
    # 联网诊断模式：TALE_NETDIAG=1 时运行一次 web_search 并把结果写入 tale_netdiag.txt
    import os as _os
    if _os.environ.get("TALE_NETDIAG") == "1":
        try:
            r = web_search('"哥伦比娅" 原神 角色 人设 介绍')
            msg = f"OK {len(r)}\n" + "\n".join(r[:3])
        except Exception as e:          # noqa: BLE001
            import traceback
            msg = f"FAIL {type(e).__name__}: {e}\n{traceback.format_exc()}"
        Path("tale_netdiag.txt").write_text(msg, encoding="utf-8")
        return
    app = QApplication(sys.argv)
    app.setStyleSheet(QSS)
    # 窗口/任务栏图标（Windows 任务栏取窗口图标而非 exe 图标资源）
    logo = _res("tale_logo.png")
    if logo.exists():
        app.setWindowIcon(QIcon(str(logo)))
    w = MainWindow()
    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
