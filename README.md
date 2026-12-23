# AI Shooter Fight

탑다운 2D 배틀로얄 **AI 대전 시뮬레이터**입니다. 여러 AI가 무작위로 만들어진 맵에 떨어져 아이템을 줍고, 싸우고, 줄어드는 자기장을 피해 마지막 1인이 될 때까지 겨룹니다. 사람은 신처럼 위에서 내려다보며 순위, 전황, AI별 소지품과 '생각'을 봅니다.

- 맵: 판마다 절차적으로 생성 (집·벙커·나무·바위·덤불·상자). 같은 시드면 같은 맵.
- 아이템: 무기 6종, 탄약 3종, 치료/부스트 4종, 방어구, 배낭, 스코프. 건물 안일수록 좋고, 벙커가 최고.
- 전장의 안개: 원형 시야 안의 적만 보임. 벽은 시야를 가리고, 덤불 속 적은 4m 안에서만 보임.
  - 총에 맞거나 총알이 스치면 쏜 위치를, 총성이 들리면 대략적인 위치를 알 수 있음.
- 스코프: 시야 반경은 1×(24m) → 2×(32m) → 4×(44m) → 8×(60m). 맵에서 주워야만 넓어짐.
- 사격 감속: 쏘는 동안과 쏜 직후에는 느려지고, 움직이면서 쏘면 탄이 퍼짐.
  - 그래서 언제 쏘고 언제 피할지가 전투의 핵심입니다.
- AI 모듈화: 규칙 기반 알고리즘, 신경망, LLM(Claude), 외부 프로그램(HTTP) 무엇이든 같은 인터페이스로 꽂을 수 있음.

순수 파이썬 표준 라이브러리만으로 돌아갑니다 (Python 3.9 이상). 설치할 것이 없습니다.

---

## 빠른 시작

```bash
python3 run.py                       # 기본 20명(봇 5종 × 4) 대전 + 관전 화면이 브라우저로 열림
python3 run.py --roster hunter=6,looter=6,sniper=4,mybot=4      # 참가자 구성 바꾸기
python3 run.py --headless --games 50                            # 화면 없이 50판 → AI 종류별 전적 표
python3 run.py --list                                           # 쓸 수 있는 AI 목록
```

관전 화면은 `http://127.0.0.1:8765/`에서 열립니다. 판이 끝나면 8초 뒤 새 맵에서 다음 판이 자동으로 시작되고, 오른쪽 아래 '누적 전적'에 AI 종류별 성적이 쌓입니다.

### 관전 화면 조작

| 조작 | 기능 |
|---|---|
| 마우스 휠 / 드래그 | 확대·축소 / 이동 |
| 클릭 (맵 또는 순위표) | AI 선택: 상세 패널에 무기, 탄약, 소모품, 장비, 통계, 현재 의도, AI 내부 상태 표시 |
| 더블클릭, `F` | 선택한 AI 따라가기 |
| `P` | 선택한 AI의 시점: 그 AI가 실제로 보는 것만 표시 (전장의 안개) |
| `V` / `I` | 모든 AI의 시야 원 / 의도 문구 표시 |
| `Space` / `.` | 일시정지 / 한 단계씩 진행 |
| `1`~`6` | 배속 0.5×, 1×, 2×, 4×, 8×, 최대 |
| `N` / `0` / `Esc` | 새 맵 / 맵 전체 보기 / 선택 해제 |

---

## 게임 규칙 요약

수치는 모두 [arena/config.py](arena/config.py)에 있고, 그 파일만 고치면 밸런스가 바뀝니다. 단위는 m(플레이어 반지름 1m), 초이며 기본 이동속도는 7m/s입니다.

