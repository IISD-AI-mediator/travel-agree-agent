# 여행 의견 조율 Agent

여럿이 함께 가는 여행을 정해 주는 웹 앱입니다. 여행지 → 숙소 → 음식점을 순서대로, 참여자마다 붙는 대리인 Agent(AI)가 실제 장소 데이터를 놓고 단체 대화방에서 대신 말싸움을 하고, 심판 Agent가 후보 세 곳과 근거를 내면 참여자가 승인 또는 거부를 누릅니다.

한 항목의 흐름은 [LangGraph 설계](docs/langraph/README.md)를 그대로 따릅니다.

```
조건 입력 → 대리인별 조사 → 토론 → 심판 → 승인 / 거부 ─ 50% 초과 승인 → 확정, 다음 항목
(한 화면)   (과정 공개)   (끼어들기 가능)              └ 그 외 → 돌아보기 → 다시 계획 (최대 3번)
```

여행지의 위치와 경계는 OpenStreetMap, 숙소와 숙박 요금은 Google 호텔(SerpApi), 음식점은 Claude 웹 검색, 환율은 ExchangeRate-API에서 가져옵니다.

## 실행

Python 3.13 기준입니다 (3.12 · 3.14에서도 테스트했습니다).

1. Python 환경을 만들고 의존성을 설치합니다.
   ```powershell
   conda env create -f environment.yml
   conda activate travel-agree
   ```
   conda를 쓰지 않으면 `python -m venv .venv` 로 가상 환경을 만들고 켠 뒤 `pip install -r requirements.txt` 를 실행합니다.
