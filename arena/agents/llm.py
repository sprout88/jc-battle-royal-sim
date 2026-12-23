"""
LLM(Claude) 지휘관 에이전트  —  --roster llm=1

상용 LLM은 응답에 수 초가 걸리므로 30Hz로 직접 조이스틱을 잡게 하면 게임이 안 됩니다.
그래서 2계층 구조를 씁니다.

    [Claude]   몇 초마다 + 중요한 순간(새 적 발견, 피격, 목표 사망 등)에
               '상황 보고서'(텍스트)를 읽고 전략 명령을 JSON으로 내림
                  goal  = loot / explore / attack / retreat / hide / heal / zone / move_to / hold / auto
                  stance= aggressive / balanced / cautious,  target_id, x, y, thought, memo
    [자동조종]  TacticalBot 이 그 명령을 실시간으로 수행 (길찾기, 리드샷, 버스트/무빙, 회피, 재장전)

- API 호출은 백그라운드 스레드에서 돌아서, 생각하는 동안에도 게임(과 자동조종)은 계속 진행됩니다.
- --lockstep 으로 실행하면 Claude가 답할 때까지 게임 시간이 멈춥니다(공정 비교용).
- 인증 정보가 없거나 anthropic 패키지가 없으면 자동조종만으로 플레이합니다(상세 패널에 이유 표시).
- ARENA_LLM_MOCK=1 (또는 mock=True)이면 API 대신 간단한 가짜 두뇌로 배관만 시험합니다.

옵션 (run.py: --llm-model / --llm-interval / --llm-effort)
    model     기본 claude-opus-5-5
    interval  정기 판단 주기(게임 초, 기본 3.0)
    effort    low(기본) / medium / high / xhigh / max  — 높을수록 신중하지만 느리고 비쌈
"""
from __future__ import annotations

import json
import math
import os
import random
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from .. import config as C
from .. import toolkit as T
from ..api import Action, GameInfo, Observation
from ..geometry import angle_to
from .tactical import TacticalBot

DEFAULT_MODEL = "claude-opus-5-5"
GOALS = ["auto", "loot", "explore", "attack", "retreat", "hide", "heal", "zone", "move_to", "hold"]
STANCES: Dict[str, Dict[str, float]] = {
    "aggressive": dict(aggression=0.85, caution=0.3, greed=0.5),
    "balanced": dict(aggression=0.55, caution=0.5, greed=0.6),
    "cautious": dict(aggression=0.3, caution=0.8, greed=0.7),
}
# 구조화 출력(JSON 스키마). 숫자 범위 제약은 지원되지 않으므로 코드에서 검증한다.
ORDER_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "goal": {"type": "string", "enum": GOALS},
        "stance": {"type": "string", "enum": list(STANCES)},
        "target_id": {"type": "integer"},
        "x": {"type": "number"},
        "y": {"type": "number"},
        "thought": {"type": "string"},
        "memo": {"type": "string"},
    },
    "required": ["goal", "stance", "target_id", "x", "y", "thought", "memo"],
    "additionalProperties": False,
}
# 서버 측 거절(refusal) 폴백을 지원하는 모델. (Haiku 계열은 지원하지 않으므로 보내지 않음)
FALLBACK_MODELS = {"claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5", "claude-fable-5", "claude-fable-5-1",
                   "claude-fable-5-2", "claude-mythos-5", "claude-mythos-5-1", "claude-mythos-5-2"}
FALLBACK_BETA = "server-side-fallback-2026-07-01"
_WARNED: set = set()


def _warn_once(msg: str) -> None:
    if msg not in _WARNED:              # 판마다 새 에이전트가 생겨도 같은 경고는 한 번만
        _WARNED.add(msg)
        print(msg, flush=True)