| 무기 | 탄 | 피해 | 발사 간격 | 탄창 | 재장전 | 사거리 | 사격 중 이동속도 |
|---|---|---|---|---|---|---|---|
| 주먹 | - | 12 | 0.45s | - | - | 근접 | ×0.9 |
| 권총 | 경탄 | 15 | 0.26s | 15 | 1.4s | 50 | ×0.9 |
| SMG | 경탄 | 10 | 0.075s | 30 | 1.9s | 40 | ×0.85 |
| 샷건 | 산탄 | 9×8발 | 0.85s | 5 | 2.8s | 24 | ×0.7 |
| 돌격소총 | 중탄 | 14 | 0.11s | 30 | 2.3s | 70 | ×0.75 |
| LMG | 중탄 | 13 | 0.095s | 75 | 4.5s | 60 | ×0.55 |
| 저격총 | 중탄 | 70 | 1.5s | 5 | 3.2s | 140 | ×0.4 |

- **방어구**: 조끼는 몸통 피해를, 헬멧은 헤드샷 피해를 Lv1/2/3에 따라 25/38/50% 줄입니다. 헤드샷은 15% 확률로 나며 피해가 ×1.5입니다.
- **치료** (사용 중에는 이동속도가 절반)
  - 붕대: 3초, +15 HP. HP 75까지만 회복됩니다.
  - 구급상자: 6초, HP 100까지 회복합니다.
- **부스트**: 음료 +25, 알약 +50. 부스트가 남아 있는 동안 초당 1 HP씩 회복하고, 50 이상이면 이동속도가 +8% 됩니다.
- **배낭**: 레벨이 오를수록 탄약과 소모품을 더 많이 들 수 있습니다.
- **상자**: 주먹으로 부수면 아이템이 나옵니다.
- **처치**: 죽은 플레이어는 가진 것을 모두 떨어뜨립니다.
- **자기장**: 6단계에 걸쳐 줄어듭니다. 구역 밖에서는 단계별로 초당 1, 2, 4, 7, 10, 15의 피해를 입습니다.
- **소리**: 총성은 무기별 반경(42~80m) 안의 모두에게 대략적인 위치로 들립니다. 쏘면 위치가 드러납니다.
- **승리**: 마지막 생존자가 이깁니다. 시간 제한(기본 420초)에 걸리면 남은 HP가 많은 순으로 순위를 매깁니다.

이 규칙들이 만드는 전략적 긴장:

- **루팅 vs 노출**: 좋은 아이템은 건물과 벙커에 몰려 있습니다. 그곳은 사람도 몰리고, 시야가 막혀 기습당하기 쉽습니다.
- **교전 vs 소모**: 싸울 때마다 탄약과 치료템이 줄고, 총성 때문에 제3자가 몰려옵니다.
- **사격 vs 회피**: 서서 쏘면 정확하지만 느려져서 맞기 쉽습니다. 버스트 사이에 옆으로 움직이는 리듬이 중요합니다.
- **정보전**: 덤불에 숨으면 안 보이지만, 쏘는 순간 위치가 드러납니다.
- **자기장**: 늦게 움직이면 밖에서 녹고, 일찍 움직이면 루팅을 못 합니다.

---

## 들어 있는 AI

| 로스터 이름 | 종류 | 설명 |
|---|---|---|
| `hunter` | 규칙 기반 | 공격적. 총성을 추적해 사냥 |
| `looter` | 규칙 기반 | 루팅 욕심, 신중함 |
| `camper` | 규칙 기반 | 덤불 매복, 자기장 안쪽 선점 |
| `sniper` | 규칙 기반 | 원거리, 저격총과 고배율 스코프 선호 |
| `balanced` | 규칙 기반 | 중간 |
| `neural` | 신경망 | MLP 정책. `models/neural_es.json` 가중치 사용 |
| `llm` | Claude | 몇 초마다 상황을 읽고 전략 명령을 내리는 지휘관 + 자동조종 |
| `remote` | 외부 프로그램 | HTTP로 조종받는 빈 슬롯 |
| `mybot` | 예제 | [bots/example_bot.py](bots/example_bot.py) 템플릿 |
| `random`, `idle` | 테스트용 | |

