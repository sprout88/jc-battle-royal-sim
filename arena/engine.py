"""
게임 엔진: 한 판의 상태, 물리, 규칙.

    game = Game([BotA(), BotB(), ...], GameConfig(seed=42))
    game.run()                    # 헤드리스로 끝까지
    print(game.result)

뷰어/서버는 game.step()을 원하는 속도로 반복 호출합니다.
"""
from __future__ import annotations

import math
import random
import traceback
from dataclasses import asdict
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import config as C
from .api import (Action, Agent, GameInfo, Observation, SeenBullet, SeenCrate, SeenItem, SeenPlayer,
                  SelfState, WeaponSlot, ZoneInfo)
from .geometry import (DynamicGrid, angle_diff, angle_to, circle_circle_push, circle_rect_push, point_seg_dist,
                       seg_circle_t, seg_rect_t)
from .mapgen import MapData, Obstacle, generate_map

PALETTE = [
    "#ff5c5c", "#4fc3f7", "#ffd54f", "#81c784", "#ba68c8", "#ff8a65", "#4dd0e1", "#f06292",
    "#aed581", "#9575cd", "#ffb74d", "#64b5f6", "#e57373", "#4db6ac", "#dce775", "#7986cb",
    "#ff80ab", "#80cbc4", "#fff176", "#a1887f", "#90a4ae", "#ce93d8", "#ffab91", "#80deea",
]
MAX_PENDING_EVENTS = 60
SOUND_COALESCE = 0.3


class Gun:
    __slots__ = ("key", "mag")

    def __init__(self, key: str, mag: int):
        self.key = key
        self.mag = mag


class Item:
    __slots__ = ("id", "type", "x", "y", "qty", "mag")

    def __init__(self, iid: int, itype: str, x: float, y: float, qty: int, mag: int):
        self.id = iid
        self.type = itype
        self.x = x
        self.y = y
        self.qty = qty
        self.mag = mag


class Bullet:
    __slots__ = ("id", "owner", "x", "y", "vx", "vy", "dmg", "left", "weapon", "ox", "oy", "warned")

    def __init__(self, bid: int, owner: int, x: float, y: float, vx: float, vy: float, dmg: float,
                 rng: float, weapon: str):
        self.id = bid
        self.owner = owner
        self.x = self.ox = x
        self.y = self.oy = y
        self.vx = vx
        self.vy = vy
        self.dmg = dmg
        self.left = rng
        self.weapon = weapon
        self.warned: Optional[set] = None


class Player:
    def __init__(self, pid: int, name: str, agent_key: str, label: str, color: str, x: float, y: float):
        self.id = pid
        self.name = name
        self.agent_key = agent_key
        self.label = label
        self.color = color
        self.x, self.y = x, y
        self.vx = self.vy = 0.0
        self.angle = 0.0
        self.hp = C.MAX_HP
        self.boost = 0.0
        self.alive = True
        self.vest = self.helmet = self.pack = 0
        self.scope = 1
        self.slots: List[Optional[Gun]] = [None, None]
        self.active = 2
        self.ammo = {k: 0 for k in C.AMMO_TYPES}
        self.items = {k: 0 for k in C.CONSUMABLE_KEYS}
        self.fire_cd = 0.0
        self.reload_t = 0.0
        self.reload_slot = -1
        self.use_key: Optional[str] = None
        self.use_t = 0.0
        self.slow_t = 0.0
        self.slow_mult = 1.0
        self.reveal_t = 0.0
        self.fired_t = 0.0
        self.pickup_cd = 0.0
        self.in_bush = False
        self.outside = False
        self.action: Optional[Action] = None
        self.intent = ""
        self.error = ""
        self.error_count = 0
        self.events: List[Dict[str, Any]] = []
        self.heard: Dict[int, float] = {}
        self.seen_ids: List[int] = []
        # 통계
        self.kills = 0
        self.damage_dealt = 0.0
        self.damage_taken = 0.0
        self.shots = 0
        self.hits = 0
        self.heals_used = 0
        self.items_picked = 0
        self.placement: Optional[int] = None
        self.death_time: Optional[float] = None
        self.killer: Optional[int] = None
        self.killed_by: Optional[str] = None

    @property
    def active_key(self) -> str:
        if self.active in (0, 1) and self.slots[self.active] is not None:
            return self.slots[self.active].key
        return "fists"

    @property
    def vision(self) -> float:
        return C.SCOPE_VISION[self.scope]

    def push_event(self, ev: Dict[str, Any]) -> None:
        self.events.append(ev)
        if len(self.events) > MAX_PENDING_EVENTS:
            del self.events[0:len(self.events) - MAX_PENDING_EVENTS]


