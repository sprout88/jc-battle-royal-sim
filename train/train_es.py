#!/usr/bin/env python3
"""
진화 전략(OpenAI-ES)으로 신경망 에이전트(arena/agents/neural.py)를 학습합니다. 외부 라이브러리 불필요.

    python3 train/train_es.py                                   # 기본 설정으로 학습 → models/neural_es.json
    python3 train/train_es.py --generations 200 --pop 24 --games 3 --resume
    python3 run.py --roster neural=4,hunter=4,looter=4,balanced=4    # 학습된 가중치로 관전

한 세대:
    1) 현재 가중치 θ 주변에 노이즈 ε 를 대칭(θ+σε, θ−σε)으로 뿌려 후보들을 만든다
    2) 모든 후보를 '같은 맵 시드들'에서 상대 봇들과 싸우게 해 점수(순위·킬·딜량·생존시간)를 매긴다
    3) 점수 순위로 ε 들을 가중 평균한 방향으로 θ 를 이동 (Adam)
여러 판을 병렬 프로세스로 돌립니다. 진지하게 학습하려면 세대 수를 수백 이상으로 늘리세요.
(PyTorch 등으로 학습하고 싶다면 arena/env.py 의 ArenaEnv 를 쓰세요.)
"""
from __future__ import annotations

import argparse
import json
import math
import os
import random
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from typing import Any, Dict, List, Sequence, Tuple

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from arena import registry  # noqa: E402
from arena.agents.neural import MLP, NeuralAgent, default_sizes  # noqa: E402
from arena.config import GameConfig  # noqa: E402
from arena.engine import Game  # noqa: E402


# ==================================================================== 평가 (워커 프로세스에서 실행)
def play_score(params: Sequence[float], sizes: Sequence[int], seed: int, opponents: str, copies: int,
               max_time: float) -> float:
    """후보 가중치로 copies 명을 출전시켜 한 판 → 평균 점수."""
    roster = registry.parse_roster(opponents)
    others, names = registry.build_agents(roster)
    mine = [NeuralAgent(params=params, sizes=sizes) for _ in range(copies)]
    agents = mine + others
    names = [f"Neural-{i + 1}" for i in range(copies)] + names
    order = list(range(len(agents)))
    random.Random(seed).shuffle(order)             # 출전 순서(스폰 위치) 섞기
    g = Game([agents[i] for i in order], GameConfig(max_time=max_time), [names[i] for i in order], seed=seed)
    g.run()
    n = len(g.players)
    total = 0.0
    for p in g.players:
        if p.agent_key != "neural":
            continue
        place = p.placement or n
        survived = p.death_time if p.death_time is not None else g.time
        total += (1.5 * (n - place) / max(1, n - 1) + 0.4 * p.kills + p.damage_dealt / 250.0
                  + 0.5 * survived / max_time)
    return total / copies


def _job(args: Tuple) -> Tuple[int, float]:
    idx, params, sizes, seeds, opponents, copies, max_time = args
    scores = [play_score(params, sizes, s, opponents, copies, max_time) for s in seeds]
    return idx, sum(scores) / len(scores)


# ==================================================================== ES 본체
class Adam:
    def __init__(self, n: int, lr: float, b1: float = 0.9, b2: float = 0.999, eps: float = 1e-8):
        self.lr, self.b1, self.b2, self.eps = lr, b1, b2, eps
        self.m = [0.0] * n
        self.v = [0.0] * n
        self.t = 0

    def ascend(self, theta: List[float], grad: Sequence[float]) -> None:
        self.t += 1
        a = self.lr * math.sqrt(1 - self.b2 ** self.t) / (1 - self.b1 ** self.t)
        b1, b2, eps, m, v = self.b1, self.b2, self.eps, self.m, self.v
        for i, g in enumerate(grad):
            m[i] = b1 * m[i] + (1 - b1) * g
            v[i] = b2 * v[i] + (1 - b2) * g * g
            theta[i] += a * m[i] / (math.sqrt(v[i]) + eps)


def centered_ranks(xs: Sequence[float]) -> List[float]:
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    r = [0.0] * len(xs)
    for rank, i in enumerate(order):
        r[i] = rank / max(1, len(xs) - 1) - 0.5
    return r