규칙 기반 봇 5종은 하나의 전술 엔진([arena/agents/tactical.py](arena/agents/tactical.py))을 성격 수치만 바꿔서 씁니다. 수치는 공격성, 루팅 욕심, 신중함, 덤불 선호, 버스트 길이, 조준·회피 실력, 선호 거리입니다. 이 엔진이 하는 일은 다음과 같습니다.

- 판단 (0.2초마다): 교전 / 도주 / 회피 / 소리 추적 / 자기장 이동 / 치료 / 루팅 / 상자 / 매복 / 탐색 중에서 고릅니다.
- 실행:
  - A* 길찾기
  - 리드샷 조준 (실력에 따른 오차 포함)
  - 버스트와 무빙의 리듬
  - 총알 회피 반사신경
  - 엄폐물 찾기

---

## 나만의 AI 만들기

`bots/` 폴더에 파일 하나를 넣으면 자동으로 등록됩니다.

```python
# bots/my_ai.py
from arena import Action, Agent
from arena import toolkit as T

class MyAI(Agent):
    key = "myai"            # --roster myai=4
    label = "MY"            # 화면에서 원 안에 표시되는 글자
    think_every = 2         # 2틱(15Hz)마다 act() 호출

    def on_game_start(self, info):          # 판 시작: 맵 지형, 규칙, 내 id
        self.navi = T.Navigator(T.get_nav(info))

    def act(self, obs):                     # 내 시야에 보이는 것만 들어 있는 관측 → 행동
        me = obs.me
        if obs.players:                     # 적이 보이면 쏜다
            t = min(obs.players, key=lambda p: p.dist)
            return Action(aim=T.lead_angle(me.x, me.y, t.x, t.y, t.vx, t.vy, 90), fire=True,
                          intent=f"{t.name} 사격")
        if obs.items:                       # 아니면 가장 가까운 아이템으로
            it = obs.items[0]
            return Action(move=self.navi.steer(me.x, me.y, it.x, it.y, obs.time), intent="루팅")
        return Action(move=(1, 0))
```

```bash
python3 run.py --roster myai=4,hunter=4,looter=4,balanced=4
python3 run.py --headless --games 100 --roster myai=5,balanced=5,hunter=5,looter=5   # 성능 비교
```

`bots/` 밖에 있는 파일도 `--roster 경로/파일.py:클래스=2` 또는 `--roster 패키지.모듈:클래스=2` 형식으로 쓸 수 있습니다. 더 자세한 예제는 [bots/example_bot.py](bots/example_bot.py)를 보세요.

### 수명주기

```
on_game_start(info)  →  [ prepare(obs) → act(obs) ] × N  →  on_game_end(result)
```

- `act(obs) -> Action`: 반드시 구현해야 합니다. `think_every` 틱마다 불리고, 그 사이에는 직전 행동이 유지됩니다.
- `prepare(obs)`: 선택. 모든 에이전트의 `act()`보다 먼저 불립니다. 느린 에이전트가 여기서 비동기 작업을 시작하면 됩니다.
- `ready()`: 선택. `--lockstep` 모드에서 False를 돌려주면 게임 시간이 멈추고 기다립니다.
- `debug_lines()`: 선택. 관전 화면 상세 패널의 'AI 내부 상태'에 표시할 문자열 목록입니다.
- 에이전트 코드에서 예외가 나도 게임은 멈추지 않습니다. 오류는 상세 패널에 빨간색으로 표시됩니다.

### Action (행동)

| 필드 | 뜻 |
|---|---|
| `move=(x, y)` | 이동 방향 벡터. 길이 1이 최고속도 (0.5면 절반 속도) |
| `aim=라디안` | 조준 각도 (0 = +x 오른쪽, π/2 = +y 아래). None이면 이동 방향을 봄 |
| `fire=True` | 방아쇠. 누르고 있으면 연사하며, 쏘는 동안 느려짐 |
| `reload=True` | 재장전 |
| `switch=0/1/2` | 총 슬롯 0, 1, 주먹(2)으로 교체 |
| `use="bandage"/"medkit"/"soda"/"pills"` | 소모품 사용 (채널링) |
| `pickup=True` | 발밑의 총을 들고 있는 총과 교체. 빈 슬롯이면 자동으로 주워짐 |
| `intent="문구"` | 관전 화면에 표시할 현재 의도 |

