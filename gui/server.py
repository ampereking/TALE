# -*- coding: utf-8 -*-
"""TALE 图形界面后端：Python 标准库 HTTP 服务 + 引擎游戏线程。

- 游戏循环跑在独立线程里；轮到玩家输入时通过 Condition 挂起
- 前端轮询 /api/state 获取新事件与等待状态，POST /api/input 供给玩家输入
- 零第三方依赖（与引擎一致）
"""
import argparse
import datetime
import json
import mimetypes
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

HERE = Path(__file__).parent
BASE = Path(getattr(sys, "_MEIPASS", HERE))   # PyInstaller 单文件模式：资源解压目录
sys.path.insert(0, str(BASE / "engine"))
import tale_proto as T  # noqa: E402

PUBLIC = BASE / "public"
FROZEN = getattr(sys, "frozen", False)
# 打包成 exe 时：模组保存在 exe 旁边（可写），而不是临时解压目录
APP_DIR = Path(sys.executable).parent if FROZEN else HERE


# ---------------------------------------------------------------- 游戏控制器

class Game:
    """单局游戏：世界状态 + 引擎线程 + 玩家输入等待点。"""

    def __init__(self):
        self.lock = threading.Lock()
        self.cond = threading.Condition(self.lock)
        self.waiting = None          # None | {"type":"menu"} | {"type":"character","name":X}
        self.pending = None          # 前端提交的玩家输入
        self.status = "idle"         # idle | running | ended
        self.world: T.World | None = None
        self.llm: T.LLM | None = None
        self.ended_reason = ""
        self.epilogue = ""
        self.auto = False            # 自动演绎：跳过每轮暂停菜单
        self._thread = None

    # ---- 输入等待点（引擎线程侧） ----
    def set_waiting(self, w):
        with self.cond:
            self.waiting = w
            self.cond.notify_all()

    def clear_waiting(self):
        with self.cond:
            self.waiting = None

    def wait_input(self):
        with self.cond:
            while self.pending is None:
                self.cond.wait()
            item, self.pending = self.pending, None
            return item

    def provide(self, item):
        with self.cond:
            self.pending = item
            self.cond.notify_all()

    # ---- 状态快照（前端轮询侧） ----
    def snapshot(self, since: int) -> dict:
        with self.lock:
            events = []
            if self.world:
                for i, ev in enumerate(self.world.events):
                    if i >= since:
                        events.append({"i": i, "type": ev.type, "actor": ev.actor,
                                       "content": ev.content, "inner": ev.inner,
                                       "round": ev.round})
            chars = []
            if self.world:
                for c in self.world.characters.values():
                    chars.append({"name": c.name, "source": c.source, "mood": c.mood,
                                  "intent": c.current_intent, "props": c.props,
                                  "goal": c.ultimate_goal, "goal_status": c.goal_status,
                                  "exited": c.exited, "is_player": c.is_player,
                                  "location": c.location, "attitudes": c.attitudes})
            stats = dict(self.llm.stats) if self.llm else {}
            tokens = dict(self.llm.tokens) if self.llm else {}
            return {"status": self.status, "waiting": self.waiting, "events": events,
                    "characters": chars, "round": self.world.round if self.world else 0,
                    "scene": self.world.scene if self.world else "",
                    "scene_goal": self.world.scene_goal if self.world else "",
                    "rating": self.world.rating if self.world else "",
                    "locations": self.world.locations if self.world else [],
                    "ended_reason": self.ended_reason, "epilogue": self.epilogue,
                    "stats": stats, "tokens": tokens}


GAME = Game()


# ---------------------------------------------------------------- 引擎线程

