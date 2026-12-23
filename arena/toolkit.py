"""
에이전트 작성용 도구 모음 (선택 사항 — 직접 다 짜도 됩니다).

- NavGrid / Navigator : 장애물을 피해 목표까지 가는 길찾기(A*) + 경로 추종
- lead_angle          : 움직이는 적을 맞히기 위한 예측 조준(리드샷)
- incoming_bullets    : 나를 맞힐 것 같은 총알 탐지 → dodge_vector 로 회피 방향
- item_value          : 현재 인벤토리 기준 아이템 가치 평가
- zone_plan           : 자기장 안전지점과 긴급도
"""
from __future__ import annotations

import heapq
import math
from typing import Dict, List, Optional, Sequence, Tuple

from . import config as C
from .api import GameInfo, Observation, SelfState, SeenBullet, ZoneInfo
from .geometry import SpatialGrid, seg_circle_t, seg_rect_t, unit

SQRT2 = math.sqrt(2.0)
_NEIGHBORS = ((1, 0, 1.0), (-1, 0, 1.0), (0, 1, 1.0), (0, -1, 1.0),
              (1, 1, SQRT2), (1, -1, SQRT2), (-1, 1, SQRT2), (-1, -1, SQRT2))


class _Ob:
    __slots__ = ("id", "kind", "circle", "x", "y", "r", "x0", "y0", "x1", "y1")

    def __init__(self, d: dict):
        self.id = d["id"]
        self.kind = d["kind"]
        self.circle = d["shape"] == "circle"
        if self.circle:
            self.x, self.y, self.r = d["x"], d["y"], d["r"]
            self.x0, self.y0, self.x1, self.y1 = self.x - self.r, self.y - self.r, self.x + self.r, self.y + self.r
        else:
            self.x0, self.y0, self.x1, self.y1 = d["x0"], d["y0"], d["x1"], d["y1"]
            self.x, self.y, self.r = (self.x0 + self.x1) / 2, (self.y0 + self.y1) / 2, 0.0