SYSTEM_RULES = """You are the strategic commander of one player in AI Shooter Fight, a top-down 2D battle-royale simulation. Around 20 AI players start unarmed on a procedurally generated map; the last one alive wins (if time runs out, the healthiest survivor wins).

You do not steer frame by frame. A built-in tactical autopilot carries out your orders in real time: path-finding, aiming with lead, burst fire with strafing, dodging bullets, reloading, weapon switching and picking up items. Every few seconds, and right away when something important happens (a new enemy appears, you get hit, your target dies), you get a situation report and choose the order the autopilot follows until your next decision. Unless the match runs in lockstep mode the game keeps running while you think, so prefer orders that stay sensible for several seconds.

How the game works
- Coordinates are meters; x grows to the right and y grows downward. Player radius 1 m, base speed 7 m/s.
- Fog of war: you only see enemies inside your vision radius (scope 1x: 24 m, 2x: 32, 4x: 44, 8x: 60). Walls block sight. A player inside a bush is invisible from more than 4 m away unless they fired in the last second. Enemies see you under the same rules.
- Information leaks: gunshots are heard from far away (reports give an approximate position), and when a bullet hits or passes near you, you learn where it was fired from.
- Firing slows you down (heavier guns slow you more) and moving makes your shots spread more. Standing still wins trades but makes you easy to hit; the autopilot alternates bursts and strafing.
- Armor: a vest reduces body damage and a helmet reduces headshot damage by 25/38/50% at level 1/2/3. 15% of hits are headshots (x1.5 damage).
- Healing is slow and you move at half speed meanwhile: bandage 3 s (+15 HP, only up to 75 HP), medkit 6 s (back to 100). Boost items (soda +25, pills +50 boost) regenerate 1 HP per second while boost lasts, and boost of 50 or more gives +8% speed.
- Every fight spends ammo and healing items. Loot is scattered across the map: more and better inside buildings, the best in the bunker. Crates can be broken with fists for loot. Killed players drop everything they carried.
- The safe zone shrinks in 6 phases. Outside it you lose HP every second (1, 2, 4, 7, 10, 15 per phase), so being caught outside late is deadly.
- Backpack level raises carrying capacity. A scope permanently enlarges your vision.

Weapons (damage per bullet, seconds between shots, magazine, reload seconds, effective range m, ammo type, speed multiplier while firing):
{weapons}

Your order
goal, what the autopilot pursues:
- auto: the autopilot decides everything by itself.
- loot: collect the most useful items, near (x, y) if given.
- explore: search unexplored buildings for loot, or go to (x, y) if given.
- attack: engage enemy target_id. If it is not visible, the autopilot hunts its last known position.
- retreat: break contact and move away from enemies, toward the safe zone.
- hide: sit in the bush nearest to (x, y), or nearest to you, and ambush: hold fire until an enemy comes close, then strike.
- heal: use the best healing item now.
- zone: move into the next safe circle now.
- move_to: walk to (x, y).
- hold: stay where you are and watch the last threat direction.
Whatever the goal, the autopilot still leaves the zone damage area on its own when it must, and for goals other than attack, retreat and hide it reacts to enemies it meets according to the stance.
stance: aggressive fights almost anyone, cautious fights only with a clear advantage, balanced is in between.
target_id: an enemy id from the report, or -1. x and y: map coordinates, or -1 when not used.
thought: one short sentence in Korean (at most about 50 characters), shown to spectators, explaining your decision.
memo: brief notes to your future self, such as plans or enemy intel. It comes back in your next report. Keep it under 300 characters."""


def _weapon_table() -> str:
    rows = []
    for k, w in C.WEAPONS.items():
        if k == "fists":
            rows.append(f"- fists: {w.damage:g} melee damage, reach {w.reach:g} m, every {w.interval:g} s; also breaks crates")
            continue
        dmg = f"{w.damage:g}x{w.pellets}" if w.pellets > 1 else f"{w.damage:g}"
        rows.append(f"- {k}: {dmg} dmg, every {w.interval:g} s, mag {w.mag}, reload {w.reload:g} s, "
                    f"range {w.range:g}, {w.ammo} ammo, x{w.fire_slow:g} speed while firing")
    return "\n".join(rows)


def _supports_effort(model: str) -> bool:
    return not (model.startswith("claude-3") or model.startswith("claude-haiku-4") or model.startswith("claude-sonnet-4-5"))


