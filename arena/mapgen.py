"""
절차적 맵 생성.

- 건물(문이 1~3개 뚫린 사각형 집, 내부 칸막이), 벙커(고급 루팅, 문 1개)
- 숲(나무 군집), 바위, 덤불(숨기 가능), 상자(부수면 아이템)
- 들판/건물/벙커/상자별로 다른 루팅 테이블

고체 장애물끼리는 항상 최소 GAP 이상 떨어뜨려서, 맵 어디든 걸어서 갈 수 있게 만든다.
"""
from __future__ import annotations

import math
import random
from typing import List, Optional, Tuple

from . import config as C
from .geometry import SpatialGrid, point_rect_dist, rect_rect_dist

GAP = 3.0            # 고체 장애물 사이 최소 간격 (플레이어 지름 2 + 여유)
BUILDING_MARGIN = 3.5
DOOR_W = 4.0


class Obstacle:
    __slots__ = ("id", "kind", "shape", "x", "y", "r", "x0", "y0", "x1", "y1",
                 "hp", "alive", "solid", "blocks_bullets", "blocks_vision", "building", "loot")

    def __init__(self, oid: int, kind: str, shape: str, x: float = 0.0, y: float = 0.0, r: float = 0.0,
                 x0: float = 0.0, y0: float = 0.0, x1: float = 0.0, y1: float = 0.0, building: int = -1):
        self.id = oid
        self.kind = kind            # wall | rock | tree | bush | crate
        self.shape = shape          # circle | rect
        self.x, self.y, self.r = x, y, r
        self.x0, self.y0, self.x1, self.y1 = x0, y0, x1, y1
        if shape == "rect":
            self.x = (x0 + x1) * 0.5
            self.y = (y0 + y1) * 0.5
        self.hp = C.CRATE_HP if kind == "crate" else 0.0
        self.alive = True
        self.solid = kind in ("wall", "rock", "tree", "crate")
        self.blocks_bullets = self.solid
        self.blocks_vision = kind == "wall"
        self.building = building
        self.loot: List[str] = []

    def aabb(self) -> Tuple[float, float, float, float]:
        if self.shape == "circle":
            return self.x - self.r, self.y - self.r, self.x + self.r, self.y + self.r
        return self.x0, self.y0, self.x1, self.y1

    def surface_dist(self, px: float, py: float) -> float:
        """점에서 장애물 표면까지 거리 (안쪽이면 0 이하)."""
        if self.shape == "circle":
            return math.hypot(px - self.x, py - self.y) - self.r
        return point_rect_dist(px, py, self.x0, self.y0, self.x1, self.y1)

    def to_info(self) -> dict:
        d = {"id": self.id, "kind": self.kind, "shape": self.shape}
        if self.shape == "circle":
            d.update(x=round(self.x, 2), y=round(self.y, 2), r=round(self.r, 2))
        else:
            d.update(x0=round(self.x0, 2), y0=round(self.y0, 2), x1=round(self.x1, 2), y1=round(self.y1, 2))
        if self.building >= 0:
            d["building"] = self.building
        return d


class Building:
    __slots__ = ("id", "kind", "x0", "y0", "x1", "y1", "walls", "doors")

    def __init__(self, bid: int, kind: str, x0: float, y0: float, x1: float, y1: float):
        self.id = bid
        self.kind = kind            # house | bunker
        self.x0, self.y0, self.x1, self.y1 = x0, y0, x1, y1
        self.walls: List[Obstacle] = []
        self.doors: List[Tuple[float, float, str]] = []   # (x, y, 방향 S/N/W/E)

    @property
    def rect(self) -> Tuple[float, float, float, float]:
        return self.x0, self.y0, self.x1, self.y1

    def contains(self, x: float, y: float, margin: float = 0.0) -> bool:
        return self.x0 - margin <= x <= self.x1 + margin and self.y0 - margin <= y <= self.y1 + margin

    def to_info(self) -> dict:
        return {"id": self.id, "kind": self.kind, "x0": round(self.x0, 2), "y0": round(self.y0, 2),
                "x1": round(self.x1, 2), "y1": round(self.y1, 2),
                "doors": [{"x": round(dx, 2), "y": round(dy, 2), "side": s} for dx, dy, s in self.doors]}