class NavGrid:
    """정적 지형으로 만든 길찾기 격자. 같은 맵이면 모든 에이전트가 공유(캐시)합니다."""

    def __init__(self, info: GameInfo, cell: float = 2.0, inflate: float = 0.85):
        self.size = info.map_size
        self.cell = cell
        self.nx = self.ny = int(math.ceil(self.size / cell))
        self.solids: List[_Ob] = [_Ob(d) for d in info.obstacles if d["kind"] in ("wall", "rock", "tree", "crate")]
        self.bushes: List[_Ob] = [_Ob(d) for d in info.obstacles if d["kind"] == "bush"]
        self.grid = SpatialGrid(self.size, 8.0)
        for i, o in enumerate(self.solids):
            self.grid.insert(i, o.x0 - 2.0, o.y0 - 2.0, o.x1 + 2.0, o.y1 + 2.0)
        self.blocked = bytearray(self.nx * self.ny)
        for o in self.solids:
            ix0 = max(0, int((o.x0 - inflate) / cell))
            ix1 = min(self.nx - 1, int((o.x1 + inflate) / cell))
            iy0 = max(0, int((o.y0 - inflate) / cell))
            iy1 = min(self.ny - 1, int((o.y1 + inflate) / cell))
            for iy in range(iy0, iy1 + 1):
                cy = (iy + 0.5) * cell
                for ix in range(ix0, ix1 + 1):
                    cx = (ix + 0.5) * cell
                    if o.circle:
                        hit = (cx - o.x) ** 2 + (cy - o.y) ** 2 < (o.r + inflate) ** 2
                    else:
                        dx = max(o.x0 - cx, 0.0, cx - o.x1)
                        dy = max(o.y0 - cy, 0.0, cy - o.y1)
                        hit = dx * dx + dy * dy < inflate * inflate
                    if hit:
                        self.blocked[iy * self.nx + ix] = 1
        for i in range(self.nx):            # 맵 테두리
            self.blocked[i] = 1
            self.blocked[(self.ny - 1) * self.nx + i] = 1
            self.blocked[i * self.nx] = 1
            self.blocked[i * self.nx + self.nx - 1] = 1

    # ------------------------------------------------------------------
    def cell_of(self, x: float, y: float) -> int:
        ix = min(self.nx - 1, max(0, int(x / self.cell)))
        iy = min(self.ny - 1, max(0, int(y / self.cell)))
        return iy * self.nx + ix

    def center(self, c: int) -> Tuple[float, float]:
        return ((c % self.nx) + 0.5) * self.cell, ((c // self.nx) + 0.5) * self.cell

    def _free_near(self, x: float, y: float, max_r: int = 6) -> Optional[int]:
        c = self.cell_of(x, y)
        if not self.blocked[c]:
            return c
        ix, iy = c % self.nx, c // self.nx
        best, best_d = None, 1e9
        for r in range(1, max_r + 1):
            for dy in range(-r, r + 1):
                for dx in range(-r, r + 1):
                    if max(abs(dx), abs(dy)) != r:
                        continue
                    ex, ey = ix + dx, iy + dy
                    if 0 <= ex < self.nx and 0 <= ey < self.ny and not self.blocked[ey * self.nx + ex]:
                        cx, cy = (ex + 0.5) * self.cell, (ey + 0.5) * self.cell
                        d = (cx - x) ** 2 + (cy - y) ** 2
                        if d < best_d:
                            best, best_d = ey * self.nx + ex, d
            if best is not None:
                return best
        return None

    def is_clear(self, x0: float, y0: float, x1: float, y1: float, radius: float = 0.9) -> bool:
        """반경 radius인 원이 (x0,y0)→(x1,y1)로 직진할 때 고체 장애물에 안 걸리는지."""
        dx, dy = x1 - x0, y1 - y0
        sol = self.solids
        for i in self.grid.query_segment(x0, y0, x1, y1):
            o = sol[i]
            if o.circle:
                t = seg_circle_t(x0, y0, dx, dy, o.x, o.y, o.r + radius)
            else:
                t = seg_rect_t(x0, y0, dx, dy, o.x0 - radius, o.y0 - radius, o.x1 + radius, o.y1 + radius)
            if t is not None:
                return False
        return True

    def line_of_fire(self, x0: float, y0: float, x1: float, y1: float, dead_crates: Optional[set] = None) -> bool:
        """총알이 두 점 사이를 지나갈 수 있는지 (벽/바위/나무/상자)."""
        dx, dy = x1 - x0, y1 - y0
        sol = self.solids
        for i in self.grid.query_segment(x0, y0, x1, y1):
            o = sol[i]
            if dead_crates and o.id in dead_crates:
                continue
            if o.circle:
                t = seg_circle_t(x0, y0, dx, dy, o.x, o.y, o.r + 0.1)
            else:
                t = seg_rect_t(x0, y0, dx, dy, o.x0 - 0.1, o.y0 - 0.1, o.x1 + 0.1, o.y1 + 0.1)
            if t is not None and t < 0.999:
                return False
        return True

    def find_path(self, sx: float, sy: float, tx: float, ty: float,
                  max_expand: int = 7000) -> Optional[List[Tuple[float, float]]]:
        s = self._free_near(sx, sy)
        t = self._free_near(tx, ty)
        if s is None or t is None:
            return None
        if s == t:
            return [(tx, ty)]
        nx, ny = self.nx, self.ny
        blocked = self.blocked
        tix, tiy = t % nx, t // nx

        def h(c: int) -> float:
            dx = abs(c % nx - tix)
            dy = abs(c // nx - tiy)
            return (dx + dy) + (SQRT2 - 2.0) * (dx if dx < dy else dy)

        g: Dict[int, float] = {s: 0.0}
        came: Dict[int, int] = {}
        closed = set()
        heap = [(h(s), 0.0, s)]
        best, best_h = s, h(s)
        expanded = 0
        found = False
        while heap:
            f, gc, c = heapq.heappop(heap)
            if c in closed:
                continue
            closed.add(c)
            if c == t:
                found = True
                break
            expanded += 1
            if expanded > max_expand:
                break
            hc = f - gc
            if hc < best_h:
                best, best_h = c, hc
            cx, cy = c % nx, c // nx
            for dx, dy, cost in _NEIGHBORS:
                ex, ey = cx + dx, cy + dy
                if ex < 0 or ey < 0 or ex >= nx or ey >= ny:
                    continue
                e = ey * nx + ex
                if blocked[e] or e in closed:
                    continue
                if dx and dy and (blocked[cy * nx + ex] or blocked[ey * nx + cx]):
                    continue
                ng = gc + cost
                if ng < g.get(e, 1e18):
                    g[e] = ng
                    came[e] = c
                    heapq.heappush(heap, (ng + h(e), ng, e))
        goal = t if found else best
        cells = []
        c = goal
        while c != s:
            cells.append(c)
            c = came.get(c, s)
        cells.reverse()
        pts = [self.center(c) for c in cells]
        if found and pts:
            pts[-1] = (tx, ty)
        return pts or None

    def smooth(self, x: float, y: float, pts: Sequence[Tuple[float, float]],
               radius: float = 0.9) -> List[Tuple[float, float]]:
        out: List[Tuple[float, float]] = []
        cx, cy = x, y
        i, n = 0, len(pts)
        while i < n:
            j = min(n - 1, i + 14)
            while j > i and not self.is_clear(cx, cy, pts[j][0], pts[j][1], radius):
                j -= 1
            out.append(pts[j])
            cx, cy = pts[j]
            i = j + 1
        return out

    def bush_at(self, x: float, y: float) -> Optional[_Ob]:
        for b in self.bushes:
            if (b.x - x) ** 2 + (b.y - y) ** 2 < b.r * b.r:
                return b
        return None


_NAV_CACHE: Dict[tuple, NavGrid] = {}


def get_nav(info: GameInfo) -> NavGrid:
    """같은 맵이면 NavGrid를 재사용."""
    key = (info.seed, info.map_size, len(info.obstacles))
    nav = _NAV_CACHE.get(key)
    if nav is None:
        if len(_NAV_CACHE) > 4:
            _NAV_CACHE.clear()
        nav = NavGrid(info)
        _NAV_CACHE[key] = nav
    return nav


class Navigator:
    """목표 지점까지 이동 방향을 알려주는 경로 추종기 (에이전트마다 1개)."""

    def __init__(self, nav: NavGrid):
        self.nav = nav
        self.path: List[Tuple[float, float]] = []
        self.goal: Optional[Tuple[float, float]] = None
        self.plan_t = -99.0
        self.direct_ok = False
        self.direct_t = -99.0
        self.prog_pos: Optional[Tuple[float, float]] = None
        self.prog_t = 0.0
        self.unstick_until = -1.0
        self.unstick_dir = (0.0, 0.0)

    def steer(self, x: float, y: float, tx: float, ty: float, now: float,
              arrive: float = 0.8) -> Tuple[float, float]:
        if math.hypot(tx - x, ty - y) < arrive:
            self.prog_pos = None
            return 0.0, 0.0
        # 끼임 감지: 0.8초 동안 거의 못 움직였으면 잠깐 옆으로 비켜서 다시 계획
        if self.prog_pos is None or now - self.prog_t > 0.8:
            if self.prog_pos is not None and math.hypot(x - self.prog_pos[0], y - self.prog_pos[1]) < 0.5:
                gx, gy = unit(tx - x, ty - y)
                side = 1.0 if (int(now * 10) % 2) else -1.0
                self.unstick_dir = unit(-gy * side - gx * 0.3, gx * side - gy * 0.3)
                self.unstick_until = now + 0.35
                self.path = []
                self.direct_t = -99.0
            self.prog_pos = (x, y)
            self.prog_t = now
        if now < self.unstick_until:
            return self.unstick_dir
        if self.goal is None or math.hypot(tx - self.goal[0], ty - self.goal[1]) > 2.5:
            self.goal = (tx, ty)
            self.path = []
            self.direct_t = -99.0
        if now - self.direct_t > 0.3:
            self.direct_ok = self.nav.is_clear(x, y, tx, ty, 0.9)
            self.direct_t = now
        if self.direct_ok:
            self.path = []
            return unit(tx - x, ty - y)
        if not self.path or now - self.plan_t > 3.0:
            self.plan_t = now
            raw = self.nav.find_path(x, y, tx, ty)
            self.path = self.nav.smooth(x, y, raw) if raw else []
            if not self.path:
                return unit(tx - x, ty - y)
        while len(self.path) > 1 and math.hypot(self.path[0][0] - x, self.path[0][1] - y) < 1.3:
            self.path.pop(0)
        if len(self.path) > 1 and self.nav.is_clear(x, y, self.path[1][0], self.path[1][1], 0.9):
            self.path.pop(0)
        wx, wy = self.path[0]
        if math.hypot(wx - x, wy - y) < 0.4 and len(self.path) == 1:
            return unit(tx - x, ty - y)
        return unit(wx - x, wy - y)


# ====================================================================== 전투 도우미
def lead_angle(sx: float, sy: float, tx: float, ty: float, tvx: float, tvy: float, speed: float) -> float:
    """총알 속도 speed로 (tvx,tvy)로 움직이는 표적을 맞히는 조준각."""
    dx, dy = tx - sx, ty - sy
    if speed <= 0:
        return math.atan2(dy, dx)
    a = tvx * tvx + tvy * tvy - speed * speed
    b = 2.0 * (dx * tvx + dy * tvy)
    c = dx * dx + dy * dy
    t = 0.0
    if abs(a) < 1e-6:
        if abs(b) > 1e-9:
            t = max(0.0, -c / b)
    else:
        disc = b * b - 4 * a * c
        if disc >= 0:
            sq = math.sqrt(disc)
            cands = [v for v in ((-b - sq) / (2 * a), (-b + sq) / (2 * a)) if v > 0]
            if cands:
                t = min(cands)
    t = min(t, 2.0)
    return math.atan2(dy + tvy * t, dx + tvx * t)


def incoming_bullets(x: float, y: float, bullets: Sequence[SeenBullet], horizon: float = 0.6,
                     radius: float = 1.8) -> List[Tuple[float, float, float, float]]:
    """나를 맞힐 것 같은 총알: (충돌까지 시간, 빗나가는 거리, 최근접점 dx, dy) 목록."""
    out = []
    for b in bullets:
        vv = b.vx * b.vx + b.vy * b.vy
        if vv < 1.0:
            continue
        rx, ry = x - b.x, y - b.y
        t = (rx * b.vx + ry * b.vy) / vv
        if t < 0 or t > horizon:
            continue
        cx = b.x + b.vx * t - x
        cy = b.y + b.vy * t - y
        miss = math.hypot(cx, cy)
        if miss < radius:
            out.append((t, miss, cx, cy, b.vx, b.vy))
    out.sort()
    return out


def dodge_vector(threats) -> Tuple[float, float]:
    """incoming_bullets 결과로부터 피할 방향 (탄 진행 방향에 수직, 탄도에서 멀어지는 쪽)."""
    sx = sy = 0.0
    for (t, miss, cx, cy, vx, vy) in threats[:4]:
        ux, uy = unit(vx, vy)
        px, py = -uy, ux                         # 탄도의 수직 방향
        side = -(cx * px + cy * py)              # 최근접점의 반대편으로
        if abs(side) < 0.05:
            side = 1.0
        w = 1.0 / (0.1 + t)
        sx += px * math.copysign(w, side)
        sy += py * math.copysign(w, side)
    return unit(sx, sy)


# ====================================================================== 아이템/무기 평가
GUN_RANGE_EFF = {
    "shotgun": ((9, 1.6), (15, 1.0), (24, 0.35)),
    "smg": ((18, 1.3), (28, 0.95), (40, 0.5)),
    "pistol": ((22, 1.0), (40, 0.65), (50, 0.4)),
    "rifle": ((45, 1.1), (70, 0.8)),
    "lmg": ((40, 1.1), (60, 0.75)),
    "sniper": ((10, 0.45), (25, 1.0), (140, 1.5)),
}
PREFERRED_RANGE = {"fists": 1.0, "shotgun": 6.0, "smg": 11.0, "pistol": 15.0, "rifle": 22.0, "lmg": 20.0,
                   "sniper": 38.0}


def gun_effectiveness(key: str, d: float) -> float:
    if key == "fists":
        return 1.0 if d < 2.5 else 0.0
    spec = C.WEAPONS[key]
    if d > spec.range:
        return 0.05
    for lim, eff in GUN_RANGE_EFF.get(key, ()):
        if d <= lim:
            return eff
    return 0.3


def best_slot_for(me: SelfState, d: float) -> int:
    """거리 d의 적을 상대로 가장 좋은 무기 슬롯 (총알 없으면 주먹=2)."""
    best, best_s = 2, 0.2 if d < 2.5 else 0.0
    for w in me.weapons[:2]:
        if w is None or (w.mag + w.reserve) <= 0:
            continue
        s = C.WEAPONS[w.key].tier * gun_effectiveness(w.key, d)
        if w.mag == 0:
            s *= 0.55
        if w.slot == me.active:
            s *= 1.12            # 교체 딜레이를 감안해 현재 무기 약간 선호
        if s > best_s:
            best, best_s = w.slot, s
    return best


def armed(me: SelfState) -> bool:
    return any(w is not None and (w.mag + w.reserve) > 0 for w in me.weapons[:2])


def item_value(itype: str, me: SelfState) -> float:
    """현재 내 상태에서 아이템 하나의 대략적 가치 (0 = 필요 없음)."""
    spec = C.ITEMS[itype]
    cat = spec.cat
    guns = [w for w in me.weapons[:2] if w is not None]
    if cat == "gun":
        if any(w.key == itype for w in guns):
            return 0.0
        tier = C.WEAPONS[itype].tier
        if len(guns) < 2:
            # 맞는 탄약이 이미 있으면 더 가치 있음 (바닥의 총은 탄창이 차 있긴 함)
            ammo_bonus = 1.0 if me.ammo.get(spec.ammo, 0) > 0 else 0.8
            return tier * ammo_bonus * (1.3 if not guns else 0.8)
        worst = min(guns, key=lambda w: C.WEAPONS[w.key].tier)
        gain = tier - C.WEAPONS[worst.key].tier
        return max(0.0, gain) * 0.9
    if cat == "ammo":
        have, cap = me.ammo[spec.ammo], me.capacity[spec.ammo]
        if have >= cap:
            return 0.0
        uses = any(w.ammo_type == spec.ammo for w in guns)
        frac = 1.0 - have / max(1, cap)
        return (1.6 if uses else 0.25) * frac
    if cat in ("heal", "boost"):
        have, cap = me.items[itype], me.capacity[itype]
        if have >= cap:
            return 0.0
        base = {"bandage": 0.7, "medkit": 1.6, "soda": 0.8, "pills": 1.2}[itype]
        return base * (1.0 - have / max(1, cap)) * (1.4 if me.hp < 60 else 1.0)
    if cat in ("vest", "helmet"):
        cur = me.vest if cat == "vest" else me.helmet
        return max(0, spec.level - cur) * (1.5 if cat == "vest" else 1.1)
    if cat == "pack":
        return max(0, spec.level - me.pack) * 0.7
    if cat == "scope":
        worth = {1: 0.0, 2: 0.9, 4: 1.5, 8: 1.9}
        return max(0.0, worth[spec.level] - worth[me.scope])
    return 0.0


def zone_plan(z: ZoneInfo, me: SelfState, shrink_time: float, margin: float = 6.0) -> Tuple[float, float, float]:
    """(안전 목표 x, y, 긴급도 0~2). 0.55 이상이면 지금 움직여야 하고, 2.0은 이미 구역 밖."""
    out_next = -z.dist_to_next_edge + margin
    if z.outside:
        if out_next > 0:
            tx, ty = _inside_point(me.x, me.y, z.next_x, z.next_y, z.next_r, margin)
        else:
            tx, ty = _inside_point(me.x, me.y, z.x, z.y, z.r, margin)
        return tx, ty, 2.0
    if out_next <= 0:
        return me.x, me.y, 0.0
    tx, ty = _inside_point(me.x, me.y, z.next_x, z.next_y, z.next_r, margin)
    travel = out_next / max(1.0, me.speed * 0.8)
    if z.shrinking:
        urgency = travel / max(1.0, z.time_left)
        if z.dist_to_edge < 8.0:          # 줄어드는 경계가 곧 나를 덮친다
            urgency = max(urgency, 0.8)
        return tx, ty, urgency
    avail = z.time_left + shrink_time * 0.7
    return tx, ty, travel / max(1.0, avail)


def _inside_point(x: float, y: float, cx: float, cy: float, r: float, margin: float) -> Tuple[float, float]:
    rr = max(0.0, r - margin)
    dx, dy = x - cx, y - cy
    d = math.hypot(dx, dy)
    if d <= rr or d < 1e-6:
        return x, y
    return cx + dx / d * rr, cy + dy / d * rr
