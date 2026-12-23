"""
나만의 AI 템플릿.  이 폴더(bots/)에 .py 파일을 두면 자동으로 등록됩니다.

    python3 run.py --roster mybot=4,hunter=4,looter=4,balanced=4
    python3 run.py --headless --games 30 --roster mybot=4,balanced=4,looter=4

규칙: arena.Agent 를 상속하고, key(로스터 이름)를 정하고, act(obs) -> Action 만 구현하면 됩니다.
obs 에는 '내 시야에 보이는 것'만 들어 있습니다 (api.py 의 Observation 참고).
아래 봇은 일부러 단순하게 짰습니다: 루팅 → 보이면 쏘고 → 맞으면 피하고 → 자기장 따라가기.
"""
from __future__ import annotations

import math

from arena import Action, Agent
from arena import config as C
from arena import toolkit as T
from arena.geometry import angle_to, unit


class MyBot(Agent):
    key = "mybot"          # --roster mybot=4
    label = "M"            # 관전 화면 원 안에 표시되는 글자
    think_every = 2        # 2틱(15Hz)마다 act() 호출, 사이에는 직전 행동 유지

    def on_game_start(self, info):
        self.info = info
        self.nav = T.get_nav(info)                 # 지형으로 만든 길찾기 격자 (같은 맵이면 공유)
        self.navi = T.Navigator(self.nav)          # A* 경로 추종기
        self.shrink = [ph["shrink"] for ph in info.zone_phases]
        self.last_hit = None                       # (x, y, 시각): 마지막으로 나를 쏜 위치
        self.strafe = 1

    def act(self, obs):
        me, z, now = obs.me, obs.zone, obs.time
        a = Action()

        # 1) 사건 처리: 맞았거나 총알이 스쳤으면 쏜 위치를 기억
        for ev in obs.events:
            if ev["type"] in ("hit_taken", "near_miss"):
                self.last_hit = (ev["from"][0], ev["from"][1], now)

        # 2) 자기장: 긴급도가 높으면 무조건 안전지점으로
        zx, zy, urgency = T.zone_plan(z, me, self.shrink[min(z.phase, len(self.shrink) - 1)])
        if urgency > 0.6:
            a.move = self.navi.steer(me.x, me.y, zx, zy, now)
            a.intent = f"자기장으로 (긴급도 {urgency:.1f})"

        # 3) 적이 보이면: 거리에 맞는 무기, 예측 조준, 쏘면서 옆으로 무빙
        elif obs.players and T.armed(me):
            t = min(obs.players, key=lambda p: p.dist)
            slot = T.best_slot_for(me, t.dist)
            if slot != me.active:
                a.switch = slot
            w = me.weapons[me.active]              # me.weapons = [슬롯0, 슬롯1, 주먹]
            spec = C.WEAPONS[w.key]
            speed = spec.bullet_speed if w.key != "fists" else 0.0
            a.aim = T.lead_angle(me.x, me.y, t.x, t.y, t.vx, t.vy, speed)
            a.fire = t.dist < (2.5 if w.key == "fists" else spec.range)
            if int(now * 1.5) % 2 == 0:            # 0.67초마다 무빙 방향 전환
                self.strafe = -self.strafe
            to = unit(t.x - me.x, t.y - me.y)
            want = T.PREFERRED_RANGE.get(w.key, 10)
            radial = 0.6 if t.dist > want * 1.3 else (-0.6 if t.dist < want * 0.7 else 0.0)
            a.move = (to[0] * radial - to[1] * self.strafe, to[1] * radial + to[0] * self.strafe)
            a.intent = f"교전 → {t.name} ({t.dist:.0f}m)"

        # 4) 맞았는데 쏜 놈이 안 보이면: 그쪽을 보며 옆으로 회피
        elif self.last_hit and now - self.last_hit[2] < 3:
            hx, hy = self.last_hit[0], self.last_hit[1]
            to = unit(hx - me.x, hy - me.y)
            a.move = (-to[1], to[0])
            a.aim = angle_to(me.x, me.y, hx, hy)
            a.intent = "보이지 않는 적에게 피격! 회피"

        # 5) 다쳤고 안전하면 치료
        elif me.hp < 60 and not me.using and (me.items["bandage"] or me.items["medkit"]):
            a.use = "medkit" if me.items["medkit"] and me.hp < 40 else ("bandage" if me.items["bandage"] else "medkit")
            a.intent = "치료"

        # 6) 보이는 아이템 중 가장 쓸모있는 것 줍기 (발밑 도착하면 자동으로 주워짐)
        else:
            best = max(obs.items, key=lambda s: T.item_value(s.type, me) / (1 + s.dist / 15), default=None)
            if best is not None and T.item_value(best.type, me) > 0.3:
                a.move = self.navi.steer(me.x, me.y, best.x, best.y, now, arrive=0.3)
                a.intent = f"루팅 → {best.type}"
            else:
                # 7) 없으면 맵 중심 쪽(다음 자기장 중심)으로 천천히 탐색
                a.move = self.navi.steer(me.x, me.y, z.next_x, z.next_y, now, arrive=8.0)
                a.intent = "탐색"

        # 재장전: 쏘지 않을 때 탄창이 비어 가면
        w = me.weapons[me.active] if me.active < 2 else None
        if w is not None and not a.fire and w.mag < w.mag_size * 0.5 and w.reserve > 0 and not me.reloading:
            a.reload = True
        return a

    def debug_lines(self):
        # (선택) 관전 화면 상세 패널의 'AI 내부 상태'에 표시됨
        if self.last_hit is None:
            return ["아직 피격 없음"]
        return [f"마지막 피격 위치 ({self.last_hit[0]:.0f}, {self.last_hit[1]:.0f}) @ {self.last_hit[2]:.0f}s"]
