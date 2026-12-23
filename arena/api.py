"""
AI 작성자가 보는 공개 API.

    class MyBot(Agent):
        key = "mybot"                 # --roster 에서 쓰는 이름
        def act(self, obs: Observation) -> Action:
            ...
            return Action(move=(1, 0), aim=0.0, fire=True)

에이전트는 매 판 새로 생성되고, 다음 순서로 호출됩니다.
    on_game_start(info)  →  [prepare(obs) → act(obs)] × N  →  on_game_end(result)

에이전트는 '자기 시야에 들어온 것'만 Observation으로 받습니다(전장의 안개).
맵의 지형(건물/바위/나무/덤불/상자 초기 위치)은 GameInfo로 미리 공개됩니다(미니맵 같은 것).
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Tuple


# =============================================================== 행동
@dataclass
class Action:
    move: Tuple[float, float] = (0.0, 0.0)   # 이동 방향 벡터 (길이 1로 잘림. 0.5면 절반 속도)
    aim: Optional[float] = None               # 조준 각도(라디안, 0=오른쪽 +x, pi/2=아래 +y). None이면 이동 방향을 봄
    fire: bool = False                        # 방아쇠 (누르고 있으면 연사. 쏘는 동안 이동속도 감소!)
    reload: bool = False                      # 재장전 시작
    switch: Optional[int] = None              # 0, 1 = 총 슬롯, 2 = 주먹
    use: Optional[str] = None                 # "bandage" | "medkit" | "soda" | "pills"
    pickup: bool = False                      # 발밑의 총을 현재 슬롯 총과 교체 (빈 슬롯이면 자동으로 주움)
    intent: Optional[str] = None              # 관전 화면에 표시할 '현재 의도' 텍스트 (디버깅용)

    @staticmethod
    def from_dict(d: Dict[str, Any]) -> "Action":
        """JSON(dict)에서 Action 생성. 원격 에이전트용. 잘못된 값은 무시."""
        a = Action()
        if not isinstance(d, dict):
            return a
        mv = d.get("move")
        if isinstance(mv, (list, tuple)) and len(mv) == 2:
            try:
                a.move = (float(mv[0]), float(mv[1]))
            except (TypeError, ValueError):
                pass
        aim = d.get("aim")
        if isinstance(aim, (int, float)) and math.isfinite(aim):
            a.aim = float(aim)
        a.fire = bool(d.get("fire", False))
        a.reload = bool(d.get("reload", False))
        sw = d.get("switch")
        if isinstance(sw, int) and sw in (0, 1, 2):
            a.switch = sw
        use = d.get("use")
        if isinstance(use, str):
            a.use = use
        a.pickup = bool(d.get("pickup", False))
        intent = d.get("intent")
        if isinstance(intent, str):
            a.intent = intent[:300]
        return a


# =============================================================== 관측
@dataclass
class WeaponSlot:
    slot: int               # 0, 1 = 총, 2 = 주먹
    key: str                # "pistol", "rifle", ..., "fists"
    mag: int                # 장전된 탄
    mag_size: int
    ammo_type: Optional[str]
    reserve: int            # 가방에 있는 해당 탄약 수


@dataclass
class SelfState:
    id: int
    name: str
    x: float
    y: float
    vx: float
    vy: float
    angle: float
    hp: float
    boost: float
    vision: float                     # 현재 시야 반경
    scope: int                        # 1, 2, 4, 8
    vest: int                         # 0~3
    helmet: int                       # 0~3
    pack: int                         # 0~3
    weapons: List[Optional[WeaponSlot]]   # [슬롯0, 슬롯1, 주먹]  (빈 슬롯은 None)
    active: int                       # 현재 들고 있는 슬롯
    ammo: Dict[str, int]              # {"light":..,"heavy":..,"shell":..}
    items: Dict[str, int]             # {"bandage":..,"medkit":..,"soda":..,"pills":..}
    capacity: Dict[str, int]          # 현재 배낭 기준 최대 소지량
    fire_cooldown: float              # 다음 발사까지 남은 시간
    reloading: float                  # 재장전 남은 시간 (0이면 안 하는 중)
    using: Optional[str]              # 사용 중인 소모품
    use_left: float
    slowed: bool                      # 사격 감속 중인지
    speed: float                      # 지금 낼 수 있는 최대 이동속도
    in_bush: bool
    kills: int
    damage_dealt: float


@dataclass
class SeenPlayer:
    id: int
    name: str
    x: float
    y: float
    vx: float
    vy: float
    angle: float
    dist: float
    weapon: str              # 들고 있는 무기 key
    vest: int
    helmet: int
    firing: bool             # 최근 발사함
    reloading: bool
    healing: bool            # 소모품 사용 중 (빈틈!)
    in_bush: bool


@dataclass
class SeenItem:
    id: int
    type: str                # config.ITEMS 의 key
    cat: str                 # gun | ammo | heal | boost | vest | helmet | pack | scope
    x: float
    y: float
    qty: int
    dist: float


@dataclass
class SeenBullet:
    x: float
    y: float
    vx: float
    vy: float


@dataclass
class SeenCrate:
    id: int
    x: float
    y: float
    hp: float
    dist: float


@dataclass
class ZoneInfo:
    x: float                 # 현재 안전구역 중심/반경
    y: float
    r: float
    next_x: float            # 다음 안전구역 (수축 목표)
    next_y: float
    next_r: float
    phase: int
    shrinking: bool
    time_left: float         # 현재 상태(대기/수축)가 끝날 때까지
    dps: float               # 구역 밖 초당 피해
    outside: bool            # 내가 지금 구역 밖인지
    dist_to_edge: float      # 현재 구역 경계까지 거리 (+면 안쪽 여유, -면 밖)
    dist_to_next_edge: float  # 다음 구역 경계까지 거리


@dataclass
class Observation:
    tick: int
    time: float
    alive: int                                   # 남은 인원
    me: SelfState
    players: List[SeenPlayer] = field(default_factory=list)   # 시야 안의 적
    items: List[SeenItem] = field(default_factory=list)       # 시야 안의 아이템
    bullets: List[SeenBullet] = field(default_factory=list)   # 시야 안의 총알
    crates: List[SeenCrate] = field(default_factory=list)     # 시야 안의 살아있는 상자
    zone: Optional[ZoneInfo] = None
    # 지난 관측 이후 일어난 일들:
    #  {"type":"hit_taken","damage":..,"from":[x,y],"dir":rad,"weapon":..,"headshot":bool}
    #  {"type":"near_miss","from":[x,y],"dir":rad}       ← 총알이 스쳐감: 쏜 위치를 앎
    #  {"type":"sound","kind":"gunshot"|"melee","weapon":..,"pos":[x,y](오차 포함),"dir":rad,"dist":..}
    #  {"type":"hit_dealt","target":id,"damage":..}  {"type":"kill","victim":id}
    #  {"type":"pickup","item":type,"qty":n}  {"type":"crate_broken","id":..}
    events: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class GameInfo:
    player_id: int
    name: str
    num_players: int
    map_size: float
    seed: int
    tick_rate: int
    obstacles: List[Dict[str, Any]]      # 정적 지형: wall/rock/tree/bush/crate (crate는 초기 위치)
    buildings: List[Dict[str, Any]]      # 건물 외곽과 문 위치
    weapons: Dict[str, Dict[str, Any]]   # 무기 스펙 표
    items: Dict[str, Dict[str, Any]]     # 아이템 표
    rules: Dict[str, Any]                # 수치 규칙 (config.public_rules)
    zone_phases: List[Dict[str, Any]]
    lockstep: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


# =============================================================== 에이전트 베이스
class Agent:
    """모든 AI의 베이스 클래스. act()만 구현하면 됩니다."""

    key: str = "agent"            # 로스터 이름 (예: --roster mybot=3)
    label: str = "?"              # 뷰어에서 플레이어 원 안에 그려질 1~2글자
    think_every: int = 1          # 몇 틱마다 act()를 부를지 (1=매 틱 30Hz, 3=10Hz). 그 사이엔 직전 행동 반복

    def __init__(self, **kwargs: Any):
        self.options = kwargs

    # --- 수명주기 -------------------------------------------------
    def on_game_start(self, info: GameInfo) -> None:
        """판 시작. 맵 지형, 내 id, 규칙이 들어옵니다."""

    def prepare(self, obs: Observation) -> None:
        """(선택) act() 직전에 모든 에이전트에게 먼저 호출됩니다.
        외부 서비스를 부르는 느린 에이전트가 여기서 비동기 요청을 시작하면 여러 에이전트가 병렬로 생각할 수 있습니다."""

    def ready(self) -> bool:
        """(선택) lockstep 모드에서 False를 돌려주면 엔진이 게임 시간을 멈추고 기다립니다."""
        return True

    def act(self, obs: Observation) -> Action:
        raise NotImplementedError

    def on_game_end(self, result: Dict[str, Any]) -> None:
        """판 종료. result["me"]에 내 순위/킬/딜량, result["ranking"]에 전체 순위."""

    def close(self) -> None:
        """프로그램 종료 시 정리."""

    def debug_lines(self) -> List[str]:
        """(선택) 관전 화면의 상세 패널 'AI 내부 상태'에 보여줄 짧은 문자열들 (최대 8줄)."""
        return []

    # --- 도우미 ---------------------------------------------------
    @property
    def display_name(self) -> str:
        return self.options.get("name") or self.key