class LLMAgent(TacticalBot):
    key = "llm"
    label = "AI"
    name_prefix = "Claude"
    profile = "balanced"
    think_every = 2

    def __init__(self, **kw: Any):
        super().__init__(**kw)
        self.model = str(kw.get("model") or DEFAULT_MODEL)
        self.interval = float(kw.get("interval") or 3.0)
        self.urgent_gap = float(kw.get("urgent_gap", 1.0))
        self.effort = str(kw.get("effort") or "low")
        self.max_tokens = int(kw.get("max_tokens", 4000))
        self.timeout = float(kw.get("timeout", 40.0))
        self.mock = bool(kw.get("mock")) or os.environ.get("ARENA_LLM_MOCK") == "1"
        self.use_fallbacks = bool(kw.get("fallbacks", True)) and self.model in FALLBACK_MODELS
        self.base_P = dict(self.P)
        self._lock = threading.Lock()
        self._client: Any = None
        self.disabled: Optional[str] = None
        # 전체 판에 걸친 통계
        self.calls = 0
        self.errors = 0
        self.lat_sum = 0.0
        self.tok_in = 0
        self.tok_out = 0
        self.tok_cache = 0

    # ================================================================ 수명주기
    def on_game_start(self, info: GameInfo) -> None:
        super().on_game_start(info)
        self.lockstep = info.lockstep
        self.order: Dict[str, Any] = {"goal": "auto", "stance": "balanced", "target_id": -1, "x": -1.0, "y": -1.0,
                                      "thought": "상황 파악 중", "memo": "", "t": 0.0}
        self.memo = ""
        self.thought = "상황 파악 중"
        self._inflight = False
        self._inflight_since = 0.0
        self._result: Optional[Dict[str, Any]] = None       # 백그라운드 스레드 → 메인 스레드
        self._last_call_t = -99.0
        self._next_call_t = 0.5
        self._urgent: Optional[str] = None
        self._reported_enemies: set = set()
        self._ev_log: List[Tuple[float, str]] = []
        self._arrived = False
        self.last_error = ""
        self._bad_requests = 0
        self._mock_rng = random.Random(info.seed * 31 + info.player_id)
        self.system_blocks = self._build_system(info)
        if self.mock or self.disabled:
            return
        try:
            import anthropic  # noqa: F401
        except ImportError:
            self.disabled = "anthropic 패키지 없음 (pip install anthropic)"
            _warn_once(f"[llm] {self.disabled} → 자동조종만 사용")
            return
        if self._client is None:
            # 자격 증명: ANTHROPIC_API_KEY, 또는 `ant auth login` 프로필을 자동으로 찾음
            try:
                self._client = anthropic.Anthropic(timeout=self.timeout, max_retries=1)
            except Exception as e:  # noqa: BLE001 - 자격 증명이 없으면 생성 단계에서 실패할 수 있음
                self.disabled = f"Claude 클라이언트를 만들 수 없음 ({type(e).__name__}: {e})"[:200]
                _warn_once(f"[llm] {self.disabled} → `ant auth login` 또는 ANTHROPIC_API_KEY 설정 필요")

    def ready(self) -> bool:
        if not self.lockstep:
            return True
        with self._lock:
            if not self._inflight:
                return True
            return time.time() - self._inflight_since > self.timeout + 5.0   # 멈춤 방지

    def act(self, obs: Observation) -> Action:
        self._take_result(obs)
        a = super().act(obs)               # 기억 갱신 → (명령 반영된) 판단 → 실행 → 반사신경
        self._log_events(obs)
        self._maybe_call(obs)
        a.intent = f"「{self.thought}」 {self.intent}"[:300]
        return a

    def on_game_end(self, result: Dict[str, Any]) -> None:
        if self.calls:
            print(f"[llm] {self.info.name}: 호출 {self.calls}회, 평균 {self.lat_sum / self.calls:.1f}s, "
                  f"토큰 in {self.tok_in} (캐시 {self.tok_cache}) / out {self.tok_out}, 오류 {self.errors}")

    def debug_lines(self) -> List[str]:
        if not hasattr(self, "order"):
            return []
        src = "모의(mock)" if self.mock else self.model
        if self.disabled:
            return [f"LLM 꺼짐: {self.disabled}", "자동조종(balanced)으로 플레이 중"]
        avg = self.lat_sum / self.calls if self.calls else 0.0
        o = self.order
        lines = [f"{src} · effort {self.effort} · 호출 {self.calls} · 평균 {avg:.1f}s"
                 + (" · 생각 중…" if self._inflight else ""),
                 f"명령: {o['goal']} / {o['stance']}"
                 + (f" / 대상 #{o['target_id']}" if o["target_id"] >= 0 else "")
                 + (f" / ({o['x']:.0f},{o['y']:.0f})" if o["x"] >= 0 else ""),
                 f"토큰 in {self.tok_in} (캐시 {self.tok_cache}) · out {self.tok_out}"]
        if self.memo:
            lines.append(f"메모: {self.memo}")
        if self.last_error:
            lines.append(f"최근 오류: {self.last_error}")
        return lines

    # ================================================================ 명령 → 전술 모드
    def _decide(self, obs: Observation) -> None:
        o = self.order
        if self.disabled or o["goal"] == "auto":
            super()._decide(obs)
            return
        me, z, now = obs.me, obs.zone, obs.time
        shrink = self.shrink_times[min(z.phase, len(self.shrink_times) - 1)]
        zx, zy, self.urgency = T.zone_plan(z, me, shrink)
        self.zone_pt = (zx, zy)
        goal, tid = o["goal"], o["target_id"]
        has_pt = o["x"] >= 0 and o["y"] >= 0
        px, py = o["x"], o["y"]
        vis = {p.id: p for p in obs.players}
        armed = T.armed(me)

        # 생존 본능: 자기장 밖이면 (바로 붙은 적과 싸우는 중이 아닌 한) 무조건 안으로
        if self.urgency >= 1.0 and goal != "zone":
            if not (armed and any(p.dist < 6 for p in obs.players)):
                self._set("zone", None, now)
                return
        if goal == "attack":
            if tid in vis:
                self._set("fight", tid, now)
            elif obs.players:
                self._set("fight", self._pick_target(me, obs.players, now).id, now)
            elif tid in self.enemy_mem:
                self._set("hunt", tid, now)
            else:
                super()._decide(obs)
            return
        if goal == "retreat":
            if obs.players:
                self._set("flee", min(obs.players, key=lambda p: p.dist).id, now)
            else:
                recent = [t for t in self.threats if now - t[2] < 6 and t[3] >= 0.7]
                if recent:
                    self._set("evade", (round(recent[-1][0]), round(recent[-1][1])), now)
                else:
                    self._set("zone", None, now)
            return
        if goal == "heal":
            h = self._heal_choice(me) or self._any_heal(me)
            if h:
                self._set("heal", h, now)
            else:
                super()._decide(obs)
            return
        if obs.players:
            if goal == "hide" and self.mode == "camp" and armed:
                near = min(obs.players, key=lambda p: p.dist)
                wkey = self._best_gun_key(me, near.dist)
                ambush = max(8.0, T.PREFERRED_RANGE.get(wkey, 10.0) * 1.1)
                hit = any(now - t[2] < 1.5 and t[3] >= 1.0 for t in self.threats)
                if near.dist <= ambush or hit:
                    self._set("fight", near.id, now)          # 기습!
                return
            super()._decide(obs)                              # 적이 보이면 stance 대로 교전/도주
            return
        if any(now - t[2] < 2.0 and t[3] >= 1.0 for t in self.threats):
            super()._decide(obs)                              # 방금 맞았다 → 엄폐/추적은 자동조종
            return
        if goal == "zone":
            self._set("zone", None, now)
        elif goal == "loot":
            if has_pt:
                iid, score = self._best_item_near(me, now, z, px, py, 30.0)
            else:
                iid, score = self._best_item(me, now, z)
            if iid is not None and score > 0.05:
                self._set("loot", iid, now)
            elif has_pt and math.hypot(px - me.x, py - me.y) > 6:
                self._set("goto", (px, py), now)
            else:
                cid = self._best_crate(me, z, now, armed)
                if cid is not None:
                    self._set("crate", cid, now)
                else:
                    self._set("explore", None, now)
        elif goal == "explore":
            if has_pt and not self._arrived:
                self._set("goto", (px, py), now)
            else:
                self._set("explore", None, now)
        elif goal == "move_to":
            if has_pt and not self._arrived:
                self._set("goto", (px, py), now)
            else:
                self._set("hold", None, now)
        elif goal == "hide":
            self._set("camp", None, now)
        elif goal == "hold":
            self._set("hold", None, now)
        else:
            super()._decide(obs)

    def _any_heal(self, me) -> Optional[str]:
        for k in ("medkit", "bandage", "pills", "soda"):
            if me.items.get(k, 0) > 0 and not (k == "bandage" and me.hp >= 75):
                return k
        return None

    def _best_gun_key(self, me, d: float) -> str:
        slot = T.best_slot_for(me, d)
        w = me.weapons[slot] if slot < 2 else None
        return w.key if w is not None else "fists"

    def _best_item_near(self, me, now: float, z, x: float, y: float, r: float) -> Tuple[Optional[int], float]:
        saved = self.items_mem
        self.items_mem = {k: v for k, v in saved.items() if math.hypot(v[1] - x, v[2] - y) <= r}
        try:
            return self._best_item(me, now, z)
        finally:
            self.items_mem = saved

    def _do_goto(self, obs: Observation, a: Action) -> None:
        me, now = obs.me, obs.time
        tx, ty = self.target
        d = math.hypot(tx - me.x, ty - me.y)
        if d < 2.0:
            if not self._arrived:
                self._arrived = True
                self._urgent = self._urgent or "you arrived at the ordered point"
            self._do_hold(obs, a)
            return
        a.move = self._go(me, tx, ty, now, 1.5)
        self.intent = f"이동 → ({tx:.0f},{ty:.0f}) {d:.0f}m"

    def _do_hold(self, obs: Observation, a: Action) -> None:
        me, now = obs.me, obs.time
        recent = [t for t in self.threats if now - t[2] < 8]
        if recent:
            a.aim = angle_to(me.x, me.y, recent[-1][0], recent[-1][1])
        else:
            self.scan_angle += 0.03
            a.aim = self.scan_angle
        self.intent = "자리 사수 (경계 중)"

    def _do_camp(self, obs: Observation, a: Action) -> None:
        super()._do_camp(obs, a)
        if obs.players:
            near = min(obs.players, key=lambda p: p.dist)
            a.aim = angle_to(obs.me.x, obs.me.y, near.x, near.y)
            self.intent = f"매복 — {near.name} 관찰 중 ({near.dist:.0f}m)"

    # ================================================================ Claude 호출
    def _log_events(self, obs: Observation) -> None:
        now = obs.time
        for ev in obs.events:
            et = ev.get("type")
            if et == "hit_taken":
                fx, fy = ev["from"]
                self._ev_log.append((now, f"hit by {ev.get('weapon')} for {ev.get('damage', 0):.0f} damage, "
                                          f"fired from ({fx:.0f},{fy:.0f})"))
                self._urgent = self._urgent or "you were hit"
            elif et == "near_miss":
                fx, fy = ev["from"]
                self._ev_log.append((now, f"bullet flew past you, fired from ({fx:.0f},{fy:.0f})"))
            elif et == "sound" and ev.get("kind") == "gunshot":
                sx, sy = ev["pos"]
                self._ev_log.append((now, f"heard {ev.get('weapon')} gunshot near ({sx:.0f},{sy:.0f}), "
                                          f"about {ev.get('dist', 0):.0f} m away"))
            elif et == "kill":
                self._ev_log.append((now, f"you killed #{ev.get('victim')}"))
                if ev.get("victim") == self.order.get("target_id"):
                    self._urgent = self._urgent or "your target was killed"
            elif et == "pickup":
                self._ev_log.append((now, f"picked up {ev.get('item')} x{ev.get('qty', 1)}"))
            elif et == "used":
                self._ev_log.append((now, f"used {ev.get('item')}"))
        # 총성 기록이 너무 많아지지 않게 정리
        self._ev_log = [e for e in self._ev_log if now - e[0] < 30][-40:]
        new_enemies = {p.id for p in obs.players} - self._reported_enemies
        if new_enemies:
            self._urgent = self._urgent or "new enemy in sight"

    def _maybe_call(self, obs: Observation) -> None:
        if self.disabled or self._inflight:
            return
        now = obs.time
        due = now >= self._next_call_t
        urgent = self._urgent is not None and now - self._last_call_t >= self.urgent_gap
        if not (due or urgent):
            return
        reason = self._urgent if (urgent and self._urgent) else "routine update"
        self._urgent = None
        snap = self._snapshot(obs, reason)
        self._reported_enemies = {e["id"] for e in snap["enemies"]}
        self._last_call_t = now
        self._next_call_t = now + self.interval
        with self._lock:
            self._inflight = True
            self._inflight_since = time.time()
        threading.Thread(target=self._worker, args=(snap, now), daemon=True).start()

    def _worker(self, snap: Dict[str, Any], game_t: float) -> None:
        t0 = time.time()
        out: Dict[str, Any] = {"t": game_t}
        try:
            if self.mock:
                time.sleep(self._mock_rng.uniform(0.2, 0.9))
                out["order"] = _mock_decide(snap, self._mock_rng)
                out["usage"] = (0, 0, 0)
            else:
                out.update(self._call_api(self._render(snap)))
        except Exception as e:  # noqa: BLE001 - 어떤 오류든 게임은 계속
            out["error"] = self._describe_error(e)
        out["latency"] = time.time() - t0
        with self._lock:
            self._result = out
            self._inflight = False

    def _call_api(self, user_text: str) -> Dict[str, Any]:
        output_config: Dict[str, Any] = {"format": {"type": "json_schema", "schema": ORDER_SCHEMA}}
        if _supports_effort(self.model):
            output_config["effort"] = self.effort
        params: Dict[str, Any] = dict(model=self.model, max_tokens=self.max_tokens, system=self.system_blocks,
                                      messages=[{"role": "user", "content": user_text}])
        try:
            if self.use_fallbacks:
                # 안전 분류기가 거절하면 서버가 권장 모델로 같은 요청을 다시 실행 (fallbacks="default")
                resp = self._client.beta.messages.create(betas=[FALLBACK_BETA], fallbacks="default",
                                                         output_config=output_config, **params)
            else:
                resp = self._client.messages.create(output_config=output_config, **params)
        except TypeError as e:
            if "unexpected keyword" not in str(e):
                raise
            # 구버전 SDK(Python 3.9에서는 0.x가 설치됨): 새 파라미터를 요청 JSON에 그대로 실어 보냄
            extra: Dict[str, Any] = {"output_config": output_config}
            if self.use_fallbacks:
                extra["fallbacks"] = "default"
                resp = self._client.beta.messages.create(betas=[FALLBACK_BETA], extra_body=extra, **params)
            else:
                resp = self._client.messages.create(extra_body=extra, **params)
        u = getattr(resp, "usage", None)
        usage = (getattr(u, "input_tokens", 0) or 0, getattr(u, "output_tokens", 0) or 0,
                 getattr(u, "cache_read_input_tokens", 0) or 0)
        if resp.stop_reason == "refusal":
            det = getattr(resp, "stop_details", None)
            cat = getattr(det, "category", None) if det is not None else None
            return {"error": f"refusal ({cat})", "usage": usage}
        if resp.stop_reason == "max_tokens":
            return {"error": "max_tokens 도달 (max_tokens 를 늘리세요)", "usage": usage}
        text = next((b.text for b in resp.content if getattr(b, "type", "") == "text"), "")
        try:
            order = json.loads(text)
        except (json.JSONDecodeError, TypeError):
            return {"error": f"JSON 해석 실패: {text[:80]!r}", "usage": usage}
        return {"order": order, "usage": usage}

    def _describe_error(self, e: Exception) -> str:
        try:
            import anthropic
        except ImportError:
            return f"{type(e).__name__}: {e}"[:160]
        text = str(e).lower()
        if isinstance(e, anthropic.AuthenticationError) or "authentication method" in text or "api_key" in text:
            self.disabled = "인증 실패 — `ant auth login` 또는 ANTHROPIC_API_KEY 설정 필요"
            _warn_once(f"[llm] {self.disabled}")
            return "인증 실패"
        if isinstance(e, anthropic.PermissionDeniedError):
            self.disabled = "권한 없음 (이 키로 해당 모델을 쓸 수 없음)"
            return "권한 없음"
        if isinstance(e, anthropic.NotFoundError):
            self.disabled = f"모델을 찾을 수 없음: {self.model}"
            return "모델 없음"
        if isinstance(e, anthropic.RateLimitError):
            return "rate limit — 잠시 후 재시도"
        if isinstance(e, anthropic.BadRequestError):
            msg = f"잘못된 요청: {getattr(e, 'message', e)}"[:200]
            self._bad_requests += 1
            if self._bad_requests >= 3:            # 같은 설정이면 계속 실패하므로 그만 보냄
                self.disabled = msg
            return msg
        if isinstance(e, anthropic.APIStatusError):
            return f"API 오류 {e.status_code}"
        if isinstance(e, anthropic.APIConnectionError):
            return "네트워크 오류"
        return f"{type(e).__name__}: {e}"[:160]

    def _take_result(self, obs: Observation) -> None:
        with self._lock:
            res, self._result = self._result, None
        if res is None:
            return
        self.calls += 1
        self.lat_sum += res.get("latency", 0.0)
        ti, to, tc = res.get("usage", (0, 0, 0))
        self.tok_in += ti
        self.tok_out += to
        self.tok_cache += tc
        if "error" in res:
            self.errors += 1
            self.last_error = res["error"]
            backoff = 8.0 if "rate limit" in res["error"] else 2.0
            self._next_call_t = obs.time + backoff
            if self.errors <= 3 and not self.disabled:
                print(f"[llm] {self.info.name}: {res['error']}")
            return
        self._bad_requests = 0
        self._apply_order(res["order"], obs)

    def _apply_order(self, raw: Dict[str, Any], obs: Observation) -> None:
        size = self.info.map_size
        goal = raw.get("goal") if raw.get("goal") in GOALS else "auto"
        stance = raw.get("stance") if raw.get("stance") in STANCES else "balanced"
        try:
            tid = int(raw.get("target_id", -1))
        except (TypeError, ValueError):
            tid = -1
        try:
            x, y = float(raw.get("x", -1)), float(raw.get("y", -1))
        except (TypeError, ValueError):
            x = y = -1.0
        if not (math.isfinite(x) and math.isfinite(y)) or x < 0 or y < 0:
            x = y = -1.0
        else:
            x, y = min(size - 2.0, max(2.0, x)), min(size - 2.0, max(2.0, y))
        thought = str(raw.get("thought") or "").strip()[:80] or goal
        self.memo = str(raw.get("memo") or "").strip()[:400]
        new = {"goal": goal, "stance": stance, "target_id": tid, "x": x, "y": y, "thought": thought, "t": obs.time}
        if (goal, tid, round(x), round(y)) != (self.order["goal"], self.order["target_id"],
                                              round(self.order["x"]), round(self.order["y"])):
            self._arrived = False
            if goal == "hide":
                self._pick_hide_spot(obs, x, y)
        self.order = new
        self.thought = thought
        self.P = dict(self.base_P)
        self.P.update(STANCES[stance])
        self.next_think = 0.0              # 다음 행동 틱에 바로 다시 판단

    def _pick_hide_spot(self, obs: Observation, x: float, y: float) -> None:
        me, z = obs.me, obs.zone
        ox, oy = (x, y) if x >= 0 else (me.x, me.y)
        best, best_s = None, 1e9
        for b in self.nav.bushes:
            if math.hypot(b.x - z.next_x, b.y - z.next_y) > z.next_r - 2:
                continue
            s = math.hypot(b.x - ox, b.y - oy) + 0.3 * math.hypot(b.x - me.x, b.y - me.y)
            if s < best_s:
                best, best_s = b, s
        if best is not None:
            self.camp_pt = (best.x, best.y)
            self.camp_phase = z.phase

    # ================================================================ 프롬프트
    def _build_system(self, info: GameInfo) -> List[Dict[str, Any]]:
        lines = [f"Map for this match: {info.map_size:.0f} x {info.map_size:.0f} m, seed {info.seed}. "
                 f"Buildings (walls block movement, bullets and sight; enter through the door gaps):"]
        for b in info.buildings:
            cx, cy = (b["x0"] + b["x1"]) / 2, (b["y0"] + b["y1"]) / 2
            lines.append(f"- B{b['id']} {b['kind']} centered at ({cx:.0f},{cy:.0f}), "
                         f"{b['x1'] - b['x0']:.0f}x{b['y1'] - b['y0']:.0f} m")
        n_bush = sum(1 for o in info.obstacles if o["kind"] == "bush")
        n_crate = sum(1 for o in info.obstacles if o["kind"] == "crate")
        lines.append(f"There are also {n_bush} bushes, {n_crate} crates, and trees and rocks that block bullets.")
        lines.append(f"You are player #{info.player_id} ({info.name}) among {info.num_players} players.")
        return [
            # 규칙 + 이 판의 지도는 판 내내 바뀌지 않으므로 캐시 (짧으면 캐시가 안 될 뿐 오류는 아님)
            {"type": "text", "text": SYSTEM_RULES.format(weapons=_weapon_table())},
            {"type": "text", "text": "\n".join(lines), "cache_control": {"type": "ephemeral"}},
        ]

    def _snapshot(self, obs: Observation, reason: str) -> Dict[str, Any]:
        me, z, now = obs.me, obs.zone, obs.time
        weapons = []
        for w in me.weapons[:2]:
            weapons.append(None if w is None else
                           {"gun": w.key, "mag": w.mag, "mag_size": w.mag_size, "ammo": w.ammo_type,
                            "reserve": w.reserve})
        enemies = []
        for p in sorted(obs.players, key=lambda q: q.dist)[:6]:
            dealt = self.damage_to.get(p.id)
            enemies.append({"id": p.id, "name": p.name, "x": p.x, "y": p.y, "dist": p.dist, "weapon": p.weapon,
                            "vest": p.vest, "helmet": p.helmet, "firing": p.firing, "reloading": p.reloading,
                            "healing": p.healing, "in_bush": p.in_bush,
                            "dealt": dealt[0] if dealt and now - dealt[1] < 20 else 0.0})
        vis_ids = {p.id for p in obs.players}
        remembered = []
        for eid, e in sorted(self.enemy_mem.items(), key=lambda kv: -kv[1]["t"]):
            if eid not in vis_ids and now - e["t"] < 20:
                remembered.append({"id": eid, "name": e["name"], "x": e["x"], "y": e["y"],
                                   "ago": now - e["t"], "weapon": e["weapon"]})
        items = []
        for iid, (typ, x, y, _t) in self.items_mem.items():
            v = T.item_value(typ, me)
            if v > 0.05:
                d = math.hypot(x - me.x, y - me.y)
                items.append((v / (1.0 + d / 25.0), typ, x, y, d))
        items.sort(reverse=True)
        bld = []
        for b in self.buildings:
            if b["id"] in self.visited:
                continue
            cx, cy = (b["x0"] + b["x1"]) / 2, (b["y0"] + b["y1"]) / 2
            bld.append((math.hypot(cx - me.x, cy - me.y), b["id"], b["kind"], cx, cy))
        bld.sort()
        since = max(self._last_call_t - 2.0, now - 15.0)
        events = [(now - t, s) for t, s in self._ev_log if t >= since]
        gunshots = [e for e in events if e[1].startswith("heard")]
        events = [e for e in events if not e[1].startswith("heard")] + gunshots[-4:]
        shrink = self.shrink_times[min(z.phase, len(self.shrink_times) - 1)]
        _, _, urg = T.zone_plan(z, me, shrink)
        return {
            "reason": reason, "t": now, "alive": obs.alive, "total": self.info.num_players,
            "me": {"id": me.id, "name": me.name, "x": me.x, "y": me.y, "hp": me.hp, "boost": me.boost,
                   "speed": me.speed, "vision": me.vision, "scope": me.scope, "vest": me.vest, "helmet": me.helmet,
                   "pack": me.pack, "weapons": weapons, "active": me.active, "items": dict(me.items),
                   "ammo": dict(me.ammo), "reloading": me.reloading > 0, "using": me.using, "in_bush": me.in_bush,
                   "kills": me.kills, "dealt": me.damage_dealt, "armed": T.armed(me)},
            "zone": {"x": z.x, "y": z.y, "r": z.r, "nx": z.next_x, "ny": z.next_y, "nr": z.next_r,
                     "phase": z.phase, "shrinking": z.shrinking, "time_left": z.time_left, "dps": z.dps,
                     "outside": z.outside, "edge": z.dist_to_edge, "next_edge": z.dist_to_next_edge,
                     "urgency": urg},
            "enemies": enemies, "remembered": remembered[:5],
            "items": [(typ, x, y, d) for _, typ, x, y, d in items[:8]],
            "buildings": [(bid, kind, cx, cy, d) for d, bid, kind, cx, cy in bld[:4]],
            "events": sorted(events, key=lambda e: e[0])[:12],
            "autopilot": f"mode={self.mode}: {self.intent}",
            "order": dict(self.order), "memo": self.memo,
        }

    def _render(self, s: Dict[str, Any]) -> str:
        me, z = s["me"], s["zone"]
        L: List[str] = [f"[t={s['t']:.1f}s] {s['alive']} of {s['total']} players alive. Report trigger: {s['reason']}"]
        n_ph = len(C.ZONE_PHASES)
        state = "SHRINKING" if z["shrinking"] else "waiting"
        L.append(f"ZONE: phase {min(z['phase'] + 1, n_ph)}/{n_ph}, {state}, {z['time_left']:.0f}s left in this state, "
                 f"damage outside {z['dps']:g}/s")
        L.append(f"  current circle center ({z['x']:.0f},{z['y']:.0f}) r={z['r']:.0f}: "
                 + (f"YOU ARE OUTSIDE by {-z['edge']:.0f} m" if z["outside"] else f"you are {z['edge']:.0f} m inside the edge"))
        L.append(f"  next circle center ({z['nx']:.0f},{z['ny']:.0f}) r={z['nr']:.0f}: "
                 + (f"you are {z['next_edge']:.0f} m inside it" if z["next_edge"] >= 0
                    else f"you are {-z['next_edge']:.0f} m outside it")
                 + f" (autopilot urgency {z['urgency']:.2f}; >=0.55 means move now)")
        L.append(f"YOU (#{me['id']} {me['name']}): pos ({me['x']:.0f},{me['y']:.0f}) HP {me['hp']:.0f}/100, "
                 f"boost {me['boost']:.0f}, speed {me['speed']:.1f}, vision {me['vision']:.0f} m (scope {me['scope']}x)")
        L.append(f"  armor: vest {me['vest']}, helmet {me['helmet']}; backpack level {me['pack']}")
        ws = []
        for i, w in enumerate(me["weapons"]):
            if w is None:
                ws.append(f"slot{i}: empty")
            else:
                ws.append(f"slot{i}: {w['gun']} {w['mag']}/{w['mag_size']} (+{w['reserve']} {w['ammo']} in bag)")
        held = "fists" if me["active"] == 2 or me["weapons"][me["active"]] is None else me["weapons"][me["active"]]["gun"]
        L.append(f"  weapons: {' | '.join(ws)} | holding {held}")
        it, am = me["items"], me["ammo"]
        L.append(f"  bag: bandage {it['bandage']}, medkit {it['medkit']}, soda {it['soda']}, pills {it['pills']}; "
                 f"ammo light {am['light']}, heavy {am['heavy']}, shell {am['shell']}")
        st = []
        if me["reloading"]:
            st.append("reloading")
        if me["using"]:
            st.append(f"using {me['using']}")
        if me["in_bush"]:
            st.append("hidden in a bush")
        L.append(f"  kills {me['kills']}, damage dealt {me['dealt']:.0f}" + (f"; now: {', '.join(st)}" if st else ""))
        if s["enemies"]:
            L.append(f"VISIBLE ENEMIES ({len(s['enemies'])}):")
            for e in s["enemies"]:
                flags = [f for f, on in (("FIRING", e["firing"]), ("reloading", e["reloading"]),
                                         ("HEALING", e["healing"]), ("in bush", e["in_bush"])) if on]
                L.append(f"  #{e['id']} {e['name']} at ({e['x']:.0f},{e['y']:.0f}), {e['dist']:.0f} m away, holding {e['weapon']}, "
                         f"vest {e['vest']} helmet {e['helmet']}" + (f", {', '.join(flags)}" if flags else "")
                         + (f"; you dealt {e['dealt']:.0f} damage to them recently" if e["dealt"] > 0 else ""))
        else:
            L.append("VISIBLE ENEMIES: none")
        if s["remembered"]:
            L.append("LAST KNOWN ENEMIES (not visible now): " + "; ".join(
                f"#{r['id']} {r['name']} at ({r['x']:.0f},{r['y']:.0f}) {r['ago']:.0f}s ago with {r['weapon']}"
                for r in s["remembered"]))
        if s["events"]:
            L.append("RECENT EVENTS:")
            for ago, txt in s["events"]:
                L.append(f"  - {ago:.1f}s ago: {txt}")
        if s["items"]:
            L.append("USEFUL ITEMS YOU KNOW OF (best first): " + "; ".join(
                f"{typ} at ({x:.0f},{y:.0f}) {d:.0f} m" for typ, x, y, d in s["items"]))
        if s["buildings"]:
            L.append("UNEXPLORED BUILDINGS (nearest): " + "; ".join(
                f"B{bid} {kind} at ({cx:.0f},{cy:.0f}) {d:.0f} m" for bid, kind, cx, cy, d in s["buildings"]))
        o = s["order"]
        L.append(f"AUTOPILOT NOW: {s['autopilot']}")
        L.append(f"YOUR CURRENT ORDER: goal={o['goal']} stance={o['stance']} target_id={o['target_id']} "
                 f"x={o['x']:.0f} y={o['y']:.0f} (issued {s['t'] - o['t']:.0f}s ago)")
        L.append(f"YOUR MEMO: {s['memo'] or '(empty)'}")
        L.append("Decide your next order.")
        return "\n".join(L)