def web_menu(g: Game, world: T.World) -> str:
    """替代控制台的暂停菜单：等待网页玩家输入（自动演绎时直接继续）。"""
    if g.auto:
        return "continue"
    g.set_waiting({"type": "menu", "round": world.round})
    item = g.wait_input()
    g.clear_waiting()
    act = (item.get("action") or "continue").strip().lower()
    if act == "end":
        return "end"
    text = (item.get("text") or "").strip()
    if act == "speech" and text:
        world.log(T.GameEvent(type="player_input", actor="玩家", content=text, round=world.round))
    elif act == "env" and text:
        world.log(T.GameEvent(type="env", actor="玩家", content=f"【环境变动】{text}", round=world.round))
    elif act == "module":
        T.export_module(world)
    elif act == "save":
        saves = APP_DIR / "saves"
        saves.mkdir(exist_ok=True)
        if T._ACTIVE_CFG is not None and T._ACTIVE_LLM is not None:
            path = T.save_game(world, T._ACTIVE_CFG, T._ACTIVE_LLM,
                               saves / f"save_{datetime.datetime.now():%Y%m%d_%H%M%S}.json")
            world.log(T.GameEvent(type="narrator", actor="系统",
                                  content=f"（本局已保存：{path.name}，可随时读档续玩）",
                                  round=world.round))
    elif act == "scene" and text:
        world.scene = text
        world.log(T.GameEvent(type="env", actor="玩家",
                              content=f"【场景已更新】{text}", round=world.round))
    return "continue"


def web_char_turn(g: Game, world: T.World, ch: T.Character):
    """替代控制台的玩家角色回合：等待网页输入台词与内心独白。"""
    g.set_waiting({"type": "character", "name": ch.name})
    item = g.wait_input()
    g.clear_waiting()
    speech = (item.get("speech") or "").strip() or "（沉默不语。）"
    inner = (item.get("inner") or "").strip()
    world.log(T.GameEvent(type="speech", actor=ch.name, content=speech,
                          inner=inner, where=ch.location, round=world.round))


def run_game(g: Game, cfg: T.Config, world: T.World):
    llm = T.LLM(cfg)
    g.llm = llm
    g.world = world
    g.status = "running"
    g.ended_reason, g.epilogue = "", ""
    T._ACTIVE_CFG, T._ACTIVE_LLM = cfg, llm   # 供暂停菜单"保存本局"使用

    # 引擎的交互函数替换为网页版（run_round 经模块全局名解析，补丁即时生效）
    T.player_insert = lambda w: web_menu(g, w)
    T.player_character_turn = lambda w, ch: web_char_turn(g, w, ch)

    if not world.events:   # 新开局补场景事件；读档续玩则保留原事件流
        world.log(T.GameEvent(type="env", actor="导演", content=f"【场景】{world.scene}", round=0))
    reason = ""
    while world.round < cfg.max_rounds:
        status = T.run_round(world, llm, cfg)
        if status.startswith("ended:"):
            reason = status[len("ended:"):]
            break
        if web_menu(g, world) == "end":
            reason = "玩家手动结束"
            break
    if not reason:
        reason = f"已达最大轮数 {cfg.max_rounds}"

    g.ended_reason = reason
    g.epilogue = T.director_epilogue(world, llm)
    g.stats_ready = dict(llm.stats)
    g.status = "ended"
    g.clear_waiting()
    save_token_record(cfg, world, llm, reason)


def _parse_props(raw) -> list:
    """道具字段兼容两种格式：逗号分隔字符串（控制台/旧前端）或字符串数组（网页前端）。"""
    if isinstance(raw, list):
        items = raw
    else:
        items = str(raw or "").replace("，", ",").split(",")
    return [str(p).strip() for p in items if str(p).strip()]


