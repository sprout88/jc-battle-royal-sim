"""
강화학습용 Gym 스타일 환경 (외부 라이브러리 없이 동작, gymnasium이 있으면 gymnasium.Env 로 동작).

    from arena.env import ArenaEnv
    env = ArenaEnv(opponents="hunter=3,looter=3,balanced=3", max_time=180)
    obs, info = env.reset(seed=1)
    while True:
        action = policy(obs)                       # 길이 ACT_SIZE(12) 실수 벡터 (features.py 참고)
        obs, reward, terminated, truncated, info = env.step(action)
        if terminated or truncated:
            break

- 학습자는 0번 플레이어 하나를 조종하고, 나머지는 opponents 로스터의 봇입니다.
- 한 step = action_repeat 틱 (기본 3틱 = 0.1초). 관측은 features.FeatureSpace.encode 결과(길이 107).
- 행동으로 api.Action 객체나 dict 를 주면 디코더를 거치지 않고 그대로 씁니다 (규칙+학습 혼합용).
- 보상은 reward_fn(prev, cur, done) 으로 바꿀 수 있습니다 (기본 _default_reward 참고).
- PyTorch/Stable-Baselines3 등과 함께 쓰려면: pip install gymnasium numpy torch stable-baselines3
"""
from __future__ import annotations

import random
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union

from . import registry
from .api import Action, Agent, GameInfo, Observation
from .config import GameConfig
from .engine import Game
from .features import ACT_SIZE, OBS_SIZE, FeatureSpace

try:  # 선택 사항
    import gymnasium as _gym
    import numpy as _np
    _Base: Any = _gym.Env
except ImportError:  # pragma: no cover
    _gym = None
    _np = None
    _Base = object


class _Puppet(Agent):
    """환경이 정해준 행동을 그대로 내는 에이전트 (매 틱 관측을 받아 이벤트를 모아둠)."""
    key = "learner"
    label = "RL"
    name_prefix = "Learner"
    think_every = 1

    def __init__(self, **kw: Any):
        super().__init__(**kw)
        self.held = Action()
        self.events: List[Dict[str, Any]] = []

    def on_game_start(self, info: GameInfo) -> None:
        self.info = info

    def act(self, obs: Observation) -> Action:
        self.events.extend(obs.events)
        return self.held


def _snapshot(p) -> Dict[str, float]:
    return {"hp": p.hp, "dealt": p.damage_dealt, "taken": p.damage_taken, "kills": p.kills,
            "items": p.items_picked, "alive": 1.0 if p.alive else 0.0, "outside": 1.0 if p.outside else 0.0}


def _default_reward(prev: Dict[str, float], cur: Dict[str, float], done: bool, placement: Optional[int],
                    n_players: int) -> float:
    r = 0.0
    r += (cur["dealt"] - prev["dealt"]) * 0.01          # 100 딜 = +1
    r -= (cur["taken"] - prev["taken"]) * 0.01
    r += (cur["kills"] - prev["kills"]) * 1.0
    r += (cur["items"] - prev["items"]) * 0.05
    r -= 0.003 if cur["outside"] else 0.0
    if done and placement is not None:
        r += 2.0 * (n_players - placement) / max(1, n_players - 1)   # 1등 +2, 꼴등 0
    return r


class ArenaEnv(_Base):
    metadata = {"render_modes": []}

    def __init__(self, opponents: str = "hunter=3,looter=3,balanced=3,sniper=2", max_time: float = 240.0,
                 action_repeat: int = 3, map_size: Optional[float] = None, seed: Optional[int] = None,
                 reward_fn: Optional[Callable[..., float]] = None, agent_kwargs: Optional[Dict[str, Dict]] = None):
        self.opponents = registry.parse_roster(opponents)
        self.agent_kwargs = agent_kwargs or {}
        self.max_time = max_time
        self.action_repeat = max(1, int(action_repeat))
        self.map_size = map_size
        self.reward_fn = reward_fn or _default_reward
        self._rng = random.Random(seed)
        self.game: Optional[Game] = None
        self.puppet: Optional[_Puppet] = None
        self.fs: Optional[FeatureSpace] = None
        self._prev: Dict[str, float] = {}
        self.last_obs: Optional[Observation] = None
        if _gym is not None:
            self.observation_space = _gym.spaces.Box(-3.0, 3.0, shape=(OBS_SIZE,), dtype=_np.float32)
            self.action_space = _gym.spaces.Box(-1.0, 1.0, shape=(ACT_SIZE,), dtype=_np.float32)

    # ---------------------------------------------------------------- Gym API
    def reset(self, seed: Optional[int] = None, options: Optional[Dict[str, Any]] = None):
        if seed is not None:
            self._rng = random.Random(seed)
        game_seed = self._rng.randrange(1 << 30)
        others, names = registry.build_agents(self.opponents, self.agent_kwargs)
        self.puppet = _Puppet()
        cfg = GameConfig(map_size=self.map_size, max_time=self.max_time)
        self.game = Game([self.puppet] + others, cfg, ["Learner"] + names, seed=game_seed)
        self.fs = FeatureSpace(self.game_info())
        obs = self._observe()
        self._prev = _snapshot(self.game.players[0])
        return self._vec(self.fs.encode(obs)), {"seed": game_seed}

    def step(self, action: Union[Sequence[float], Action, Dict[str, Any]]):
        g, me = self.game, self.game.players[0]
        if isinstance(action, Action):
            self.puppet.held = action
        elif isinstance(action, dict):
            self.puppet.held = Action.from_dict(action)
        else:
            self.puppet.held = self.fs.decode([float(v) for v in action], self.last_obs)
        for _ in range(self.action_repeat):
            if g.over or not me.alive:
                break
            g.step()
        terminated = not me.alive or (g.over and g.alive_count <= 1)
        truncated = g.over and not terminated
        done = terminated or truncated          # 죽는 순간 순위(placement)가 확정되므로 남은 경기는 돌리지 않음
        obs = self._observe()
        cur = _snapshot(me)
        reward = self.reward_fn(self._prev, cur, done, me.placement if done else None, len(g.players))
        self._prev = cur
        info = {"time": g.time, "alive": g.alive_count, "placement": me.placement, "kills": me.kills}
        return self._vec(self.fs.encode(obs)), float(reward), bool(terminated), bool(truncated), info

    def close(self) -> None:
        self.game = None

    # ---------------------------------------------------------------- 도우미
    def game_info(self) -> GameInfo:
        """학습자 시점의 GameInfo (맵 지형 등)."""
        return self.puppet.info

    def _observe(self) -> Observation:
        """학습자의 최신 관측. 틱 사이에 받은 이벤트도 합쳐서 돌려준다."""
        obs = self.game.observe(self.game.players[0])
        obs.events = self.puppet.events + obs.events
        self.puppet.events = []
        self.last_obs = obs
        return obs

    @staticmethod
    def _vec(x: List[float]):
        return _np.asarray(x, dtype=_np.float32) if _np is not None else x
