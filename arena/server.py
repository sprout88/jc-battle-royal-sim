"""
관전 서버.

- SimRunner: 게임을 실시간(배속 조절)으로 돌리고, 끝나면 새 맵으로 다음 판을 자동 시작
- HTTP 서버 (표준 라이브러리만 사용):
    GET  /                    관전 뷰어 (viewer/index.html)
    GET  /api/stream          Server-Sent Events: init / frame / items / crates / series
    GET  /api/state           현재 상태 요약 JSON
    POST /api/control         {"cmd": "pause"|"resume"|"toggle"|"speed"|"step"|"restart"|"auto_restart", ...}
    GET  /api/remote ...      원격 에이전트 API (arena/agents/remote.py 참고)
"""
from __future__ import annotations

import json
import math
import os
import queue
import random
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import config as C
from .agents.remote import RemoteAgent
from .api import Agent
from .engine import Game
from .match import SeriesStats

VIEWER_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "viewer")
STATIC = {"/": ("index.html", "text/html; charset=utf-8"),
          "/index.html": ("index.html", "text/html; charset=utf-8"),
          "/app.js": ("app.js", "application/javascript; charset=utf-8"),
          "/style.css": ("style.css", "text/css; charset=utf-8")}
WEAPON_KEYS = list(C.WEAPONS.keys())
WIDX = {k: i for i, k in enumerate(WEAPON_KEYS)}
OBS_KIND = {"wall": 0, "rock": 1, "tree": 2, "bush": 3, "crate": 4}


def _r(v: float, n: int = 2) -> float:
    return round(v, n)


def _dumps(obj: Any) -> bytes:
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