class Zone:
    def __init__(self, size: float, rng: random.Random, time_scale: float):
        self.size = size
        self.rng = rng
        self.scale = time_scale
        self.phases = C.ZONE_PHASES
        self.x = self.y = size / 2.0
        self.r = size * 0.72
        self.sx, self.sy, self.sr = self.x, self.y, self.r
        self.phase = 0
        self.shrinking = False
        self.timer = self.phases[0][0] * self.scale
        self.nx, self.ny, self.nr = self.x, self.y, self.r
        self._choose_next()

    @property
    def done(self) -> bool:
        return self.phase >= len(self.phases)

    @property
    def dps(self) -> float:
        return self.phases[min(self.phase, len(self.phases) - 1)][3]

    def _choose_next(self) -> None:
        if self.done:
            self.nx, self.ny, self.nr = self.x, self.y, self.r
            return
        nr = self.phases[self.phase][2] * self.size
        max_off = max(0.0, self.r - nr)
        lo, hi = self.size * 0.15, self.size * 0.85
        nx, ny = self.x, self.y
        for _ in range(40):
            a = self.rng.uniform(0, math.tau)
            d = math.sqrt(self.rng.random()) * max_off
            cx, cy = self.x + math.cos(a) * d, self.y + math.sin(a) * d
            if lo <= cx <= hi and lo <= cy <= hi:
                nx, ny = cx, cy
                break
        self.nx, self.ny, self.nr = nx, ny, nr

    def update(self, dt: float) -> None:
        if self.done:
            return
        wait, shrink, _frac, _dps = self.phases[self.phase]
        self.timer -= dt
        if not self.shrinking:
            if self.timer <= 0:
                self.shrinking = True
                self.timer = shrink * self.scale
                self.sx, self.sy, self.sr = self.x, self.y, self.r
        else:
            total = max(1e-6, shrink * self.scale)
            f = min(1.0, max(0.0, 1.0 - self.timer / total))
            self.x = self.sx + (self.nx - self.sx) * f
            self.y = self.sy + (self.ny - self.sy) * f
            self.r = self.sr + (self.nr - self.sr) * f
            if self.timer <= 0:
                self.x, self.y, self.r = self.nx, self.ny, self.nr
                self.phase += 1
                self.shrinking = False
                if not self.done:
                    self.timer = self.phases[self.phase][0] * self.scale
                else:
                    self.timer = 0.0
                self._choose_next()


