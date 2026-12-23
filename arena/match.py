"""여러 판 연속 실행(헤드리스)과 누적 전적 집계."""
from __future__ import annotations

import os
import random
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import asdict
from typing import Any, Dict, List, Optional, Tuple

from .config import GameConfig


class SeriesStats:
    """에이전트 종류(key)별 누적 성적."""

    def __init__(self) -> None:
        self.games = 0
        self.by_agent: Dict[str, Dict[str, float]] = {}
        self.history: List[Dict[str, Any]] = []

    def add(self, result: Dict[str, Any]) -> None:
        if not result or not result.get("ranking"):
            return
        self.games += 1
        present = set()
        for r in result["ranking"]:
            key = r["agent"]
            s = self.by_agent.setdefault(key, dict(games=0, entries=0, wins=0, top3=0, place_sum=0.0,
                                                    kills=0, damage=0.0, survival=0.0))
            if key not in present:
                s["games"] += 1
                present.add(key)
            s["entries"] += 1
            s["wins"] += 1 if r["placement"] == 1 else 0
            s["top3"] += 1 if r["placement"] <= 3 else 0
            s["place_sum"] += r["placement"]
            s["kills"] += r["kills"]
            s["damage"] += r["damage_dealt"]
            s["survival"] += r["survival"]
        w = result["winner"]
        self.history.append({"game": self.games, "seed": result.get("seed"), "winner": w["name"],
                             "agent": w["agent"], "kills": w["kills"], "time": result.get("time")})
        self.history = self.history[-50:]

    def rows(self) -> List[Dict[str, Any]]:
        out = []
        for key, s in self.by_agent.items():
            e = max(1, s["entries"])
            out.append({
                "agent": key, "games": s["games"], "entries": s["entries"], "wins": s["wins"],
                "win_rate": s["wins"] / max(1, s["games"]),          # 이 종류가 참가한 판 중 우승한 비율
                "win_per_bot": s["wins"] / e,                        # 봇 1명당 우승 확률
                "top3_rate": s["top3"] / e, "avg_place": s["place_sum"] / e,
                "avg_kills": s["kills"] / e, "avg_damage": s["damage"] / e, "avg_survival": s["survival"] / e,
            })
        out.sort(key=lambda r: (-r["win_per_bot"], r["avg_place"]))
        return out

    def to_dict(self) -> Dict[str, Any]:
        return {"games": self.games, "rows": self.rows(), "history": self.history[-12:]}

    def print_table(self) -> None:
        rows = self.rows()
        print(f"\n=== 누적 전적: {self.games}판 ===")
        print(f"{'에이전트':<16}{'참가':>5}{'우승':>6}{'봇당우승%':>10}{'TOP3%':>8}{'평균순위':>9}{'평균킬':>8}{'평균딜':>8}{'평균생존(s)':>12}")
        for r in rows:
            print(f"{r['agent']:<16}{r['entries']:>5}{r['wins']:>6}{100 * r['win_per_bot']:>9.1f}%"
                  f"{100 * r['top3_rate']:>7.0f}%{r['avg_place']:>9.1f}{r['avg_kills']:>8.2f}"
                  f"{r['avg_damage']:>8.0f}{r['avg_survival']:>12.0f}")


def _play_one(args: Tuple[str, Dict[str, Any], int, Dict[str, Dict[str, Any]]]) -> Dict[str, Any]:
    roster_spec, cfg_dict, seed, agent_kwargs = args
    from .engine import Game
    from .registry import build_agents, parse_roster
    agents, names = build_agents(parse_roster(roster_spec), agent_kwargs)
    cfg = GameConfig(**cfg_dict)
    game = Game(agents, cfg, names=names, seed=seed)
    t0 = time.time()
    try:
        result = game.run()
    finally:
        for a in agents:
            try:
                a.close()
            except Exception:
                pass
    result["wall"] = round(time.time() - t0, 2)
    return result


def run_series(roster_spec: str, games: int, cfg: GameConfig, seed: Optional[int] = None, workers: int = 1,
               agent_kwargs: Optional[Dict[str, Dict[str, Any]]] = None, quiet: bool = False) -> SeriesStats:
    """헤드리스로 여러 판을 돌려 집계. workers>1 이면 프로세스 병렬."""
    rng = random.Random(seed)
    seeds = [rng.randrange(1 << 30) for _ in range(games)]
    cfg_dict = asdict(cfg)
    cfg_dict["seed"] = None
    jobs = [(roster_spec, cfg_dict, s, agent_kwargs or {}) for s in seeds]
    stats = SeriesStats()
    t0 = time.time()

    def report(i: int, res: Dict[str, Any]) -> None:
        stats.add(res)
        if not quiet:
            w = res["winner"]
            print(f"[{i:>3}/{games}] seed={res['seed']:<10} 우승 {w['name']:<14} ({w['agent']}) "
                  f"킬 {w['kills']}  게임시간 {res['time']:.0f}s  실제 {res['wall']:.1f}s")

    if workers <= 1:
        for i, job in enumerate(jobs, 1):
            report(i, _play_one(job))
    else:
        with ProcessPoolExecutor(max_workers=workers) as ex:
            futs = [ex.submit(_play_one, j) for j in jobs]
            for i, f in enumerate(as_completed(futs), 1):
                report(i, f.result())
    if not quiet:
        print(f"총 {time.time() - t0:.1f}초")
    return stats


def default_workers() -> int:
    return max(1, min(8, (os.cpu_count() or 2) - 1))