def start_game(body: dict) -> tuple[int, dict]:
    if GAME.status == "running":
        return 409, {"error": "已有对局进行中"}
    cfg = T.Config()
    cfg.base_url = body.get("base_url", cfg.base_url).strip() or cfg.base_url
    cfg.model = body.get("model", "").strip() or cfg.model
    cfg.aux_model = body.get("aux_model", "").strip()
    cfg.api_key = body.get("api_key", "").strip() or cfg.api_key
    try:
        cfg.temperature = float(body.get("temperature", 0.7))
        cfg.max_rounds = int(body.get("max_rounds", 12))
        cfg.goal_pressure_limit = int(body.get("goal_pressure_limit", cfg.goal_pressure_limit))
        cfg.no_speech_limit = int(body.get("no_speech_limit", cfg.no_speech_limit))
        cfg.context_window = int(body.get("context_window", cfg.context_window))
        cfg.ctx_scene_pct = int(body.get("ctx_scene_pct", cfg.ctx_scene_pct))
        cfg.ctx_profile_pct = int(body.get("ctx_profile_pct", cfg.ctx_profile_pct))
    except (TypeError, ValueError):
        return 400, {"error": "数值参数格式错误"}
    if not (1024 <= cfg.context_window <= 1000000):
        return 400, {"error": "上下文窗口需在 1024–1000000 之间"}
    for pct in (cfg.ctx_scene_pct, cfg.ctx_profile_pct):
        if not (10 <= pct <= 80):
            return 400, {"error": "上下文预算占比需在 10–80 之间"}
    if cfg.ctx_scene_pct + cfg.ctx_profile_pct > 90:
        return 400, {"error": "场景与人设预算占比之和不能超过 90"}
    weights = body.get("cast_weights")
    if isinstance(weights, dict):
        for k in T.CAST_CRITERIA:
            if k in weights:
                try:
                    v = float(weights[k])
                except (TypeError, ValueError):
                    return 400, {"error": f"权重 {k} 不是数字"}
                if not (0.0 <= v <= 5.0):
                    return 400, {"error": f"权重 {k} 需在 0–5 之间"}
                cfg.cast_weights[k] = v
    cfg.guided = str(body.get("guided", "")).lower() in ("y", "yes", "true", "1")
    cfg.mock = bool(body.get("mock"))
    GAME.auto = bool(body.get("auto"))

    chars = []
    for c in body.get("characters", [])[:6]:
        name = (c.get("name") or "").strip()
        if not name:
            continue
        chars.append(T.Character(
            name=name, source=(c.get("source") or "原创").strip() or "原创",
            persona=(c.get("persona") or "").strip() or "（未填写人设）",
            ultimate_goal=(c.get("goal") or "").strip() or "活下去",
            current_intent=(c.get("intent") or "").strip() or "弄清当前的处境",
            props=_parse_props(c.get("props")),
        ))
    if len(chars) < 2:
        return 400, {"error": "至少需要 2 个角色"}
    role = (body.get("player_role") or "").strip()
    if role in {c.name for c in chars}:
        next(c for c in chars if c.name == role).is_player = True

    rating = body.get("rating", "全年龄向")
    if rating not in T.RATINGS:
        rating = "全年龄向"
    world = T.World(scene=(body.get("scene") or "一个无名的地方").strip(),
                    characters=chars,
                    scene_goal=(body.get("scene_goal") or "").strip(),
                    rating=rating,
                    locations=[s.strip() for s in str(body.get("locations") or "")
                               .replace("，", ",").split(",") if s.strip()][:8])
    thread = threading.Thread(target=run_game, args=(GAME, cfg, world), daemon=True)
    GAME.status = "running"
    GAME.waiting = None
    GAME.pending = None
    thread.start()
    return 200, {"ok": True}


# ---------------------------------------------------------------- token 统计持久化

TOKEN_FILE = APP_DIR / "data" / "token_stats.jsonl"