2. `.env.example`을 `.env`로 복사하고 키를 채웁니다. 환경변수에 같은 이름이 있으면 그 값이 우선합니다.
   - Claude Console에서 발급받은 `ANTHROPIC_API_KEY`로 모든 에이전트와 장소 검색을 실행합니다. 기본 모델은 Claude Opus 5.5입니다.
   - 조직 관리자가 웹 검색을 꺼 둔 경우 Claude Console에서 Web Search를 켭니다.
   - 숙소 키(선택이지만 강력 권장): `SERPAPI_API_KEY` — [SerpApi](https://serpapi.com)에 가입하면 받는 키. 무료 요금제는 한 달 250회 조회. 숙소 후보와 숙박 요금을 여기서 받습니다
3. 연결을 점검합니다. 실제 API를 호출하므로 소액의 사용량이 발생합니다.
   ```powershell
   python scripts/check_live_providers.py
   ```
4. 실행합니다.
   ```powershell
   python -m travel_app
   ```
   - 내 컴퓨터: http://localhost:8000
   - 같은 와이파이의 다른 기기: 터미널에 나오는 `http://192.168.x.x:8000`
   - 혼자 시험할 때: 초대 링크를 **새 탭**에 열면 탭마다 다른 참여자로 들어갑니다.
   - 포트와 주소는 `.env`의 `PORT`, `HOST`로 바꿉니다. 내 컴퓨터에서만 열려면 `HOST=127.0.0.1`.

`ANTHROPIC_API_KEY`가 있어야 방을 만들 수 있습니다. 숙소 키(SerpApi)가 없으면 Claude 웹 검색으로 숙소 후보를 찾고, 숙박 요금 조건은 "미확인"으로 남습니다.

숙박 요금 키가 있으면 방을 만들 때 **여행 날짜**(체크인 날짜와 숙박 일수)를 꼭 골라야 합니다. 요금을 그 날짜로 조회하기 때문입니다.

## AI가 하는 일

| Agent | 하는 일 |
| --- | --- |
| planner (질문 설계) | 항목마다, 정해진 여행지와 지난 시도의 교훈에 맞춰 질문과 선택지를 만든다 |
| 대리인 Agent · 조건 입력 | 참여자와 1:1로 대화하고, 답과 대화를 조건 목록으로 정리한다 |
| 대리인 Agent · 조사 | 자기 사용자의 조건으로 후보를 검색한다. 여행지는 OpenStreetMap에서, 숙소는 Google 호텔에서, 음식점은 Claude 웹 검색으로 찾는다. 검색 과정은 그 사용자에게 실시간으로 보인다 |
| 조건 검증 | 모인 후보를 모든 참여자의 조건에 대해 **충족 · 위반 · 미확인**으로 판정하고 근거를 남긴다 |
| 대리인 Agent · 토론 | 단체 대화방에서 한 명씩 말한다. 상대가 방금 한 말을 받아쳐 반박하고, 상대가 바라는 것을 들어 설득하고, 거래를 제안한다. 필요하면 그 자리에서 웹을 검색하고, 후보를 사진 · 지도 카드로 꺼낸다. 사용자가 정한 주장 강도와 말투로 말한다 |
| 심판 Agent | 사람별 만족도와 공정한 순서를 계산한 표 위에서 후보 3곳과 순위의 이유, 절충 방식, 맞교환(누가 무엇을 내려놓고 무엇을 얻는가)을 낸다. 꼭 지켜요끼리 부딪히면 둘 다 되는 곳을 한 번 더 찾는다 |
| reflect (돌아보기) | 승인받지 못한 이유를 교훈 한 줄로 정리해 다음 계획에 넘긴다 |

진행자(supervisor)는 AI가 아닙니다. 검증표에서 쟁점을 뽑고, 다음에 말할 대리인을 정하고, 토론을 끝낼 때를 정하는 규칙입니다. 후보의 평가는 심판만 합니다.

**토론.** 대리인은 발표하듯 돌아가며 말하지 않습니다. 지목받은 대리인이 바로 받아치고, 말풍선 위에는 누구의 어떤 말에 답하는지 인용이 붙습니다. 한 차례의 말은 한두 문장짜리 말풍선 1~3개로 나뉘어 간격을 두고 올라오고, 그 사이에는 "입력 중" 표시가 보입니다. 말투는 글로 정할 수 있습니다(예: "mz 말투로 해줘", "부산 사투리를 사용하며 웃긴 개그맨").

**끼어들기.** 토론 · 심판 · 승인 대기 중에 내 대리인에게 글로 말할 수 있습니다(항목마다 3번). 조건을 고치거나 더하고 빼기, 꼭 지켜요 ↔ 양보 가능해요 바꾸기, 말투 바꾸기, "이렇게 말해 줘" 같은 부탁이 반영되고, 조건이나 부탁이 바뀌면 토론을 다시 엽니다. 글을 쓰는 동안에는 대화가 멈추고, 토론을 끝내기 전에는 덧붙일 시간을 줍니다.

**승인.** 심판의 후보마다 각자 승인하기 또는 거부하기를 누릅니다. 참여 인원의 **50%를 초과**해 승인한 후보가 있어야 확정됩니다(2명 중 1명은 통과가 아닙니다). 없으면 거부 이유를 돌아보고 조건을 다시 묻습니다. 한 항목을 3번 시도해도 정해지지 않으면 확정하지 않고 끝냅니다.

**양보는 다음 항목에서 돌려받습니다.** 여행지에서 꼭 지켜요를 내려놓은 사람은 숙소를 정할 때 대리인이 먼저 말하고, 심판이 그 사람의 조건을 먼저 챙깁니다.

## 데이터의 한계

- **숙소는 Google 호텔(SerpApi)에서 먼저 찾습니다** (`travel_app/hotels.py`). 여행 날짜에 요금이 있는 숙소의 이름, 좌표, 1박 최저가, 평점, 시설을 조회합니다.
  - 숙소가 여행지 안에 있는지는 OpenStreetMap에서 받은 행정 구역 경계로 가릅니다(경계에서 1km 안쪽이면 안으로 봅니다). 그래서 강릉 여행에 평창의 호텔이 섞이지 않고, 중심에서 먼 주문진 · 정동진의 숙소는 남습니다. 경계를 모르는 여행지는 중심에서 12km 안의 숙소만 받습니다.
  - 조건 검증에는 요금 · 등급 · 시설 목록 · 소개글과 함께, Google 호텔이 주는 위치 평점, 손님 리뷰를 주제별로 센 값(예: 수영장 긍정 21 · 부정 8), 주변 명소까지의 이동 시간을 씁니다. 시설 목록이 4개 이상인 숙소에서 수영장 · 조식 같은 주요 시설이 목록에 없으면 "없음"으로 판정합니다.
  - **질문지는 데이터로 확인할 수 있는 것만 묻습니다.** 층수, 인테리어, 소음, 시설의 생김새(인피니티 풀), 가성비 같은 것은 데이터에 없어서 선택지로 내지 않습니다(`travel_app/prompts.py`의 `CHECKABLE`). 음식점도 웨이팅 · 맛 · 분위기는 묻지 않습니다. 참여자가 직접 입력하거나 대화로 말한 조건이 데이터에 없으면 "미확인"으로 남고, 결과 화면에서 직접 확인하라고 알립니다.
  - Google 호텔의 숙소에는 주소가 없어서 화면에 주소가 나오지 않고, 지도 링크는 숙소 이름으로 검색하는 링크입니다.
  - Google 호텔을 쓸 수 없거나 여행지 안의 숙소가 3곳 미만이면 Claude 웹 검색으로 숙소를 찾습니다. 요금을 확인한 숙소에만 금액을 표시합니다.
  - 기준은 객실 1개 · 참여자 수만큼의 성인(최대 4명) · 조회 시점의 최저가입니다. 세금 포함 여부나 실제 예약가는 예약처마다 다를 수 있습니다.
  - 미확인은 위반으로 치지 않아 후보에 남고, 결과 화면에서 직접 확인하라고 알립니다.
- Claude 웹 검색 결과에 출처 링크가 있는 장소를 후보로 사용합니다. 가격대나 편의 정보가 빠져 있으면 해당 조건은 미확인으로 남습니다.
- **여행지의 위치는 OpenStreetMap(Nominatim)에서 먼저 찾습니다** (`travel_app/geo.py`). OpenStreetMap에서 찾지 못한 장소는 Claude 웹 검색을 사용합니다.
- 바다가 있는지, 온천이 있는지 같은 여행지 조건은 AI가 잘 알려진 지리 사실로 판정합니다. 여행지까지의 이동 시간은 출발지와의 직선거리로 AI가 어림한 값입니다 (근거에 "어림"으로 표시).
- 장소 카드에는 사진, 지도 미리보기, 검색 출처, 지도에서 볼 수 있는 링크를 표시합니다. 숙박 요금의 출처는 Google 호텔입니다.
- **사진**은 숙소면 Google 호텔의 사진, 그 밖에는 SerpApi 이미지 검색(키가 있을 때), 여행지는 위키백과의 대표 사진을 씁니다 (`travel_app/images.py`). 못 찾으면 지도만 보입니다. 지도 미리보기는 OpenStreetMap 타일이고, 사진과 지도는 브라우저가 해당 서비스에서 직접 받습니다.

## 해외 여행지

해외도 지원합니다. 지역에 따라 웹에서 확인할 수 있는 장소 정보가 다릅니다.

- 조건에 다른 말이 없으면 출발지와 같은 나라에서 찾습니다. 여행지 질문지에서 "가까운 해외"를 고르거나 대화로 "일본 가고 싶어"라고 하면 해외 도시가 후보에 들어갑니다. 국내를 원하는 사람과 해외를 원하는 사람이 함께 있으면 대리인마다 자기 사용자의 조건으로 찾은 후보가 함께 토론에 오릅니다.
- 숙박 요금은 해외 숙소도 원화로 받습니다.
- **음식점의 현지 통화 가격대를 확인한 경우** 공개 환율(ExchangeRate-API)로 환산해 원화 예산 조건과 대조합니다 (`travel_app/fx.py`). 환율을 받지 못하면 해당 조건은 미확인으로 표시합니다.
- 해외 장소의 주소는 현지 표기(예: "Chuo Ward, Fukuoka")로 내려와 주소로 여행지 안인지 가를 수 없습니다. 그때는 지도 검색 결과가 퍼져 있는 범위까지를 여행지로 봅니다.
- 이동 시간은 비행 시간을 AI가 어림한 값입니다. 공항까지 가는 시간, 항공권 값, 비자 같은 것은 다루지 않습니다.
- 해외 숙소도 국내와 같이 Google 호텔에서 찾고, 여행지 안인지는 그 도시의 행정 구역 경계로 가릅니다.

## 비용과 사용 한도

장소 검색은 검색어별로 Claude를 호출합니다. 웹 검색은 Claude의 모델 토큰 사용량과 별도로 집계됩니다. 숙박 요금 조회와 이미지 검색은 SerpApi 사용량에 포함됩니다. 토론은 대리인이 한 차례 말할 때마다 Claude를 한 번 부릅니다(2명 기준 한 항목에 최대 8차례 안팎, 끼어들면 더 늘어납니다). 심판은 한 항목에 1~3번 부릅니다. [Claude API 요금표](https://platform.claude.com/docs/en/about-claude/pricing)

## 구조

웹과 조율 실행기를 한 서비스로 돌립니다. 방 상태는 DB에 저장하고(로컬은 SQLite, 클라우드는 PostgreSQL), 방을 고칠 때마다 방 단위 트랜잭션 하나로 처리합니다. 화면은 같은 출처의 JSON API를 짧은 주기로 다시 읽습니다.

조율 흐름은 LangGraph 그래프입니다. 방 하나가 State이고 방 코드가 thread_id입니다. 방에 저장된 상태에서 "지금 돌릴 Node"가 정해지고(`step_of`), 실행기가 때가 된 방을 꺼내 그래프를 돌립니다. 노드는 방을 맡고(작업 임대) → 트랜잭션 밖에서 AI · 장소 API를 부르고 → 임대와 수정 번호가 그대로일 때만 결과를 저장합니다. 사람의 입력을 기다리는 곳(HITL)에서 그래프가 끝나고, 입력이 오거나 서버가 다시 시작되면 저장된 단계부터 이어 갑니다.

```
resume ─┬─ planner                                   질문 설계 (LLM)
        ├─ research ─ Send × N → personal_agent      대리인별 조사: agent ⇄ tools (LLM + 장소 API)
        ├─ verify                                    조건 검증 (LLM)
        ├─ supervisor                                쟁점 추출 · 발언자 지목 · 토론 종료 (규칙)
        ├─ personal_agent → speak                    토론 한 차례: 말을 쓰고(LLM) 말풍선을 하나씩 낸다
        ├─ judge ⇄ find_compromise                   심판: 공정성 계산 → 절충 후보 검색 → 후보 3곳 · Goal 점검 (LLM)
        ├─ reflect                                   돌아보기: 교훈 누적 → 다시 계획 (LLM)
        └─ advance                                   확정 저장 · 다음 항목
사람을 기다리는 곳: 조건 입력(HITL ①) · 승인 / 거부(HITL ②)
```

```
travel_app/
  __init__.py   create_app: HTTP API, 오류 응답, 요청 보호
  __main__.py   python -m travel_app (waitress)
  wsgi.py       배포용 진입점 (waitress-serve travel_app.wsgi:app)
  config.py     .env와 환경변수 읽기
  domain.py     단계 이름, 조건 형식, 표기 도우미(금액 · 시간 · 조사), Problem(요청 오류)
  store.py      방 저장소(SQLite · PostgreSQL): 방 단위 트랜잭션, 방 만들기, 입장, 저장된 단계, 작업 임대
  actions.py    사람의 입력 (조건 입력과 중요도, 마감, 대리인 설정, 끼어들기, 승인 / 거부)
  graph.py      LangGraph 흐름: 노드마다 방을 맡고 → 계산하고 → 저장한다
  runner.py     실행기: 때가 된 방을 꺼내 그래프를 돌린다
  agents.py     AI Agent들의 입출력 형식 (질문 설계, 조건 정리, 후보 제안, 검증, 토론 한 차례, 심판, 돌아보기)
  judge.py      심판: 입력 구성, 공정성 계산, 판단 검증, 다시 묻기, Goal 점검(G2 · G3)
  presentation.py 닉네임 표시와 심판 설명(결론 · 핵심 이유 · 확인할 점)
  prompts.py    Agent 지시문
  models.py     Claude · OpenAI · Gemini 연결 (한 인터페이스), ModelError
  places.py     Claude 웹 검색으로 장소 조회 및 출처 정리, 대화 중 실시간 검색
  images.py     장소 사진 찾기 (Google 호텔 사진 · SerpApi 이미지 검색 · 위키백과)
  geo.py        OpenStreetMap(Nominatim): 출발지 · 여행지의 위치와 행정 구역 경계
  hotels.py     숙소와 숙박 요금: SerpApi의 Google Hotels API
  fx.py         환율: 해외 음식점의 현지 통화 가격대를 원화로 환산
  decisions.py  검증표 계산: 쟁점 추출, 사람별 만족도와 공정한 순서, 승인 집계 (AI를 부르지 않는다)
  view.py       참여자별 화면 상태 (조사 기록과 끼어들기의 답은 본인에게만 보낸다)
  static/       화면 (Preact + htm, 빌드 없음)
  templates/    index.html
scripts/check_live_providers.py   실제 키로 연결 점검
scripts/mock_server.py            키 없이 화면만 볼 때 쓰는 서버
tests/        흐름 테스트 — 가짜 AI · 가짜 장소 데이터로 진행 규칙, 저장과 복구를 검증
docs/
  prd/travel.md             제품 요구사항
  adr/travel.md             아키텍처 결정
  design/                   화면 설계(travel-flow.md), 구현 명세(travel-implementation.md)
  api/travel.md             HTTP API
  test/verification.md      검증 방법
  langraph/                 여행 의견 조율 LangGraph 설계도와 단계별 설명
.github/workflows/verify-release.yml   푸시 · PR 때 Linux · Windows에서 테스트 실행
```

테스트는 `python -m unittest discover -s tests` 로 실행합니다.

`python scripts/mock_server.py`는 키 없이 화면과 흐름을 볼 때 쓰는 서버입니다. 대리인의 말과 심판의 판단은 가짜 AI가 정해진 틀로 쓴 것이라, 받아치기 · 절충 같은 흐름은 실제와 같지만 문장의 자연스러움과 말투는 실제 키를 넣어야 확인할 수 있습니다. 방은 `instance/mock.sqlite3`에 따로 저장합니다. 자세한 것은 [검증 방법](docs/test/verification.md)에 있습니다.

## 알아 둘 점

- 방은 DB에 저장합니다. 기본은 `instance/travel.sqlite3`이고, `DATABASE_URL`에 PostgreSQL 연결 주소를 넣으면 그쪽에 저장합니다. 서버를 다시 시작해도 방과 입장 상태가 남고, 하던 조율은 저장된 단계부터 이어 갑니다.
- `ROOM_DAYS`(기본 7)일 동안 쓰지 않은 방은 새 방을 만들 때 지웁니다. 저장해 둘 수 있는 방은 `ROOM_LIMIT`(기본 200)개까지입니다.
- AI를 기다리던 중에 서버가 갑자기 꺼지면, 그 방은 작업 임대가 만료될 때(최대 7분)까지 기다렸다가 같은 단계를 다시 실행합니다. 그 호출의 비용은 한 번 더 듭니다.
- 무료 클라우드처럼 디스크가 재시작 때 지워지는 곳에서는 SQLite 파일도 함께 지워집니다. 방을 남기려면 `DATABASE_URL`로 PostgreSQL을 연결하세요.
- 입장 열쇠와 비밀번호는 해시로만 저장합니다.
- 참여자가 입력한 조건과 대화는 선택한 AI 제공사로 전송됩니다.
- 에이전트와 장소 검색은 기본적으로 `claude-opus-5-5`를 사용합니다. `CLAUDE_MODEL`로 모델을 지정할 수 있습니다.


## Render에 올리기

1. 이 수정본의 변경을 GitHub 저장소에 반영한 뒤 Render에서 해당 브랜치를 선택합니다. Web Service의 설정은 저장소의 `render.yaml`에 있습니다.
2. Build Command는 `pip install -r requirements.txt`, Start Command는 `waitress-serve --listen=0.0.0.0:$PORT --threads=8 travel_app.wsgi:app`, Health Check Path는 `/healthz`입니다. Python 버전은 `3.13.9`입니다.
3. Render 환경변수에 `ANTHROPIC_API_KEY`를 입력합니다. 숙박 요금을 조회하려면 `SERPAPI_API_KEY`도 입력합니다. 에이전트와 웹 장소 검색은 Claude Opus 5.5를 사용합니다.
4. 방과 진행 상태를 재배포 후에도 남기려면 PostgreSQL을 연결하고 `DATABASE_URL`을 설정합니다. 설정이 없으면 SQLite를 쓰며 Render 무료 인스턴스의 임시 디스크에서는 재시작·재배포 후 데이터가 사라질 수 있습니다.
5. 배포 후 `/healthz`가 `version: 0.4.0`을 반환하는지 확인하고, 두 명으로 한 항목을 끝까지 진행합니다. 조사 과정, 대리인들의 토론과 끼어들기, 심판의 후보와 근거, 승인 / 거부, 결과 화면을 확인합니다.

실제 AI·장소 연결 점검은 `python scripts/check_live_providers.py`로 실행합니다. 실제 API 사용량이 발생하며, 심판 호출도 포함됩니다. 모의 모델 회귀 시험은 `python -m unittest discover -s tests -v`입니다.

Render 공식 문서: https://render.com/docs/web-services · https://render.com/docs/health-checks · https://render.com/docs/databases
