"""
에이전트 등록부와 로스터(참가자 구성) 파싱.

로스터 문법:   "hunter=4,looter=4,camper=4,balanced=4,sniper=4"
    - 이름=인원수 를 쉼표로 나열 (인원수 생략 시 1)
    - 이름은 내장 에이전트 key, bots/ 폴더에서 자동 발견된 에이전트 key,
      또는 "패키지.모듈:클래스" / "경로/파일.py:클래스" 형식
"""
from __future__ import annotations

import importlib
import importlib.util
import inspect
import os
import sys
from typing import Any, Dict, List, Optional, Tuple, Type

from .api import Agent

BUILTIN: Dict[str, str] = {
    "balanced": "arena.agents.tactical:BalancedBot",
    "hunter": "arena.agents.tactical:HunterBot",
    "looter": "arena.agents.tactical:LooterBot",
    "camper": "arena.agents.tactical:CamperBot",
    "sniper": "arena.agents.tactical:SniperBot",
    "random": "arena.agents.basic:RandomAgent",
    "idle": "arena.agents.basic:IdleAgent",
    "neural": "arena.agents.neural:NeuralAgent",
    "llm": "arena.agents.llm:LLMAgent",
    "remote": "arena.agents.remote:RemoteAgent",
}
DEFAULT_ROSTER = "hunter=4,looter=4,camper=4,balanced=4,sniper=4"
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_DISCOVERED: Dict[str, Type[Agent]] = {}
_DISCOVERY_DONE = False


def _load_path_class(spec: str) -> Type[Agent]:
    mod_part, _, cls_name = spec.rpartition(":")
    if mod_part.endswith(".py"):
        path = mod_part if os.path.isabs(mod_part) else os.path.join(PROJECT_ROOT, mod_part)
        name = "user_agent_" + os.path.splitext(os.path.basename(path))[0]
        mspec = importlib.util.spec_from_file_location(name, path)
        if mspec is None or mspec.loader is None:
            raise ImportError(f"파일을 불러올 수 없음: {path}")
        module = importlib.util.module_from_spec(mspec)
        sys.modules[name] = module
        mspec.loader.exec_module(module)
    else:
        if PROJECT_ROOT not in sys.path:
            sys.path.insert(0, PROJECT_ROOT)
        module = importlib.import_module(mod_part)
    cls = getattr(module, cls_name)
    if not (inspect.isclass(cls) and issubclass(cls, Agent)):
        raise TypeError(f"{spec} 는 Agent 를 상속한 클래스가 아닙니다")
    return cls


def discover(folder: Optional[str] = None, verbose: bool = False) -> Dict[str, Type[Agent]]:
    """bots/ 폴더의 .py 파일에서 Agent 하위 클래스(key 속성 보유)를 자동 등록."""
    global _DISCOVERY_DONE
    folder = folder or os.path.join(PROJECT_ROOT, "bots")
    if _DISCOVERY_DONE or not os.path.isdir(folder):
        return _DISCOVERED
    _DISCOVERY_DONE = True
    if PROJECT_ROOT not in sys.path:
        sys.path.insert(0, PROJECT_ROOT)
    for fn in sorted(os.listdir(folder)):
        if not fn.endswith(".py") or fn.startswith("_"):
            continue
        path = os.path.join(folder, fn)
        mod_name = "bots." + fn[:-3]
        try:
            mspec = importlib.util.spec_from_file_location(mod_name, path)
            module = importlib.util.module_from_spec(mspec)
            sys.modules[mod_name] = module
            mspec.loader.exec_module(module)
        except Exception as e:  # 사용자 코드 오류가 전체를 막지 않게
            print(f"[registry] {fn} 불러오기 실패: {type(e).__name__}: {e}")
            continue
        for _, cls in inspect.getmembers(module, inspect.isclass):
            if issubclass(cls, Agent) and cls.__module__ == module.__name__ and cls is not Agent:
                key = getattr(cls, "key", None)
                if key and key != "agent":
                    if key in BUILTIN and verbose:
                        print(f"[registry] {fn}: key '{key}' 가 내장 에이전트를 덮어씁니다")
                    _DISCOVERED[key] = cls
    return _DISCOVERED


def resolve(name: str) -> Type[Agent]:
    discover()
    if name in _DISCOVERED:
        return _DISCOVERED[name]
    if name in BUILTIN:
        return _load_path_class(BUILTIN[name])
    if ":" in name:
        return _load_path_class(name)
    raise KeyError(f"알 수 없는 에이전트 '{name}'. 사용 가능: {', '.join(available())}")


def available() -> List[str]:
    discover()
    return sorted(set(BUILTIN) | set(_DISCOVERED))


def parse_roster(spec: str) -> List[Tuple[str, int]]:
    out: List[Tuple[str, int]] = []
    for part in (spec or "").split(","):
        part = part.strip()
        if not part:
            continue
        if "=" in part:
            name, _, cnt = part.rpartition("=")
            count = int(cnt)
        else:
            name, count = part, 1
        out.append((name.strip(), max(0, count)))
    if not out:
        raise ValueError("로스터가 비어 있습니다")
    return out


def build_agents(roster: List[Tuple[str, int]], agent_kwargs: Optional[Dict[str, Dict[str, Any]]] = None
                 ) -> Tuple[List[Agent], List[str]]:
    """로스터대로 에이전트 인스턴스와 표시 이름 목록을 만든다."""
    agent_kwargs = agent_kwargs or {}
    agents: List[Agent] = []
    names: List[str] = []
    for name, count in roster:
        cls = resolve(name)
        prefix = getattr(cls, "name_prefix", None) or str(getattr(cls, "key", name)).capitalize()
        for i in range(count):
            kw = dict(agent_kwargs.get(name, {}))
            agents.append(cls(**kw))
            names.append(f"{prefix}-{i + 1}")
    return agents, names