탄약, 치료템, 방어구, 스코프, 배낭은 밟으면 자동으로 주워집니다. 더 좋은 장비는 알아서 갈아 끼웁니다.

### Observation (관측): 내 시야 안의 것만

- `obs.me`: 위치, 속도, HP, 부스트, 시야 반경, 스코프, 방어구, 배낭, 무기 슬롯 3개(탄창, 예비탄), 탄약, 소모품, 소지 한도, 재장전/사용 중 상태, 사격 감속 여부, 현재 최고속도, 덤불 안인지, 킬, 딜량
- `obs.players`: 보이는 적의 위치, 속도, 거리, 든 무기, 방어구, 사격/재장전/치료 중인지, 덤불 안인지. 적의 HP는 보이지 않습니다.
- `obs.items`, `obs.crates`, `obs.bullets`: 보이는 아이템, 상자, 총알 (내 총알 제외)
- `obs.zone`: 현재 구역과 다음 구역의 중심과 반경, 단계, 수축 중인지, 남은 시간, 초당 피해, 경계까지 거리
- `obs.events`: 지난 관측 이후 일어난 일
  - `hit_taken`: 피해량, **쏜 위치**, 무기, 헤드샷 여부
  - `near_miss`: 총알이 스쳐감 → **쏜 위치**
  - `sound`: 총성이나 타격음. **대략적인 위치**(거리에 비례한 오차), 방향, 거리
  - `hit_dealt`, `kill`, `pickup`, `crate_broken`, `used`
- `info`(GameInfo): 맵 크기, 정적 지형(벽, 바위, 나무, 덤불, 상자의 초기 위치), 건물과 문, 무기표, 아이템표, 규칙, 자기장 단계

### 도구 상자 ([arena/toolkit.py](arena/toolkit.py), 선택 사항)

| 도구 | 하는 일 |
|---|---|
| `NavGrid`, `Navigator` | 장애물을 피해 목표까지 가는 A* 길찾기와 경로 추종 (끼임 탈출 포함) |
| `lead_angle` | 움직이는 적을 맞히는 예측 조준각 |
| `incoming_bullets`, `dodge_vector` | 나를 맞힐 총알을 감지하고 회피 방향을 계산 |
| `item_value` | 내 인벤토리 기준으로 아이템의 가치를 평가 |
| `best_slot_for` | 거리별로 가장 좋은 무기 슬롯 |
| `zone_plan` | 자기장 안전지점과 긴급도 |

---

## 신경망 AI

```bash
python3 run.py --roster neural=4,hunter=4,looter=4,balanced=4                 # 기본 가중치 사용
python3 run.py --roster neural=4,balanced=4 --neural-weights models/my.json   # 다른 가중치 사용
```

- **입력 107개**: [arena/features.py](arena/features.py)의 `FeatureSpace.encode`가 만듭니다.
  - 나의 상태, 자기장, 가까운 적 3명, 가치 높은 아이템 3개, 날아오는 총알 2발
  - 12방향 라이다 (장애물까지 거리)
  - 마지막 피격 방향, 마지막 총성 방향
- **출력 12개**: `FeatureSpace.decode`가 행동으로 바꿉니다.
  - 이동 벡터, 사격 여부, 조준할 적 선택, 조준 미세조정, 재장전, 치료, 무기 교체
  - '루팅 드라이브'와 '자기장 드라이브': 길찾기 보조를 켭니다.
  - 조준 자체는 선택한 적을 향한 리드샷으로 보조합니다.
  - 완전한 end-to-end 조준을 원하면 이 파일을 고치면 됩니다. 그때는 `FEATURE_VERSION`도 올리세요.