class SimRunner(threading.Thread):
    def __init__(self, roster_factory: Callable[[], Tuple[List[Agent], List[str]]], cfg: C.GameConfig,
                 seed: Optional[int] = None, speed: float = 1.0, auto_restart: bool = True,
                 gameover_pause: float = 8.0):
        super().__init__(daemon=True)
        self.roster_factory = roster_factory
        self.cfg = cfg
        self.seed_rng = random.Random(seed)
        self.fixed_seed = seed
        self.speed = speed
        self.paused = False
        self.step_req = 0
        self.auto_restart = auto_restart
        self.gameover_pause = gameover_pause
        self.cmd_q: "queue.Queue[Dict[str, Any]]" = queue.Queue()
        self.cond = threading.Condition()
        self.payloads: Dict[str, Tuple[int, bytes]] = {k: (0, b"") for k in ("init", "frame", "items", "crates", "series")}
        self.game: Optional[Game] = None
        self.agents: List[Agent] = []
        self.game_no = 0
        self.series = SeriesStats()
        self.stop_flag = False
        self.remote: Dict[int, RemoteAgent] = {}
        self.next_in = 0.0
        self._items_ver = -1
        self._crates_ver = -1
        self._dbg_wall = 0.0
        self._restart_seed: Optional[int] = None
        self.error: Optional[str] = None

    # ================================================================ 퍼블리시
    def _publish(self, name: str, obj: Any) -> None:
        data = _dumps(obj)
        with self.cond:
            seq = self.payloads[name][0] + 1
            self.payloads[name] = (seq, data)
            self.cond.notify_all()

    def snapshot(self) -> Dict[str, Tuple[int, bytes]]:
        return dict(self.payloads)

    def _publish_init(self, g: Game) -> None:
        obstacles = []
        for o in g.obstacles:
            if o.shape == "circle":
                obstacles.append([o.id, OBS_KIND[o.kind], 0, _r(o.x), _r(o.y), _r(o.r), 0])
            else:
                obstacles.append([o.id, OBS_KIND[o.kind], 1, _r(o.x0), _r(o.y0), _r(o.x1), _r(o.y1)])
        self._publish("init", {
            "game": self.game_no, "seed": g.seed, "size": g.size, "lockstep": g.lockstep,
            "obstacles": obstacles,
            "buildings": [[_r(b.x0), _r(b.y0), _r(b.x1), _r(b.y1), b.kind] for b in g.buildings],
            "players": [{"id": p.id, "name": p.name, "agent": p.agent_key, "label": p.label, "color": p.color}
                        for p in g.players],
            "weapons": {k: {"name": w.name, "color": w.color, "ammo": w.ammo, "mag": w.mag, "reload": w.reload,
                            "range": w.range} for k, w in C.WEAPONS.items()},
            "weaponKeys": WEAPON_KEYS,
            "items": {k: {"name": s.name, "cat": s.cat, "short": s.short, "color": s.color, "level": s.level}
                      for k, s in C.ITEMS.items()},
            "capacity": {k: list(v) for k, v in C.CAPACITY.items()},
            "scopeVision": {str(k): v for k, v in C.SCOPE_VISION.items()},
            "consumables": {k: {"name": c.name, "time": c.time} for k, c in C.CONSUMABLES.items()},
            "zonePhases": len(C.ZONE_PHASES),
        })
        self._items_ver = -1
        self._crates_ver = -1

    def _publish_frame(self, g: Game) -> None:
        z = g.zone
        players = []
        inv: Dict[str, Any] = {}
        sees: Dict[str, List[int]] = {}
        for p in g.players:
            flags = ((1 if p.fired_t > 0 else 0) | (2 if p.reload_t > 0 else 0) | (4 if p.use_key else 0)
                     | (8 if p.in_bush else 0) | (16 if p.slow_t > 0 else 0) | (32 if p.outside else 0))
            players.append([p.id, _r(p.x), _r(p.y), _r(p.angle, 3), _r(p.hp, 1), _r(p.boost, 1),
                            1 if p.alive else 0, p.active, flags, p.vision])
            reload_prog = -1.0
            if p.reload_t > 0 and p.active in (0, 1) and p.slots[p.active] is not None:
                total = C.WEAPONS[p.slots[p.active].key].reload
                reload_prog = _r(1.0 - p.reload_t / max(1e-6, total), 2)
            use = None
            if p.use_key:
                total = C.CONSUMABLES[p.use_key].time
                use = [p.use_key, _r(1.0 - p.use_t / max(1e-6, total), 2)]
            inv[str(p.id)] = {
                "w": [[g_.key, g_.mag] if g_ is not None else None for g_ in p.slots],
                "am": [p.ammo["light"], p.ammo["heavy"], p.ammo["shell"]],
                "it": [p.items["bandage"], p.items["medkit"], p.items["soda"], p.items["pills"]],
                "g": [p.vest, p.helmet, p.pack, p.scope],
                "k": p.kills, "dd": _r(p.damage_dealt, 0), "dt": _r(p.damage_taken, 0), "sh": p.shots,
                "hi": p.hits, "pk": p.items_picked, "hu": p.heals_used,
                "pl": p.placement or 0, "kl": p.killer if p.killer is not None else -1, "kb": p.killed_by or "",
                "rl": reload_prog, "us": use, "in": p.intent, "er": p.error,
            }
            if p.alive:
                sees[str(p.id)] = p.seen_ids
        bullets = [[_r(b.x), _r(b.y), _r(b.vx, 1), _r(b.vy, 1), WIDX.get(b.weapon, 0)] for b in g.bullets]
        fx = [[k, _r(x), _r(y), _r(a, 2), WIDX.get(w, -1)] for (k, x, y, a, w) in g.fx[-300:]]
        g.fx.clear()
        g.new_feed.clear()
        frame = {
            "game": self.game_no, "t": _r(g.time, 2), "tick": g.tick, "alive": g.alive_count,
            "total": len(g.players), "speed": self.speed, "paused": self.paused, "over": g.over,
            "waiting": [g.players[i].name for i in g.waiting_on] if g.lockstep else [],
            "zone": [_r(z.x), _r(z.y), _r(z.r), _r(z.nx), _r(z.ny), _r(z.nr), z.phase, 1 if z.shrinking else 0,
                     _r(max(0.0, z.timer), 1), z.dps],
            "p": players, "inv": inv, "sees": sees, "b": bullets, "fx": fx, "feed": g.feed[-10:],
        }
        now_wall = time.time()
        if now_wall - self._dbg_wall >= 0.4 or g.over:      # AI 내부 상태는 초당 2.5번만 (대역폭 절약)
            self._dbg_wall = now_wall
            dbg = {}
            for p in g.players:
                lines = self._debug_lines(g, p) if p.alive else []
                if lines:
                    dbg[str(p.id)] = lines
            frame["dbg"] = dbg
        if g.over:
            frame["result"] = g.result
            frame["nextIn"] = _r(self.next_in, 1) if self.auto_restart else -1
        self._publish("frame", frame)
        if g.items_version != self._items_ver:
            self._items_ver = g.items_version
            self._publish("items", [[it.id, it.type, _r(it.x), _r(it.y), it.qty] for it in g.items.values()])
        if g.crates_version != self._crates_ver:
            self._crates_ver = g.crates_version
            self._publish("crates", [[o.id, _r(o.hp, 0)] for o in g.crates if o.alive])

    @staticmethod
    def _debug_lines(g: Game, p) -> List[str]:
        fn = getattr(g.agents[p.id], "debug_lines", None)
        if fn is None:
            return []
        try:
            lines = fn()
        except Exception:  # 에이전트 코드의 오류가 방송을 멈추지 않게
            return []
        if not isinstance(lines, (list, tuple)):
            return []
        return [str(x)[:200] for x in lines[:8]]

    # ================================================================ 제어
    def command(self, cmd: Dict[str, Any]) -> None:
        self.cmd_q.put(cmd)

    def _handle_commands(self) -> bool:
        """True 를 돌려주면 현재 판을 즉시 끝내고 새 판 시작."""
        restart = False
        while True:
            try:
                c = self.cmd_q.get_nowait()
            except queue.Empty:
                break
            name = c.get("cmd")
            if name == "pause":
                self.paused = True
            elif name == "resume":
                self.paused = False
            elif name == "toggle":
                self.paused = not self.paused
            elif name == "speed":
                try:
                    v = float(c.get("value", 1))
                    self.speed = v if v > 0 else 0.0          # 0 = 최대 속도
                except (TypeError, ValueError):
                    pass
            elif name == "step":
                self.paused = True
                self.step_req += max(1, int(c.get("n", 1)))
            elif name == "restart":
                seed = c.get("seed")
                self._restart_seed = int(seed) if isinstance(seed, (int, float)) else None
                restart = True
            elif name == "auto_restart":
                self.auto_restart = bool(c.get("value", True))
        return restart

    # ================================================================ 메인 루프
    def run(self) -> None:
        try:
            while not self.stop_flag:
                self._start_game()
                restarted = self._play()
                if self.stop_flag:
                    break
                if not restarted:
                    self._after_game()
        except Exception as e:  # 서버가 조용히 죽지 않도록
            import traceback
            traceback.print_exc()
            self.error = f"{type(e).__name__}: {e}"

    def _close_agents(self) -> None:
        for a in self.agents:
            try:
                a.close()
            except Exception:
                pass

    def _start_game(self) -> None:
        self._close_agents()
        agents, names = self.roster_factory()
        if self._restart_seed is not None:
            seed = self._restart_seed
            self._restart_seed = None
        elif self.fixed_seed is not None and self.game_no == 0:
            seed = self.fixed_seed
        else:
            seed = self.seed_rng.randrange(1 << 30)
        g = Game(agents, self.cfg, names=names, seed=seed)
        g.record_fx = True
        self.agents = agents
        self.game = g
        self.game_no += 1
        self.remote = {p.id: a for p, a in zip(g.players, agents) if isinstance(a, RemoteAgent)}
        self._publish_init(g)
        self._publish_frame(g)
        print(f"[game {self.game_no}] seed={seed} map={g.size:.0f} players={len(agents)}", flush=True)

    def _play(self) -> bool:
        g = self.game
        assert g is not None
        dt = C.DT
        last = time.perf_counter()
        acc = 0.0
        last_pub = 0.0
        while not g.over and not self.stop_flag:
            if self._handle_commands():
                return True
            now = time.perf_counter()
            stepped = 0
            if self.paused:
                while self.step_req > 0 and not g.over:
                    if g.step():
                        self.step_req -= 1
                        stepped += 1
                    else:
                        break
                last = now
                acc = 0.0
            elif self.speed <= 0:              # 최대 속도
                deadline = now + 1.0 / 30
                while time.perf_counter() < deadline and not g.over:
                    if not g.step():
                        break
                    stepped += 1
                last = time.perf_counter()
            else:
                acc = min(acc + (now - last) * self.speed, 0.5 * max(1.0, self.speed))
                last = now
                while acc >= dt and not g.over:
                    if not g.step():
                        acc = 0.0
                        break
                    acc -= dt
                    stepped += 1
                    if time.perf_counter() - now > 0.05:     # 컴퓨터가 못 따라가면 배속을 포기
                        acc = 0.0
                        break
            t = time.perf_counter()
            if t - last_pub >= 1.0 / 30 or g.over:
                self._publish_frame(g)
                last_pub = t
            if stepped == 0:
                time.sleep(0.004)
            else:
                time.sleep(0.0005)
        self._publish_frame(g)
        return False

    def _after_game(self) -> None:
        g = self.game
        if g is None or g.result is None:
            return
        self.series.add(g.result)
        self._publish("series", self.series.to_dict())
        w = g.result["winner"]
        print(f"[game {self.game_no}] 우승: {w['name']} ({w['agent']}) 킬 {w['kills']}, {g.result['time']:.0f}s", flush=True)
        self.next_in = self.gameover_pause
        last = time.perf_counter()
        while not self.stop_flag:
            if self._handle_commands():
                return
            now = time.perf_counter()
            if self.auto_restart and not self.paused:
                self.next_in -= now - last
                if self.next_in <= 0:
                    return
            last = now
            self._publish_frame(g)
            time.sleep(0.25)

    # ================================================================ API 도우미
    def state_summary(self) -> Dict[str, Any]:
        g = self.game
        if g is None:
            return {"status": "starting"}
        return {
            "game": self.game_no, "seed": g.seed, "time": round(g.time, 2), "tick": g.tick, "over": g.over,
            "alive": g.alive_count, "speed": self.speed, "paused": self.paused, "lockstep": g.lockstep,
            "players": [{"id": p.id, "name": p.name, "agent": p.agent_key, "alive": p.alive, "hp": round(p.hp, 1),
                         "kills": p.kills, "placement": p.placement, "intent": p.intent} for p in g.players],
            "result": g.result, "series": self.series.to_dict(), "error": self.error,
        }


