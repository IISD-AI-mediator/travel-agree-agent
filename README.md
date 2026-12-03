# 여행 의견 조율 Agent

여럿이 함께 가는 여행을 정해 주는 웹 앱입니다. 여행지 → 숙소 → 음식점을 순서대로, 참여자마다 붙는 대리인 Agent(AI)가 실제 장소 데이터를 놓고 대신 조율합니다.

데이터 출처: 여행지의 위치와 경계는 OpenStreetMap, 숙소와 숙박 요금은 Google 호텔(SerpApi), 음식점은 Google Places, 환율은 ExchangeRate-API.

## 실행

Python 3.13 기준입니다 (3.12 · 3.14에서도 테스트했습니다).

1. Python 환경을 만들고 의존성을 설치합니다.
   ```powershell
   conda env create -f environment.yml
   conda activate travel-agree
   ```
   conda를 쓰지 않으면 `python -m venv .venv` 로 가상 환경을 만들고 켠 뒤 `pip install -r requirements.txt` 를 실행합니다.
2. `.env.example`을 `.env`로 복사하고 키를 채웁니다. 환경변수에 같은 이름이 있으면 그 값이 우선합니다.
   - AI 키: `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY` 중 하나 이상
   - 장소 데이터 키: `GOOGLE_MAPS_API_KEY` — Google Cloud 콘솔에서 **Places API (New)**를 켠 프로젝트의 키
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

AI 키나 장소 데이터 키가 없으면 방을 만들 수 없습니다. 규칙 기반으로 대신 돌아가지 않습니다. 숙소 키(SerpApi)만 없으면 방은 만들 수 있지만, 숙소를 Google Places에서 찾게 되어 하루 한도를 더 쓰고 숙소 요금 조건이 "미확인"으로 남습니다.

숙박 요금 키가 있으면 방을 만들 때 **여행 날짜**(체크인 날짜와 숙박 일수)를 꼭 골라야 합니다. 요금을 그 날짜로 조회하기 때문입니다.

## AI가 하는 일과 하지 않는 일

| Agent | 하는 일 |
| --- | --- |
| 질문 설계 Agent | 단계마다, 정해진 여행지에 맞춰 질문과 선택지를 만든다 |
| 대리인 Agent | 참여자와 1:1로 대화하고, 대화를 조건 목록으로 정리한다. 파이터 모드에서는 주장 강도 · 말투에 맞춰 발언하고, 개입을 알아듣는다 |
| 후보 탐색 Agent | 조건을 보고 여행지 후보와 지도 검색어를 정한다. 여행지의 위치는 OpenStreetMap에서, 숙소는 Google 호텔에서, 음식점은 Google Places에서 가져온다 |
| AI 판사(Supervisor) | 검증표와 실제 공개 대화를 읽고 중재한다. 파이터 모드에서는 다음 화자와 질문·타협안을 정하거나 최종 후보·동률·조건 완화를 선택한다. 일반 모드에서는 추천과 추가 질문을 맡는다 |
| 필수조건 검증 | 후보 × 조건을 실제 데이터(Google 지도의 유형 · 평점 · 가격대 · 소개 · 편의 정보 · 거리, Google 호텔의 1박 요금 · 시설)에 근거해 **충족 · 위반 · 미확인**으로 판정하고 근거를 남긴다 |

**AI 판사와 규칙의 역할**: `supervisor`는 실제 LLM 노드입니다. 파이터 모드는 전원의 첫 발언 → 판사 중재 → 지정된 대리인의 응답 → 판사 재검토로 이어집니다. 각 대리인은 직전 대리인의 실제 발언과 자신의 확인 조건·후보 검증표를 읽고 답합니다. 판사는 `discuss`로 다음 화자와 질문을 지정하거나 `decide`·`tie`·`relax`로 진행을 정합니다. 추가 대화는 단계별 최대 6회이며 이후에는 최종 판단을 요청합니다. 필수조건 위반과 허용 후보·화자·근거는 코드가 검증하지만, 점수순 승자나 양보 대사를 미리 정하지 않습니다. 조건 변경에는 사용자 동의가 필요합니다. 일반 모드의 최종 선택은 참여자 투표가 정합니다.

판사는 주장 강도나 말투로 우대하지 않도록 지시받지만, LLM 판단이므로 동일 조건의 결론이 항상 같다고 보장하지 않습니다. 필수조건 위반 후보 선택은 코드에서 차단합니다. 판정 실패 시 오류와 재시도 버튼을 표시하며 규칙 판정으로 대체하지 않습니다. 일반 모드에는 다른 사람의 조건이 섞일 수 있는 판사 자유서술을 전달하지 않고, 파이터 모드의 참여자에게만 판결 이유와 검증표 근거를 보여 줍니다.

## 데이터의 한계