# ==================================================================== 모의 두뇌 (API 없이 배관 시험용)
def _mock_decide(s: Dict[str, Any], rng: random.Random) -> Dict[str, Any]:
    me, z, en = s["me"], s["zone"], s["enemies"]
    order = {"goal": "auto", "stance": "balanced", "target_id": -1, "x": -1, "y": -1, "thought": "", "memo": ""}
    heals = me["items"]["medkit"] + me["items"]["bandage"]
    if z["outside"] or z["urgency"] > 0.6:
        order.update(goal="zone", stance="cautious", thought="[모의] 자기장 안으로")
    elif en:
        e = en[0]
        if me["armed"] and me["hp"] > 40:
            order.update(goal="attack", stance="aggressive", target_id=e["id"], thought=f"[모의] #{e['id']} 공격")
        else:
            order.update(goal="retreat", stance="cautious", thought="[모의] 불리하다, 후퇴")
    elif me["hp"] < 60 and heals:
        order.update(goal="heal", stance="cautious", thought="[모의] 치료")
    elif not me["armed"]:
        order.update(goal="loot", thought="[모의] 무기부터 줍자")
    else:
        pick = rng.choice(["loot", "explore", "hide", "auto", "move_to"])
        order.update(goal=pick, thought=f"[모의] {pick}")
        if pick == "move_to":
            order.update(x=z["nx"] + rng.uniform(-10, 10), y=z["ny"] + rng.uniform(-10, 10))
    order["memo"] = f"t={s['t']:.0f} {order['goal']}"
    return order
