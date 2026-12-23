"""
원격 에이전트: 외부 프로세스(아무 언어, 아무 AI 서비스)가 HTTP로 플레이어 하나를 조종합니다.

서버 API (run.py 로 뷰어 서버를 띄웠을 때, 기본 http://127.0.0.1:8765):
    GET  /api/remote                         원격 슬롯 목록
    GET  /api/remote/<pid>/info              맵 지형/규칙 (GameInfo)
    GET  /api/remote/<pid>/obs?since=N&wait=5   새 관측이 올 때까지 대기(롱폴링) 후 반환
    POST /api/remote/<pid>/action            {"move":[x,y],"aim":rad,"fire":true,...,"seq":N}

보낸 행동은 다음 행동이 올 때까지 '계속 누르고 있는 것'으로 간주됩니다.
--lockstep 모드에서는 이 에이전트가 응답할 때까지 게임 시간이 멈춥니다(최대 timeout 초).
예제 클라이언트: examples/remote_client.py
"""
from __future__ import annotations

import threading
import time
from typing import Any, Dict, Optional, Tuple

from ..api import Action, Agent, GameInfo, Observation


class RemoteAgent(Agent):
    key = "remote"
    label = "RC"
    name_prefix = "Remote"
    think_every = 3                    # 10Hz 로 관측 발행

    def __init__(self, **kw: Any):
        super().__init__(**kw)
        self.timeout = float(kw.get("timeout", 10.0))
        self.cond = threading.Condition()
        self.info_dict: Optional[Dict[str, Any]] = None
        self.obs_dict: Optional[Dict[str, Any]] = None
        self.obs_seq = 0
        self.obs_wall = 0.0
        self.action = Action(intent="원격 연결 대기 중")
        self.action_seq = 0
        self.last_contact = 0.0
        self.over = False
        self.result: Optional[Dict[str, Any]] = None

    # ---------------------------------------------------------------- 엔진 쪽
    def on_game_start(self, info: GameInfo) -> None:
        with self.cond:
            self.info_dict = info.to_dict()
            self.obs_dict = None
            self.obs_seq = 0
            self.action_seq = 0
            self.over = False
            self.result = None
            self.cond.notify_all()

    def prepare(self, obs: Observation) -> None:
        with self.cond:
            self.obs_dict = obs.to_dict()
            self.obs_seq += 1
            self.obs_wall = time.time()
            self.cond.notify_all()

    def ready(self) -> bool:
        with self.cond:
            if self.action_seq >= self.obs_seq:
                return True
            return time.time() - self.obs_wall > self.timeout

    def act(self, obs: Observation) -> Action:
        with self.cond:
            a = self.action
            connected = time.time() - self.last_contact < 3.0
            return Action(move=a.move, aim=a.aim, fire=a.fire, reload=a.reload, switch=a.switch, use=a.use,
                          pickup=a.pickup, intent=a.intent if connected else "원격 연결 대기 중")

    def on_game_end(self, result: Dict[str, Any]) -> None:
        with self.cond:
            self.over = True
            self.result = result
            self.cond.notify_all()

    def debug_lines(self):
        with self.cond:
            ago = time.time() - self.last_contact
            state = "연결됨" if ago < 3.0 else ("연결 대기 중" if self.last_contact == 0 else f"응답 없음 ({ago:.0f}초)")
            return [f"원격 클라이언트: {state}", f"관측 seq {self.obs_seq} · 행동 seq {self.action_seq}"]

    # ---------------------------------------------------------------- HTTP 쪽
    def wait_obs(self, since: int, wait: float) -> Tuple[int, Optional[Dict[str, Any]], bool]:
        with self.cond:
            self.last_contact = time.time()
            self.cond.wait_for(lambda: self.obs_seq > since or self.over, timeout=max(0.0, min(wait, 30.0)))
            return self.obs_seq, self.obs_dict, self.over

    def submit(self, data: Dict[str, Any]) -> int:
        with self.cond:
            self.last_contact = time.time()
            self.action = Action.from_dict(data)
            seq = data.get("seq")
            self.action_seq = seq if isinstance(seq, int) and seq > 0 else self.obs_seq
            self.cond.notify_all()
            return self.action_seq