- **숙소는 Google 호텔(SerpApi)에서만 찾습니다** (`travel_app/hotels.py`). 숙소 검색어를 여행 날짜로 조회하면 이름 · 좌표 · 1박 최저가 · 평점 · 시설이 함께 오므로 Google Places를 부르지 않습니다. 그 날짜에 요금이 나온 숙소만 후보가 됩니다.
  - 숙소가 여행지 안에 있는지는 OpenStreetMap에서 받은 행정 구역 경계로 가릅니다(경계에서 1km 안쪽이면 안으로 봅니다). 그래서 강릉 여행에 평창의 호텔이 섞이지 않고, 중심에서 먼 주문진 · 정동진의 숙소는 남습니다. 경계를 모르는 여행지는 중심에서 12km 안의 숙소만 받습니다.
  - 조건 검증에는 요금 · 등급 · 시설 목록 · 소개글과 함께, Google 호텔이 주는 위치 평점, 손님 리뷰를 주제별로 센 값(예: 수영장 긍정 21 · 부정 8), 주변 명소까지의 이동 시간을 씁니다. 시설 목록이 4개 이상인 숙소에서 수영장 · 조식 같은 주요 시설이 목록에 없으면 "없음"으로 판정합니다.
  - **질문지는 데이터로 확인할 수 있는 것만 묻습니다.** 층수, 인테리어, 소음, 시설의 생김새(인피니티 풀), 가성비 같은 것은 데이터에 없어서 선택지로 내지 않습니다(`travel_app/prompts.py`의 `CHECKABLE`). 음식점도 웨이팅 · 맛 · 분위기는 묻지 않습니다. 참여자가 직접 입력하거나 대화로 말한 조건이 데이터에 없으면 "미확인"으로 남고, 결과 화면에서 직접 확인하라고 알립니다.
  - Google 호텔의 숙소에는 주소가 없어서 화면에 주소가 나오지 않고, 지도 링크는 숙소 이름으로 검색하는 링크입니다.
  - Google 호텔을 쓸 수 없을 때(키 없음, 월 한도 소진)나 여행지 안의 숙소가 3곳이 안 될 때는 Google Places에서 숙소를 찾습니다. 그때 요금은 붙는 곳에만 붙고, 없는 곳의 요금 조건은 미확인이 됩니다.
  - 기준은 객실 1개 · 참여자 수만큼의 성인(최대 4명) · 조회 시점의 최저가입니다. 세금 포함 여부나 실제 예약가는 예약처마다 다를 수 있습니다.
  - 미확인은 위반으로 치지 않아 후보에 남고, 결과 화면에서 직접 확인하라고 알립니다.
- **리뷰는 키에 따라 내려오지 않습니다.** 리뷰를 요청하지만, 실제 키로 확인했을 때 Google이 리뷰와 사진을 돌려주지 않았습니다. 그 경우 "오션뷰", "해산물 제외"처럼 유형 · 소개 · 편의 정보로 알 수 없는 조건은 미확인이 됩니다. 숙소 시설(수영장, 조식 등)은 Google 호텔의 시설 목록으로 확인합니다.
- 음식점은 가격대가 있는 곳이 많아 예산 조건을 검증할 수 있습니다.
- **여행지의 위치는 OpenStreetMap(Nominatim)에서 찾습니다** (`travel_app/geo.py`). 키가 필요 없고 해외도 됩니다. 여행지 단계에는 평점 · 가격이 필요 없어서, Google Places의 하루 한도를 숙소 · 음식점 검색에 남겨 두려는 것입니다. OpenStreetMap에서 못 찾은 곳만 Google Places에 묻습니다. 이용 정책에 따라 1초에 한 번만 요청하므로 여행지 후보를 찾는 데 5~10초가 더 걸립니다.
- 바다가 있는지, 온천이 있는지 같은 여행지 조건은 AI가 잘 알려진 지리 사실로 판정합니다. 여행지까지의 이동 시간은 출발지와의 직선거리로 AI가 어림한 값입니다 (근거에 "어림"으로 표시).
- 리뷰가 내려오는 키에서도 리뷰 원문은 화면에 싣지 않고 검증 근거로만 씁니다. 장소 정보에는 Google Maps, 요금에는 Google 호텔 출처를 표시합니다.

## 해외 여행지

해외도 됩니다. 장소 데이터(Google Places)와 숙박 요금(Google 호텔)은 나라 제한이 없습니다.

