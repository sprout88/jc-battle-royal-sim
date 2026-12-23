"""
게임 규칙과 밸런스 수치.

밸런스를 바꾸고 싶으면 거의 이 파일만 고치면 됩니다.
단위: 거리 = 유닛(플레이어 반지름 1.0), 시간 = 초, 각도 = 라디안 (단, 무기 spread만 '도').
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Dict, Optional, Tuple

TICK_RATE = 30
DT = 1.0 / TICK_RATE

# ---------------------------------------------------------------- 플레이어
PLAYER_RADIUS = 1.0
BASE_SPEED = 7.0              # 유닛/초
MAX_HP = 100.0
PICKUP_RADIUS = 2.0           # 아이템 줍는 거리
SWITCH_DELAY = 0.25           # 무기 교체 후 사격 불가 시간
USE_ITEM_SLOW = 0.5           # 치료/부스트 아이템 사용 중 이동속도 배율
RELOAD_SLOW = 0.85            # 재장전 중 이동속도 배율
MOVE_SPREAD_PENALTY = 0.8     # 최고속도로 이동하며 쏘면 탄퍼짐 ×1.8
BOOST_HEAL_PER_SEC = 1.0      # 부스트가 남아있는 동안 초당 회복량
BOOST_DECAY_PER_SEC = 1.0
BOOST_SPEED_THRESHOLD = 50.0  # 부스트가 이 이상이면 이동속도 보너스
BOOST_SPEED_BONUS = 1.08

# ---------------------------------------------------------------- 전투
HEADSHOT_CHANCE = 0.15
HEADSHOT_MULT = 1.5
VEST_REDUCTION = (0.0, 0.25, 0.38, 0.50)     # 레벨 0~3 몸통 피해 감소율
HELMET_REDUCTION = (0.0, 0.25, 0.38, 0.50)   # 레벨 0~3 헤드샷 피해 감소율
NEAR_MISS_DIST = 3.0          # 총알이 이 거리 안으로 스쳐가면 '근접 탄' 이벤트 발생
SOUND_POS_NOISE = 0.12        # 총성 위치 추정 오차 = 거리 × 이 값

# ---------------------------------------------------------------- 시야
SCOPE_VISION = {1: 24.0, 2: 32.0, 4: 44.0, 8: 60.0}   # 스코프 배율 → 시야 반경
SCOPE_LEVELS = (1, 2, 4, 8)
BUSH_REVEAL_DIST = 4.0        # 덤불 안의 플레이어는 이 거리 안에서만 보임
FIRE_REVEAL_TIME = 1.0        # 덤불 안에서 쏘면 이 시간 동안 노출

# ---------------------------------------------------------------- 상자
CRATE_HP = 60.0
CRATE_HALF = 1.2              # 상자(정사각형) 반폭


@dataclass(frozen=True)
class WeaponSpec:
    key: str
    name: str
    kind: str                 # "melee" | "gun"
    ammo: Optional[str]       # "light" | "heavy" | "shell" | None
    damage: float             # 탄 1발(산탄은 펠릿 1개)당 피해
    interval: float           # 발사 간격(초)
    mag: int = 0              # 탄창 크기
    reload: float = 0.0       # 재장전 시간
    spread: float = 0.0       # 탄퍼짐 반각(도)
    pellets: int = 1
    bullet_speed: float = 0.0
    range: float = 0.0
    fire_slow: float = 1.0    # 사격 중 이동속도 배율  ← "공격하면 느려진다"
    slow_time: float = 0.0    # 마지막 발사 후 감속이 유지되는 시간
    weight: float = 1.0       # 손에 들고 있을 때 이동속도 배율
    noise: float = 0.0        # 총성이 들리는 반경
    reach: float = 0.0        # 근접 공격 사거리(몸 표면 기준)
    tier: float = 0.0         # 대략적인 무기 가치 (봇 참고용)
    color: str = "#ffffff"


WEAPONS: Dict[str, WeaponSpec] = {
    "fists": WeaponSpec("fists", "Fists", "melee", None, damage=12, interval=0.45,
                        fire_slow=0.9, slow_time=0.2, noise=18, reach=1.3, tier=0.0, color="#d9c9a3"),
    "pistol": WeaponSpec("pistol", "Pistol", "gun", "light", damage=15, interval=0.26, mag=15, reload=1.4,
                         spread=2.5, bullet_speed=75, range=50, fire_slow=0.9, slow_time=0.25,
                         weight=1.0, noise=42, tier=2.0, color="#f5d76e"),
    "smg": WeaponSpec("smg", "SMG", "gun", "light", damage=10, interval=0.075, mag=30, reload=1.9,
                      spread=6.0, bullet_speed=75, range=40, fire_slow=0.85, slow_time=0.25,
                      weight=1.0, noise=42, tier=3.4, color="#f7a541"),
    "shotgun": WeaponSpec("shotgun", "Shotgun", "gun", "shell", damage=9, interval=0.85, mag=5, reload=2.8,
                          spread=9.0, pellets=8, bullet_speed=68, range=24, fire_slow=0.7, slow_time=0.45,
                          weight=0.97, noise=50, tier=3.6, color="#e8594f"),
    "rifle": WeaponSpec("rifle", "Assault Rifle", "gun", "heavy", damage=14, interval=0.11, mag=30, reload=2.3,
                        spread=3.0, bullet_speed=90, range=70, fire_slow=0.75, slow_time=0.3,
                        weight=0.96, noise=55, tier=4.4, color="#5cc8ff"),
    "lmg": WeaponSpec("lmg", "LMG", "gun", "heavy", damage=13, interval=0.095, mag=75, reload=4.5,
                      spread=5.0, bullet_speed=85, range=60, fire_slow=0.55, slow_time=0.4,
                      weight=0.9, noise=60, tier=4.1, color="#8f7cff"),
    "sniper": WeaponSpec("sniper", "Sniper Rifle", "gun", "heavy", damage=70, interval=1.5, mag=5, reload=3.2,
                         spread=0.4, bullet_speed=150, range=140, fire_slow=0.4, slow_time=0.8,
                         weight=0.94, noise=80, tier=4.6, color="#46e3a5"),
}
GUN_KEYS = tuple(k for k, w in WEAPONS.items() if w.kind == "gun")
AMMO_TYPES = ("light", "heavy", "shell")


@dataclass(frozen=True)
class ConsumableSpec:
    key: str
    name: str
    time: float               # 사용(채널링) 시간
    heal: float = 0.0
    heal_cap: float = 100.0   # 이 HP 이상으로는 회복 불가
    boost: float = 0.0


CONSUMABLES: Dict[str, ConsumableSpec] = {
    "bandage": ConsumableSpec("bandage", "Bandage", 3.0, heal=15, heal_cap=75),
    "medkit": ConsumableSpec("medkit", "Medkit", 6.0, heal=100, heal_cap=100),
    "soda": ConsumableSpec("soda", "Soda", 3.0, boost=25),
    "pills": ConsumableSpec("pills", "Pills", 5.0, boost=50),
}
CONSUMABLE_KEYS = tuple(CONSUMABLES.keys())

# 배낭 레벨(0~3)별 최대 소지량
CAPACITY: Dict[str, Tuple[int, int, int, int]] = {
    "light": (90, 180, 240, 300),
    "heavy": (90, 180, 240, 300),
    "shell": (15, 30, 45, 60),
    "bandage": (5, 10, 15, 30),
    "medkit": (1, 2, 3, 4),
    "soda": (2, 5, 10, 15),
    "pills": (1, 2, 3, 4),
}


@dataclass(frozen=True)
class ItemSpec:
    key: str
    name: str
    cat: str                  # gun | ammo | heal | boost | vest | helmet | pack | scope
    level: int = 0
    qty: int = 1              # 한 묶음 수량 (탄약/붕대)
    ammo: Optional[str] = None
    short: str = ""           # 뷰어 표시용 약어
    color: str = "#ffffff"


def _build_items() -> Dict[str, ItemSpec]:
    items = {}
    shorts = {"pistol": "PS", "smg": "SMG", "shotgun": "SG", "rifle": "AR", "lmg": "LMG", "sniper": "SR"}
    for k in GUN_KEYS:
        w = WEAPONS[k]
        items[k] = ItemSpec(k, w.name, "gun", ammo=w.ammo, short=shorts[k], color=w.color)
    items["ammo_light"] = ItemSpec("ammo_light", "Light Ammo", "ammo", qty=30, ammo="light", short="L", color="#f5d76e")
    items["ammo_heavy"] = ItemSpec("ammo_heavy", "Heavy Ammo", "ammo", qty=30, ammo="heavy", short="H", color="#5cc8ff")
    items["ammo_shell"] = ItemSpec("ammo_shell", "Shells", "ammo", qty=8, ammo="shell", short="S", color="#e8594f")
    items["bandage"] = ItemSpec("bandage", "Bandage", "heal", qty=3, short="+", color="#f2f2f2")
    items["medkit"] = ItemSpec("medkit", "Medkit", "heal", qty=1, short="M+", color="#ff6b6b")
    items["soda"] = ItemSpec("soda", "Soda", "boost", qty=1, short="SD", color="#4dd0e1")
    items["pills"] = ItemSpec("pills", "Pills", "boost", qty=1, short="PL", color="#4db6ff")
    for lv in (1, 2, 3):
        items[f"vest{lv}"] = ItemSpec(f"vest{lv}", f"Vest Lv{lv}", "vest", level=lv, short=f"V{lv}", color="#9aa5b1")
        items[f"helmet{lv}"] = ItemSpec(f"helmet{lv}", f"Helmet Lv{lv}", "helmet", level=lv, short=f"H{lv}", color="#b0bec5")
        items[f"pack{lv}"] = ItemSpec(f"pack{lv}", f"Backpack Lv{lv}", "pack", level=lv, short=f"B{lv}", color="#c8a26b")
    for lv in (2, 4, 8):
        items[f"scope{lv}"] = ItemSpec(f"scope{lv}", f"{lv}x Scope", "scope", level=lv, short=f"{lv}x", color="#c792ea")
    return items


ITEMS: Dict[str, ItemSpec] = _build_items()

# ---------------------------------------------------------------- 루팅 테이블 (가중치)
LOOT_FIELD = {
    "pistol": 9, "smg": 6, "shotgun": 6, "rifle": 4, "lmg": 1.2, "sniper": 1.2,
    "ammo_light": 12, "ammo_heavy": 10, "ammo_shell": 7,
    "bandage": 13, "medkit": 2.5, "soda": 6, "pills": 2,
    "vest1": 5, "vest2": 2, "vest3": 0.4, "helmet1": 5, "helmet2": 2, "helmet3": 0.4,
    "pack1": 3.5, "pack2": 1.5, "pack3": 0.3, "scope2": 3.5, "scope4": 1.2, "scope8": 0.3,
}
LOOT_BUILDING = {
    "pistol": 5, "smg": 7, "shotgun": 7, "rifle": 6, "lmg": 2.5, "sniper": 2.5,
    "ammo_light": 9, "ammo_heavy": 10, "ammo_shell": 6,
    "bandage": 10, "medkit": 5, "soda": 7, "pills": 3.5,
    "vest1": 3, "vest2": 4, "vest3": 1.2, "helmet1": 3, "helmet2": 4, "helmet3": 1.2,
    "pack1": 3, "pack2": 3, "pack3": 1, "scope2": 4, "scope4": 3, "scope8": 1,
}
LOOT_BUNKER = {
    "rifle": 4, "lmg": 4, "sniper": 5, "shotgun": 2,
    "vest3": 3, "helmet3": 3, "scope8": 3, "scope4": 3, "pack3": 2,
    "medkit": 4, "pills": 3, "ammo_heavy": 3,
}
LOOT_CRATE = {
    "pistol": 3, "smg": 4, "shotgun": 4, "rifle": 4, "lmg": 1.5, "sniper": 1.5,
    "ammo_light": 5, "ammo_heavy": 5, "ammo_shell": 4,
    "bandage": 6, "medkit": 3, "soda": 5, "pills": 2,
    "vest2": 2.5, "helmet2": 2.5, "vest3": 0.6, "helmet3": 0.6,
    "pack2": 2, "scope2": 2, "scope4": 2, "scope8": 0.5,
}

# ---------------------------------------------------------------- 자기장(안전구역)
# (대기 시간, 수축 시간, 목표 반경 = 맵크기 × 비율, 구역 밖 초당 피해)
ZONE_PHASES = (
    (40.0, 30.0, 0.42, 1.0),
    (30.0, 25.0, 0.28, 2.0),
    (25.0, 20.0, 0.17, 4.0),
    (20.0, 15.0, 0.09, 7.0),
    (15.0, 15.0, 0.035, 10.0),
    (10.0, 10.0, 0.0, 15.0),
)


@dataclass
class GameConfig:
    """한 판의 설정. 대부분 기본값이면 됩니다."""
    map_size: Optional[float] = None      # None이면 인원수에 맞춰 자동 결정
    seed: Optional[int] = None            # None이면 무작위 맵
    max_time: float = 420.0               # 이 시간이 지나면 남은 HP 순으로 순위 결정
    vision_occlusion: bool = True         # 건물 벽이 시야를 가리는지
    density: float = 1.0                  # 장애물 밀도 배율
    loot_multiplier: float = 1.0          # 아이템 양 배율
    zone_time_scale: Optional[float] = None   # None이면 맵 크기에 맞춰 자동
    lockstep: bool = False                # True면 느린 에이전트(LLM/원격)가 답할 때까지 게임 시간이 멈춤

    def resolve_map_size(self, n_players: int) -> float:
        if self.map_size:
            return float(self.map_size)
        return float(min(760, max(150, round(math.sqrt(max(1, n_players)) * 84))))

    def resolve_zone_scale(self, map_size: float) -> float:
        if self.zone_time_scale:
            return float(self.zone_time_scale)
        return min(1.6, max(0.6, map_size / 320.0))


def public_rules() -> dict:
    """에이전트(봇)에게 공개되는 규칙 요약. GameInfo.rules 로 전달됩니다."""
    return {
        "tick_rate": TICK_RATE,
        "player_radius": PLAYER_RADIUS,
        "base_speed": BASE_SPEED,
        "max_hp": MAX_HP,
        "pickup_radius": PICKUP_RADIUS,
        "switch_delay": SWITCH_DELAY,
        "use_item_slow": USE_ITEM_SLOW,
        "reload_slow": RELOAD_SLOW,
        "move_spread_penalty": MOVE_SPREAD_PENALTY,
        "boost_heal_per_sec": BOOST_HEAL_PER_SEC,
        "boost_decay_per_sec": BOOST_DECAY_PER_SEC,
        "headshot_chance": HEADSHOT_CHANCE,
        "headshot_mult": HEADSHOT_MULT,
        "vest_reduction": list(VEST_REDUCTION),
        "helmet_reduction": list(HELMET_REDUCTION),
        "scope_vision": {str(k): v for k, v in SCOPE_VISION.items()},
        "bush_reveal_dist": BUSH_REVEAL_DIST,
        "capacity": {k: list(v) for k, v in CAPACITY.items()},
        "consumables": {k: {"time": c.time, "heal": c.heal, "heal_cap": c.heal_cap, "boost": c.boost}
                        for k, c in CONSUMABLES.items()},
        "crate_hp": CRATE_HP,
    }
