"""
규칙 기반 전술 봇. 성격(프로필) 파라미터에 따라 플레이 스타일이 달라집니다.

판단 (0.2초마다, 또는 피격·새 적 발견 시 즉시)
    교전 / 도주 / 엄폐·회피 / 소리 추적 / 자기장 이동 / 치료 / 루팅 / 상자 / 매복 / 탐색
실행 (매 행동 틱)
    A* 경로 추종, 리드샷 조준(+실력에 따른 오차), '쏘기 ↔ 무빙' 버스트 리듬, 총알 회피 반사신경

전략적 긴장:
    - 쏘는 동안 느려지므로(fire_slow) 계속 쏘면 맞기 쉽다 → 버스트 사이에 옆으로 무빙
    - 루팅하러 돌아다니면 노출 → greed/caution 으로 균형
    - 치료는 채널링 시간 동안 느리고 무방비 → 안전할 때, 가능하면 덤불에서
"""
from __future__ import annotations

import math
import random
from typing import Any, Dict, List, Optional, Tuple

from .. import config as C
from .. import toolkit as T
from ..api import Action, Agent, GameInfo, Observation, SeenPlayer, SelfState
from ..geometry import angle_to, unit

PROFILES: Dict[str, Dict[str, Any]] = {
    #            공격성        루팅욕심     신중함        덤불선호        버스트길이   조준실력        회피실력          선호거리배율
    "balanced": dict(aggression=0.55, greed=0.6, caution=0.5, bushiness=0.2, burst=0.6, aim_skill=0.75,
                     dodge_skill=0.7, range_bias=1.0),
    "hunter": dict(aggression=0.9, greed=0.45, caution=0.25, bushiness=0.05, burst=0.8, aim_skill=0.78,
                   dodge_skill=0.6, range_bias=0.85),
    "looter": dict(aggression=0.3, greed=0.95, caution=0.7, bushiness=0.15, burst=0.55, aim_skill=0.7,
                   dodge_skill=0.75, range_bias=1.1),
    "camper": dict(aggression=0.45, greed=0.5, caution=0.8, bushiness=0.95, burst=0.5, aim_skill=0.8,
                   dodge_skill=0.6, range_bias=1.2),
    "sniper": dict(aggression=0.5, greed=0.65, caution=0.6, bushiness=0.5, burst=0.4, aim_skill=0.9,
                   dodge_skill=0.6, range_bias=1.6, prefers=("sniper", "rifle", "scope4", "scope8")),
}