- **신경망**: [arena/agents/neural.py](arena/agents/neural.py)의 `MLP`입니다. 은닉층은 tanh, 출력층은 선형입니다. numpy가 있으면 numpy로, 없으면 순수 파이썬으로 계산합니다.
- **가중치 파일 (JSON)**:

  ```json
  {"format": "arena-mlp", "feature_version": 1, "sizes": [107, 32, 32, 12], "W": [...], "b": [...]}
  ```

  - `W[i]`는 i번째 층의 out×in 행렬입니다. PyTorch `nn.Linear.weight`와 모양이 같습니다.

### 학습 방법 1: 진화 전략 (외부 라이브러리 불필요)

```bash
python3 train/train_es.py --generations 200 --pop 24 --games 3      # → models/neural_es.json
python3 train/train_es.py --generations 100 --resume                 # 이어서 학습
```

한 세대는 다음 세 단계로 진행됩니다.

1. 현재 가중치 주변에 노이즈를 대칭으로 뿌려 후보들을 만듭니다.
2. 모든 후보를 같은 맵들에서 봇들과 싸우게 하고 점수를 매깁니다. 점수는 순위, 킬, 딜량, 생존시간으로 계산합니다.
3. 점수 순위로 가중치를 갱신합니다. 갱신에는 Adam을 쓰고, 판은 CPU 코어 수만큼 병렬로 돌립니다.

함께 들어 있는 `models/neural_es.json`은 이 학습기로 120세대(약 30분) 학습한 시작점입니다. 같은 24개 맵에서 학습 전(무작위 가중치)과 비교한 결과는 아래와 같습니다.

| 상대 | | 평균 순위 | 킬 | 딜량 | 주운 아이템 |
|---|---|---|---|---|---|
| 봇 6명 (8명 판, 학습 조건) | 학습 전 → 후 | 6.1 → 5.3 | 0 → 0.42 | 0 → 90 | 0.7 → 13 |
| 봇 18명 (20명 판) | 학습 전 → 후 | 12.7 → 12.3 | 0 → 0.52 | 0 → 85 | 0.2 → 12 |

루팅하고 싸우는 법은 배웠지만, 아직 규칙 기반 봇보다 약합니다. 세대 수, 후보 수, 판 수를 늘리고 `--opponents`로 상대를 바꿔 가며 키워 보세요.

### 학습 방법 2: 강화학습 (PyTorch, Stable-Baselines3 등)

[arena/env.py](arena/env.py)의 `ArenaEnv`는 Gym 스타일 환경입니다 (`reset()`, `step()`). gymnasium과 numpy가 설치되어 있으면 `gymnasium.Env`로 동작합니다.

```python
from arena.env import ArenaEnv
env = ArenaEnv(opponents="hunter=3,looter=3,balanced=3", max_time=180)
obs, info = env.reset(seed=1)                 # obs: 길이 107
obs, reward, terminated, truncated, info = env.step(action)   # action: 길이 12, -1~1
```

- 학습자는 0번 플레이어입니다.
- 한 step은 3틱(0.1초)입니다.
- 기본 보상: 딜 +0.01/HP, 피격 −0.01/HP, 킬 +1, 아이템 +0.05, 자기장 밖 페널티, 최종 순위 보너스(1등 +2).
- `reward_fn`으로 보상을 바꿀 수 있습니다.

PyTorch로 학습한 정책을 위 JSON 형식으로 저장하면 그대로 `neural` 에이전트로 출전합니다. 아래 예시는 이 컴퓨터에 torch와 SB3가 없어 실행해 보지는 못했습니다.

```python
# pip install gymnasium numpy torch stable-baselines3
from stable_baselines3 import PPO
from arena.env import ArenaEnv
model = PPO("MlpPolicy", ArenaEnv(), verbose=1)
model.learn(total_timesteps=500_000)

# 직접 만든 torch 정책(nn.Linear + nn.Tanh) 내보내기
import json, torch.nn as nn
layers = [m for m in policy if isinstance(m, nn.Linear)]
json.dump({"format": "arena-mlp", "feature_version": 1,
           "sizes": [layers[0].in_features] + [l.out_features for l in layers],
           "W": [l.weight.tolist() for l in layers], "b": [l.bias.tolist() for l in layers]},
          open("models/my_policy.json", "w"))
```