- 조건에 다른 말이 없으면 출발지와 같은 나라에서 찾습니다. 여행지 질문지에서 "가까운 해외"를 고르거나 대화로 "일본 가고 싶어"라고 하면 해외 도시가 후보에 들어갑니다. 국내를 원하는 사람과 해외를 원하는 사람이 함께 있으면 양쪽을 섞어 찾고, 나머지는 조율 규칙대로 정해집니다.
- 숙박 요금은 해외 숙소도 원화로 받습니다.
- **음식점 가격대는 현지 통화로 내려옵니다.** 실제 환율(ExchangeRate-API의 공개 환율, 키 없음, 하루 한 번 갱신)로 환산한 금액을 붙여 원화 예산 조건과 대조합니다 (`travel_app/fx.py`). 환율을 받지 못하면 환산하지 않고 그 조건은 미확인이 됩니다. AI가 환율을 짐작하지 않습니다.
- 해외 장소의 주소는 현지 표기(예: "Chuo Ward, Fukuoka")로 내려와 주소로 여행지 안인지 가를 수 없습니다. 그때는 지도 검색 결과가 퍼져 있는 범위까지를 여행지로 봅니다.
- 이동 시간은 비행 시간을 AI가 어림한 값입니다. 공항까지 가는 시간, 항공권 값, 비자 같은 것은 다루지 않습니다.
- 해외 숙소도 국내와 같이 Google 호텔에서 찾고, 여행지 안인지는 그 도시의 행정 구역 경계로 가릅니다.

## 비용과 사용 한도

방 하나에 대략 Google Places Text Search 2~3회(음식점 단계), SerpApi 조회 2~3회(숙소 단계), AI 호출 수십 회가 듭니다. 여행지 단계는 OpenStreetMap을, 숙소 단계는 Google 호텔을 써서 Google Places를 부르지 않습니다. SerpApi 무료 요금제(월 250회)로는 한 달에 방 80~100개쯤입니다.

Google Places에는 **하루 사용 한도**가 있습니다. 실제 키로 확인했을 때 검색 100회 안쪽에서 그날 한도가 끝났습니다. 한도를 넘으면 후보 탐색이 멈추고 "하루 사용 한도를 다 썼어요"라고 나옵니다. Google Cloud 콘솔 → API 및 서비스 → Places API (New) → 할당량에서 `SearchTextRequest per day`를 올릴 수 있습니다. 숙소 · 음식점 검색은 리뷰와 편의 정보까지 받아 Places의 가장 높은 요금 등급(Enterprise + Atmosphere)에 해당합니다.

## 구조

웹과 조율 실행기를 한 서비스로 돌립니다. 방 상태는 DB에 저장하고(로컬은 SQLite, 클라우드는 PostgreSQL), 방을 고칠 때마다 방 단위 트랜잭션 하나로 처리합니다. 화면은 같은 출처의 JSON API를 짧은 주기로 다시 읽습니다.

조율 흐름은 LangGraph 그래프입니다. 방에 저장된 상태에서 "지금 할 일"이 정해지고, 실행기가 때가 된 방을 꺼내 그래프를 돌립니다. 노드는 방을 맡고(작업 임대) → 트랜잭션 밖에서 AI · 장소 API를 부르고 → 임대와 단계가 그대로일 때만 결과를 저장합니다. 사람의 입력을 기다리는 곳에서 그래프가 끝나고, 입력이 오거나 서버가 다시 시작되면 저장된 단계부터 이어 갑니다.

```
resume ─┬─ design_questions                                  질문 설계 Agent (LLM)
        ├─ plan_search → fetch_places → verify_conditions    후보 탐색 Agent (LLM) → 장소 API → 필수조건 검증 (LLM)
        ├─ compare → supervisor → recommend                  일반 모드: AI 판사 → 추천·사용자 응답
        └─ plan_beat → write_lines → speak → supervisor       파이터 모드: 토론 → AI 판사 → 판결 게시
```

```
travel_app/
  __init__.py   create_app: HTTP API, 오류 응답, 요청 보호
  __main__.py   python -m travel_app (waitress)
  wsgi.py       배포용 진입점 (waitress-serve travel_app.wsgi:app)
  config.py     .env와 환경변수 읽기
  domain.py     단계 이름, 조건 형식, 표기 도우미(금액 · 시간 · 조사), Problem(요청 오류)
  store.py      방 저장소(SQLite · PostgreSQL): 방 단위 트랜잭션, 방 만들기, 입장, 저장된 단계, 작업 임대
  actions.py    사람의 입력 (의견 입력, 조건 표시, 마감, 설정, 후보 선택, 투표, 조건 풀기, 개입)
  graph.py      LangGraph 흐름: 노드마다 방을 맡고 → 계산하고 → 저장한다
  runner.py     실행기: 때가 된 방을 꺼내 그래프를 돌린다
  agents.py     AI Agent들의 입출력 형식. 필수조건 검증은 후보를 나눠 LangGraph Send로 동시에 묻는다
  supervisor.py AI 판사 입력 구성과 후보·행동·근거 검증
  prompts.py    Agent 지시문
  models.py     Claude · OpenAI · Gemini 연결 (한 인터페이스), ModelError
  places.py     Google Places API (New): 음식점 검색 (숙소는 Google 호텔을 못 쓸 때만)
  geo.py        OpenStreetMap(Nominatim): 출발지 · 여행지의 위치와 행정 구역 경계
  hotels.py     숙소와 숙박 요금: SerpApi의 Google Hotels API
  fx.py         환율: 해외 음식점의 현지 통화 가격대를 원화로 환산
  decisions.py  통과 · 탈락 · 조건 일치도 · 결론 (AI를 부르지 않는다)
  notices.py    조율 Agent의 안내문, 대리인에게 주는 발언 지시
  view.py       참여자별 화면 상태 (일반 모드에서는 남의 조건을 넣지 않는다)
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
  langraph/                 컴파일된 LangGraph를 그림으로 내보내기(export_graph.py)와 그 그림
.github/workflows/verify-release.yml   푸시 · PR 때 Linux · Windows에서 테스트 실행
```

