#!/usr/bin/env python3
"""
원격 조종 클라이언트 예제 (표준 라이브러리만 사용).

외부 프로그램이 HTTP로 플레이어 하나를 조종하는 방법을 보여줍니다. 같은 방식으로
JavaScript, Go, Rust 무엇이든, 또는 다른 회사의 AI 서비스를 부르는 프로그램이든 붙일 수 있습니다.

    # 1) 원격 슬롯이 있는 판을 띄운다 (--lockstep 이면 이 클라이언트가 답할 때까지 게임 시간이 멈춤)
    python3 run.py --roster remote=1,hunter=5,looter=5,balanced=5 --lockstep
    # 2) 다른 터미널에서
    python3 examples/remote_client.py

프로토콜 (JSON)
    GET  /api/remote                        → {"game": 판번호, "lockstep": bool, "players": [{"id", "name"}]}
    GET  /api/remote/<id>/info              → {"game", "info": GameInfo}          (맵 지형, 규칙, 무기표)
    GET  /api/remote/<id>/obs?since=N&wait=5 → {"game", "seq", "over", "obs": Observation, "result"}
         seq 가 N 보다 큰 새 관측이 올 때까지 최대 wait 초 기다림 (롱폴링)
    POST /api/remote/<id>/action            ← {"move": [x, y], "aim": 라디안, "fire": bool, "reload": bool,
                                               "switch": 0|1|2, "use": "bandage"|..., "pickup": bool,
                                               "intent": "관전 화면에 보일 문구", "seq": 받은 관측의 seq}
보낸 행동은 다음 행동을 보낼 때까지 계속 유지됩니다. 관측은 10Hz로 갱신됩니다.
"""
from __future__ import annotations

import argparse
import json
import math
import time
import urllib.error
import urllib.request
from typing import Any, Dict, Optional


def get(url: str, timeout: float = 15.0) -> Dict[str, Any]:
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def post(url: str, body: Dict[str, Any]) -> Dict[str, Any]:
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10.0) as r:
        return json.loads(r.read().decode("utf-8"))


# ==================================================================== 아주 단순한 두뇌
GUN_SPEED = {"pistol": 75, "smg": 75, "shotgun": 68, "rifle": 90, "lmg": 85, "sniper": 150}
ITEM_WANT = {"gun": 3.0, "vest": 2.0, "helmet": 1.5, "heal": 1.0, "boost": 0.8, "ammo": 0.8, "scope": 1.2,
             "pack": 1.0}


def decide(obs: Dict[str, Any]) -> Dict[str, Any]:
    me, zone = obs["me"], obs["zone"]
    x, y = me["x"], me["y"]
    act: Dict[str, Any] = {"move": [0.0, 0.0], "fire": False}

    def toward(tx: float, ty: float, scale: float = 1.0):
        d = math.hypot(tx - x, ty - y) or 1.0
        return [(tx - x) / d * scale, (ty - y) / d * scale]

    holding = me["weapons"][me["active"]]["key"] if me["weapons"][me["active"]] else "fists"
    enemies = sorted(obs["players"], key=lambda p: p["dist"])
    if zone["outside"] or zone["dist_to_next_edge"] < -5 and zone["time_left"] < 15:
        act["move"] = toward(zone["next_x"], zone["next_y"])
        act["intent"] = "[원격] 자기장으로 이동"
    elif enemies and holding != "fists":
        e = enemies[0]
        t = e["dist"] / GUN_SPEED.get(holding, 80)              # 간단한 예측 조준
        act["aim"] = math.atan2(e["y"] + e["vy"] * t - y, e["x"] + e["vx"] * t - x)
        act["fire"] = True
        side = 1 if int(obs["time"] * 2) % 2 else -1             # 쏘면서 옆으로 왔다 갔다
        dx, dy = toward(e["x"], e["y"])
        act["move"] = [-dy * side, dx * side]
        act["intent"] = f"[원격] {e['name']} 사격 ({e['dist']:.0f}m)"
    elif enemies:
        act["move"] = toward(enemies[0]["x"], enemies[0]["y"], -1.0)  # 맨손이면 도망
        act["intent"] = "[원격] 맨손이라 후퇴"
    elif me["hp"] < 60 and me["items"]["bandage"] > 0 and not me["using"]:
        act["use"] = "bandage"
        act["intent"] = "[원격] 붕대 사용"
    elif obs["items"]:
        best = max(obs["items"], key=lambda it: ITEM_WANT.get(it["cat"], 0.5) / (1 + it["dist"] / 10))
        act["move"] = toward(best["x"], best["y"])
        act["intent"] = f"[원격] 루팅 → {best['type']}"
    else:
        act["move"] = toward(zone["next_x"], zone["next_y"], 0.8)
        act["intent"] = "[원격] 탐색"
    w = me["weapons"][me["active"]] if me["active"] < 2 else None
    if w and w["mag"] == 0 and w["reserve"] > 0 and not act["fire"]:
        act["reload"] = True
    return act


# ==================================================================== 통신 루프
def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8765")
    ap.add_argument("--id", type=int, default=None, help="조종할 원격 플레이어 id (기본: 첫 번째 원격 슬롯)")
    args = ap.parse_args()
    base = args.url.rstrip("/")

    pid: Optional[int] = args.id
    game: Optional[int] = None
    since = 0
    sent = 0
    while True:
        try:
            if pid is None:
                slots = get(f"{base}/api/remote")
                if not slots["players"]:
                    print("원격 슬롯이 없습니다. run.py --roster 에 remote=1 을 넣으세요.", flush=True)
                    time.sleep(2)
                    continue
                pid = slots["players"][0]["id"]
                print(f"조종 대상: #{pid} {slots['players'][0]['name']} (lockstep={slots['lockstep']})", flush=True)
            r = get(f"{base}/api/remote/{pid}/obs?since={since}&wait=5")
            if r["game"] != game:                     # 새 판: 순번 초기화, 지형 정보 받기
                game, since = r["game"], 0
                info = get(f"{base}/api/remote/{pid}/info")["info"]
                if info:
                    print(f"판 #{game}: 맵 {info['map_size']:.0f}m, 건물 {len(info['buildings'])}개, "
                          f"참가 {info['num_players']}명", flush=True)
                continue
            if r["over"]:
                me = (r.get("result") or {}).get("me") or {}
                print(f"판 #{game} 종료: {me.get('placement')}위, 킬 {me.get('kills')}", flush=True)
                time.sleep(1.0)
                continue
            if r["obs"] is None or r["seq"] <= since:
                continue
            since = r["seq"]
            action = decide(r["obs"])
            action["seq"] = since
            post(f"{base}/api/remote/{pid}/action", action)
            sent += 1
            if sent % 100 == 0:
                me = r["obs"]["me"]
                print(f"  t={r['obs']['time']:.0f}s HP {me['hp']:.0f} 킬 {me['kills']} | {action.get('intent')}", flush=True)
        except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
            print(f"서버 연결 실패 ({e}). 재시도...", flush=True)
            time.sleep(2)
        except KeyboardInterrupt:
            break


if __name__ == "__main__":
    main()