---

## 상용 AI(LLM)를 API로 연결하기

**됩니다.** 다만 LLM은 한 번 답하는 데 수 초가 걸려서, 30Hz로 조이스틱을 직접 잡게 하면 게임이 되지 않습니다. 그래서 세 가지 방법을 넣어 두었습니다.

### 방법 1: 내장 Claude 지휘관 (`--roster llm=1`)

```
[Claude]   몇 초마다, 그리고 중요한 순간(새 적 발견, 피격, 목표 사망)마다
           텍스트 '상황 보고서'를 읽고 JSON 전략 명령을 내림
              goal  : loot / explore / attack / retreat / hide / heal / zone / move_to / hold / auto
              stance: aggressive / balanced / cautious,   target_id, x, y
              thought(관전자에게 보이는 한 줄 생각), memo(다음 판단 때 돌려받는 자기 메모)
[자동조종]  전술 봇 엔진이 그 명령을 실시간으로 수행 (길찾기, 리드샷, 무빙, 회피, 재장전)
```

- 상황 보고서에는 내 상태, 자기장, 보이는 적, 최근에 본 적, 피격·총성 기록, 알고 있는 아이템, 안 가 본 건물이 들어갑니다. 보이지 않는 정보는 넣지 않으므로 전장의 안개 규칙이 그대로 지켜집니다.
- 생각하는 동안에도 게임과 자동조종은 계속 돌아갑니다. `--lockstep`으로 실행하면 Claude가 답할 때까지 게임 시간이 멈춥니다. 느린 AI와 빠른 봇을 공정하게 비교할 때 쓰세요.
  - `--headless`로 Claude를 평가할 때는 꼭 `--lockstep`을 함께 쓰세요. 그렇지 않으면 게임이 최대 속도로 끝나 버려서 Claude가 거의 개입하지 못합니다.
- 관전 화면에서 Claude 플레이어를 클릭하면 'AI 내부 상태'가 보입니다. 현재 명령, 생각, 메모, 호출 수, 평균 응답시간, 토큰 사용량이 표시됩니다.

설치와 인증:

```bash
pip install anthropic                 # Python 3.10 이상 권장 (아래 참고)
ant auth login                        # 또는 ANTHROPIC_API_KEY 환경변수 설정
python3 run.py --roster llm=1,hunter=5,looter=5,balanced=5 --lockstep
```

- `ant`는 Anthropic CLI입니다. macOS에서는 `brew install anthropics/tap/ant`로 설치합니다.
  - `ant auth login`을 실행하면 브라우저에서 Claude Console 계정으로 로그인합니다. API 키를 만들 필요가 없습니다.
  - 사용 요금은 그 Console 조직에 청구됩니다. claude.ai 구독과는 별개입니다.
  - 키를 쓰려면 Console에서 API 키를 만들어 `export ANTHROPIC_API_KEY=...`로 설정하세요.
- anthropic SDK 1.x는 Python 3.10 이상이 필요합니다. Python 3.9에서는 pip이 마지막 0.x 버전을 설치합니다.
  - 이 코드는 0.x에서도 동작하도록 만들었습니다.
  - 다만 0.x가 `ant auth login` 로그인을 못 읽을 수 있으니, 그럴 때는 `ANTHROPIC_API_KEY`를 쓰세요.
- 인증이나 패키지가 없으면 자동조종만으로 플레이하고, 상세 패널에 이유를 표시합니다.
- `--llm-mock`을 붙이면 API 없이 가짜 두뇌로 배관만 시험할 수 있습니다.

옵션:

| 옵션 | 설명 |
|---|---|
| `--llm-model` | 기본 `claude-opus-5-5`. 예: `claude-sonnet-5-5`, `claude-haiku-5-5` |
| `--llm-effort` | 사고 노력. 기본 `low` (빠르고 저렴). `medium`, `high`, `xhigh`, `max`로 올리면 신중해지지만 느려지고 비싸짐 |
| `--llm-interval` | 정기 판단 주기 (게임 초, 기본 3) |

