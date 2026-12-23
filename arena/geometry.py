"""2D 기하 도우미 (순수 파이썬, 외부 의존성 없음)."""
from __future__ import annotations

import math
from typing import Dict, Iterable, List, Optional, Tuple

TAU = math.pi * 2.0


def clamp(v: float, lo: float, hi: float) -> float:
    return lo if v < lo else hi if v > hi else v


def dist(ax: float, ay: float, bx: float, by: float) -> float:
    return math.hypot(bx - ax, by - ay)


def dist2(ax: float, ay: float, bx: float, by: float) -> float:
    dx = bx - ax
    dy = by - ay
    return dx * dx + dy * dy


def unit(x: float, y: float) -> Tuple[float, float]:
    l = math.hypot(x, y)
    if l < 1e-9:
        return 0.0, 0.0
    return x / l, y / l


def angle_to(ax: float, ay: float, bx: float, by: float) -> float:
    return math.atan2(by - ay, bx - ax)


def wrap_angle(a: float) -> float:
    """[-pi, pi) 범위로."""
    return (a + math.pi) % TAU - math.pi


def angle_diff(a: float, b: float) -> float:
    """a - b 를 [-pi, pi) 로."""
    return wrap_angle(a - b)


def point_rect_dist(px: float, py: float, x0: float, y0: float, x1: float, y1: float) -> float:
    dx = max(x0 - px, 0.0, px - x1)
    dy = max(y0 - py, 0.0, py - y1)
    return math.hypot(dx, dy)


def rect_rect_dist(a: Tuple[float, float, float, float], b: Tuple[float, float, float, float]) -> float:
    dx = max(b[0] - a[2], 0.0, a[0] - b[2])
    dy = max(b[1] - a[3], 0.0, a[1] - b[3])
    return math.hypot(dx, dy)


def seg_circle_t(x0: float, y0: float, dx: float, dy: float,
                 cx: float, cy: float, r: float) -> Optional[float]:
    """선분 p(t)=p0+t*d (0<=t<=1)이 원과 처음 닿는 t. 시작점이 원 안이면 0."""
    fx = x0 - cx
    fy = y0 - cy
    c = fx * fx + fy * fy - r * r
    if c <= 0.0:
        return 0.0
    a = dx * dx + dy * dy
    if a < 1e-12:
        return None
    b = 2.0 * (fx * dx + fy * dy)
    if b >= 0.0:            # 원에서 멀어지는 중
        return None
    disc = b * b - 4.0 * a * c
    if disc < 0.0:
        return None
    t = (-b - math.sqrt(disc)) / (2.0 * a)
    if 0.0 <= t <= 1.0:
        return t
    return None


def seg_rect_t(x0: float, y0: float, dx: float, dy: float,
               rx0: float, ry0: float, rx1: float, ry1: float) -> Optional[float]:
    """선분이 AABB와 처음 닿는 t (slab 방식). 시작점이 안이면 0."""
    tmin = 0.0
    tmax = 1.0
    if abs(dx) < 1e-12:
        if x0 < rx0 or x0 > rx1:
            return None
    else:
        inv = 1.0 / dx
        t1 = (rx0 - x0) * inv
        t2 = (rx1 - x0) * inv
        if t1 > t2:
            t1, t2 = t2, t1
        if t1 > tmin:
            tmin = t1
        if t2 < tmax:
            tmax = t2
        if tmin > tmax:
            return None
    if abs(dy) < 1e-12:
        if y0 < ry0 or y0 > ry1:
            return None
    else:
        inv = 1.0 / dy
        t1 = (ry0 - y0) * inv
        t2 = (ry1 - y0) * inv
        if t1 > t2:
            t1, t2 = t2, t1
        if t1 > tmin:
            tmin = t1
        if t2 < tmax:
            tmax = t2
        if tmin > tmax:
            return None
    return tmin


def circle_rect_push(cx: float, cy: float, r: float,
                     x0: float, y0: float, x1: float, y1: float) -> Optional[Tuple[float, float]]:
    """원이 사각형과 겹치면 원을 밀어낼 벡터, 아니면 None."""
    nx = clamp(cx, x0, x1)
    ny = clamp(cy, y0, y1)
    dx = cx - nx
    dy = cy - ny
    d2 = dx * dx + dy * dy
    if d2 >= r * r:
        return None
    if d2 > 1e-12:
        d = math.sqrt(d2)
        k = (r - d) / d
        return dx * k, dy * k
    # 중심이 사각형 내부: 가장 얕은 축으로 밀어냄
    left = cx - x0 + r
    right = x1 - cx + r
    down = cy - y0 + r
    up = y1 - cy + r
    m = min(left, right, down, up)
    if m == left:
        return -left, 0.0
    if m == right:
        return right, 0.0
    if m == down:
        return 0.0, -down
    return 0.0, up