class Handler(BaseHTTPRequestHandler):
    runner: SimRunner = None  # type: ignore
    server_version = "AIShooterFight/1.0"

    def log_message(self, fmt: str, *args: Any) -> None:     # 조용히
        pass

    # ---------------------------------------------------------------- 공통
    def _send(self, code: int, body: bytes, ctype: str = "application/json; charset=utf-8") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj: Any, code: int = 200) -> None:
        self._send(code, _dumps(obj))

    def _body(self) -> Dict[str, Any]:
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0 or n > 1_000_000:
            return {}
        try:
            data = json.loads(self.rfile.read(n).decode("utf-8"))
            return data if isinstance(data, dict) else {}
        except (ValueError, UnicodeDecodeError):
            return {}

    def _query(self) -> Dict[str, str]:
        from urllib.parse import parse_qs, urlsplit
        q = parse_qs(urlsplit(self.path).query)
        return {k: v[-1] for k, v in q.items()}

    # ---------------------------------------------------------------- GET
    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path in STATIC:
            fn, ctype = STATIC[path]
            try:
                with open(os.path.join(VIEWER_DIR, fn), "rb") as f:
                    self._send(200, f.read(), ctype)
            except OSError:
                self._send(404, b"not found", "text/plain")
            return
        if path == "/api/stream":
            self._stream()
            return
        if path == "/api/state":
            self._json(self.runner.state_summary())
            return
        if path == "/api/remote":
            r = self.runner
            g = r.game
            self._json({"game": r.game_no, "lockstep": bool(g and g.lockstep),
                        "players": [{"id": pid, "name": g.players[pid].name} for pid in sorted(r.remote)] if g else []})
            return
        if path.startswith("/api/remote/"):
            self._remote_get(path)
            return
        self._send(404, b"not found", "text/plain")

    def _remote_agent(self, path: str) -> Tuple[Optional[RemoteAgent], List[str]]:
        parts = path.strip("/").split("/")       # api remote <pid> <what>
        if len(parts) < 4:
            return None, parts
        try:
            pid = int(parts[2])
        except ValueError:
            return None, parts
        return self.runner.remote.get(pid), parts

    def _remote_get(self, path: str) -> None:
        agent, parts = self._remote_agent(path)
        if agent is None:
            self._json({"error": "해당 id의 원격 슬롯이 없습니다. --roster 에 remote=1 을 넣었는지 확인하세요."}, 404)
            return
        what = parts[3]
        if what == "info":
            self._json({"game": self.runner.game_no, "info": agent.info_dict})
        elif what == "obs":
            q = self._query()
            try:
                since = int(q.get("since", "0"))
                wait = float(q.get("wait", "5"))
            except ValueError:
                since, wait = 0, 5.0
            game_no = self.runner.game_no
            seq, obs, over = agent.wait_obs(since, wait)
            self._json({"game": game_no, "seq": seq, "over": over, "obs": obs,
                        "result": agent.result if over else None})
        else:
            self._json({"error": "unknown"}, 404)

    def _stream(self) -> None:
        r = self.runner
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        sent = {k: -1 for k in ("init", "items", "crates", "series", "frame")}
        last_beat = time.time()
        try:
            while not r.stop_flag:
                with r.cond:
                    r.cond.wait_for(lambda: any(r.payloads[k][0] != sent[k] for k in sent), timeout=10.0)
                    snap = r.snapshot()
                wrote = False
                for name in ("init", "items", "crates", "series", "frame"):
                    seq, data = snap[name]
                    if seq != sent[name] and data:
                        self.wfile.write(b"event: " + name.encode() + b"\ndata: " + data + b"\n\n")
                        sent[name] = seq
                        wrote = True
                    elif seq != sent[name]:
                        sent[name] = seq
                if not wrote and time.time() - last_beat > 10:
                    self.wfile.write(b": ping\n\n")
                    wrote = True
                if wrote:
                    self.wfile.flush()
                    last_beat = time.time()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            return

    # ---------------------------------------------------------------- POST
    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/api/control":
            cmd = self._body()
            if not cmd.get("cmd"):
                self._json({"error": "cmd 필요"}, 400)
                return
            self.runner.command(cmd)
            self._json({"ok": True})
            return
        if path.startswith("/api/remote/") and path.endswith("/action"):
            agent, _ = self._remote_agent(path)
            if agent is None:
                self._json({"error": "해당 id의 원격 슬롯이 없습니다"}, 404)
                return
            seq = agent.submit(self._body())
            self._json({"ok": True, "seq": seq})
            return
        self._json({"error": "not found"}, 404)


def serve(runner: SimRunner, host: str = "127.0.0.1", port: int = 8765, open_browser: bool = True) -> None:
    Handler.runner = runner
    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.daemon_threads = True
    runner.start()
    url = f"http://{'127.0.0.1' if host in ('0.0.0.0', '') else host}:{port}/"
    print(f"관전 뷰어: {url}   (Ctrl+C 로 종료)", flush=True)
    if open_browser:
        try:
            import webbrowser
            threading.Timer(0.8, lambda: webbrowser.open(url)).start()
        except Exception:
            pass
    try:
        httpd.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        print("\n종료 중...")
    finally:
        runner.stop_flag = True
        with runner.cond:
            runner.cond.notify_all()
        runner._close_agents()
        httpd.server_close()
