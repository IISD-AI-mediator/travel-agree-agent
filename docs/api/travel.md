# 여행 방 내부 HTTP API

브라우저 화면은 같은 출처의 Flask 서버에 방 생성을 요청하고, 참여한 방의 상태를 짧은 주기로 조회한다. Flask, 방 저장소, 실행기, LangGraph는 하나의 웹 서비스 안에서 동작한다. 서버 내부에서는 Python 메서드 호출과 실행기 깨우기 신호를 쓴다. `/healthz`는 배포 상태 점검용이다.

## 호출 목록

`<id>`에는 방 생성 응답의 방 코드(영문 대문자와 숫자 4자, 대소문자 구분 없음)를 넣는다. 성공하면 모두 HTTP 200과 JSON을 돌려준다.

| 메서드와 경로 | 호출자와 용도 | 성공 응답 |
| --- | --- | --- |
| `GET /api/status` | 방 만들기 화면이 키 준비 상태를 확인 | `{"ready", "ai", "aiText", "places", "placesText", "hotels", "hotelsText"}` |
| `POST /api/rooms` | 방을 만든다 | `{"id": "…", "hostKey": "…"}` |
| `GET /api/rooms/<id>` | 초대 링크를 연 사람이 방 정보를 확인 | `{"id", "title", "deadline", "origin", "trip", "foodCount", "closed", "people"}` |
| `POST /api/rooms/<id>/join` | 이름과 비밀번호로 입장 | `{"token": "…"}` |
| `GET /api/rooms/<id>/state` | 참여자가 자기 화면 상태를 조회 | 화면 상태 객체 |
| `POST /api/rooms/<id>/act` | 참여자의 모든 행동 | `{"ok": true, "data": …, "view": 화면 상태}` |
| `GET /api/rooms/<id>/summary` | 공유 링크로 여행 계획 요약을 조회 | `{"id", "title", "done", "people", "trip", "failed", "results"}` |
| `GET /api/rooms/<id>/watch` | 방에 들어오지 않은 사람이 대리인들의 토론을 구경 | 구경 상태 객체 ([구경](#구경)) |
| `POST /api/rooms/<id>/watch/recap` | 구경하는 사람이 토론 요약을 요청 | `{"ok": true, "data": 요약}` |
| `GET /healthz` | 배포 상태 점검 (DB 연결 확인) | `{"status": "ok", "version": "…"}` |

POST는 JSON 객체를 본문으로 보낸다. 본문 한도는 20,000바이트다. `Origin` 헤더가 있으면 호스트와 포트가 요청 대상과 같아야 한다. API 응답은 `Cache-Control: no-store`를 쓴다.

참여자 요청(`state`, `act`)에는 입장 때 받은 열쇠를 `X-Token` 헤더로 보낸다. `state`는 `?token=`으로 보내도 된다. 열쇠는 브라우저 탭마다 따로 보관하므로, 같은 브라우저의 다른 탭에서 다른 참여자로 들어갈 수 있다. `GET /api/rooms/<id>`, `summary`, `watch`, `watch/recap`은 열쇠 없이 방 코드만으로 받는다.

`summary`의 `results`는 세 항목이 모두 정해졌을 때(`done`)만 채워진다. 합의하지 못하고 끝난 방은 `failed`에 사유가 실린다.

## 방 생성과 입장

`POST /api/rooms`

| 입력 | 형식 |
| --- | --- |
| `title` | 여행 이름, 1~24자 (필수) |
| `origin` | 출발지, 20자까지. 기본 `서울` |
| `deadline` | 목표 시간을 적은 글, 40자까지 (선택) |
| `trip` | `{"checkIn": "YYYY-MM-DD", "nights": 1~14}`. 숙박 요금 키가 있는 서버에서는 필수 |
| `foodCount` | 정할 음식점 수, 1~3. 기본 1. 범위를 벗어나면 400 `bad_food_count` |

음식점 항목에서 심판은 `foodCount + 2`곳의 후보를 내고, 참여 인원의 절반을 넘게 승인받은 후보 가운데 승인이 많은 순서로 `foodCount`곳을 확정한다. 여행지와 숙소는 늘 한 곳을 정하고 후보는 3곳이다.

AI 키나 장소 데이터 키가 없는 서버는 방을 만들지 않고 503 `setup`을 돌려준다. `hostKey`는 방을 만든 브라우저가 보관했다가 입장할 때 보낸다. 서버에는 해시만 남는다.

`POST /api/rooms/<id>/join`

| 입력 | 형식 |
| --- | --- |
| `name` | 이름 또는 별명, 1~12자 |
| `password` | 숫자 4자리 |
| `hostKey` | 방을 만든 사람만 보낸다. 맞으면 방장이 된다 |

같은 이름으로 다시 입장하면 비밀번호를 확인하고 같은 참여자로 돌아온다(새 열쇠를 준다). 비밀번호가 틀리면 403 `wrong_password`, 마감된 방에 새 이름으로 들어오면 403 `closed`다.

## 화면 상태와 폴링

`GET /api/rooms/<id>/state`는 그 참여자에게 보여 줄 것만 담는다. 토론에 나온 조건과 발언은 모든 참여자에게 보내고, 방 코드를 아는 구경하는 사람에게도 보낸다([구경](#구경)). 조건을 입력하는 1:1 대화, 내 대리인의 조사 기록, 끼어들기에 대한 답은 본인에게만 보낸다. 화면은 이 주소를 1.4초마다 다시 읽는다. 조사 · 토론 · 심판이 진행 중이면 0.8초마다, 탭이 가려져 있으면 4.5초마다 읽는다.

| 필드 | 의미 |
| --- | --- |
| `stamp` | 방이 바뀔 때마다 커지는 수. 화면은 가진 것보다 작은 `stamp`의 응답을 버린다 |
| `ai` | 쓰고 있는 AI 제공사 (`claude`, `openai`, `gemini`) |
| `room` | `id`, `title`, `deadline`, `origin`, `trip`, `foodCount`, `closed`, `stageIdx`, `parts[]`(`id`, `name`, `isHost`, `me`, `submitted`, `ready`) |
| `me` | `id`, `name`, `isHost`, `persona`(`intensity`, `tone`, `style`, `set`) |
| `cur` | 지금 항목. 아래 표 참고 |
| `pending` | 결과를 아직 확인하지 않은 항목의 키 또는 `null` |
| `failed` | 합의하지 못하고 끝났을 때 `stage`, `label`, `text`, `reason`, `lessons[]`. 아니면 `null` |
| `finished` | 세 항목의 결과를 모두 확인했는지 |
| `lastDebate` | 방금 끝난 토론의 기록 (결과를 확인하기 전까지). `cur.debate`와 같은 모양 |
| `results` | 정해진 항목별 결과: `key`, `label`, `cand`, `approvals`, `total`, `picks[]`(`cand`, `approvals`, `unknown[]`), `wanted`, `attempt`, `unknown[]`, `ranking[]`, `judge`, `next`. `picks`는 확정된 곳 전부(승인이 많은 순서)이고 `cand` · `approvals`는 그 첫 곳이다. `wanted`는 정하려던 수다 |

`cur`의 필드

| 필드 | 의미 |
| --- | --- |
| `key`, `label` | 항목 (`dest` 여행지, `stay` 숙소, `food` 음식점) |
| `pickCount` | 이 항목에서 확정할 곳의 수. 음식점은 방의 `foodCount`, 나머지는 1 |
| `phase` | `collect` → `research` → `debate` → `judge` → `review` → `advance` → `done`. 승인을 받지 못하면 `reflect`를 거쳐 `collect`로 돌아간다 |
| `attempt`, `maxAttempts`, `lessons[]` | 몇 번째 시도인지, 시도 상한, 지난 시도에서 얻은 교훈 |
| `dest`, `stay` | 앞에서 정해진 여행지와 숙소의 이름 |
| `preparing` | 질문을 만드는 중인지 |
| `error` | AI나 장소 API가 답하지 못했을 때 `{"step": "questions"|"search"|"debate"|"judge", "message": "…"}` |
| `questions[]` | 공통 질문. 조건을 보낸 뒤에는 빈 목록 |
| `my` | `method`, `answers`, `chat[]`, `chatDone`, `inputConflict`, `conds[]`, `kept[]`, `drafted`, `submitted` |
| `counts` | `total`, `submitted`, `cands` |
| `research` | 내 대리인의 조사: `status`(`wait`, `run`, `done`), `log[]`, `cands[]`, `step`, `agents[]`(`name`, `me`, `status`, `found`) |
| `debate` | 토론이 열린 뒤에 있다: `id`, `stage`, `msgs[]`, `priv[]`, `typing`, `round`, `maxRounds`, `closing`, `picks[]`, `board[]`, `canIntervene`, `left`, `maxInterventions` |
| `review` | `phase`가 `review`일 때 있다: `ranking[]`, `judge`, `myVotes`, `myReasons`(`{거부한 후보 id: 이유}`), `voted[]`, `waiting[]`, `people[]`(`name`, `me`, `voted`), `total`, `need`, `pick`(이번에 확정할 곳의 수), `last`(마지막 시도인지) |

`cur.error`가 있으면 흐름은 멈춰 있고, 아무 참여자나 `retry`를 보내면 저장된 단계부터 이어 간다.

`cur.my.inputConflict`는 내 답변에 모순이 있을 때 `id`, `reason`, `question`, `questionKeys[]`, `canChat`, `pending`을 담는다. `questionKeys`는 다시 답할 수 있는 원래 질문의 키다. `canChat`이 참이면 안내된 쟁점에 대화로 답할 수 있다. `pending`이 참이면 수정한 답이 저장됐고 `summarize`를 다시 보낼 수 있다. `cur.my.kept`는 지난 시도에 냈던 조건이다.

`debate.msgs[]`의 발언은 `id`, `who`, `kind`, `round`, `text`, `name`, `mine`을 담는다. `kind`는 `agent`(대리인), `coord`(진행자), `judge`(심판), `search`(대화 중 검색), `change`(조건 변경 안내), `persona`(대리인 설정 변경 안내)다. 발언에 따라 `card`(장소 카드), `re`(답하는 상대의 말 인용), `source`(검색 출처), `explanation`(심판의 설명)이 붙는다. `debate.typing`은 다음에 말할 쪽을 `who`, `kind`, `name`, `text`로 알린다. `debate.priv[]`는 내 끼어들기와 그 답(`after`, `mine`, `ok`, `reply`)이다.

`debate.id`는 어느 토론인지를 가리킨다(`항목:몇 번째 시도`, 예: `stay:2`). `debate.stage`는 그 항목의 키이고, 요약(`recap`)을 요청할 때 보낸다. 다시 보기는 `msgs[]`를 순서대로 다시 보여 주는 화면 동작이라 서버를 부르지 않는다.

`ranking[]`의 후보는 `rank`, `cand`, `why`, `reflected[]`, `conceded[]`, `people[]`, `alt`를 담고(`alt`가 참이면 심판이 제안한 곳 뒤에 붙인 대안이다), 승인을 집계한 뒤에는 `approvals`가 붙는다. `people[]`는 사람별 만족도(`name`, `must`, `flex`, `score`, `broken`)다. `judge`는 심판의 설명(`summary`, `reasons[]`, `checks[]`)과 절충 방식 `method`, 맞교환 `deals[]`(`who`, `gives`, `gets`)다.

## 행동

`POST /api/rooms/<id>/act`의 본문은 `{"type": "…", …}`다.

| `type` | 추가 입력 | 하는 일 |
| --- | --- | --- |
| `method` | `stage`, `method`(`quick`, `chat`) | 간단 질문형 또는 대화형 선택. 대화형을 처음 고르면 대리인이 먼저 말을 건다 |
| `form` | `stage`, `answers`: `{질문 키: {"values"[], "customs"[], "levels": {답: "must"|"flex"}}` 또는 `{"none": true}}`, `kept[]`: `{"id", "level"}` | 한 화면에서 고른 답과 중요도를 한 번에 보낸다. 대리인이 조건을 정리하고, 모든 조건에 중요도가 있으면 바로 제출한다. `kept`에 넣지 않은 지난 조건은 뺀다 |
| `answer` | `stage`, `key`, 그리고 `values[]` · `none: true` · `custom`(60자까지) 중 하나 | 질문 하나의 답을 저장한다 |
| `chat` | `stage`, `text`(300자까지) | 대리인에게 말한다. 답이 돌아오면 두 발언이 함께 저장된다 |
| `more` | `stage` | 조건을 확인하다가 대화로 돌아간다 |
| `summarize` | `stage` | 내 답변과 대화에서 모순을 확인한다. 모순이 없으면 조건을 정리하고, 모순이 있으면 관련 질문과 사유를 돌려준다 |
| `resolveInput` | `stage`, `conflictId`, `key`와 `values[]`·`customs[]` 또는 `none: true`. 대화로 답할 때는 `key` 대신 `text`(300자까지) | 지목된 질문 하나의 답을 바꾸거나 안내된 쟁점에 다시 답한다. 이후 `summarize`를 보낸다 |
| `level` | `stage`, `condId`, `level`(`must`, `flex`) | 정리된 조건의 꼭 지켜요 / 양보 가능해요를 고른다 |
| `submit` | `stage` | 정리가 끝나고 중요도를 모두 고른 조건을 보낸다 |
| `close` | – | 방장이 입장을 마감한다. 두 명 이상 들어와 있어야 한다 |
| `persona` | `intensity`, `tone`(0~10), `style`(30자까지) | 대리인의 주장 강도와 말투. `phase`가 `collect`일 때만 받는다 |
| `preview` | `intensity`, `tone`, `style` | 설정대로 쓴 발언 한 줄. `data.text`로 돌려준다 |
| `hold` | `on`(`true`/`false`) | 끼어들 말을 쓰는 동안 대화를 멈춰 둔다. 화면이 쓰는 동안 4초마다 다시 보낸다 |
| `intervene` | `text`(200자까지) | 내 대리인에게 말한다. `phase`가 `debate`, `judge`, `review`일 때 받는다. 항목마다 3번 |
| `recap` | `stage` | 그 항목의 토론을 AI가 요약한다. 대리인이 한 번이라도 말한 토론이면 받는다(지금 항목, 결과를 확인하기 전의 항목). `data`로 `upto`(몇 번째 말까지 요약했는지), `headline`(지금 어디까지 왔는지), `flow[]`(흘러온 순서대로의 장면), `stances[]`(대리인별 입장: `id`, `name`, `text`), `open[]`(남은 쟁점)을 돌려준다. 마지막 말까지의 요약이 이미 있으면 AI를 다시 부르지 않고 그것을 준다. 방의 진행은 바꾸지 않는다 |
| `vote` | `votes`: `{후보 id: true|false}`(심판의 후보 전부), `reasons`: `{거부한 후보 id: 이유}`(후보마다 200자까지, 선택) | 후보마다 승인 또는 거부를 보낸다. 승인한 후보에 적은 이유는 버린다. 전원이 보내기 전에는 다시 보내 바꿀 수 있다 |
| `ack` | `stage` | 그 항목의 결과를 확인했다 |
| `retry` | – | 멈춘 흐름을 다시 시도한다 |

입장을 마감했고 전원이 조건을 보내고 대리인 설정을 마치면 조사가 시작된다. 전원이 `vote`를 보내면 집계한다. 참여 인원의 절반을 넘게 승인한 후보가 있으면 그곳으로 정하고, 없으면 돌아본 뒤 같은 항목을 다시 계획한다. 음식점을 여러 곳 정하는 방에서는 절반을 넘게 승인받은 후보가 그 수만큼 있어야 확정하고, 모자라면 다시 계획한다. 마지막(3번째) 시도에서는 승인받은 곳이 한 곳이라도 있으면 그곳까지만 확정한다.

## 구경

방에 들어오지 않은 사람(이름과 비밀번호를 내지 않은 사람)도 대리인들의 토론을 볼 수 있다. 화면 주소는 `/w/<방 코드>`이고, 입장을 마감한 방이나 끝난 방도 열린다. `/w/<방 코드>?stage=dest|stay|food`는 그 항목의 토론을 열고, `&from=start`를 붙이면 처음부터 다시 보기로 연다(`요약 보내기`가 만드는 링크). 열쇠가 없으므로 방 코드를 아는 사람은 누구나 읽을 수 있다. 읽기만 하고, 방의 진행은 바꾸지 못한다(`act`는 열쇠가 없어 401 `auth`다).

`GET /api/rooms/<id>/watch[?stage=dest|stay|food]`

참여자 모두가 보는 것만 담는다: 대리인들의 토론과 정해진 결과. 조건을 입력하는 1:1 대화, 대리인의 조사 기록, 끼어들기에 대한 답, 누가 무엇을 승인 / 거부했는지와 거부 이유, 심판의 후보 화면(`review`)은 담지 않는다. 화면은 이 주소를 1초마다(탭이 가려져 있으면 4.5초마다) 다시 읽는다.

| 필드 | 의미 |
| --- | --- |
| `stamp` | `state`와 같다 |
| `id`, `title`, `trip`, `people`, `closed` | 방 코드, 여행 이름, 여행 날짜를 적은 글, 참여 인원, 입장을 마감했는지 |
| `showing` | 토론 기록을 실은 항목의 키. `?stage=`로 고른 항목이고, 안 주었거나 아직 차례가 오지 않은 항목이면 지금 항목이다(지금 항목에 토론이 아직 없으면 가장 최근에 토론한 항목) |
| `done`, `failed` | 세 항목이 모두 정해졌는지, 합의하지 못하고 끝났을 때의 사유(`state.failed`와 같은 모양) |
| `stages[]` | 항목마다 `key`, `label`, `phase`. 아직 차례가 오지 않은 항목은 `phase`가 `null`이고 아래 필드가 없다 |
| `stages[].attempt`, `stopped` | 몇 번째 시도인지, AI나 장소 API가 답하지 못해 멈춰 있는지 |
| `stages[].submitted`, `voted` | 조건을 보낸 사람 수, 승인 / 거부를 보낸 사람 수 (누구인지는 싣지 않는다) |
| `stages[].hasDebate` | 볼 수 있는 토론이 있는지 |
| `stages[].debate` | `showing` 항목에만 있다. `cur.debate`와 같은 모양이지만 `mine`은 모두 거짓, `priv[]`는 빈 목록, `canIntervene`은 거짓이다 |
| `stages[].result` | 정해진 항목이면 `total`(참여 인원), `picks[]`(`name`, `approvals`). 아니면 `null` |

`POST /api/rooms/<id>/watch/recap`의 본문은 `{"stage": "…"}`다. 참여자의 `recap`과 같은 요약을 같은 모양으로 `data`에 돌려준다. 요약은 참여자와 구경하는 사람이 함께 쓴다: 마지막 말까지의 요약이 이미 있으면 AI를 부르지 않고, 없을 때만 한 번 부른다. 오류도 `recap`과 같다(`no_debate`, 409 `input_changed`, 502 `ai`).

구경하는 사람도 화면에서 처음부터 다시 볼 수 있다. 다시 보기는 받은 `msgs[]`를 순서대로 다시 보여 주는 화면 동작이라 서버를 따로 부르지 않는다.

## 오류

오류 본문은 `{"error": 코드, "message": 사용자에게 보여 줄 말}`이다.

| HTTP 상태 | 코드 | 대표 원인 |
| --- | --- | --- |
| 400 | `bad_json`, `bad_title`, `bad_trip`, `bad_food_count`, `bad_name`, `bad_password`, `bad_action`, `bad_key`, `bad_value`, `bad_cond`, `bad_persona`, `bad_vote`, `empty` | 잘못된 JSON, 입력 형식 오류, 알 수 없는 `type` |
| 400 | `stage`, `submitted`, `preparing`, `phase`, `need_answer`, `need_level`, `not_ready`, `too_few`, `used`, `fighting`, `no_result`, `no_debate` | 지금 할 수 없는 행동. `no_debate`는 요약할 토론이 아직 없을 때다. `used`는 끼어들기 횟수를 다 썼을 때, `fighting`은 토론이 시작된 뒤 `persona`를 보냈을 때다 |
| 401 | `auth` | 열쇠가 없거나 맞지 않음. 화면은 입장 화면으로 돌아간다 |
| 403 | `wrong_password`, `closed`, `host_only`, `origin` | 비밀번호 불일치, 마감된 방, 방장만 할 수 있는 행동, 다른 출처의 요청 |
| 404 | `no_room`, `not_found` | 없는 방, 없는 주소 |
| 409 | `input_conflict`, `input_changed` | 모순이 남아 있거나, 요청을 처리하는 동안 답변 · 조건 또는 수정할 질문이 바뀜. 요약을 만드는 동안 토론이 새로 시작됨 |
| 413 | `too_large` | 본문 크기 초과 |
| 429 | `room_limit` | 저장해 둘 수 있는 방의 수를 넘음 |
| 502 | `ai`, `places` | 요청을 처리하던 중 AI 또는 장소 API가 답하지 못함 |
| 503 | `setup` | 서버에 AI 키 또는 장소 데이터 키가 없음 |
| 500 | `server` | 그 밖의 서버 오류 |

[HTTP 라우트](../../travel_app/__init__.py) · [사람의 입력](../../travel_app/actions.py) · [방 저장소](../../travel_app/store.py) · [화면 상태](../../travel_app/view.py) · [HTTP 시험](../../tests/test_http.py) · [따라잡기 시험](../../tests/test_catch_up.py) · [저장과 복구 시험](../../tests/test_room_recovery.py)