def circle_circle_push(cx: float, cy: float, r: float,
                       ox: float, oy: float, orad: float) -> Optional[Tuple[float, float]]:
    dx = cx - ox
    dy = cy - oy
    rr = r + orad
    d2 = dx * dx + dy * dy
    if d2 >= rr * rr:
        return None
    if d2 < 1e-12:
        return rr, 0.0
    d = math.sqrt(d2)
    k = (rr - d) / d
    return dx * k, dy * k


def point_seg_dist(px: float, py: float, x0: float, y0: float, dx: float, dy: float) -> float:
    a = dx * dx + dy * dy
    if a < 1e-12:
        return math.hypot(px - x0, py - y0)
    t = clamp(((px - x0) * dx + (py - y0) * dy) / a, 0.0, 1.0)
    return math.hypot(px - (x0 + dx * t), py - (y0 + dy * t))


class SpatialGrid:
    """정적인 물체용 균일 격자. 각 물체를 AABB가 걸치는 모든 칸에 등록."""

    def __init__(self, size: float, cell: float = 8.0):
        self.cell = cell
        self.n = int(math.ceil(size / cell)) + 1
        self.cells: Dict[int, List[int]] = {}

    def _key(self, ix: int, iy: int) -> int:
        return iy * self.n + ix

    def _idx(self, v: float) -> int:
        i = int(v // self.cell)
        return 0 if i < 0 else self.n - 1 if i >= self.n else i

    def insert(self, idx: int, x0: float, y0: float, x1: float, y1: float) -> None:
        for iy in range(self._idx(y0), self._idx(y1) + 1):
            for ix in range(self._idx(x0), self._idx(x1) + 1):
                self.cells.setdefault(self._key(ix, iy), []).append(idx)

    def query(self, x0: float, y0: float, x1: float, y1: float) -> Iterable[int]:
        ix0, ix1 = self._idx(x0), self._idx(x1)
        iy0, iy1 = self._idx(y0), self._idx(y1)
        if ix0 == ix1 and iy0 == iy1:
            return self.cells.get(self._key(ix0, iy0), ())
        out = set()
        cells = self.cells
        n = self.n
        for iy in range(iy0, iy1 + 1):
            base = iy * n
            for ix in range(ix0, ix1 + 1):
                lst = cells.get(base + ix)
                if lst:
                    out.update(lst)
        return out

    def query_segment(self, x0: float, y0: float, x1: float, y1: float) -> Iterable[int]:
        """긴 선분용: 선분이 지나가는 칸만 훑는다 (등록 시 AABB를 충분히 부풀려 두었다는 가정)."""
        length = math.hypot(x1 - x0, y1 - y0)
        if length <= self.cell * 2:
            return self.query(min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
        steps = int(length / (self.cell * 0.5)) + 1
        keys = set()
        for i in range(steps + 1):
            t = i / steps
            keys.add(self._key(self._idx(x0 + (x1 - x0) * t), self._idx(y0 + (y1 - y0) * t)))
        out = set()
        for k in keys:
            lst = self.cells.get(k)
            if lst:
                out.update(lst)
        return out


class DynamicGrid:
    """자주 추가/삭제되는 점 물체(아이템)용 격자."""

    def __init__(self, size: float, cell: float = 16.0):
        self.cell = cell
        self.cells: Dict[Tuple[int, int], set] = {}
        self.where: Dict[int, Tuple[int, int]] = {}

    def add(self, oid: int, x: float, y: float) -> None:
        k = (int(x // self.cell), int(y // self.cell))
        self.cells.setdefault(k, set()).add(oid)
        self.where[oid] = k

    def remove(self, oid: int) -> None:
        k = self.where.pop(oid, None)
        if k is not None:
            s = self.cells.get(k)
            if s is not None:
                s.discard(oid)
                if not s:
                    del self.cells[k]

    def query(self, x: float, y: float, r: float) -> List[int]:
        c = self.cell
        ix0, ix1 = int((x - r) // c), int((x + r) // c)
        iy0, iy1 = int((y - r) // c), int((y + r) // c)
        out: List[int] = []
        cells = self.cells
        for iy in range(iy0, iy1 + 1):
            for ix in range(ix0, ix1 + 1):
                s = cells.get((ix, iy))
                if s:
                    out.extend(s)
        return out