def save_token_record(cfg: T.Config, world: T.World, llm: T.LLM, reason: str):
    """每局落幕时追加一条 token / 用量记录（JSONL，便于后续分析）。"""
    if cfg.mock:
        return
    rec = {
        "time": __import__("datetime").datetime.now().isoformat(timespec="seconds"),
        "model": cfg.model,
        "aux_model": cfg.aux_model or cfg.model,
        "base_url": cfg.base_url,
        "rounds": world.round,
        "events": len(world.events),
        "ended_reason": reason[:80],
        "tokens": dict(llm.tokens),
        "calls": llm.stats["calls"],
        "parse_fail": llm.stats["parse_fail"],
        "prop_move": llm.stats.get("prop_move", 0),
        "crisis": llm.stats["crisis"],
        "goal_pressure": llm.stats["goal_pressure"],
    }
    try:
        TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(TOKEN_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        pass


def load_token_records(limit: int = 50) -> list:
    try:
        lines = TOKEN_FILE.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines[-limit:]:
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return list(reversed(out))


# ---------------------------------------------------------------- 联网搜索人设

def web_snippets(query: str, limit: int = 4) -> list:
    """搜索取摘要：DuckDuckGo 优先，必应兜底（尽力而为，失败返回空列表）。"""
    import re as _re
    import html as _html
    import urllib.parse
    import urllib.request

    def clean(s: str) -> str:
        s = _html.unescape(_re.sub(r"<[^>]+>", "", s))
        return " ".join(s.split())

    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    # 1) DuckDuckGo
    try:
        url = "https://html.duckduckgo.com/html/?q=" + urllib.parse.quote(query)
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=6) as r:
            html = r.read().decode("utf-8", errors="replace")
        snips = [clean(s) for s in
                 _re.findall(r'class="result__snippet"[^>]*>(.*?)</', html, _re.S)]
        snips = [s for s in snips if s]
        if snips:
            return snips[:limit]
    except Exception:
        pass
    # 2) 必应
    try:
        url = "https://www.bing.com/search?q=" + urllib.parse.quote(query)
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=8) as r:
            html = r.read().decode("utf-8", errors="replace")
        out = []
        for algo in _re.findall(r'<li class="b_algo".*?</li>', html, _re.S)[:limit]:
            m = _re.search(r"<p[^>]*>(.*?)</p>", algo, _re.S)
            s = clean(m.group(1)) if m else ""
            if s:
                out.append(s)
        return out
    except Exception:
        return []


PERSONA_SEARCH_SYSTEM = """你是角色卡撰写员。根据角色名、出处与检索到的网络资料（可能为空），
为「桌面角色扮演」撰写一张简洁可玩的角色卡。严格依据资料；资料不足时用你对该作品的常识；
完全不知道时如实说明，不要编造。只输出 JSON：
{{"persona": "性格/口癖/价值观（80字内）",
  "ultimate_goal": "终极目标（一句话）",
  "current_intent": "开局时的当前意图（一句话）",
  "props": ["随身道具1", "道具2"],
  "note": "资料来源说明（网络资料 / 模型常识 / 未知）"}}"""


def search_persona(body: dict) -> tuple[int, dict]:
    name = (body.get("name") or "").strip()
    if not name:
        return 400, {"error": "请提供角色名"}
    source = (body.get("source") or "").strip()
    cfg = T.Config()
    cfg.base_url = (body.get("base_url") or cfg.base_url).strip() or cfg.base_url
    cfg.model = (body.get("model") or "").strip() or cfg.model
    cfg.api_key = (body.get("api_key") or "").strip() or cfg.api_key
    cfg.guided = False
    cfg.mock = bool(body.get("mock"))

    query = f"{name} {source} 角色 介绍 性格".strip()
    snippets = [] if cfg.mock else web_snippets(query)
    llm = T.LLM(cfg)
    user = (f"角色名：{name}\n出处：{source or '（未填写）'}\n"
            f"【网络检索资料】\n" + ("\n".join(f"- {s}" for s in snippets) if snippets else "（未获取到，请依常识或如实说明）"))
    raw = llm.chat(PERSONA_SEARCH_SYSTEM, user)
    data = T.extract_json(raw) or {}
    if not data.get("persona"):
        return 502, {"error": "人设生成失败，请手动填写", "detail": raw[:200]}
    data["snippets"] = snippets
    return 200, data


# ---------------------------------------------------------------- 模组保存

MODULES_DIR = APP_DIR / "modules"


def save_module(body: dict) -> tuple[int, dict]:
    scene = (body.get("scene") or "").strip()
    chars = body.get("characters") or []
    if not scene or not chars:
        return 400, {"error": "场景与角色不能为空"}
    name = (body.get("module_name") or "未命名模组").strip()
    mod = {"brand": "TALE/桌上剧团", "version": 1,
           "scene": scene, "scene_goal": (body.get("scene_goal") or "").strip(),
           "rating": body.get("rating") or "全年龄向",
           "locations": body.get("locations") or [],
           "characters": chars}
    MODULES_DIR.mkdir(exist_ok=True)
    safe = "".join(c for c in name if c not in '\\/:*?"<>|')[:40] or "未命名模组"
    path = MODULES_DIR / f"module_{safe}.json"
    path.write_text(json.dumps(mod, ensure_ascii=False, indent=2), encoding="utf-8")
    return 200, {"ok": True, "path": str(path)}