- **비용 감각** (모델 가격표 기준 대략치): Opus 5.5는 입력 100만 토큰당 4달러, 출력 100만 토큰당 20달러입니다.
  - 한 번 판단할 때 입력 약 2천 토큰과 출력 수백 토큰을 씁니다. 한 판에 수십~100회 판단하면 LLM 플레이어 1명당 판당 1~2달러 정도입니다.
  - 정확한 사용량은 상세 패널의 토큰 수로 확인하세요.
  - Haiku 5.5는 이보다 수십 배 싸지만 덜 똑똑합니다.
- **요청 방식**:
  - 매 요청이 독립된 한 턴입니다. 규칙 설명, 상황 보고서, 자기 메모만 보냅니다. 그래서 대화가 길어져도 비용이 늘지 않습니다.
  - 규칙과 맵 설명 부분에는 프롬프트 캐시 표시를 해 두었습니다.
  - 응답 형식은 JSON 스키마 구조화 출력으로 고정됩니다.
  - 안전 분류기가 요청을 거절하면 서버가 권장 모델로 다시 시도하는 **서버 측 폴백**(`fallbacks="default"`)이 켜져 있습니다. 폴백을 지원하지 않는 Haiku 계열 모델에서는 자동으로 빠집니다.

### 방법 2: HTTP 원격 조종 (`--roster remote=1`): 아무 언어, 아무 AI 서비스

```bash
python3 run.py --roster remote=1,hunter=5,looter=5,balanced=5 --lockstep
python3 examples/remote_client.py            # 다른 터미널에서
```

| 요청 | 설명 |
|---|---|
| `GET /api/remote` | 원격 슬롯 목록 |
| `GET /api/remote/<id>/info` | 맵 지형, 규칙, 무기표 (GameInfo JSON) |
| `GET /api/remote/<id>/obs?since=N&wait=5` | seq가 N보다 큰 새 관측이 올 때까지 기다렸다가 반환 (롱폴링) |
| `POST /api/remote/<id>/action` | `{"move":[x,y], "aim":rad, "fire":true, ..., "intent":"...", "seq":N}` |

- 관측은 10Hz로 갱신됩니다. 보낸 행동은 다음 행동을 보낼 때까지 유지됩니다.
- `--lockstep`이면 원격 클라이언트가 답할 때까지 게임 시간이 멈춥니다. 최대 10초를 기다립니다.
- JavaScript, Go 등 어떤 언어로든 클라이언트를 만들 수 있습니다. 다른 회사의 LLM API를 부르는 프로그램도 이 HTTP API로 그대로 붙일 수 있습니다.
- 서버는 기본적으로 내 컴퓨터(127.0.0.1)에서만 접속을 받습니다. 다른 컴퓨터에서 붙이려면 `--host 0.0.0.0`을 쓰세요. 이 API에는 인증이 없으니 신뢰할 수 있는 네트워크에서만 쓰세요.

### 방법 3: 직접 만들기

`Agent`를 상속해 `prepare()`에서 비동기 요청을 시작하고, `act()`에서 결과를 적용하면 됩니다. `ready()`로 lockstep을 지원할 수 있습니다. [arena/agents/llm.py](arena/agents/llm.py)가 그 예시입니다.

더 확장한다면 이런 방향이 있습니다.

- 관전 화면 캡처 이미지를 비전 입력으로 주기
- 게임 조작을 MCP 도구로 노출해 Claude Desktop이나 Claude Code 같은 에이전트가 직접 플레이하게 하기
- 여러 LLM을 한 판에 넣어 서로 싸우게 하기 (예: `--roster llm=4,hunter=8`)
  - 모델이 다른 Claude끼리 붙이려면 `bots/`에 `LLMAgent`를 상속하고 모델만 바꾼 클래스를 만드세요.

    ```python
    # bots/haiku_commander.py  →  --roster llm=2,llm_haiku=2,hunter=8
    from arena.agents.llm import LLMAgent

    class HaikuCommander(LLMAgent):
        key, label, name_prefix = "llm_haiku", "HK", "Haiku"

        def __init__(self, **kw):
            kw.setdefault("model", "claude-haiku-5-5")
            super().__init__(**kw)
    ```

