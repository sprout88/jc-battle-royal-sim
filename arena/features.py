"""
신경망용 관측 인코더 / 행동 디코더.

    fs = FeatureSpace(info)          # 판마다 하나 (내부에 짧은 기억이 있음)
    x  = fs.encode(obs)              # 길이 OBS_SIZE 의 float 리스트 (대략 -1~1 범위)
    a  = fs.decode(y, obs)           # 길이 ACT_SIZE 의 신경망 출력 → Action

관측 벡터 (OBS_SIZE = 107, 좌표는 모두 월드 기준: +x 오른쪽, +y 아래)
    [0:27]   나: HP, 부스트, 속도, 시야, 방어구, 배낭, 든 슬롯, 총 2자루(티어/탄창/예비탄/사거리), 상태, 치료템
    [27:36]  자기장: 밖인지, 경계까지 거리, 안전지점 방향/거리, 긴급도, 수축 중, 초당 피해
    [36:66]  보이는 적 3명(가까운 순) × 10: 있음, 상대위치, 거리, 속도, 무기 티어, 방어구, 사격/빈틈
    [66:78]  보이는 아이템 3개(가치 순) × 4: 있음, 상대위치, 가치
    [78:86]  나를 향하는 총알 2발 × 4: 있음, 임박도, 진행 방향
    [86:98]  라이다 12방향: 장애물까지 거리 (12m 기준)
    [98:104] 마지막 피격 방향과 경과, 마지막 총성 방향과 경과
    [104:107] 생존자 비율, 경과 시간, 바이어스(1)

행동 출력 (ACT_SIZE = 12, 실수값)
    0,1  이동 벡터 x, y           2  사격 (>0)              3~5  조준할 적 선택 (가장 큰 값)
    6    조준 미세 오프셋(±0.15rad) 7  재장전 (>0)            8   치료/부스트 사용 (>0)
    9    거리에 맞는 무기로 교체   10  '루팅 드라이브': 가장 좋은 아이템(없으면 안 가본 건물)으로 길찾기
    11   '자기장 드라이브': 안전지점으로 길찾기  (10, 11 중 더 크고 양수인 것이 0,1 이동을 대체)

조준 자체는 선택한 적을 향한 예측 사격(리드샷) 각도로 보조합니다. 완전한 end-to-end를 원하면
이 파일을 고쳐서 자유롭게 바꾸면 됩니다 (FEATURE_VERSION도 올리세요: 저장된 가중치와 호환 확인용).
"""
from __future__ import annotations

import math
from typing import List, Optional, Sequence, Tuple

from . import config as C
from . import toolkit as T
from .api import Action, GameInfo, Observation, SeenPlayer
from .geometry import angle_to, unit

FEATURE_VERSION = 1
K_ENEMIES = 3
K_ITEMS = 3
K_BULLETS = 2
N_RAYS = 12
RAY_LEN = 12.0
OBS_SIZE = 27 + 9 + K_ENEMIES * 10 + K_ITEMS * 4 + K_BULLETS * 4 + N_RAYS + 6 + 3
ACT_SIZE = 12
_RAY_DIRS = [(math.cos(i * math.tau / N_RAYS), math.sin(i * math.tau / N_RAYS)) for i in range(N_RAYS)]


def _clip(v: float, lo: float = -1.0, hi: float = 1.0) -> float:
    return lo if v < lo else hi if v > hi else v