class TacticalBot(Agent):
    key = "balanced"
    label = "B"
    profile = "balanced"
    think_every = 2

    def __init__(self, **kw: Any):
        super().__init__(**kw)
        prof = dict(PROFILES[kw.get("profile", self.profile)])
        for k, v in kw.items():
            if k in prof:
                prof[k] = v
        self.P = prof

    # ================================================================ 수명주기
    def on_game_start(self, info: GameInfo) -> None:
        self.info = info
        self.me_id = info.player_id
        self.rng = random.Random(info.seed * 1009 + info.player_id * 7 + 1)
        self.nav = T.get_nav(info)
        self.navi = T.Navigator(self.nav)
        self.shrink_times = [ph["shrink"] for ph in info.zone_phases]
        self.items_mem: Dict[int, list] = {}          # id → [type, x, y, 마지막 확인 시각]
        self.enemy_mem: Dict[int, dict] = {}          # id → 마지막 목격 정보
        self.threats: List[list] = []                 # [x, y, 시각, 가중치]  (피격/근접탄/총성)
        self.damage_to: Dict[int, list] = {}          # 내가 준 피해 [누적, 마지막 시각]
        self.crates = {o["id"]: ((o["x0"] + o["x1"]) / 2, (o["y0"] + o["y1"]) / 2)
                       for o in info.obstacles if o["kind"] == "crate"}
        self.dead_crates: set = set()
        self.buildings = info.buildings
        self.visited: set = set()
        self.give_up: Dict[Any, float] = {}
        self.mode = "explore"
        self.target: Any = None
        self.mode_t = 0.0
        self.next_think = 0.0
        self.alert = False
        self.zone_pt = (info.map_size / 2, info.map_size / 2)
        self.urgency = 0.0
        self.strafe = 1 if self.rng.random() < 0.5 else -1
        self.strafe_flip_t = 0.0
        self.burst_on = True
        self.burst_until = 0.0
        self.dodge_until = -1.0
        self.dodge_dir = (0.0, 0.0)
        self.commit = False
        self.aim_noise = 0.0
        self.aim_noise_t = 0.0
        self.explore_pt: Optional[Tuple[float, float]] = None
        self.explore_bid: Optional[int] = None
        self.camp_pt: Optional[Tuple[float, float]] = None
        self.camp_phase = -1
        self.loot_arrive_t: Optional[float] = None
        self.scan_angle = self.rng.uniform(-math.pi, math.pi)
        self.intent = ""

    def act(self, obs: Observation) -> Action:
        now = obs.time
        self._remember(obs)
        if now >= self.next_think or self.alert:
            self.alert = False
            self._decide(obs)
            self.next_think = now + 0.2
        a = Action()
        getattr(self, "_do_" + self.mode)(obs, a)
        self._reflexes(obs, a)
        a.intent = self.intent
        return a

    def debug_lines(self) -> List[str]:
        if not hasattr(self, "mode"):
            return []
        P = self.P
        return [f"모드 {self.mode} · 자기장 긴급도 {self.urgency:.2f}",
                f"기억: 아이템 {len(self.items_mem)} · 적 {len(self.enemy_mem)} · 위협 {len(self.threats)} · "
                f"가 본 건물 {len(self.visited)}",
                f"성격: 공격성 {P['aggression']:.2f} · 욕심 {P['greed']:.2f} · 신중 {P['caution']:.2f} · "
                f"덤불 {P['bushiness']:.2f}"]

    # ================================================================ 기억
    def _remember(self, obs: Observation) -> None:
        me, now = obs.me, obs.time
        R = me.vision
        seen = set()
        for it in obs.items:
            seen.add(it.id)
            self.items_mem[it.id] = [it.type, it.x, it.y, now]
        for iid in list(self.items_mem):
            rec = self.items_mem[iid]
            if iid not in seen and (math.hypot(rec[1] - me.x, rec[2] - me.y) < R - 1.5 or now - rec[3] > 120):
                del self.items_mem[iid]
        for p in obs.players:
            if p.id not in self.enemy_mem or now - self.enemy_mem[p.id]["t"] > 3:
                if self.mode not in ("fight", "flee"):
                    self.alert = True
            self.enemy_mem[p.id] = dict(x=p.x, y=p.y, vx=p.vx, vy=p.vy, t=now, weapon=p.weapon, name=p.name)
        for eid in list(self.enemy_mem):
            if now - self.enemy_mem[eid]["t"] > 25:
                del self.enemy_mem[eid]
        seen_crates = {c.id for c in obs.crates}
        for cid in list(self.crates):
            cx, cy = self.crates[cid]
            if cid not in seen_crates and math.hypot(cx - me.x, cy - me.y) < R - 2:
                del self.crates[cid]
                self.dead_crates.add(cid)
        for ev in obs.events:
            et = ev.get("type")
            if et == "hit_taken":
                self.threats.append([ev["from"][0], ev["from"][1], now, 1.0])
                self.alert = True
            elif et == "near_miss":
                self.threats.append([ev["from"][0], ev["from"][1], now, 0.7])
            elif et == "sound" and ev.get("kind") == "gunshot":
                self.threats.append([ev["pos"][0], ev["pos"][1], now, 0.3])
            elif et == "hit_dealt":
                rec = self.damage_to.setdefault(ev["target"], [0.0, now])
                rec[0] += ev["damage"]
                rec[1] = now
            elif et == "kill":
                self.enemy_mem.pop(ev.get("victim"), None)
            elif et == "crate_broken":
                self.crates.pop(ev.get("id"), None)
                self.dead_crates.add(ev.get("id"))
        self.threats = [t for t in self.threats if now - t[2] < 8.0][-24:]
        for b in self.buildings:
            if b["x0"] <= me.x <= b["x1"] and b["y0"] <= me.y <= b["y1"]:
                self.visited.add(b["id"])

    # ================================================================ 판단
    def _set(self, mode: str, target: Any, now: float) -> None:
        if mode != self.mode or target != self.target:
            self.mode_t = now
            self.loot_arrive_t = None
        self.mode = mode
        self.target = target

    def _decide(self, obs: Observation) -> None:
        me, z, now, P = obs.me, obs.zone, obs.time, self.P
        hp_eff = me.hp + min(me.boost, 50) * 0.5
        is_armed = T.armed(me)
        shrink = self.shrink_times[min(z.phase, len(self.shrink_times) - 1)]
        zx, zy, self.urgency = T.zone_plan(z, me, shrink)
        self.zone_pt = (zx, zy)

        if obs.players:
            tgt = self._pick_target(me, obs.players, now)
            if self.urgency >= 1.0 and not (tgt.dist < 6 and is_armed):
                self._set("zone", None, now)       # 자기장 밖: 싸움보다 생존 (이동하며 응사)
            elif self._should_fight(me, tgt, obs.players, hp_eff, is_armed, now):
                self._set("fight", tgt.id, now)
            else:
                self._set("flee", tgt.id, now)
            return
        recent = [t for t in self.threats if now - t[2] < 2.5 and t[3] >= 0.7]
        if recent and self.urgency < 1.0:
            tx, ty = recent[-1][0], recent[-1][1]
            if P["aggression"] >= 0.6 and is_armed and hp_eff > 55:
                self._set("investigate", (round(tx), round(ty)), now)
            else:
                self._set("evade", (round(tx), round(ty)), now)
            return
        if self.urgency > 0.55:
            self._set("zone", None, now)
            return
        heal = self._heal_choice(me)
        if heal and not any(now - t[2] < 3.0 and t[3] >= 0.7 for t in self.threats):
            self._set("heal", heal, now)
            return
        if P["aggression"] > 0.65 and is_armed and hp_eff > 60:
            e = self._recent_enemy(now, 8.0)
            if e is not None:
                self._set("hunt", e, now)
                return
            snd = [t for t in self.threats if now - t[2] < 5 and math.hypot(t[0] - me.x, t[1] - me.y) < 45]
            if snd and self.urgency < 0.3:
                self._set("investigate", (round(snd[-1][0]), round(snd[-1][1])), now)
                return
        iid, score = self._best_item(me, now, z)
        if iid is not None and score > 0.25 + (1.0 - P["greed"]) * 0.7:
            self._set("loot", iid, now)
            return
        cid = self._best_crate(me, z, now, is_armed)
        if cid is not None:
            self._set("crate", cid, now)
            return
        if P["bushiness"] > 0.6 and is_armed and now > 35:
            self._set("camp", None, now)
            return
        self._set("explore", None, now)

    def _pick_target(self, me: SelfState, enemies: List[SeenPlayer], now: float) -> SeenPlayer:
        def score(p: SeenPlayer) -> float:
            s = p.dist
            if p.healing or p.reloading:
                s -= 12
            rec = self.damage_to.get(p.id)
            if rec and now - rec[1] < 12:
                s -= min(15.0, rec[0] * 0.2)
            if p.id == self.target and self.mode == "fight":
                s -= 6               # 목표를 자주 바꾸지 않기
            return s + (p.vest + p.helmet) * 1.5
        return min(enemies, key=score)

    def _power(self, me: SelfState, hp_eff: float) -> float:
        best = 0.0
        for w in me.weapons[:2]:
            if w is not None and (w.mag + w.reserve) > 0:
                best = max(best, C.WEAPONS[w.key].tier)
        return best + me.vest * 0.6 + me.helmet * 0.4 + hp_eff / 35.0

    def _should_fight(self, me: SelfState, tgt: SeenPlayer, enemies: List[SeenPlayer], hp_eff: float,
                      is_armed: bool, now: float) -> bool:
        P = self.P
        if not is_armed:
            return tgt.dist < 4 and (tgt.weapon == "fists" or P["aggression"] > 0.85)
        if self.mode == "flee" and self.target == tgt.id and now - self.mode_t > 5 and tgt.dist < 16:
            return True                  # 도망쳐도 계속 따라붙는다 → 궁지에 몰린 쥐는 싸운다
        if self.mode == "fight" and self.target == tgt.id and tgt.dist < 10 and hp_eff > 20:
            return True                  # 근거리에서 이미 붙었으면 끝까지
        their = C.WEAPONS[tgt.weapon].tier + tgt.vest * 0.6 + tgt.helmet * 0.4 + 100.0 / 35.0
        rec = self.damage_to.get(tgt.id)
        if rec and now - rec[1] < 15:
            their -= min(100.0, rec[0]) / 35.0
        if tgt.healing or tgt.reloading:
            their -= 1.5
        their += 1.6 * (len(enemies) - 1)
        score = self._power(me, hp_eff) - their + (P["aggression"] - 0.5) * 5.0
        if hp_eff < 35:
            score -= 3.0 * P["caution"]
        if tgt.dist < 7:
            score += 1.5             # 이 거리에선 도망치는 게 더 위험
        if tgt.dist > 45 and P["aggression"] < 0.5:
            score -= 1.0
        return score > 0

    def _heal_choice(self, me: SelfState) -> Optional[str]:
        if me.using:
            return me.using
        it = me.items
        if me.hp < 45 and it["medkit"] > 0:
            return "medkit"
        if me.hp < 70 and it["bandage"] > 0:
            return "bandage"
        if me.hp < 60 and it["medkit"] > 0:
            return "medkit"
        if me.boost < 25 and me.hp < 92:
            if it["pills"] > 0 and me.hp < 75:
                return "pills"
            if it["soda"] > 0:
                return "soda"
        if self.P["caution"] > 0.6 and me.hp < 75 and it["bandage"] > 0:
            return "bandage"
        return None

    def _recent_enemy(self, now: float, horizon: float) -> Optional[int]:
        best, best_t = None, -1.0
        for eid, e in self.enemy_mem.items():
            if now - e["t"] < horizon and e["t"] > best_t and self.give_up.get(("hunt", eid), -1) < now:
                best, best_t = eid, e["t"]
        return best

    def _best_item(self, me: SelfState, now: float, z=None) -> Tuple[Optional[int], float]:
        prefers = self.P.get("prefers", ())
        best, best_s = None, 0.0
        for iid, (typ, x, y, _t) in self.items_mem.items():
            if self.give_up.get(iid, -1.0) > now:
                continue
            if z is not None:                      # 자기장 밖(또는 곧 밖이 될) 아이템은 무시
                if math.hypot(x - z.x, y - z.y) > z.r - 2:
                    continue
                if z.shrinking and math.hypot(x - z.next_x, y - z.next_y) > z.next_r:
                    continue
            v = T.item_value(typ, me)
            if v <= 0:
                continue
            if typ in prefers:
                v *= 1.5
            d = math.hypot(x - me.x, y - me.y)
            if self.urgency > 0.3 and math.hypot(x - self.zone_pt[0], y - self.zone_pt[1]) > d:
                v *= 0.4
            for e in self.enemy_mem.values():    # 최근 적이 있던 곳 근처는 위험
                if now - e["t"] < 8 and math.hypot(e["x"] - x, e["y"] - y) < 15:
                    v *= 0.5 + 0.5 * self.P["aggression"]
            s = v * (0.6 + self.P["greed"]) / (1.0 + d / 22.0)
            if s > best_s:
                best, best_s = iid, s
        return best, best_s

    def _best_crate(self, me: SelfState, z, now: float, is_armed: bool) -> Optional[int]:
        if not (self.P["greed"] > 0.45 or not is_armed):
            return None
        reach = 35.0 if self.P["greed"] > 0.7 or not is_armed else 22.0
        best, best_d = None, reach
        for cid, (cx, cy) in self.crates.items():
            if self.give_up.get(("crate", cid), -1.0) > now:
                continue
            d = math.hypot(cx - me.x, cy - me.y)
            if d < best_d and math.hypot(cx - z.next_x, cy - z.next_y) < z.next_r + 5:
                best, best_d = cid, d
        return best

    # ================================================================ 실행 (모드별)
    def _go(self, me: SelfState, x: float, y: float, now: float, arrive: float = 0.8) -> Tuple[float, float]:
        return self.navi.steer(me.x, me.y, x, y, now, arrive)

    def _do_fight(self, obs: Observation, a: Action) -> None:
        me, now, P = obs.me, obs.time, self.P
        t = next((p for p in obs.players if p.id == self.target), None)
        if t is None:
            self._do_hunt(obs, a, self.target)
            return
        d = t.dist
        slot = T.best_slot_for(me, d)
        if slot != me.active:
            a.switch = slot
        w = me.weapons[me.active]
        wkey = w.key if w is not None else "fists"
        spec = C.WEAPONS[wkey]
        to = unit(t.x - me.x, t.y - me.y)
        desired = T.PREFERRED_RANGE[wkey] * (P["range_bias"] if wkey != "fists" else 1.0)
        radial = 0.0
        if d > desired * 1.3:
            radial = 1.0
        elif d < desired * 0.7:
            radial = -0.8
        if (t.healing or t.reloading) and P["aggression"] > 0.4:
            radial = 1.0
        if wkey == "fists":
            radial = 1.0
        if now >= self.strafe_flip_t:
            if self.rng.random() < 0.75:
                self.strafe = -self.strafe
            self.strafe_flip_t = now + self.rng.uniform(0.35, 1.0)
        px, py = -to[1] * self.strafe, to[0] * self.strafe
        mx, my = to[0] * radial + px, to[1] * radial + py
        if self.urgency > 0.4:
            zx, zy = unit(self.zone_pt[0] - me.x, self.zone_pt[1] - me.y)
            mx, my = mx + zx * 1.5, my + zy * 1.5
        mx, my = unit(mx, my)
        if not self.nav.is_clear(me.x, me.y, me.x + mx * 2.2, me.y + my * 2.2, 0.9):
            self.strafe = -self.strafe
            mx, my = unit(to[0] * radial - px, to[1] * radial - py)
            if not self.nav.is_clear(me.x, me.y, me.x + mx * 2.2, me.y + my * 2.2, 0.9):
                mx, my = self._go(me, t.x, t.y, now, 2.0)
        lof = self.nav.line_of_fire(me.x, me.y, t.x, t.y, self.dead_crates)
        in_range = d < 2.6 if wkey == "fists" else d <= spec.range * 0.95
        if now >= self.burst_until:
            self.burst_on = not self.burst_on
            if self.burst_on:
                self.burst_until = now + self.rng.uniform(0.45, 1.1) * (0.5 + P["burst"])
            else:
                self.burst_until = now + self.rng.uniform(0.2, 0.55) * (1.4 - P["burst"])
        self.commit = d < 7 or t.healing or t.reloading
        fire = lof and in_range and (self.burst_on or self.commit)
        if wkey in ("sniper", "shotgun"):
            fire = lof and in_range and me.fire_cooldown <= 0.05
            if wkey == "sniper" and fire:
                mx, my = mx * 0.25, my * 0.25          # 저격 순간엔 멈춰서 정확도↑
        if not lof:
            if self.urgency > 0.4:
                mx, my = self._go(me, self.zone_pt[0], self.zone_pt[1], now, 1.0)
            elif P["aggression"] > 0.4 or d < 12:
                mx, my = self._go(me, t.x, t.y, now, 2.0)
            fire = False
        a.move = (mx, my)
        speed = spec.bullet_speed if spec.bullet_speed > 0 else 100.0
        ang = T.lead_angle(me.x, me.y, t.x, t.y, t.vx, t.vy, speed)
        if now >= self.aim_noise_t:
            self.aim_noise = self.rng.gauss(0.0, (1.0 - P["aim_skill"]) * 0.10 + 0.008)
            self.aim_noise_t = now + 0.3
        a.aim = ang + self.aim_noise
        a.fire = fire
        self.intent = f"교전 → {t.name} ({spec.name}, {d:.0f}m)"

    def _do_flee(self, obs: Observation, a: Action) -> None:
        me, now = obs.me, obs.time
        enemies = obs.players
        if not enemies:
            e = self.enemy_mem.get(self.target)
            self._do_evade(obs, a, (e["x"], e["y"]) if e else None)
            return
        cx = sum(p.x for p in enemies) / len(enemies)
        cy = sum(p.y for p in enemies) / len(enemies)
        ax, ay = unit(me.x - cx, me.y - cy)
        if self.urgency > 0.2:
            zx, zy = unit(self.zone_pt[0] - me.x, self.zone_pt[1] - me.y)
            ax, ay = unit(ax + zx * 0.8, ay + zy * 0.8)
        cover = self._cover_point(me, cx, cy) if self.urgency < 0.3 else None
        z = obs.zone
        if cover is not None and math.hypot(cover[0] - z.next_x, cover[1] - z.next_y) > z.next_r - 2:
            cover = None                       # 자기장 밖 엄폐물은 함정
        if cover is not None and math.hypot(cover[0] - me.x, cover[1] - me.y) < 9:
            gx, gy = cover
        else:
            s = self.info.map_size
            gx = min(s - 3, max(3, me.x + ax * 14))
            gy = min(s - 3, max(3, me.y + ay * 14))
        a.move = self._go(me, gx, gy, now, 0.6)
        t = min(enemies, key=lambda p: p.dist)
        if T.armed(me) and t.dist < 11:
            slot = T.best_slot_for(me, t.dist)
            if slot != me.active:
                a.switch = slot
            w = me.weapons[me.active]
            spd = C.WEAPONS[w.key].bullet_speed if w is not None and w.slot != 2 else 100.0
            a.aim = T.lead_angle(me.x, me.y, t.x, t.y, t.vx, t.vy, spd)
            a.fire = self.nav.line_of_fire(me.x, me.y, t.x, t.y, self.dead_crates)
        self.intent = f"후퇴 ← {t.name} ({t.dist:.0f}m)"

    def _cover_point(self, me: SelfState, tx: float, ty: float) -> Optional[Tuple[float, float]]:
        """위협(tx,ty)으로부터 몸을 가릴 수 있는 가까운 엄폐 지점."""
        best, best_d = None, 1e9
        for i in self.nav.grid.query(me.x - 12, me.y - 12, me.x + 12, me.y + 12):
            o = self.nav.solids[i]
            if o.kind == "crate" and o.id in self.dead_crates:
                continue
            size = o.r if o.circle else max(o.x1 - o.x0, o.y1 - o.y0) * 0.5
            if size < 1.2:
                continue
            ux, uy = unit(o.x - tx, o.y - ty)
            off = (o.r if o.circle else 0.5 * math.hypot(o.x1 - o.x0, o.y1 - o.y0)) + 1.6
            cx, cy = o.x + ux * off, o.y + uy * off
            d = math.hypot(cx - me.x, cy - me.y)
            if d < best_d and math.hypot(cx - tx, cy - ty) > 6:
                best, best_d = (cx, cy), d
        return best

    def _do_evade(self, obs: Observation, a: Action, src: Optional[Tuple[float, float]] = None) -> None:
        me, now = obs.me, obs.time
        src = src or self.target
        if not isinstance(src, tuple):
            self._do_explore(obs, a)
            return
        tx, ty = src
        cover = self._cover_point(me, tx, ty)
        if cover is not None and math.hypot(cover[0] - me.x, cover[1] - me.y) < 12:
            a.move = self._go(me, cover[0], cover[1], now, 0.5)
            self.intent = "엄폐 (피격 방향 경계)"
        else:
            to = unit(tx - me.x, ty - me.y)
            if now >= self.strafe_flip_t:
                self.strafe = -self.strafe if self.rng.random() < 0.6 else self.strafe
                self.strafe_flip_t = now + self.rng.uniform(0.4, 0.9)
            mx, my = -to[1] * self.strafe - to[0] * 0.5, to[0] * self.strafe - to[1] * 0.5
            if self.urgency > 0.2:
                zx, zy = unit(self.zone_pt[0] - me.x, self.zone_pt[1] - me.y)
                mx, my = mx + zx, my + zy
            a.move = unit(mx, my)
            self.intent = "회피 기동 (보이지 않는 적)"
        a.aim = angle_to(me.x, me.y, tx, ty)

    def _do_investigate(self, obs: Observation, a: Action) -> None:
        me, now = obs.me, obs.time
        tx, ty = self.target
        if math.hypot(tx - me.x, ty - me.y) < 4:
            self.threats = [t for t in self.threats if math.hypot(t[0] - tx, t[1] - ty) > 12]
            self.next_think = 0.0
        a.move = self._go(me, tx, ty, now, 2.0)
        a.aim = angle_to(me.x, me.y, tx, ty)
        self.intent = f"소리/총격 추적 → ({tx:.0f},{ty:.0f})"

    def _do_hunt(self, obs: Observation, a: Action, eid: Any = None) -> None:
        me, now = obs.me, obs.time
        eid = self.target if eid is None else eid
        e = self.enemy_mem.get(eid)
        if e is None:
            self.next_think = 0.0
            self._do_explore(obs, a)
            return
        dt = min(3.0, now - e["t"])
        tx, ty = e["x"] + e["vx"] * dt, e["y"] + e["vy"] * dt
        if math.hypot(tx - me.x, ty - me.y) < 3:
            self.give_up[("hunt", eid)] = now + 10
            self.next_think = 0.0
        a.move = self._go(me, tx, ty, now, 1.5)
        a.aim = angle_to(me.x, me.y, tx, ty)
        self.intent = f"추적 → {e['name']} (마지막 목격 {now - e['t']:.0f}초 전)"

    def _do_zone(self, obs: Observation, a: Action) -> None:
        me, now = obs.me, obs.time
        a.move = self._go(me, self.zone_pt[0], self.zone_pt[1], now, 1.5)
        self.intent = f"자기장 이동 (남은 {obs.zone.time_left:.0f}초)"
        if obs.zone.outside:
            self.intent = "자기장 밖! 안으로 이동"
        if obs.players and T.armed(me):            # 이동하면서 가까운 적에게 응사
            t = min(obs.players, key=lambda p: p.dist)
            slot = T.best_slot_for(me, t.dist)
            if slot != me.active:
                a.switch = slot
            w = me.weapons[me.active]
            if w is not None and w.slot != 2:
                spec = C.WEAPONS[w.key]
                a.aim = T.lead_angle(me.x, me.y, t.x, t.y, t.vx, t.vy, spec.bullet_speed)
                a.fire = (t.dist <= spec.range * 0.9 and t.dist < 25
                          and self.nav.line_of_fire(me.x, me.y, t.x, t.y, self.dead_crates))
                self.intent += f" (응사 → {t.name})"

    def _do_heal(self, obs: Observation, a: Action) -> None:
        me, now = obs.me, obs.time
        item = self.target
        if not me.using:
            if me.items.get(item, 0) <= 0:
                self.next_think = 0.0
                return
            a.use = item
        bush = None
        if self.P["bushiness"] > 0.3 or self.P["caution"] > 0.6:
            best_d = 9.0
            for b in self.nav.bushes:
                d = math.hypot(b.x - me.x, b.y - me.y)
                if d < best_d:
                    bush, best_d = b, d
        if bush is not None and not me.in_bush:
            a.move = self._go(me, bush.x, bush.y, now, 0.6)
        self.intent = f"치료 중 ({item}) HP {me.hp:.0f}"

    def _do_loot(self, obs: Observation, a: Action) -> None:
        me, now = obs.me, obs.time
        iid = self.target
        rec = self.items_mem.get(iid)
        if rec is None:
            self.next_think = 0.0
            self._do_explore(obs, a)
            return
        typ, x, y = rec[0], rec[1], rec[2]
        d = math.hypot(x - me.x, y - me.y)
        a.move = self._go(me, x, y, now, 0.3)
        spec = C.ITEMS[typ]
        if d < C.PICKUP_RADIUS - 0.3:
            if self.loot_arrive_t is None:
                self.loot_arrive_t = now
            if spec.cat == "gun" and me.weapons[0] is not None and me.weapons[1] is not None:
                worst = min((w for w in me.weapons[:2] if w is not None), key=lambda w: C.WEAPONS[w.key].tier)
                if me.active != worst.slot:
                    a.switch = worst.slot
                else:
                    a.pickup = True
            if now - self.loot_arrive_t > 1.2:          # 못 줍는 상황(가방 꽉 참 등)
                self.give_up[iid] = now + 60
                self.next_think = 0.0
        if now - self.mode_t > 25:
            self.give_up[iid] = now + 45
            self.next_think = 0.0
        self.intent = f"루팅 → {spec.name} ({d:.0f}m)"

    def _do_crate(self, obs: Observation, a: Action) -> None:
        me, now = obs.me, obs.time
        cid = self.target
        pos = self.crates.get(cid)
        if pos is None:
            self.next_think = 0.0
            self._do_explore(obs, a)
            return
        cx, cy = pos
        d = math.hypot(cx - me.x, cy - me.y)
        if d > 2.55:
            a.move = self._go(me, cx, cy, now, 2.3)
        else:
            if me.active != 2:
                a.switch = 2
            a.aim = angle_to(me.x, me.y, cx, cy)
            a.fire = me.active == 2
        if now - self.mode_t > 20:
            self.give_up[("crate", cid)] = now + 60
            self.next_think = 0.0
        self.intent = "상자 부수는 중" if d <= 2.55 else f"상자로 이동 ({d:.0f}m)"

    def _do_camp(self, obs: Observation, a: Action) -> None:
        me, now, z = obs.me, obs.time, obs.zone
        if self.camp_pt is None or self.camp_phase != z.phase:
            best, best_s = None, 1e9
            for b in self.nav.bushes:
                dc = math.hypot(b.x - z.next_x, b.y - z.next_y)
                if dc > max(3.0, z.next_r - 4):
                    continue
                s = math.hypot(b.x - me.x, b.y - me.y) + dc * 0.4
                if s < best_s:
                    best, best_s = b, s
            self.camp_pt = (best.x, best.y) if best is not None else (z.next_x, z.next_y)
            self.camp_phase = z.phase
        d = math.hypot(self.camp_pt[0] - me.x, self.camp_pt[1] - me.y)
        if d > 0.8:
            a.move = self._go(me, self.camp_pt[0], self.camp_pt[1], now, 0.6)
            self.intent = f"매복 지점으로 이동 ({d:.0f}m)"
        else:
            recent = [t for t in self.threats if now - t[2] < 6]
            if recent:
                a.aim = angle_to(me.x, me.y, recent[-1][0], recent[-1][1])
            else:
                self.scan_angle += 0.02
                a.aim = self.scan_angle
            self.intent = "덤불 매복 중" if me.in_bush else "매복 중"

    def _do_explore(self, obs: Observation, a: Action) -> None:
        me, now, z = obs.me, obs.time, obs.zone
        if self.explore_pt is not None:
            if math.hypot(self.explore_pt[0] - me.x, self.explore_pt[1] - me.y) < 3 or now - self.mode_t > 45:
                if self.explore_bid is not None:
                    self.visited.add(self.explore_bid)
                self.explore_pt = None
        if self.explore_pt is None:
            self.mode_t = now
            best, best_d = None, 160.0
            for b in self.buildings:
                if b["id"] in self.visited:
                    continue
                cx, cy = (b["x0"] + b["x1"]) / 2, (b["y0"] + b["y1"]) / 2
                if z.phase > 0 and math.hypot(cx - z.next_x, cy - z.next_y) > z.next_r - 4:
                    continue
                d = math.hypot(cx - me.x, cy - me.y)
                if b["kind"] == "bunker":
                    d *= 1.2 - self.P["aggression"] * 0.6    # 공격적일수록 핫스팟(벙커) 선호
                if d < best_d:
                    best, best_d = b, d
            if best is not None:
                self.explore_pt = ((best["x0"] + best["x1"]) / 2, (best["y0"] + best["y1"]) / 2)
                self.explore_bid = best["id"]
            else:
                ang = self.rng.uniform(0, math.tau)
                rr = math.sqrt(self.rng.random()) * max(4.0, z.next_r * 0.75)
                s = self.info.map_size
                self.explore_pt = (min(s - 4, max(4, z.next_x + math.cos(ang) * rr)),
                                   min(s - 4, max(4, z.next_y + math.sin(ang) * rr)))
                self.explore_bid = None
        a.move = self._go(me, self.explore_pt[0], self.explore_pt[1], now, 2.0)
        d = math.hypot(self.explore_pt[0] - me.x, self.explore_pt[1] - me.y)
        self.intent = f"탐색 → {'건물' if self.explore_bid is not None else '지역'} ({d:.0f}m)"

    # ================================================================ 반사신경 (모든 모드 공통)
    def _reflexes(self, obs: Observation, a: Action) -> None:
        me, now = obs.me, obs.time
        if obs.bullets and now >= self.dodge_until:
            threats = T.incoming_bullets(me.x, me.y, obs.bullets, horizon=0.55)
            if threats and self.rng.random() < self.P["dodge_skill"]:
                dx, dy = T.dodge_vector(threats)
                if not self.nav.is_clear(me.x, me.y, me.x + dx * 2.5, me.y + dy * 2.5, 0.9):
                    dx, dy = -dx, -dy
                self.dodge_dir = (dx, dy)
                self.dodge_until = now + 0.25
        if now < self.dodge_until:
            a.move = self.dodge_dir
            if not self.commit or self.mode != "fight":
                a.fire = False             # 피할 땐 쏘지 않는다 (쏘면 느려지니까)
        if self.mode != "crate" and a.switch is None and me.active == 2 and T.armed(me):
            a.switch = T.best_slot_for(me, 30.0)
        w = me.weapons[me.active] if me.active < 2 else None
        if w is not None and not a.fire and not me.reloading and w.mag < w.mag_size and w.reserve > 0:
            if w.mag == 0 or not obs.players:
                a.reload = True
        if self.mode == "fight" and w is not None and w.mag == 0:
            other = me.weapons[1 - me.active]
            if other is not None and other.mag > 0 and a.switch is None:
                a.switch = other.slot
        if a.use and me.using is None and a.fire:
            a.use = None


class BalancedBot(TacticalBot):
    key, label, profile = "balanced", "B", "balanced"


class HunterBot(TacticalBot):
    key, label, profile = "hunter", "H", "hunter"


class LooterBot(TacticalBot):
    key, label, profile = "looter", "L", "looter"


class CamperBot(TacticalBot):
    key, label, profile = "camper", "C", "camper"


class SniperBot(TacticalBot):
    key, label, profile = "sniper", "S", "sniper"