테스트는 `python -m unittest discover -s tests` 로 실행합니다.

`python scripts/mock_server.py`는 키 없이 화면만 볼 때 쓰는 서버입니다. 가짜 AI라서 대리인의 말이 "발언 지시" 그대로 나옵니다. 방은 `instance/mock.sqlite3`에 따로 저장합니다.

## 알아 둘 점

- 방은 DB에 저장합니다. 기본은 `instance/travel.sqlite3`이고, `DATABASE_URL`에 PostgreSQL 연결 주소를 넣으면 그쪽에 저장합니다. 서버를 다시 시작해도 방과 입장 상태가 남고, 하던 조율은 저장된 단계부터 이어 갑니다.
- `ROOM_DAYS`(기본 7)일 동안 쓰지 않은 방은 새 방을 만들 때 지웁니다. 저장해 둘 수 있는 방은 `ROOM_LIMIT`(기본 200)개까지입니다.
- AI를 기다리던 중에 서버가 갑자기 꺼지면, 그 방은 작업 임대가 만료될 때(최대 7분)까지 기다렸다가 같은 단계를 다시 실행합니다. 그 호출의 비용은 한 번 더 듭니다.
- 무료 클라우드처럼 디스크가 재시작 때 지워지는 곳에서는 SQLite 파일도 함께 지워집니다. 방을 남기려면 `DATABASE_URL`로 PostgreSQL을 연결하세요.
- 입장 열쇠와 비밀번호는 해시로만 저장합니다.
- 참여자가 입력한 조건과 대화는 선택한 AI 제공사로 전송됩니다.
- 기본 모델은 Claude `claude-opus-5-5`, OpenAI `gpt-6.2-sol`, Gemini `gemini-4-hydrogen`이고 `.env`에서 바꿀 수 있습니다.


## Render에 올리기

1. 이 수정본의 변경을 GitHub 저장소에 반영한 뒤 Render에서 해당 브랜치를 선택합니다. Web Service의 설정은 저장소의 `render.yaml`에 있습니다.
2. Build Command는 `pip install -r requirements.txt`, Start Command는 `waitress-serve --listen=0.0.0.0:$PORT --threads=8 travel_app.wsgi:app`, Health Check Path는 `/healthz`입니다. Python 버전은 `3.13.9`입니다.
3. Blueprint 기본 AI는 Gemini입니다. `GEMINI_API_KEY`, `GEMINI_MODEL`, `GOOGLE_MAPS_API_KEY`, 필요하면 `SERPAPI_API_KEY`를 Render 환경변수에 입력합니다. 다른 AI를 쓰려면 `AI_PROVIDER`와 해당 제공사의 키·모델명을 함께 변경합니다. 판사도 같은 모델 설정을 사용하므로 별도 판사 키는 필요 없습니다. `.env`는 GitHub에 올리지 않습니다.
4. 방과 판결을 재배포 후에도 남기려면 PostgreSQL을 연결하고 `DATABASE_URL`을 설정합니다. 설정이 없으면 SQLite를 쓰며 Render 무료 인스턴스의 임시 디스크에서는 재시작·재배포 후 데이터가 사라질 수 있습니다.
5. 배포 후 `/healthz`가 `version: 0.3.0`을 반환하는지 확인하고, 두 명으로 일반 모드와 파이터 모드를 각각 진행합니다. 파이터 모드에서는 `AI 판사`의 중재 질문, 대리인의 응답, 결과 화면의 근거를 확인합니다.

실제 AI·장소 연결 점검은 `python scripts/check_live_providers.py`로 실행합니다. 실제 API 사용량이 발생하며, 판사 호출도 포함됩니다. 모의 모델 회귀 시험은 `python -m unittest discover -s tests -v`입니다.

Render 공식 문서: https://render.com/docs/web-services · https://render.com/docs/health-checks · https://render.com/docs/databases
