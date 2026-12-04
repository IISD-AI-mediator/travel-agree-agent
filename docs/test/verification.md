# 검증 방법

시험은 가짜 AI와 가짜 장소 데이터(`tests/fixtures.py`)로 진행 흐름, 조율 규칙, 저장과 복구를 확인한다. 실제 AI · 장소 API 연결은 따로 점검한다.

## 실행

```powershell
python -m unittest discover -s tests -v
```

방은 시험마다 임시 폴더의 SQLite에 저장한다. 실행기(스케줄러 스레드)를 실제로 켜고 돌린다.

| 파일 | 확인하는 것 |
| --- | --- |
| `test_setup.py` | 키가 없으면 방을 만들 수 없다(규칙 기반으로 대신 돌아가지 않는다), AI 제공사 선택, 모드 결정 |
| `test_agents_flow.py` | 질문지 · 대화 · 조건 정리 · 후보 탐색 · 검증 · 발언이 모두 AI Agent를 거친다. AI가 실패하면 멈추고 다시 시도하면 이어 간다 |
| `test_normal_mode.py` | 세 단계 진행, 개인 조건 공개 범위, 선택 수가 같을 때의 AI 추천 순서, 숙소·음식점 예산 충돌 시 자동 파이터 전환과 후보 3곳 추천 |
| `test_fighter_mode.py` | 고정된 모의 판사에서 말투와 필수조건을 분리하는 회귀, 개입 규칙, 직접 정한 말투, 조건을 푼 뒤 싸움 이어 가기 |
| `test_stay_prices.py` | 숙박 요금 조회와 대조, 여행지 경계로 숙소 가르기, 이름 · 좌표로 요금 붙이기 |
| `test_geo.py` | 여행지 위치 찾기, OpenStreetMap에서 못 찾으면 Claude 웹 검색 호출 |
| `test_places.py` | Claude 웹 검색 요청, 출처가 있는 후보만 선택, 검색 도중 재개와 한도 오류 처리 |
| `test_overseas.py` | 현지 통화 가격대의 환산, Google 호텔을 쓸 수 없을 때의 숙소 찾기 |
| `test_http.py` | 주소, 입출력 형식, 오류 응답, 상태 조회의 `stamp`, 다시 입장, 다른 출처 거절 |
| `test_supervisor.py` | 실제 판사 분기, AI가 선택한 순서·결론 적용, 잘못된 후보·근거 차단, 비공개 정보, 재시도와 개입 도중 판정 폐기 |
| `test_mediation.py` | 실제 발언이 다음 대리인과 판사에게 전달되는지, 판사의 추가 질문·화자 지정·재판정, 잘못된 화자 차단, 추가 대화 상한 |
| `test_room_recovery.py` | 재시작 뒤 저장된 단계부터 이어 가기, 작업 임대와 만료, 동시 제출, 오래된 방 정리 |

## 실제 연결 점검

```powershell
python scripts/check_live_providers.py
```

Claude의 질문 설계, 조건 검증, AI 판사, 웹 장소 검색과 OpenStreetMap, 숙박 요금 조회를 실제로 호출한다.

## 화면 확인

```powershell
python scripts/mock_server.py
```

키 없이 화면과 흐름을 본다. 가짜 AI라서 대리인의 말이 "발언 지시" 그대로 나온다.

## LangGraph 그림

```powershell
python docs/langraph/export_graph.py
```

컴파일된 그래프에서 노드와 edge를 읽어 `docs/langraph/travel-graph.svg`를 만든다. 그래프가 바뀌었는데 그림을 고치지 않으면 실패한다. SVG를 브라우저에서 열면 최신 흐름을 볼 수 있다.