class Game:
    def __init__(self, agents: Sequence[Agent], cfg: Optional[C.GameConfig] = None,
                 names: Optional[Sequence[str]] = None, seed: Optional[int] = None):
        self.cfg = cfg or C.GameConfig()
        if seed is None:
            seed = self.cfg.seed if self.cfg.seed is not None else random.randrange(1 << 30)
        self.seed = int(seed)
        self.rng = random.Random(self.seed * 7919 + 13)
        self.agents: List[Agent] = list(agents)
        n = len(self.agents)
        if n < 1:
            raise ValueError("에이전트가 최소 1명은 있어야 합니다")
        self.map: MapData = generate_map(self.cfg, n, self.seed)
        self.size = self.map.size
        self.obstacles: List[Obstacle] = self.map.obstacles
        self.grid = self.map.grid
        self.buildings = self.map.buildings
        self.crates = [o for o in self.obstacles if o.kind == "crate"]
        self.lockstep = bool(self.cfg.lockstep)

        self.items: Dict[int, Item] = {}
        self.item_grid = DynamicGrid(self.size, 16.0)
        self.items_version = 0
        self.crates_version = 0
        self._next_item = 1
        self.bullets: List[Bullet] = []
        self._next_bullet = 1
        self.tick = 0
        self.time = 0.0
        self.zone = Zone(self.size, self.rng, self.cfg.resolve_zone_scale(self.size))
        self.alive_count = n
        self.over = False
        self.result: Optional[Dict[str, Any]] = None
        self.feed: List[Dict[str, Any]] = []
        self.record_fx = False          # 뷰어가 켤 때만 시각효과를 모음
        self.fx: List[tuple] = []
        self.new_feed: List[Dict[str, Any]] = []
        self.waiting_on: List[int] = []
        self._pending: Optional[List[Tuple[Player, Agent, Observation]]] = None

        for kind, x, y in self.map.loot:
            self.spawn_item(kind, x, y)

        self.players: List[Player] = []
        spawns = self._spawn_points(n)
        for i, agent in enumerate(self.agents):
            name = names[i] if names and i < len(names) else f"{agent.display_name}-{i + 1}"
            label = str(getattr(agent, "label", "?") or "?")[:2]
            p = Player(i, name, agent.key, label, PALETTE[i % len(PALETTE)], spawns[i][0], spawns[i][1])
            p.angle = self.rng.uniform(-math.pi, math.pi)
            self.players.append(p)

        static_obs = [o.to_info() for o in self.obstacles]
        static_bld = [b.to_info() for b in self.buildings]
        weapons = {k: asdict(w) for k, w in C.WEAPONS.items()}
        items = {k: asdict(s) for k, s in C.ITEMS.items()}
        rules = C.public_rules()
        zscale = self.zone.scale
        phases = [{"wait": w * zscale, "shrink": s * zscale, "radius": f * self.size, "dps": d}
                  for (w, s, f, d) in C.ZONE_PHASES]
        for p, agent in zip(self.players, self.agents):
            info = GameInfo(player_id=p.id, name=p.name, num_players=n, map_size=self.size, seed=self.seed,
                            tick_rate=C.TICK_RATE, obstacles=static_obs, buildings=static_bld, weapons=weapons,
                            items=items, rules=rules, zone_phases=phases, lockstep=self.lockstep)
            self._safe(p, agent.on_game_start, info)

    # ================================================================== 공개 루프
    def run(self, max_ticks: Optional[int] = None) -> Dict[str, Any]:
        """헤드리스로 끝까지 진행 (lockstep이면 느린 에이전트를 기다리며 진행)."""
        import time as _time
        ticks = 0
        while not self.over:
            if self.step():
                ticks += 1
                if max_ticks is not None and ticks >= max_ticks:
                    break
            else:
                _time.sleep(0.002)
        return self.result or {}

    def step(self) -> bool:
        """한 틱 진행. lockstep 모드에서 에이전트를 기다리는 중이면 False."""
        if self.over:
            return False
        if self._pending is None:
            pending = []
            for p in self.players:
                if not p.alive:
                    continue
                agent = self.agents[p.id]
                every = getattr(agent, "think_every", 1) or 1
                if p.action is None or (self.tick + p.id) % max(1, int(every)) == 0:
                    pending.append((p, agent, self.observe(p)))
            for p, agent, obs in pending:
                self._safe(p, agent.prepare, obs)
            self._pending = pending
        if self.lockstep:
            waiting = [p.id for p, agent, _ in self._pending if not self._safe(p, agent.ready, default=True)]
            self.waiting_on = waiting
            if waiting:
                return False
        for p, agent, obs in self._pending:
            act = self._sanitize(self._safe(p, agent.act, obs))
            p.action = act
            if act.intent is not None:
                p.intent = act.intent
        self._pending = None
        self._advance()
        return True

    # ================================================================== 내부: 틱 진행
    def _advance(self) -> None:
        dt = C.DT
        alive = [p for p in self.players if p.alive]
        for p in alive:
            self._apply_action(p, dt)
        for p in alive:
            if p.alive and p.action.fire:
                self._try_fire(p)
        self._move_players(dt)
        self._update_bullets(dt)
        self.zone.update(dt)
        self._zone_damage(dt)
        self._auto_pickup()
        self.tick += 1
        self.time += dt
        self._check_end()

    def _apply_action(self, p: Player, dt: float) -> None:
        a = p.action
        mx, my = a.move
        if a.aim is not None:
            p.angle = a.aim
        elif mx != 0.0 or my != 0.0:
            p.angle = math.atan2(my, mx)
        if a.switch is not None and a.switch != p.active:
            if a.switch == 2 or p.slots[a.switch] is not None:
                p.active = a.switch
                p.reload_t = 0.0
                p.fire_cd = max(p.fire_cd, C.SWITCH_DELAY)
        if a.use and p.use_key is None and not a.fire:
            self._start_use(p, a.use)
        if a.reload:
            self._start_reload(p)
        if a.pickup and p.pickup_cd <= 0:
            self._manual_pickup(p)
        # 타이머
        p.fire_cd = max(-dt, p.fire_cd - dt)
        if p.slow_t > 0:
            p.slow_t -= dt
        if p.reveal_t > 0:
            p.reveal_t -= dt
        if p.fired_t > 0:
            p.fired_t -= dt
        if p.pickup_cd > 0:
            p.pickup_cd -= dt
        if p.reload_t > 0:
            p.reload_t -= dt
            if p.reload_t <= 0:
                self._finish_reload(p)
        if p.use_key is not None:
            p.use_t -= dt
            if p.use_t <= 0:
                self._finish_use(p)
        if p.boost > 0:
            p.hp = min(C.MAX_HP, p.hp + C.BOOST_HEAL_PER_SEC * dt)
            p.boost = max(0.0, p.boost - C.BOOST_DECAY_PER_SEC * dt)

    def _speed(self, p: Player) -> float:
        s = C.BASE_SPEED * C.WEAPONS[p.active_key].weight
        if p.slow_t > 0:
            s *= p.slow_mult
        if p.use_key is not None:
            s *= C.USE_ITEM_SLOW
        if p.reload_t > 0:
            s *= C.RELOAD_SLOW
        if p.boost >= C.BOOST_SPEED_THRESHOLD:
            s *= C.BOOST_SPEED_BONUS
        return s

    # ---------------------------------------------------------------- 소모품/재장전
    def _start_use(self, p: Player, key: str) -> None:
        spec = C.CONSUMABLES.get(key)
        if spec is None or p.items.get(key, 0) <= 0:
            return
        if spec.heal > 0 and p.hp >= spec.heal_cap:
            return
        if spec.boost > 0 and p.boost >= 100:
            return
        p.use_key = key
        p.use_t = spec.time
        p.reload_t = 0.0

    def _finish_use(self, p: Player) -> None:
        key = p.use_key
        p.use_key = None
        p.use_t = 0.0
        spec = C.CONSUMABLES.get(key or "")
        if spec is None or p.items.get(key, 0) <= 0:
            return
        p.items[key] -= 1
        if spec.heal > 0:
            p.hp = max(p.hp, min(spec.heal_cap, p.hp + spec.heal))
        if spec.boost > 0:
            p.boost = min(100.0, p.boost + spec.boost)
        p.heals_used += 1
        p.push_event({"type": "used", "item": key})

    def _start_reload(self, p: Player) -> None:
        if p.active == 2 or p.reload_t > 0 or p.use_key is not None:
            return
        gun = p.slots[p.active]
        if gun is None:
            return
        spec = C.WEAPONS[gun.key]
        if gun.mag >= spec.mag or p.ammo[spec.ammo] <= 0:
            return
        p.reload_t = spec.reload
        p.reload_slot = p.active

    def _finish_reload(self, p: Player) -> None:
        p.reload_t = 0.0
        if p.reload_slot != p.active or p.active == 2:
            return
        gun = p.slots[p.active]
        if gun is None:
            return
        spec = C.WEAPONS[gun.key]
        take = min(spec.mag - gun.mag, p.ammo[spec.ammo])
        if take > 0:
            gun.mag += take
            p.ammo[spec.ammo] -= take

    # ---------------------------------------------------------------- 사격
    def _try_fire(self, p: Player) -> None:
        if p.use_key is not None:           # 쏘면 치료가 끊긴다
            p.use_key = None
            p.use_t = 0.0
        if p.fire_cd > 0 or p.reload_t > 0:
            return
        if p.active == 2:
            self._melee(p)
            return
        gun = p.slots[p.active]
        if gun is None:
            p.active = 2
            return
        spec = C.WEAPONS[gun.key]
        if gun.mag <= 0:
            self._start_reload(p)
            return
        gun.mag -= 1
        p.fire_cd += spec.interval
        p.slow_t = spec.slow_time
        p.slow_mult = spec.fire_slow
        p.reveal_t = C.FIRE_REVEAL_TIME
        p.fired_t = 0.15
        p.shots += 1
        mx, my = p.action.move
        move_frac = min(1.0, math.hypot(mx, my))
        spread = math.radians(spec.spread) * (1.0 + C.MOVE_SPREAD_PENALTY * move_frac)
        for _ in range(spec.pellets):
            ang = p.angle + self.rng.uniform(-spread, spread)
            spd = spec.bullet_speed * (self.rng.uniform(0.92, 1.08) if spec.pellets > 1 else 1.0)
            self.bullets.append(Bullet(self._next_bullet, p.id, p.x, p.y, math.cos(ang) * spd,
                                       math.sin(ang) * spd, spec.damage, spec.range, gun.key))
            self._next_bullet += 1
        self._emit_sound(p, spec.noise, "gunshot", gun.key)
        if self.record_fx:
            self.fx.append(("shot", p.x, p.y, p.angle, gun.key))
        if gun.mag == 0:
            self._start_reload(p)

    def _melee(self, p: Player) -> None:
        spec = C.WEAPONS["fists"]
        p.fire_cd += spec.interval
        p.slow_t = spec.slow_time
        p.slow_mult = spec.fire_slow
        p.reveal_t = C.FIRE_REVEAL_TIME
        p.fired_t = 0.15
        reach = C.PLAYER_RADIUS + spec.reach
        best: Optional[Player] = None
        best_d = 1e9
        for q in self.players:
            if q is p or not q.alive:
                continue
            d = math.hypot(q.x - p.x, q.y - p.y)
            if d - C.PLAYER_RADIUS > reach or d >= best_d:
                continue
            if abs(angle_diff(angle_to(p.x, p.y, q.x, q.y), p.angle)) > math.radians(55):
                continue
            if self.los_blocked(p.x, p.y, q.x, q.y):
                continue
            best, best_d = q, d
        if best is not None:
            self._damage(best, spec.damage, p, "fists", p.x, p.y)
        else:
            for oid in self.grid.query(p.x - reach, p.y - reach, p.x + reach, p.y + reach):
                ob = self.obstacles[oid]
                if ob.kind != "crate" or not ob.alive:
                    continue
                if ob.surface_dist(p.x, p.y) - C.PLAYER_RADIUS > spec.reach + 0.3:
                    continue
                if abs(angle_diff(angle_to(p.x, p.y, ob.x, ob.y), p.angle)) > math.radians(70):
                    continue
                self._damage_crate(ob, spec.damage, p)
                break
        self._emit_sound(p, spec.noise, "melee", "fists")
        if self.record_fx:
            self.fx.append(("melee", p.x, p.y, p.angle, "fists"))

    def _emit_sound(self, src: Player, radius: float, kind: str, weapon: str) -> None:
        for q in self.players:
            if q is src or not q.alive:
                continue
            d = math.hypot(q.x - src.x, q.y - src.y)
            if d > radius:
                continue
            last = q.heard.get(src.id, -9.0)
            if self.time - last < SOUND_COALESCE:
                continue
            q.heard[src.id] = self.time
            err = d * C.SOUND_POS_NOISE
            sx = src.x + self.rng.gauss(0.0, err * 0.6)
            sy = src.y + self.rng.gauss(0.0, err * 0.6)
            q.push_event({"type": "sound", "kind": kind, "weapon": weapon, "pos": [round(sx, 1), round(sy, 1)],
                          "dir": round(angle_to(q.x, q.y, sx, sy), 3), "dist": round(d)})

    # ---------------------------------------------------------------- 이동/충돌
    def _move_players(self, dt: float) -> None:
        alive = [p for p in self.players if p.alive]
        r = C.PLAYER_RADIUS
        olds = []
        for p in alive:
            mx, my = p.action.move
            spd = self._speed(p)
            olds.append((p.x, p.y))
            p.x += mx * spd * dt
            p.y += my * spd * dt
            self._collide_static(p)
        n = len(alive)
        for i in range(n):
            a = alive[i]
            for j in range(i + 1, n):
                b = alive[j]
                dx = b.x - a.x
                dy = b.y - a.y
                if dx * dx + dy * dy < 4 * r * r:
                    push = circle_circle_push(b.x, b.y, r, a.x, a.y, r)
                    if push:
                        b.x += push[0] * 0.5
                        b.y += push[1] * 0.5
                        a.x -= push[0] * 0.5
                        a.y -= push[1] * 0.5
        lim = self.size - r
        for k, p in enumerate(alive):
            self._collide_static(p)
            p.x = min(lim, max(r, p.x))
            p.y = min(lim, max(r, p.y))
            ox, oy = olds[k]
            p.vx = (p.x - ox) / dt
            p.vy = (p.y - oy) / dt
            p.in_bush = self._in_bush(p.x, p.y)

    def _collide_static(self, p: Player) -> None:
        r = C.PLAYER_RADIUS
        obs = self.obstacles
        for _ in range(3):
            moved = False
            for oid in self.grid.query(p.x - r, p.y - r, p.x + r, p.y + r):
                ob = obs[oid]
                if not ob.solid or not ob.alive:
                    continue
                if ob.shape == "circle":
                    push = circle_circle_push(p.x, p.y, r, ob.x, ob.y, ob.r)
                else:
                    push = circle_rect_push(p.x, p.y, r, ob.x0, ob.y0, ob.x1, ob.y1)
                if push:
                    p.x += push[0]
                    p.y += push[1]
                    moved = True
            if not moved:
                break

    def _in_bush(self, x: float, y: float) -> bool:
        for oid in self.grid.query(x, y, x, y):
            ob = self.obstacles[oid]
            if ob.kind == "bush" and (x - ob.x) ** 2 + (y - ob.y) ** 2 < ob.r * ob.r:
                return True
        return False

    def los_blocked(self, x0: float, y0: float, x1: float, y1: float) -> bool:
        """건물 벽이 두 점 사이 시야를 가리는지."""
        dx = x1 - x0
        dy = y1 - y0
        for b in self.buildings:
            if seg_rect_t(x0, y0, dx, dy, b.x0, b.y0, b.x1, b.y1) is None:
                continue
            for w in b.walls:
                if seg_rect_t(x0, y0, dx, dy, w.x0, w.y0, w.x1, w.y1) is not None:
                    return True
        return False

    # ---------------------------------------------------------------- 총알
    def _update_bullets(self, dt: float) -> None:
        if not self.bullets:
            return
        alive = [p for p in self.players if p.alive]
        obs = self.obstacles
        keep: List[Bullet] = []
        r = C.PLAYER_RADIUS
        nm = C.NEAR_MISS_DIST
        size = self.size
        for b in self.bullets:
            spd = math.hypot(b.vx, b.vy)
            step = spd * dt
            frac = 1.0 if step <= b.left else b.left / step
            dx = b.vx * dt * frac
            dy = b.vy * dt * frac
            ex = b.x + dx
            ey = b.y + dy
            bx0, bx1 = (b.x, ex) if b.x < ex else (ex, b.x)
            by0, by1 = (b.y, ey) if b.y < ey else (ey, b.y)
            best_t = 2.0
            hit_ob: Optional[Obstacle] = None
            hit_p: Optional[Player] = None
            for oid in self.grid.query(bx0, by0, bx1, by1):
                ob = obs[oid]
                if not ob.alive or not ob.blocks_bullets:
                    continue
                if ob.shape == "circle":
                    t = seg_circle_t(b.x, b.y, dx, dy, ob.x, ob.y, ob.r)
                else:
                    t = seg_rect_t(b.x, b.y, dx, dy, ob.x0, ob.y0, ob.x1, ob.y1)
                if t is not None and t < best_t:
                    best_t, hit_ob = t, ob
            for p in alive:
                if p.id == b.owner or p.x < bx0 - r or p.x > bx1 + r or p.y < by0 - r or p.y > by1 + r:
                    continue
                t = seg_circle_t(b.x, b.y, dx, dy, p.x, p.y, r)
                if t is not None and t < best_t:
                    best_t, hit_p, hit_ob = t, p, None
            if hit_p is not None:
                shooter = self.players[b.owner]
                self._damage(hit_p, b.dmg, shooter, b.weapon, b.ox, b.oy)
                continue
            if hit_ob is not None:
                if hit_ob.kind == "crate":
                    self._damage_crate(hit_ob, b.dmg, self.players[b.owner])
                if self.record_fx:
                    self.fx.append(("spark", b.x + dx * best_t, b.y + dy * best_t, 0.0, b.weapon))
                continue
            for p in alive:          # 근접 탄 경고: 쏜 위치를 알려줌
                if p.id == b.owner or p.x < bx0 - nm or p.x > bx1 + nm or p.y < by0 - nm or p.y > by1 + nm:
                    continue
                if b.warned is not None and p.id in b.warned:
                    continue
                if point_seg_dist(p.x, p.y, b.x, b.y, dx, dy) < nm:
                    if b.warned is None:
                        b.warned = set()
                    b.warned.add(p.id)
                    p.push_event({"type": "near_miss", "from": [round(b.ox, 1), round(b.oy, 1)],
                                  "dir": round(angle_to(p.x, p.y, b.ox, b.oy), 3), "weapon": b.weapon})
            b.x = ex
            b.y = ey
            b.left -= step * frac
            if b.left > 0.01 and -5 < ex < size + 5 and -5 < ey < size + 5:
                keep.append(b)
        self.bullets = keep

    def _damage(self, victim: Player, raw: float, attacker: Optional[Player], weapon: str,
                ox: float, oy: float, allow_head: bool = True) -> None:
        if not victim.alive:
            return
        head = allow_head and self.rng.random() < C.HEADSHOT_CHANCE
        if head:
            dmg = raw * C.HEADSHOT_MULT * (1.0 - C.HELMET_REDUCTION[victim.helmet])
        else:
            dmg = raw * (1.0 - C.VEST_REDUCTION[victim.vest])
        applied = min(dmg, victim.hp)
        victim.hp -= dmg
        victim.damage_taken += applied
        victim.push_event({"type": "hit_taken", "damage": round(applied, 1), "from": [round(ox, 1), round(oy, 1)],
                           "dir": round(angle_to(victim.x, victim.y, ox, oy), 3), "weapon": weapon,
                           "headshot": head})
        if attacker is not None and attacker is not victim:
            attacker.damage_dealt += applied
            attacker.hits += 1
            attacker.push_event({"type": "hit_dealt", "target": victim.id, "damage": round(applied, 1),
                                 "headshot": head})
        if self.record_fx:
            self.fx.append(("hit", victim.x, victim.y, 1.0 if head else 0.0, weapon))
        if victim.hp <= 0:
            self._kill(victim, attacker, weapon)

    def _damage_crate(self, ob: Obstacle, dmg: float, attacker: Optional[Player]) -> None:
        if not ob.alive:
            return
        ob.hp -= dmg
        self.crates_version += 1
        if ob.hp > 0:
            return
        ob.alive = False
        n = len(ob.loot)
        for i, kind in enumerate(ob.loot):
            a = (i / max(1, n)) * math.tau + 0.4
            self.spawn_item(kind, ob.x + math.cos(a) * 0.8, ob.y + math.sin(a) * 0.8)
            spec = C.ITEMS[kind]
            if spec.cat == "gun":
                self.spawn_item("ammo_" + spec.ammo, ob.x + math.cos(a + 0.8) * 1.0, ob.y + math.sin(a + 0.8) * 1.0)
        if attacker is not None:
            attacker.push_event({"type": "crate_broken", "id": ob.id})
        if self.record_fx:
            self.fx.append(("crate", ob.x, ob.y, 0.0, ""))

    def _kill(self, victim: Player, attacker: Optional[Player], weapon: str) -> None:
        victim.alive = False
        victim.hp = 0.0
        victim.placement = self.alive_count
        self.alive_count -= 1
        victim.death_time = self.time
        victim.killer = attacker.id if attacker is not None and attacker is not victim else None
        victim.killed_by = weapon
        victim.use_key = None
        victim.reload_t = 0.0
        if attacker is not None and attacker is not victim:
            attacker.kills += 1
            attacker.push_event({"type": "kill", "victim": victim.id, "weapon": weapon})
        entry = {"t": round(self.time, 1), "killer": victim.killer if victim.killer is not None else -1,
                 "victim": victim.id, "weapon": weapon}
        self.feed.append(entry)
        if self.record_fx:
            self.new_feed.append(entry)
            self.fx.append(("death", victim.x, victim.y, 0.0, weapon))
        self._drop_inventory(victim)

    def _drop_inventory(self, p: Player) -> None:
        drops: List[Tuple[str, int, int]] = []
        for g in p.slots:
            if g is not None:
                drops.append((g.key, 1, g.mag))
        for k in C.AMMO_TYPES:
            if p.ammo[k] > 0:
                drops.append(("ammo_" + k, p.ammo[k], 0))
        for k in C.CONSUMABLE_KEYS:
            if p.items[k] > 0:
                drops.append((k, p.items[k], 0))
        if p.vest:
            drops.append((f"vest{p.vest}", 1, 0))
        if p.helmet:
            drops.append((f"helmet{p.helmet}", 1, 0))
        if p.pack:
            drops.append((f"pack{p.pack}", 1, 0))
        if p.scope > 1:
            drops.append((f"scope{p.scope}", 1, 0))
        n = len(drops)
        for i, (kind, qty, mag) in enumerate(drops):
            a = i / max(1, n) * math.tau
            rad = 1.4 + (i % 2) * 0.9
            x, y = p.x + math.cos(a) * rad, p.y + math.sin(a) * rad
            if self.map.solid_clearance(x, y, 0.0, search=3) < 0.6 or not (1 < x < self.size - 1 and 1 < y < self.size - 1):
                x, y = p.x, p.y
            self.spawn_item(kind, x, y, qty=qty, mag=mag)

    # ---------------------------------------------------------------- 아이템
    def spawn_item(self, kind: str, x: float, y: float, qty: Optional[int] = None,
                   mag: Optional[int] = None) -> Item:
        spec = C.ITEMS[kind]
        if mag is None:
            mag = C.WEAPONS[kind].mag if spec.cat == "gun" else 0
        it = Item(self._next_item, kind, x, y, qty if qty is not None else spec.qty, mag)
        self._next_item += 1
        self.items[it.id] = it
        self.item_grid.add(it.id, x, y)
        self.items_version += 1
        return it

    def _remove_item(self, it: Item) -> None:
        self.items.pop(it.id, None)
        self.item_grid.remove(it.id)
        self.items_version += 1

    def _auto_pickup(self) -> None:
        rr = C.PICKUP_RADIUS * C.PICKUP_RADIUS
        for p in self.players:
            if not p.alive:
                continue
            for iid in self.item_grid.query(p.x, p.y, C.PICKUP_RADIUS):
                it = self.items.get(iid)
                if it is None or (it.x - p.x) ** 2 + (it.y - p.y) ** 2 > rr:
                    continue
                self._auto_take(p, it)

    def _auto_take(self, p: Player, it: Item) -> None:
        spec = C.ITEMS[it.type]
        cat = spec.cat
        taken = 0
        if cat == "ammo" or cat in ("heal", "boost"):
            key = spec.ammo if cat == "ammo" else it.type
            store = p.ammo if cat == "ammo" else p.items
            room = C.CAPACITY[key][p.pack] - store[key]
            taken = min(room, it.qty)
            if taken <= 0:
                return
            store[key] += taken
            it.qty -= taken
            if it.qty <= 0:
                self._remove_item(it)
            else:
                self.items_version += 1
        elif cat in ("vest", "helmet", "pack"):
            cur = getattr(p, cat)
            if spec.level <= cur:
                return
            setattr(p, cat, spec.level)
            self._remove_item(it)
            if cur > 0:
                self.spawn_item(f"{cat}{cur}", p.x, p.y)
            taken = 1
        elif cat == "scope":
            if spec.level <= p.scope:
                return
            p.scope = spec.level
            self._remove_item(it)
            taken = 1
        elif cat == "gun":
            if any(g is not None and g.key == it.type for g in p.slots):
                return
            slot = 0 if p.slots[0] is None else 1 if p.slots[1] is None else -1
            if slot < 0:
                return
            p.slots[slot] = Gun(it.type, it.mag)
            self._remove_item(it)
            if p.active == 2:
                p.active = slot
                p.fire_cd = max(p.fire_cd, C.SWITCH_DELAY)
            taken = 1
        if taken:
            p.items_picked += 1
            p.push_event({"type": "pickup", "item": it.type, "qty": taken})

    def _manual_pickup(self, p: Player) -> None:
        best: Optional[Item] = None
        best_d = (C.PICKUP_RADIUS + 0.5) ** 2
        for iid in self.item_grid.query(p.x, p.y, C.PICKUP_RADIUS + 0.5):
            it = self.items.get(iid)
            if it is None or C.ITEMS[it.type].cat != "gun":
                continue
            d = (it.x - p.x) ** 2 + (it.y - p.y) ** 2
            if d < best_d:
                best, best_d = it, d
        if best is None:
            return
        if p.active in (0, 1):
            slot = p.active
        else:
            slot = 0 if p.slots[0] is None else 1 if p.slots[1] is None else 0
        old = p.slots[slot]
        p.slots[slot] = Gun(best.type, best.mag)
        self._remove_item(best)
        if old is not None:
            self.spawn_item(old.key, p.x, p.y, qty=1, mag=old.mag)
        p.active = slot
        p.reload_t = 0.0
        p.fire_cd = max(p.fire_cd, C.SWITCH_DELAY)
        p.pickup_cd = 0.5
        p.items_picked += 1
        p.push_event({"type": "pickup", "item": best.type, "qty": 1})

    # ---------------------------------------------------------------- 자기장/종료
    def _zone_damage(self, dt: float) -> None:
        z = self.zone
        dps = z.dps
        for p in self.players:
            if not p.alive:
                continue
            if math.hypot(p.x - z.x, p.y - z.y) > z.r:
                p.outside = True
                dmg = dps * dt
                p.damage_taken += min(dmg, p.hp)
                p.hp -= dmg
                if p.hp <= 0:
                    self._kill(p, None, "zone")
            else:
                p.outside = False

    def _check_end(self) -> None:
        if self.over:
            return
        if self.alive_count <= 1 or self.time >= self.cfg.max_time:
            alive = sorted((p for p in self.players if p.alive), key=lambda q: -q.hp)
            for i, p in enumerate(alive):
                p.placement = i + 1
            self.over = True
            self.result = self._build_result()
            for p, agent in zip(self.players, self.agents):
                me = next((r for r in self.result["ranking"] if r["id"] == p.id), None)
                self._safe(p, agent.on_game_end, dict(self.result, me=me))

    def _build_result(self) -> Dict[str, Any]:
        rows = []
        for p in sorted(self.players, key=lambda q: (q.placement or 999)):
            rows.append({
                "id": p.id, "name": p.name, "agent": p.agent_key, "placement": p.placement,
                "kills": p.kills, "damage_dealt": round(p.damage_dealt, 1), "damage_taken": round(p.damage_taken, 1),
                "survival": round(p.death_time if p.death_time is not None else self.time, 1),
                "shots": p.shots, "hits": p.hits, "heals_used": p.heals_used, "items_picked": p.items_picked,
                "killer": p.killer, "killed_by": p.killed_by, "errors": p.error_count,
            })
        return {"seed": self.seed, "time": round(self.time, 1), "ticks": self.tick,
                "winner": rows[0] if rows else None, "ranking": rows}

    # ================================================================== 관측 생성
    def observe(self, p: Player) -> Observation:
        R = p.vision
        R2 = R * R
        occl = self.cfg.vision_occlusion
        players: List[SeenPlayer] = []
        seen_ids: List[int] = []
        for q in self.players:
            if q is p or not q.alive:
                continue
            dx = q.x - p.x
            dy = q.y - p.y
            d2 = dx * dx + dy * dy
            if d2 > R2:
                continue
            d = math.sqrt(d2)
            if q.in_bush and q.reveal_t <= 0 and d > C.BUSH_REVEAL_DIST:
                continue
            if occl and self.los_blocked(p.x, p.y, q.x, q.y):
                continue
            seen_ids.append(q.id)
            players.append(SeenPlayer(
                id=q.id, name=q.name, x=round(q.x, 3), y=round(q.y, 3), vx=round(q.vx, 3), vy=round(q.vy, 3),
                angle=round(q.angle, 3), dist=round(d, 3), weapon=q.active_key, vest=q.vest, helmet=q.helmet,
                firing=q.fired_t > 0, reloading=q.reload_t > 0, healing=q.use_key is not None, in_bush=q.in_bush))
        p.seen_ids = seen_ids
        items: List[SeenItem] = []
        for iid in self.item_grid.query(p.x, p.y, R):
            it = self.items.get(iid)
            if it is None:
                continue
            d2 = (it.x - p.x) ** 2 + (it.y - p.y) ** 2
            if d2 <= R2:
                items.append(SeenItem(id=it.id, type=it.type, cat=C.ITEMS[it.type].cat, x=round(it.x, 2),
                                      y=round(it.y, 2), qty=it.qty, dist=round(math.sqrt(d2), 2)))
        items.sort(key=lambda s: s.dist)
        bullets = [SeenBullet(round(b.x, 2), round(b.y, 2), round(b.vx, 2), round(b.vy, 2))
                   for b in self.bullets if (b.x - p.x) ** 2 + (b.y - p.y) ** 2 <= R2 and b.owner != p.id]
        crates = []
        for ob in self.crates:
            if ob.alive:
                d2 = (ob.x - p.x) ** 2 + (ob.y - p.y) ** 2
                if d2 <= R2:
                    crates.append(SeenCrate(ob.id, round(ob.x, 2), round(ob.y, 2), round(ob.hp, 1),
                                            round(math.sqrt(d2), 2)))
        events = p.events
        p.events = []
        return Observation(tick=self.tick, time=round(self.time, 3), alive=self.alive_count, me=self._self_state(p),
                           players=players, items=items, bullets=bullets, crates=crates,
                           zone=self._zone_info(p), events=events)

    def _self_state(self, p: Player) -> SelfState:
        weapons: List[Optional[WeaponSlot]] = []
        for i in (0, 1):
            g = p.slots[i]
            if g is None:
                weapons.append(None)
            else:
                spec = C.WEAPONS[g.key]
                weapons.append(WeaponSlot(i, g.key, g.mag, spec.mag, spec.ammo, p.ammo[spec.ammo]))
        weapons.append(WeaponSlot(2, "fists", 0, 0, None, 0))
        return SelfState(
            id=p.id, name=p.name, x=round(p.x, 3), y=round(p.y, 3), vx=round(p.vx, 3), vy=round(p.vy, 3),
            angle=round(p.angle, 3), hp=round(p.hp, 2), boost=round(p.boost, 2), vision=p.vision, scope=p.scope,
            vest=p.vest, helmet=p.helmet, pack=p.pack, weapons=weapons, active=p.active, ammo=dict(p.ammo),
            items=dict(p.items), capacity={k: v[p.pack] for k, v in C.CAPACITY.items()},
            fire_cooldown=round(max(0.0, p.fire_cd), 3), reloading=round(max(0.0, p.reload_t), 3),
            using=p.use_key, use_left=round(max(0.0, p.use_t), 3), slowed=p.slow_t > 0,
            speed=round(self._speed(p), 3), in_bush=p.in_bush, kills=p.kills, damage_dealt=round(p.damage_dealt, 1))

    def _zone_info(self, p: Player) -> ZoneInfo:
        z = self.zone
        d = math.hypot(p.x - z.x, p.y - z.y)
        nd = math.hypot(p.x - z.nx, p.y - z.ny)
        return ZoneInfo(x=round(z.x, 2), y=round(z.y, 2), r=round(z.r, 2), next_x=round(z.nx, 2),
                        next_y=round(z.ny, 2), next_r=round(z.nr, 2), phase=z.phase, shrinking=z.shrinking,
                        time_left=round(max(0.0, z.timer), 2), dps=z.dps, outside=d > z.r,
                        dist_to_edge=round(z.r - d, 2), dist_to_next_edge=round(z.nr - nd, 2))

    # ================================================================== 기타
    def _spawn_points(self, n: int) -> List[Tuple[float, float]]:
        pts: List[Tuple[float, float]] = []
        sep = max(14.0, self.size / math.sqrt(n) * 0.75)
        rng = self.rng
        tries = 0
        while len(pts) < n and tries < n * 600:
            tries += 1
            x = rng.uniform(6, self.size - 6)
            y = rng.uniform(6, self.size - 6)
            if self.map.in_building(x, y, 2.0):
                continue
            if self.map.solid_clearance(x, y, C.PLAYER_RADIUS, search=4) < 0.8:
                continue
            if any(math.hypot(x - px, y - py) < sep for px, py in pts):
                if tries % 150 == 0:
                    sep *= 0.85
                continue
            pts.append((x, y))
        while len(pts) < n:
            pts.append((rng.uniform(6, self.size - 6), rng.uniform(6, self.size - 6)))
        rng.shuffle(pts)
        return pts

    def _safe(self, p: Player, fn, *args, default=None):
        try:
            return fn(*args)
        except Exception as e:  # 에이전트 코드의 예외가 게임을 멈추지 않게
            p.error_count += 1
            tb = traceback.extract_tb(e.__traceback__)
            where = f" @ {tb[-1].filename.split('/')[-1]}:{tb[-1].lineno}" if tb else ""
            p.error = f"{type(e).__name__}: {e}{where}"[:300]
            if p.error_count <= 3:
                print(f"[agent error] {p.name}: {p.error}")
            return default

    @staticmethod
    def _sanitize(a: Any) -> Action:
        if isinstance(a, dict):
            a = Action.from_dict(a)
        if not isinstance(a, Action):
            return Action()
        try:
            mx, my = float(a.move[0]), float(a.move[1])
        except (TypeError, ValueError, IndexError):
            mx = my = 0.0
        if not (math.isfinite(mx) and math.isfinite(my)):
            mx = my = 0.0
        l = math.hypot(mx, my)
        if l > 1.0:
            mx /= l
            my /= l
        aim = a.aim
        if aim is not None:
            try:
                aim = float(aim)
                if not math.isfinite(aim):
                    aim = None
            except (TypeError, ValueError):
                aim = None
        sw = a.switch if a.switch in (0, 1, 2) else None
        use = a.use if a.use in C.CONSUMABLES else None
        intent = a.intent if isinstance(a.intent, str) else None
        return Action(move=(mx, my), aim=aim, fire=bool(a.fire), reload=bool(a.reload), switch=sw, use=use,
                      pickup=bool(a.pickup), intent=intent[:300] if intent else intent)