class MapData:
    def __init__(self, size: float, seed: int):
        self.size = size
        self.seed = seed
        self.obstacles: List[Obstacle] = []
        self.buildings: List[Building] = []
        self.loot: List[Tuple[str, float, float]] = []     # (아이템 종류, x, y)
        self.grid = SpatialGrid(size, cell=8.0)

    # ----------------------------------------------------------- 공간 질의
    def add_obstacle(self, ob: Obstacle) -> Obstacle:
        self.obstacles.append(ob)
        x0, y0, x1, y1 = ob.aabb()
        pad = 2.0    # 길찾기/시야 질의용 여유
        self.grid.insert(ob.id, x0 - pad, y0 - pad, x1 + pad, y1 + pad)
        return ob

    def nearby(self, x0: float, y0: float, x1: float, y1: float):
        obs = self.obstacles
        for i in self.grid.query(x0, y0, x1, y1):
            yield obs[i]

    def solid_clearance(self, x: float, y: float, r: float, search: float = 8.0) -> float:
        """반경 r인 원을 (x,y)에 놓았을 때 가장 가까운 고체 장애물까지의 여유 거리."""
        best = 1e9
        for ob in self.nearby(x - r - search, y - r - search, x + r + search, y + r + search):
            if not ob.solid:
                continue
            d = ob.surface_dist(x, y) - r
            if d < best:
                best = d
        return best

    def in_building(self, x: float, y: float, margin: float = 0.0) -> Optional[Building]:
        for b in self.buildings:
            if b.contains(x, y, margin):
                return b
        return None


def _weighted(rng: random.Random, table: dict) -> str:
    keys = list(table.keys())
    return rng.choices(keys, weights=[table[k] for k in keys])[0]


