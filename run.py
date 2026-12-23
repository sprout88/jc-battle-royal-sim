#!/usr/bin/env python3
"""
AI Shooter Fight 실행기.

    python3 run.py                                  # 관전 뷰어 (브라우저 자동 열림)
    python3 run.py --roster hunter=6,looter=6,llm=1
    python3 run.py --headless --games 50            # 화면 없이 여러 판 → 전적 표
    python3 run.py --list                           # 사용 가능한 에이전트 목록
"""
from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from arena import registry  # noqa: E402
from arena.config import GameConfig  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser(description="AI Shooter Fight — 탑다운 배틀로얄 AI 시뮬레이터")
    ap.add_argument("--roster", default=registry.DEFAULT_ROSTER,
                    help=f"참가자 구성 '이름=인원,...' (기본: {registry.DEFAULT_ROSTER})")
    ap.add_argument("--seed", type=int, default=None, help="맵 시드 (같은 시드 = 같은 맵)")
    ap.add_argument("--map-size", type=float, default=None, help="맵 한 변 길이 (기본: 인원수로 자동)")
    ap.add_argument("--max-time", type=float, default=420.0, help="한 판 최대 게임시간(초)")
    ap.add_argument("--no-occlusion", action="store_true", help="벽이 시야를 가리지 않게")
    ap.add_argument("--lockstep", action="store_true",
                    help="느린 에이전트(LLM/원격)가 응답할 때까지 게임 시간을 멈춤 (공정한 비교용)")
    # 뷰어
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--speed", type=float, default=1.0, help="시작 배속 (0 = 최대)")
    ap.add_argument("--no-browser", action="store_true", help="브라우저 자동 열기 끄기")
    ap.add_argument("--no-auto-restart", action="store_true", help="판이 끝나도 자동으로 다음 판 시작 안 함")
    # 헤드리스
    ap.add_argument("--headless", action="store_true", help="화면 없이 여러 판 실행 후 전적 출력")
    ap.add_argument("--games", type=int, default=20)
    ap.add_argument("--workers", type=int, default=0, help="병렬 프로세스 수 (0 = 자동)")
    # 에이전트 옵션
    ap.add_argument("--llm-model", default=None, help="LLM 에이전트 모델 (기본 claude-opus-5-5)")
    ap.add_argument("--llm-interval", type=float, default=None, help="LLM 판단 주기(게임 초)")
    ap.add_argument("--llm-effort", default=None, choices=["low", "medium", "high", "xhigh", "max"],
                    help="LLM 사고 노력 수준 (기본 low: 빠르고 저렴)")
    ap.add_argument("--llm-mock", action="store_true", help="API 없이 가짜 두뇌로 LLM 에이전트 배관 시험")
    ap.add_argument("--neural-weights", default=None, help="신경망 에이전트 가중치 파일(.json)")
    ap.add_argument("--list", action="store_true", help="사용 가능한 에이전트 목록")
    args = ap.parse_args()

    if args.list:
        print("사용 가능한 에이전트:", ", ".join(registry.available()))
        print("(bots/ 폴더에 Agent 하위 클래스를 넣으면 자동으로 추가됩니다)")
        return

    roster = registry.parse_roster(args.roster)
    agent_kwargs = {}
    llm_kw = {k: v for k, v in (("model", args.llm_model), ("interval", args.llm_interval),
                                 ("effort", args.llm_effort), ("mock", args.llm_mock or None)) if v is not None}
    for name, _ in roster:
        if name.startswith("llm") and llm_kw:
            agent_kwargs[name] = dict(llm_kw)
        if name.startswith("neural") and args.neural_weights:
            agent_kwargs[name] = {"weights": args.neural_weights}

    cfg = GameConfig(map_size=args.map_size, max_time=args.max_time, vision_occlusion=not args.no_occlusion,
                     lockstep=args.lockstep)

    # 로스터를 미리 한 번 만들어 보며 오류를 일찍 알려준다
    try:
        test_agents, _ = registry.build_agents(roster, agent_kwargs)
        for a in test_agents:
            a.close()
    except Exception as e:
        print(f"로스터 오류: {type(e).__name__}: {e}")
        sys.exit(1)

    if args.headless:
        from arena.match import default_workers, run_series
        workers = args.workers or default_workers()
        print(f"헤드리스 {args.games}판, 로스터 {args.roster}, 병렬 {workers}")
        stats = run_series(args.roster, args.games, cfg, seed=args.seed, workers=workers, agent_kwargs=agent_kwargs)
        stats.print_table()
        return

    from arena.server import SimRunner, serve
    runner = SimRunner(lambda: registry.build_agents(roster, agent_kwargs), cfg, seed=args.seed, speed=args.speed,
                       auto_restart=not args.no_auto_restart)
    serve(runner, args.host, args.port, open_browser=not args.no_browser)


if __name__ == "__main__":
    main()
