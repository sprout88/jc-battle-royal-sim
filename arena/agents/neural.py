"""
신경망 에이전트  —  --roster neural=4  [--neural-weights models/neural_es.json]

    관측 → features.FeatureSpace.encode → MLP(tanh) → features.FeatureSpace.decode → Action

- 가중치는 JSON 파일입니다. train/train_es.py(진화 전략, 외부 라이브러리 불필요)로 학습하거나,
  PyTorch 등으로 학습한 뒤 같은 형식으로 저장하면 됩니다 (README '신경망' 절 참고).
- 가중치를 안 주면 models/neural_es.json 이 있으면 그것을, 없으면 무작위 가중치를 씁니다.
- numpy가 있으면 numpy로, 없으면 순수 파이썬으로 계산합니다 (결과는 같음).

가중치 파일 형식
    {"format": "arena-mlp", "feature_version": 1, "sizes": [107, 32, 32, 12],
     "W": [ [[...]...] (out×in 행렬) , ...], "b": [[...], ...], "meta": {...}}
"""
from __future__ import annotations

import json
import math
import os
import random
from typing import Any, Dict, List, Optional, Sequence

from ..api import Action, Agent, GameInfo, Observation
from ..features import ACT_SIZE, FEATURE_VERSION, OBS_SIZE, FeatureSpace

try:  # 선택 사항
    import numpy as _np
except ImportError:  # pragma: no cover
    _np = None

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DEFAULT_WEIGHTS = os.path.join(PROJECT_ROOT, "models", "neural_es.json")


class MLP:
    """tanh 은닉층 + 선형 출력층의 작은 다층 퍼셉트론."""

    def __init__(self, sizes: Sequence[int], seed: Optional[int] = 0):
        self.sizes = [int(s) for s in sizes]
        rng = random.Random(seed)
        self.W: List[List[List[float]]] = []
        self.b: List[List[float]] = []
        for n_in, n_out in zip(self.sizes[:-1], self.sizes[1:]):
            scale = 1.0 / math.sqrt(n_in)
            self.W.append([[rng.gauss(0.0, scale) for _ in range(n_in)] for _ in range(n_out)])
            self.b.append([0.0] * n_out)
        self._np_cache = None

    # ---------------------------------------------------------------- 파라미터
    @property
    def n_params(self) -> int:
        return sum(len(W) * len(W[0]) + len(b) for W, b in zip(self.W, self.b))

    def get_flat(self) -> List[float]:
        out: List[float] = []
        for W, b in zip(self.W, self.b):
            for row in W:
                out.extend(row)
            out.extend(b)
        return out

    def set_flat(self, flat: Sequence[float]) -> None:
        if len(flat) != self.n_params:
            raise ValueError(f"파라미터 수가 다릅니다: {len(flat)} != {self.n_params}")
        i = 0
        for W, b in zip(self.W, self.b):
            for row in W:
                n = len(row)
                row[:] = [float(v) for v in flat[i:i + n]]
                i += n
            n = len(b)
            b[:] = [float(v) for v in flat[i:i + n]]
            i += n
        self._np_cache = None

    # ---------------------------------------------------------------- 계산
    def forward(self, x: Sequence[float]) -> List[float]:
        if _np is not None:
            if self._np_cache is None:
                self._np_cache = [(_np.asarray(W, dtype=_np.float64), _np.asarray(b, dtype=_np.float64))
                                  for W, b in zip(self.W, self.b)]
            h = _np.asarray(x, dtype=_np.float64)
            last = len(self._np_cache) - 1
            for li, (W, b) in enumerate(self._np_cache):
                h = W @ h + b
                if li < last:
                    h = _np.tanh(h)
            return h.tolist()
        h = list(x)
        last = len(self.W) - 1
        for li, (W, b) in enumerate(zip(self.W, self.b)):
            nh = [sum(wi * hi for wi, hi in zip(row, h)) + bi for row, bi in zip(W, b)]
            h = [math.tanh(v) for v in nh] if li < last else nh
        return h

    # ---------------------------------------------------------------- 저장
    def to_dict(self, meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        return {"format": "arena-mlp", "feature_version": FEATURE_VERSION, "sizes": self.sizes,
                "W": self.W, "b": self.b, "meta": meta or {}}

    @staticmethod
    def from_dict(d: Dict[str, Any]) -> "MLP":
        if d.get("feature_version") != FEATURE_VERSION:
            raise ValueError(f"가중치의 feature_version({d.get('feature_version')})이 "
                             f"현재 인코더({FEATURE_VERSION})와 다릅니다")
        net = MLP(d["sizes"], seed=None)
        net.W = [[list(map(float, row)) for row in W] for W in d["W"]]
        net.b = [list(map(float, b)) for b in d["b"]]
        return net

    def save(self, path: str, meta: Optional[Dict[str, Any]] = None) -> None:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self.to_dict(meta), fh)
        os.replace(tmp, path)

    @staticmethod
    def load(path: str) -> "MLP":
        with open(path, encoding="utf-8") as fh:
            return MLP.from_dict(json.load(fh))


def default_sizes(hidden: Sequence[int] = (32, 32)) -> List[int]:
    return [OBS_SIZE, *[int(h) for h in hidden], ACT_SIZE]


class NeuralAgent(Agent):
    key = "neural"
    label = "N"
    name_prefix = "Neural"
    think_every = 3                       # 10Hz

    def __init__(self, **kw: Any):
        super().__init__(**kw)
        self.source = "무작위 초기화"
        params = kw.get("params")
        weights = kw.get("weights")
        if params is not None:                                  # 학습기(ES)가 직접 넘겨주는 파라미터
            self.net = MLP(kw.get("sizes") or default_sizes(kw.get("hidden", (32, 32))), seed=None)
            self.net.set_flat(params)
            self.source = "학습 중인 후보"
        elif isinstance(weights, dict):
            self.net = MLP.from_dict(weights)
            self.source = "dict"
        else:
            path = weights or (DEFAULT_WEIGHTS if os.path.exists(DEFAULT_WEIGHTS) else None)
            if path:
                self.net = MLP.load(path)
                self.source = os.path.basename(path)
            else:
                self.net = MLP(default_sizes(kw.get("hidden", (32, 32))), seed=kw.get("seed", 0))
        if self.net.sizes[0] != OBS_SIZE or self.net.sizes[-1] != ACT_SIZE:
            raise ValueError(f"신경망 입출력 크기 {self.net.sizes[0]}→{self.net.sizes[-1]} 가 "
                             f"특징 공간 {OBS_SIZE}→{ACT_SIZE} 와 다릅니다")
        self.last_out: List[float] = []

    def on_game_start(self, info: GameInfo) -> None:
        self.fs = FeatureSpace(info)

    def act(self, obs: Observation) -> Action:
        x = self.fs.encode(obs)
        y = self.net.forward(x)
        self.last_out = y
        a = self.fs.decode(y, obs)
        what = []
        if a.fire:
            what.append("사격")
        if a.use:
            what.append(a.use)
        a.intent = f"신경망 · 이동:{self.fs.drive}" + (f" · {' '.join(what)}" if what else "")
        return a

    def debug_lines(self) -> List[str]:
        y = self.last_out
        if not y:
            return [f"가중치: {self.source}"]
        names = ["mx", "my", "fire", "t1", "t2", "t3", "aim", "reload", "heal", "switch", "loot", "zone"]
        outs = " ".join(f"{n}={v:+.2f}" for n, v in zip(names, y))
        return [f"가중치: {self.source} · 파라미터 {self.net.n_params}", f"출력: {outs}"]