# ---------------------------------------------------------------- 读档续玩

def load_save(body: dict) -> tuple[int, dict]:
    if GAME.status == "running":
        return 409, {"error": "已有对局进行中"}
    name = (body.get("file") or "").strip()
    if not name or "/" in name or "\\" in name or ".." in name:
        return 400, {"error": "存档名不合法"}
    path = APP_DIR / "saves" / name
    if not path.exists():
        return 404, {"error": "存档不存在"}
    try:
        cfg, world, tokens, stats = T.load_game(path)
    except (json.JSONDecodeError, KeyError, TypeError) as e:
        return 400, {"error": f"存档损坏：{e}"}
    llm = T.LLM(cfg)
    llm.tokens.update(tokens)
    llm.stats.update(stats)
    thread = threading.Thread(target=run_game, args=(GAME, cfg, world), daemon=True)
    GAME.status = "running"
    GAME.waiting = None
    GAME.pending = None
    thread.start()
    return 200, {"ok": True, "round": world.round}


# ---------------------------------------------------------------- HTTP 服务

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):      # 静默访问日志
        pass

    def _send(self, obj, code=200):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _static(self, path: Path):
        if not path.exists() or not path.is_file():
            self.send_error(404)
            return
        data = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type",
                         mimetypes.guess_type(str(path))[0] or "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        url = urlparse(self.path)
        if url.path in ("/", "/index.html"):
            self._static(PUBLIC / "index.html")
        elif url.path.startswith("/static/"):
            self._static(PUBLIC / url.path[len("/static/"):])
        elif url.path == "/api/state":
            since = int(parse_qs(url.query).get("since", ["0"])[0])
            self._send(GAME.snapshot(since))
        elif url.path == "/api/token_stats":
            self._send({"records": load_token_records()})
        elif url.path == "/api/saves":
            saves = []
            d = APP_DIR / "saves"
            if d.exists():
                for p in sorted(d.glob("save_*.json"), reverse=True):
                    try:
                        head = json.loads(p.read_text(encoding="utf-8"))
                        saves.append({"file": p.name,
                                      "saved_at": head.get("saved_at", ""),
                                      "round": head.get("world", {}).get("round", 0),
                                      "scene": head.get("world", {}).get("scene", "")[:40],
                                      "model": head.get("cfg", {}).get("model", "")})
                    except (json.JSONDecodeError, OSError):
                        continue
            self._send({"saves": saves})
        else:
            self.send_error(404)

    def do_POST(self):
        url = urlparse(self.path)
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length)
        try:
            body = json.loads(raw.decode("utf-8") or "{}")
        except UnicodeDecodeError:
            try:
                body = json.loads(raw.decode("gbk") or "{}")   # 兼容 GBK 编码的客户端
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._send({"error": "请求体不是合法 JSON"}, 400)
                return
        except json.JSONDecodeError:
            self._send({"error": "请求体不是合法 JSON"}, 400)
            return
        if url.path == "/api/new_game":
            code, obj = start_game(body)
            self._send(obj, code)
        elif url.path == "/api/search_persona":
            code, obj = search_persona(body)
            self._send(obj, code)
        elif url.path == "/api/save_module":
            code, obj = save_module(body)
            self._send(obj, code)
        elif url.path == "/api/load_save":
            code, obj = load_save(body)
            self._send(obj, code)
        elif url.path == "/api/input":
            if GAME.status != "running":
                self._send({"error": "当前没有进行中的对局"}, 409)
                return
            GAME.provide(body)
            self._send({"ok": True})
        else:
            self.send_error(404)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=int(__import__("os").environ.get("PORT", 7100)))
    args = ap.parse_args()
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    url = f"http://{args.host}:{args.port}"
    print(f"TALE 桌上剧团 GUI → {url}")
    if FROZEN:
        try:
            import webbrowser
            webbrowser.open(url)          # 打包版双击后自动打开浏览器
        except Exception:
            pass
    server.serve_forever()


if __name__ == "__main__":
    main()
