# 여행 의견 조율 Agent

여럿이 **여행지, 숙소, 음식점**을 순서대로 정하는 웹 앱입니다. 각자 원하는 조건을 입력하면 AI 대리인들이 후보를 조사하고 토론합니다. 참여자들은 추천 이유를 보고 투표한 뒤 완성된 계획을 링크로 공유하거나 이미지와 PDF로 저장할 수 있습니다.

## 1. Render에서 바로 열기

[여행 의견 조율 Agent 웹사이트](https://travel-agree-agent-hhrq.onrender.com)를 클릭하면 바로 열립니다.

## 2. 로컬에서 설치하고 실행하기

### 설치

Git과 [Python 3.13.9](.python-version)를 준비하세요. 프런트엔드는 별도 빌드가 필요 없습니다.

```bash
git clone https://github.com/IISD-AI-mediator/travel-agree-agent.git
cd travel-agree-agent
```

운영체제에 맞게 가상 환경을 만들고 의존성을 설치합니다.

**Windows PowerShell**

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

**macOS · Linux**

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

<details>
<summary>Conda를 사용하는 경우</summary>

위의 가상 환경 생성과 의존성 설치를 아래 두 명령으로 대신할 수 있습니다.

```bash
conda env create -f environment.yml
conda activate travel-agree
```

</details>

### 실행

**API 키 없이 체험하기**

```bash
python scripts/mock_server.py
```

[http://127.0.0.1:8000](http://127.0.0.1:8000)에서 모의 AI와 예시 장소로 전체 흐름을 체험할 수 있습니다. 방장 포함 **최소 2명**이 필요합니다. 혼자라면 브라우저 탭 두 개로 진행하세요.

<details>
<summary>탭 두 개로 테스트하는 방법과 화면 예시</summary>

1. 여행 이름과 날짜, 음식점 수(1~3곳)를 정하고 **링크 생성하기**를 누릅니다.
2. 초대 링크를 복사한 뒤 원래 탭에서 **내 의견 남기기**를 눌러 입장합니다. 새 탭에 링크를 붙여 넣고 다른 별명으로 입장합니다.
3. 두 탭에서 **간단 질문형**으로 조건을 제출하고 대리인을 설정합니다. 방장 탭에서 **입장 마감하기**를 누르면 조사가 시작됩니다.
4. 토론이 끝나면 각 탭에서 후보마다 승인 또는 거부를 선택해 보냅니다. 두 명이 참여한 방에서는 둘 다 승인한 후보만 확정됩니다.

| 조건 입력 | 대리인 토론 | 여행 계획 |
| :---: | :---: | :---: |
| ![바다를 필수 조건으로 선택](docs/assets/conditions.png) | ![대리인들이 속초에 합의한 토론](docs/assets/debate.png) | ![속초 여행 계획과 저장 버튼](docs/assets/plan.png) |

</details>

**실제 AI와 장소 검색 사용하기**

모의 서버가 실행 중이면 `Ctrl+C`로 종료합니다. 저장소 루트에 `.env`가 없다면 [.env.example](.env.example)을 `.env`로 복사합니다.

| Windows PowerShell | macOS · Linux |
| --- | --- |
| `Copy-Item .env.example .env` | `cp .env.example .env` |

기본 설정에서는 `.env`에 아래 키를 입력하고 저장합니다. 같은 이름의 환경변수가 있으면 그 값이 우선합니다.

| 환경변수 | 용도 |
| --- | --- |
| `ANTHROPIC_API_KEY` | **필수** · 기본 AI 대리인과 Claude 웹 검색에 사용합니다. 웹 검색을 사용할 수 있는 키를 입력하세요. |
| `SERPAPI_API_KEY` | **선택** · 여행 날짜를 기준으로 Google 호텔 요금을 조회합니다. 키가 없으면 웹 검색으로 숙소를 찾고 요금은 미확인으로 표시합니다. |

```bash
python -m travel_app
```

- **내 컴퓨터**에서 [http://localhost:8000](http://localhost:8000)을 엽니다. 이 기기에서만 접속하려면 실행 전에 `.env`에 `HOST=127.0.0.1`을 설정합니다.
- **같은 Wi-Fi의 다른 기기**를 초대하려면 터미널에 표시된 네트워크 주소로 접속한 뒤 초대 링크를 복사하세요.

> 실제 실행 시 조건과 대화가 AI 제공사에 전송되며 API 사용료가 발생할 수 있습니다. 방 링크를 아는 사람은 별명, 제출한 조건과 토론을 볼 수 있으니 공유 범위에 유의하세요.

<details>
<summary>로컬 서버 상태 확인과 테스트</summary>

- [`/healthz`](http://localhost:8000/healthz)에서 서버와 DB 연결을, [`/api/status`](http://localhost:8000/api/status)에서 방 생성에 필요한 설정(`ready`)을 확인합니다.
- `python -m unittest discover -s tests -v`로 API 키 없이 회귀 테스트를 실행합니다.
- `python scripts/check_live_providers.py`는 실제 외부 서비스를 호출하므로 API 사용료가 발생할 수 있습니다.

</details>

---

[최신 릴리즈](https://github.com/IISD-AI-mediator/travel-agree-agent/releases/latest) · [화면 흐름](docs/design/travel-flow.md) · [구현과 조율 규칙](docs/design/travel-implementation.md) · [HTTP API](docs/api/travel.md) · [검증 방법](docs/test/verification.md)
