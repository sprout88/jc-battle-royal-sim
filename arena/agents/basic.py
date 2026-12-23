"""가장 단순한 예제 에이전트들. 새 AI를 만들 때 출발점으로 쓰세요."""
from __future__ import annotations

import math
import random

from ..api import Action, Agent, GameInfo, Observation


class IdleAgent(Agent):
    """아무것도 안 함 (샌드백)."""
    key = "idle"
    label = "Z"
    think_every = 15

    def act(self, obs: Observation) -> Action:
        return Action(intent="zzz")


class RandomAgent(Agent):
    """무작위로 돌아다니다 보이는 적에게 총을 쏨. 자기장 밖이면 안쪽으로 이동."""
    key = "random"
    label = "R"
    think_every = 3

    def on_game_start(self, info: GameInfo) -> None:
        self.rng = random.Random(info.seed * 31 + info.player_id)
        self.dir = self.rng.uniform(-math.pi, math.pi)

    def act(self, obs: Observation) -> Action:
        me, z = obs.me, obs.zone
        if self.rng.random() < 0.03:
            self.dir = self.rng.uniform(-math.pi, math.pi)
        if z.dist_to_next_edge < 5:
            self.dir = math.atan2(z.next_y - me.y, z.next_x - me.x)
        move = (math.cos(self.dir), math.sin(self.dir))
        if obs.players:
            t = min(obs.players, key=lambda p: p.dist)
            aim = math.atan2(t.y - me.y, t.x - me.x)
            return Action(move=move, aim=aim, fire=True, intent=f"쏘는 중 → {t.name}")
        return Action(move=move, intent="배회")