def main() -> None:
    ap = argparse.ArgumentParser(description="진화 전략으로 신경망 에이전트 학습")
    ap.add_argument("--generations", type=int, default=20)
    ap.add_argument("--pop", type=int, default=16, help="세대당 후보 수 (짝수, 대칭 샘플링)")
    ap.add_argument("--games", type=int, default=2, help="후보당 평가 판 수 (모든 후보가 같은 맵 사용)")
    ap.add_argument("--sigma", type=float, default=0.05, help="탐색 노이즈 크기")
    ap.add_argument("--lr", type=float, default=0.03)
    ap.add_argument("--weight-decay", type=float, default=0.005)
    ap.add_argument("--hidden", default="32,32", help="은닉층 크기들")
    ap.add_argument("--opponents", default="balanced=3,looter=3", help="상대 봇 로스터")
    ap.add_argument("--copies", type=int, default=2, help="한 판에 출전시키는 후보의 복제 수")
    ap.add_argument("--max-time", type=float, default=120.0, help="평가 판 최대 시간(초) — 짧을수록 빠름")
    ap.add_argument("--workers", type=int, default=0, help="병렬 프로세스 수 (0 = CPU 수)")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--out", default=os.path.join(ROOT, "models", "neural_es.json"))
    ap.add_argument("--resume", action="store_true", help="--out 파일이 있으면 거기서 이어서 학습")
    args = ap.parse_args()

    pop = max(2, args.pop + (args.pop % 2))
    hidden = [int(h) for h in args.hidden.split(",") if h.strip()]
    sizes = default_sizes(hidden)
    meta: Dict[str, Any] = {"history": []}
    if args.resume and os.path.exists(args.out):
        net = MLP.load(args.out)
        sizes = net.sizes
        with open(args.out, encoding="utf-8") as fh:
            meta = json.load(fh).get("meta") or meta
        print(f"이어서 학습: {args.out} (세대 {meta.get('generation', 0)})")
    else:
        net = MLP(sizes, seed=args.seed)
    theta = net.get_flat()
    n = len(theta)
    rng = random.Random(args.seed * 7 + 1)
    opt = Adam(n, args.lr)
    workers = args.workers or max(1, (os.cpu_count() or 2))
    start_gen = int(meta.get("generation", 0))
    print(f"파라미터 {n}개, 구조 {sizes}, 후보 {pop}명 × {args.games}판, 병렬 {workers}, "
          f"상대 [{args.opponents}] + 신경망 {args.copies}명")

    with ProcessPoolExecutor(max_workers=workers) as ex:
        for gen in range(start_gen + 1, start_gen + args.generations + 1):
            t0 = time.time()
            seeds = [rng.randrange(1 << 30) for _ in range(args.games)]
            noises = []
            jobs = []
            for k in range(pop // 2):
                eps = [rng.gauss(0.0, 1.0) for _ in range(n)]
                noises.append(eps)
                plus = [t + args.sigma * e for t, e in zip(theta, eps)]
                minus = [t - args.sigma * e for t, e in zip(theta, eps)]
                jobs.append((2 * k, plus, sizes, seeds, args.opponents, args.copies, args.max_time))
                jobs.append((2 * k + 1, minus, sizes, seeds, args.opponents, args.copies, args.max_time))
            fitness = [0.0] * pop
            for idx, score in ex.map(_job, jobs):
                fitness[idx] = score
            ranks = centered_ranks(fitness)
            grad = [0.0] * n
            for k, eps in enumerate(noises):
                w = ranks[2 * k] - ranks[2 * k + 1]
                if w != 0.0:
                    for i, e in enumerate(eps):
                        grad[i] += w * e
            scale = 1.0 / (pop * args.sigma)
            grad = [g * scale - args.weight_decay * t for g, t in zip(grad, theta)]
            opt.ascend(theta, grad)
            mean_f = sum(fitness) / pop
            meta["generation"] = gen
            meta["history"].append({"gen": gen, "mean": round(mean_f, 4), "max": round(max(fitness), 4)})
            meta.update({"opponents": args.opponents, "copies": args.copies, "max_time": args.max_time,
                         "sigma": args.sigma, "lr": args.lr})
            net.set_flat(theta)
            net.save(args.out, meta)
            print(f"세대 {gen:4d}  평균 점수 {mean_f:6.3f}  최고 {max(fitness):6.3f}  "
                  f"({time.time() - t0:5.1f}s)  → {os.path.relpath(args.out, ROOT)}", flush=True)


if __name__ == "__main__":
    main()