---

## 헤드리스 리그와 전적

```bash
python3 run.py --headless --games 100 --workers 8 --roster hunter=4,looter=4,camper=4,sniper=4,balanced=4
```

판을 CPU 코어 수만큼 병렬로 돌린 뒤 AI 종류별로 다음 항목을 표로 출력합니다.

- 우승 수, 봇당 우승률, Top3 비율
- 평균 순위, 평균 킬, 평균 딜량, 평균 생존시간

판 하나에 몇 초 정도 걸립니다 (20명 기준, CPU 성능에 따라 다름).

## 실행 옵션 (run.py)

| 옵션 | 기본값 | 설명 |
|---|---|---|
| `--roster` | `hunter=4,looter=4,camper=4,balanced=4,sniper=4` | 참가자 구성 |
| `--seed` | 무작위 | 맵 시드 |
| `--map-size` | 인원수로 자동 | 맵 한 변 길이 (m) |
| `--max-time` | 420 | 한 판 최대 시간 (초) |
| `--no-occlusion` | | 벽이 시야를 가리지 않게 |
| `--lockstep` | | 느린 에이전트(LLM, 원격)가 답할 때까지 게임 시간을 멈춤 |
| `--host`, `--port` | 127.0.0.1, 8765 | 관전 서버 주소 |
| `--speed` | 1 | 시작 배속 (0 = 최대) |
| `--no-browser`, `--no-auto-restart` | | 브라우저 자동 열기 끄기, 다음 판 자동 시작 끄기 |
| `--headless`, `--games`, `--workers` | | 화면 없이 여러 판 |
| `--llm-model`, `--llm-effort`, `--llm-interval`, `--llm-mock` | | LLM 에이전트 옵션 |
| `--neural-weights` | `models/neural_es.json` | 신경망 가중치 파일 |

## 파일 구조

```
run.py                      실행기 (관전 서버 / 헤드리스 리그)
arena/
  config.py                 규칙과 밸런스 수치 (무기, 아이템, 자기장, 시야, 루팅 표)
  mapgen.py                 절차적 맵 생성 (집, 벙커, 나무, 바위, 덤불, 상자, 루팅 배치)
  engine.py                 시뮬레이션 (30Hz 고정 틱, 탄도, 충돌, 시야, 소리, 자기장)
  api.py                    AI가 보는 공개 API (Agent, Action, Observation, GameInfo)
  toolkit.py                AI 작성 도구 (길찾기, 리드샷, 탄 회피, 아이템 평가, 자기장 계획)
  features.py               신경망용 관측 인코더와 행동 디코더
  env.py                    강화학습용 Gym 스타일 환경
  registry.py               에이전트 등록과 로스터 파싱 (bots/ 자동 발견)
  match.py                  헤드리스 리그와 전적 통계
  server.py                 관전 서버 (SSE 스트리밍)와 원격 조종 HTTP API
  agents/
    tactical.py             규칙 기반 전술 봇 5종
    llm.py                  Claude 지휘관
    neural.py               신경망 에이전트
    remote.py               HTTP 원격 조종 슬롯
    basic.py                random, idle
bots/example_bot.py         나만의 AI 템플릿 (자동 등록)
train/train_es.py           진화 전략 학습기
examples/remote_client.py   원격 조종 클라이언트 예제
models/neural_es.json       학습된 기본 신경망 가중치
viewer/                     관전 화면 (HTML, CSS, JavaScript)
```

## 선택 패키지

필수 패키지는 없습니다. 아래는 필요한 기능을 쓸 때만 설치하세요.

| 패키지 | 용도 |
|---|---|
| `anthropic` | Claude 지휘관 (`llm`) |
| `numpy` | 신경망 계산 가속 |
| `gymnasium`, `torch`, `stable-baselines3` | 강화학습 |