def generate_map(cfg: C.GameConfig, n_players: int, seed: int) -> MapData:
    rng = random.Random(seed)
    size = cfg.resolve_map_size(n_players)
    m = MapData(size, seed)
    area = (size / 320.0) ** 2 * cfg.density
    loot_mult = cfg.loot_multiplier

    # ------------------------------------------------------------- 건물
    n_houses = max(2, int(round(10 * area)))
    want_bunker = size >= 180
    house_rects: List[Tuple[float, float, float, float, str]] = []
    specs = [("bunker", 15.0, 15.0)] if want_bunker else []
    for _ in range(n_houses):
        specs.append(("house", rng.uniform(14, 26), rng.uniform(12, 22)))
    for kind, w, h in specs:
        for _attempt in range(80):
            x0 = rng.uniform(6, size - 6 - w)
            y0 = rng.uniform(6, size - 6 - h)
            r = (x0, y0, x0 + w, y0 + h)
            if any(rect_rect_dist(r, o[:4]) < 10.0 for o in house_rects):
                continue
            house_rects.append((r[0], r[1], r[2], r[3], kind))
            break
    for bid, (x0, y0, x1, y1, kind) in enumerate(house_rects):
        _make_building(m, bid, kind, x0, y0, x1, y1, rng)

    def building_clear(x: float, y: float, r: float, margin: float) -> bool:
        for b in m.buildings:
            if point_rect_dist(x, y, b.x0, b.y0, b.x1, b.y1) - r < margin:
                return False
        return True

    def place_solid_circle(kind: str, x: float, y: float, r: float) -> Optional[Obstacle]:
        if not (r + 2 <= x <= size - r - 2 and r + 2 <= y <= size - r - 2):
            return None
        if not building_clear(x, y, r, BUILDING_MARGIN):
            return None
        if m.solid_clearance(x, y, r, search=GAP + 4) < GAP:
            return None
        for ob in m.nearby(x - r - 3, y - r - 3, x + r + 3, y + r + 3):   # 덤불 위에 놓지 않기
            if ob.kind == "bush" and ob.surface_dist(x, y) - r < 0.5:
                return None
        return m.add_obstacle(Obstacle(len(m.obstacles), kind, "circle", x=x, y=y, r=r))

    # ------------------------------------------------------------- 숲(나무 군집)
    n_trees = int(round(110 * area))
    n_clusters = max(1, int(round(8 * area)))
    centers = [(rng.uniform(15, size - 15), rng.uniform(15, size - 15)) for _ in range(n_clusters)]
    placed = 0
    for _ in range(n_trees * 6):
        if placed >= n_trees:
            break
        if rng.random() < 0.8:
            cx, cy = rng.choice(centers)
            x, y = rng.gauss(cx, 13), rng.gauss(cy, 13)
        else:
            x, y = rng.uniform(4, size - 4), rng.uniform(4, size - 4)
        if place_solid_circle("tree", x, y, rng.uniform(0.9, 1.5)):
            placed += 1

    # ------------------------------------------------------------- 바위
    n_rocks = int(round(50 * area))
    placed = 0
    for _ in range(n_rocks * 6):
        if placed >= n_rocks:
            break
        if place_solid_circle("rock", rng.uniform(4, size - 4), rng.uniform(4, size - 4), rng.uniform(1.6, 3.4)):
            placed += 1

    # ------------------------------------------------------------- 덤불
    n_bushes = int(round(45 * area))
    placed = 0
    for _ in range(n_bushes * 8):
        if placed >= n_bushes:
            break
        r = rng.uniform(1.8, 2.8)
        if rng.random() < 0.5 and centers:
            cx, cy = rng.choice(centers)
            x, y = rng.gauss(cx, 16), rng.gauss(cy, 16)
        else:
            x, y = rng.uniform(4, size - 4), rng.uniform(4, size - 4)
        if not (r + 2 <= x <= size - r - 2 and r + 2 <= y <= size - r - 2):
            continue
        if not building_clear(x, y, r, 2.5):
            continue
        if m.solid_clearance(x, y, r, search=6) < 0.6:
            continue
        if any(ob.kind == "bush" and ob.surface_dist(x, y) - r < -0.8
               for ob in m.nearby(x - r - 4, y - r - 4, x + r + 4, y + r + 4)):
            continue
        m.add_obstacle(Obstacle(len(m.obstacles), "bush", "circle", x=x, y=y, r=r))
        placed += 1

    # ------------------------------------------------------------- 상자
    def make_crate(x: float, y: float, building: int = -1) -> Obstacle:
        h = C.CRATE_HALF
        ob = Obstacle(len(m.obstacles), "crate", "rect", x0=x - h, y0=y - h, x1=x + h, y1=y + h, building=building)
        n_items = 2 if rng.random() < 0.75 else 3
        ob.loot = [_weighted(rng, C.LOOT_CRATE) for _ in range(n_items)]
        return m.add_obstacle(ob)

    n_crates = int(round(24 * area))
    placed = 0
    for _ in range(n_crates * 8):
        if placed >= n_crates:
            break
        x, y = rng.uniform(6, size - 6), rng.uniform(6, size - 6)
        if not building_clear(x, y, C.CRATE_HALF * 1.42, BUILDING_MARGIN):
            continue
        if m.solid_clearance(x, y, C.CRATE_HALF * 1.42, search=GAP + 4) < GAP:
            continue
        make_crate(x, y)
        placed += 1
    # 집 안 상자 (문 근처는 피함)
    for b in m.buildings:
        if b.kind != "house":
            continue
        for _ in range(rng.choice([0, 1, 1, 2])):
            for _attempt in range(30):
                x = rng.uniform(b.x0 + 3.8, b.x1 - 3.8)
                y = rng.uniform(b.y0 + 3.8, b.y1 - 3.8)
                if any(math.hypot(x - dx, y - dy) < 5.0 for dx, dy, _s in b.doors):
                    continue
                if m.solid_clearance(x, y, C.CRATE_HALF * 1.42, search=GAP + 4) < 2.6:
                    continue
                make_crate(x, y, building=b.id)
                break

    # ------------------------------------------------------------- 루팅
    def point_ok(x: float, y: float) -> bool:
        if not (2.5 <= x <= size - 2.5 and 2.5 <= y <= size - 2.5):
            return False
        return m.solid_clearance(x, y, 0.0, search=4) >= 1.2

    def drop(kind: str, x: float, y: float) -> None:
        m.loot.append((kind, x, y))
        spec = C.ITEMS[kind]
        if spec.cat == "gun":           # 총 옆에는 맞는 탄약을 같이 둔다
            for _ in range(1 + (rng.random() < 0.5)):
                for _a in range(12):
                    a = rng.uniform(0, math.tau)
                    ax, ay = x + math.cos(a) * rng.uniform(1.3, 2.4), y + math.sin(a) * rng.uniform(1.3, 2.4)
                    if point_ok(ax, ay):
                        m.loot.append(("ammo_" + spec.ammo, ax, ay))
                        break

    n_field = int(round(110 * area * loot_mult))
    placed = 0
    for _ in range(n_field * 10):
        if placed >= n_field:
            break
        x, y = rng.uniform(3, size - 3), rng.uniform(3, size - 3)
        if m.in_building(x, y, 1.0) or not point_ok(x, y):
            continue
        drop(_weighted(rng, C.LOOT_FIELD), x, y)
        placed += 1
    for b in m.buildings:
        inset = 2.4
        if b.kind == "bunker":
            n, table = int(round(6 * loot_mult)), C.LOOT_BUNKER
        else:
            n = max(2, int(round((b.x1 - b.x0) * (b.y1 - b.y0) / 55.0 * loot_mult)))
            table = C.LOOT_BUILDING
        placed = 0
        for _ in range(n * 15):
            if placed >= n:
                break
            x = rng.uniform(b.x0 + inset, b.x1 - inset)
            y = rng.uniform(b.y0 + inset, b.y1 - inset)
            if not point_ok(x, y):
                continue
            drop(_weighted(rng, table), x, y)
            placed += 1
    return m


