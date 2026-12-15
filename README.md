# 여행 의견 조율 Agent

여럿이 **여행지, 숙소, 음식점**을 함께 정하는 웹 앱입니다. 각자의 조건에 맞춰 AI 대리인들이 후보를 조사하고 토론합니다. 참여자들은 추천 이유를 보고 투표한 뒤 최종 여행 계획을 링크로 공유하거나 이미지와 PDF로 저장할 수 있습니다.

<details>
<summary>앱 화면 미리 보기</summary>

| 조건 입력 | 대리인 토론 | 여행 계획 |
| :---: | :---: | :---: |
| ![바다를 필수 조건으로 선택](docs/assets/conditions.png) | ![대리인들이 속초에 합의한 토론](docs/assets/debate.png) | ![속초 여행 계획과 저장 버튼](docs/assets/plan.png) |

</details>

## 1. Render에 배포된 웹사이트 접속

[**여행 의견 조율 Agent 웹사이트**](https://travel-agree-agent-hhrq.onrender.com)를 클릭하면 설치 없이 바로 열립니다.

## 2. 로컬에 설치하고 localhost에서 실행

### 저장소 복제

Git과 [Python 3.13.9](.python-version)를 준비한 뒤 터미널에서 다음 명령을 실행합니다.

```bash
git clone https://github.com/IISD-AI-mediator/travel-agree-agent.git
cd travel-agree-agent
```

### 가상 환경 생성과 패키지 설치

운영체제에 맞는 명령을 실행합니다. 프런트엔드는 별도 빌드가 필요 없습니다.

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
<summary>Conda로 설치하는 경우</summary>

위의 가상 환경 생성과 패키지 설치를 아래 두 명령으로 대신할 수 있습니다.

```bash
conda env create -f environment.yml
conda activate travel-agree
```

</details>

### API 키 설정

프로젝트 폴더에 `.env` 파일이 없다면 [.env.example](.env.example)을 복사해 만듭니다.

| Windows PowerShell | macOS · Linux |
| --- | --- |
| `Copy-Item .env.example .env` | `cp .env.example .env` |

`.env`를 열고 기본 설정에 필요한 키를 입력합니다.

| 환경변수 | 구분 | 용도 |
| --- | --- | --- |
| `ANTHROPIC_API_KEY` | 필수 | AI 대리인과 Claude 웹 검색에 사용합니다. 웹 검색을 사용할 수 있는 키가 필요합니다. |
| `SERPAPI_API_KEY` | 선택 | 여행 날짜에 맞춰 Google 호텔 요금을 조회합니다. 키가 없으면 웹 검색으로 숙소를 찾고 요금은 미확인으로 표시합니다. |

### 서버 실행

```bash
python -m travel_app
```

브라우저에서 [**http://localhost:8000**](http://localhost:8000)을 엽니다. 서버를 종료하려면 터미널에서 `Ctrl+C`를 누릅니다.

> 같은 Wi-Fi에 연결된 다른 기기를 초대하려면 터미널에 표시된 네트워크 주소로 접속한 뒤 초대 링크를 복사하세요. 내 컴퓨터에서만 접속하려면 실행 전에 `.env`에 `HOST=127.0.0.1`을 설정하세요.