class FeatureSpace:
    obs_size = OBS_SIZE
    act_size = ACT_SIZE

    def __init__(self, info: GameInfo):
        self.info = info
        self.nav = T.get_nav(info)
        self.navi = T.Navigator(self.nav)
        self.size = info.map_size
        self.shrink_times = [ph["shrink"] for ph in info.zone_phases]
        self.last_hit: Optional[Tuple[float, float, float]] = None      # (x, y, t)
        self.last_sound: Optional[Tuple[float, float, float]] = None
        self.visited: set = set()
        self.zone_pt = (self.size / 2, self.size / 2)
        self.enemies: List[SeenPlayer] = []
        self.best_items: List[Tuple[float, float, float]] = []          # (x, y, value)
        self.drive = ""

    # ================================================================ 인코딩
    def encode(self, obs: Observation) -> List[float]:
        me, z, now = obs.me, obs.zone, obs.time
        for ev in obs.events:
            et = ev.get("type")
            if et in ("hit_taken", "near_miss"):
                self.last_hit = (ev["from"][0], ev["from"][1], now)
            elif et == "sound" and ev.get("kind") == "gunshot":
                self.last_sound = (ev["pos"][0], ev["pos"][1], now)
        for b in self.info.buildings:
            if b["x0"] <= me.x <= b["x1"] and b["y0"] <= me.y <= b["y1"]:
                self.visited.add(b["id"])

        f: List[float] = []
        # --- 나 (27)
        f += [me.hp / 100.0, me.boost / 100.0, me.speed / 8.0, me.vision / 60.0,
              me.vest / 3.0, me.helmet / 3.0, me.pack / 3.0]
        f += [1.0 if me.active == i else 0.0 for i in range(3)]
        for w in me.weapons[:2]:
            if w is None:
                f += [0.0, 0.0, 0.0, 0.0, 0.0]
            else:
                spec = C.WEAPONS[w.key]
                cap = me.capacity.get(w.ammo_type or "", 1) or 1
                f += [1.0, spec.tier / 5.0, w.mag / max(1, w.mag_size), min(1.0, w.reserve / cap), spec.range / 140.0]
        it = me.items
        f += [min(1.0, me.fire_cooldown / 1.5), 1.0 if me.reloading > 0 else 0.0, 1.0 if me.using else 0.0,
              1.0 if me.slowed else 0.0, 1.0 if me.in_bush else 0.0,
              min(1.0, (it["bandage"] * 15 + it["medkit"] * 100) / 150.0),
              min(1.0, (it["soda"] * 25 + it["pills"] * 50) / 100.0)]
        # --- 자기장 (9)
        shrink = self.shrink_times[min(z.phase, len(self.shrink_times) - 1)]
        zx, zy, urg = T.zone_plan(z, me, shrink)
        self.zone_pt = (zx, zy)
        zd = math.hypot(zx - me.x, zy - me.y)
        ux, uy = unit(zx - me.x, zy - me.y) if zd > 1e-6 else (0.0, 0.0)
        f += [1.0 if z.outside else 0.0, _clip(z.dist_to_edge / 50.0), _clip(z.dist_to_next_edge / 50.0),
              ux, uy, min(1.0, zd / 100.0), min(2.0, urg) / 2.0, 1.0 if z.shrinking else 0.0, z.dps / 15.0]
        # --- 적 (3 × 10)
        self.enemies = sorted(obs.players, key=lambda p: p.dist)[:K_ENEMIES]
        for i in range(K_ENEMIES):
            if i < len(self.enemies):
                p = self.enemies[i]
                f += [1.0, (p.x - me.x) / 60.0, (p.y - me.y) / 60.0, p.dist / 60.0, _clip(p.vx / 10.0),
                      _clip(p.vy / 10.0), C.WEAPONS[p.weapon].tier / 5.0, (p.vest + p.helmet) / 6.0,
                      1.0 if p.firing else 0.0, 1.0 if (p.healing or p.reloading) else 0.0]
            else:
                f += [0.0] * 10
        # --- 아이템 (3 × 4)
        cands = []
        for s in obs.items:
            v = T.item_value(s.type, me)
            if v > 0:
                cands.append((v / (1.0 + s.dist / 20.0), s.x, s.y, v))
        cands.sort(reverse=True)
        self.best_items = [(x, y, v) for _, x, y, v in cands[:K_ITEMS]]
        for i in range(K_ITEMS):
            if i < len(self.best_items):
                x, y, v = self.best_items[i]
                f += [1.0, (x - me.x) / 60.0, (y - me.y) / 60.0, min(2.0, v) / 2.0]
            else:
                f += [0.0] * 4
        # --- 총알 (2 × 4)
        th = T.incoming_bullets(me.x, me.y, obs.bullets, horizon=0.6)
        for i in range(K_BULLETS):
            if i < len(th):
                t, _miss, _cx, _cy, vx, vy = th[i]
                bx, by = unit(vx, vy)
                f += [1.0, 1.0 - t / 0.6, bx, by]
            else:
                f += [0.0] * 4
        # --- 라이다 (12)
        f += [self._ray(me.x, me.y, dx, dy) for dx, dy in _RAY_DIRS]
        # --- 위협 기억 (6)
        for mem, tau in ((self.last_hit, 3.0), (self.last_sound, 5.0)):
            if mem is None:
                f += [0.0, 0.0, 0.0]
            else:
                hx, hy = unit(mem[0] - me.x, mem[1] - me.y)
                f += [hx, hy, math.exp(-(now - mem[2]) / tau)]
        # --- 기타 (3)
        f += [obs.alive / max(1, self.info.num_players), min(1.0, now / 300.0), 1.0]
        return f

    def _ray(self, x: float, y: float, dx: float, dy: float) -> float:
        nav = self.nav
        cell, nx, blocked = nav.cell, nav.nx, nav.blocked
        d = 1.0
        while d <= RAY_LEN:
            px, py = x + dx * d, y + dy * d
            if px < 0 or py < 0 or px >= self.size or py >= self.size:
                return d / RAY_LEN
            if blocked[int(py / cell) * nx + int(px / cell)]:
                return d / RAY_LEN
            d += 1.0
        return 1.0

    # ================================================================ 디코딩
    def decode(self, y: Sequence[float], obs: Observation) -> Action:
        me, now = obs.me, obs.time
        y = list(y) + [0.0] * max(0, ACT_SIZE - len(y))
        a = Action()
        # 조준 대상
        tgt = None
        if self.enemies:
            k = max(range(len(self.enemies)), key=lambda i: y[3 + i])
            tgt = self.enemies[k]
        # 이동: 드라이브(길찾기 보조) 또는 직접 벡터
        loot_d, zone_d = y[10], y[11]
        if zone_d > 0 and zone_d >= loot_d:
            a.move = self.navi.steer(me.x, me.y, self.zone_pt[0], self.zone_pt[1], now, 1.5)
            self.drive = "자기장"
        elif loot_d > 0:
            goal = self._loot_goal(me)
            a.move = self.navi.steer(me.x, me.y, goal[0], goal[1], now, 0.3) if goal else (0.0, 0.0)
            self.drive = "루팅"
        else:
            mx, my = _clip(y[0]), _clip(y[1])
            a.move = (mx, my)
            self.drive = "직접"
        # 조준/사격
        if tgt is not None:
            w = me.weapons[me.active] if me.active < 2 else None
            speed = C.WEAPONS[w.key].bullet_speed if w is not None else 0.0
            a.aim = T.lead_angle(me.x, me.y, tgt.x, tgt.y, tgt.vx, tgt.vy, speed) + _clip(y[6]) * 0.15
            a.fire = y[2] > 0
        elif self.last_hit is not None and now - self.last_hit[2] < 3.0:
            a.aim = angle_to(me.x, me.y, self.last_hit[0], self.last_hit[1])
        # 무기 교체 / 재장전 / 치료
        if y[9] > 0:
            slot = T.best_slot_for(me, tgt.dist if tgt is not None else 30.0)
            if slot != me.active:
                a.switch = slot
        w = me.weapons[me.active] if me.active < 2 else None
        if y[7] > 0 and w is not None and w.mag < w.mag_size and w.reserve > 0 and not me.reloading:
            a.reload = True
        if y[8] > 0 and not me.using:
            a.use = self._heal_item(me)
        return a

    def _loot_goal(self, me) -> Optional[Tuple[float, float]]:
        if self.best_items:
            return self.best_items[0][0], self.best_items[0][1]
        best, best_d = None, 1e9
        for b in self.info.buildings:                       # 안 가본 가장 가까운 건물
            if b["id"] in self.visited:
                continue
            cx, cy = (b["x0"] + b["x1"]) / 2, (b["y0"] + b["y1"]) / 2
            d = math.hypot(cx - me.x, cy - me.y)
            if d < best_d:
                best, best_d = (cx, cy), d
        return best or self.zone_pt

    @staticmethod
    def _heal_item(me) -> Optional[str]:
        it = me.items
        if me.hp < 50 and it["medkit"] > 0:
            return "medkit"
        if me.hp < 75 and it["bandage"] > 0:
            return "bandage"
        if me.boost < 50 and it["pills"] > 0:
            return "pills"
        if me.boost < 50 and it["soda"] > 0:
            return "soda"
        if me.hp < 90 and it["medkit"] > 0:
            return "medkit"
        return None