def _make_building(m: MapData, bid: int, kind: str, x0: float, y0: float, x1: float, y1: float,
                   rng: random.Random) -> None:
    b = Building(bid, kind, x0, y0, x1, y1)
    m.buildings.append(b)
    t = 1.5 if kind == "bunker" else 1.0
    w, h = x1 - x0, y1 - y0
    sides = ["S", "N", "W", "E"]
    n_doors = 1 if kind == "bunker" else rng.choice([1, 2, 2, 3])
    door_sides = set(rng.sample(sides, n_doors))
    rects: List[Tuple[float, float, float, float]] = []
    for side in ("S", "N"):
        wy0, wy1 = (y0, y0 + t) if side == "S" else (y1 - t, y1)
        if side in door_sides:
            dx = rng.uniform(x0 + t + 1.0, x1 - t - 1.0 - DOOR_W)
            rects.append((x0, wy0, dx, wy1))
            rects.append((dx + DOOR_W, wy0, x1, wy1))
            b.doors.append((dx + DOOR_W / 2, (wy0 + wy1) / 2, side))
        else:
            rects.append((x0, wy0, x1, wy1))
    for side in ("W", "E"):
        wx0, wx1 = (x0, x0 + t) if side == "W" else (x1 - t, x1)
        if side in door_sides:
            dy = rng.uniform(y0 + t + 1.0, y1 - t - 1.0 - DOOR_W)
            rects.append((wx0, y0 + t, wx1, dy))
            rects.append((wx0, dy + DOOR_W, wx1, y1 - t))
            b.doors.append(((wx0 + wx1) / 2, dy + DOOR_W / 2, side))
        else:
            rects.append((wx0, y0 + t, wx1, y1 - t))
    # 큰 집은 내부 칸막이(문 포함)로 방 2개
    if kind == "house" and rng.random() < 0.7 and max(w, h) >= 19:
        if w >= h:
            ix = rng.uniform(x0 + w * 0.4, x0 + w * 0.6)
            gy = rng.uniform(y0 + t + 1.5, y1 - t - 1.5 - DOOR_W)
            rects.append((ix - 0.5, y0 + t, ix + 0.5, gy))
            rects.append((ix - 0.5, gy + DOOR_W, ix + 0.5, y1 - t))
        else:
            iy = rng.uniform(y0 + h * 0.4, y0 + h * 0.6)
            gx = rng.uniform(x0 + t + 1.5, x1 - t - 1.5 - DOOR_W)
            rects.append((x0 + t, iy - 0.5, gx, iy + 0.5))
            rects.append((gx + DOOR_W, iy - 0.5, x1 - t, iy + 0.5))
    for (rx0, ry0, rx1, ry1) in rects:
        if rx1 - rx0 < 0.05 or ry1 - ry0 < 0.05:
            continue
        ob = m.add_obstacle(Obstacle(len(m.obstacles), "wall", "rect", x0=rx0, y0=ry0, x1=rx1, y1=ry1, building=bid))
        b.walls.append(ob)
