# 여행 의견 조율 LangGraph

방장이 정한 여행 테마에서 출발해 **여행지 → 숙소 → 음식** 순서로 한 항목씩 합의하는 그래프다. 항목마다 참여자는 자기 개인 에이전트에게 조건을 입력하고, 개인 에이전트들은 후보를 검색한 뒤 단체 대화방에서 서로의 말을 받아치며 토론한다. 참여자는 토론 중에 자기 에이전트에게 말을 걸어 끼어들 수 있다. 심판 에이전트가 사람별 만족도와 공정함을 따져 후보 세 곳과 근거를 내면 참여자 각자가 **승인하기** 또는 **거부하기**를 누르고, 참여 인원의 50%를 초과해 승인해야 다음 항목으로 넘어간다.

![planner, supervisor, 개인 에이전트 병렬 실행, 심판, 과반 승인, Reflexion으로 이어지는 흐름](travel-graph.svg)

실선은 항상 이동하는 Regular Edge이고 점선은 Routing Function이 State를 보고 고르는 Conditional Edge다. 빨간 Node 두 곳이 그래프가 멈춰 사람을 기다리는 지점이다. 토론 중의 끼어들기는 그래프를 멈추지 않는 State 수정이다. [전체 크기 도식](travel-graph.svg)

## Goal

그래프가 한 항목을 확정하려면 아래 세 가지를 모두 충족해야 한다. 이 Goal은 항목과 시도에 관계없이 고정이다. G2와 G3는 사람에게 보여 주기 전에 judge가 `goal_met`으로 점검하고, G1은 `hitl_review`에서 받은 실제 승인 수로 점검한다.

| Goal | 그래프에서 점검하는 방법 |
| --- | --- |
| **G1. 참여 인원의 50%를 초과해 승인한다** | `hitl_review`에서 참여자 각자가 누른 승인하기·거부하기를 집계한다. 승인 수가 참여 인원수의 50%를 초과하면 충족이다. 정확히 50%는 충족이 아니다(4명 중 2명 승인은 미달). 모든 참여자의 필수 조건을 지키는 것은 Goal이 아니다. 조건이 상충하면 심판 에이전트가 일부 조건을 양보한 절충안을 낼 수 있고, 그 절충안을 받아들일지는 승인 수가 결정한다. |
| **G2. 해당 지역·숙소·음식점이 실제로 존재한다** | 후보마다 `web_search` 결과(ToolMessage)에서 이름과 위치를 확인한 출처가 하나 이상 있어야 한다. 출처가 없는 후보는 개인 에이전트가 반환하지 않고, judge도 후보에서 제외한다. |
| **G3. 선택의 근거가 그래프 안에 존재한다** | judge가 쓰는 선택 이유는 하나하나가 State 안의 항목(참여자 조건, 검색 출처, 토론 발언)을 가리켜야 한다. State에 없는 사실, 즉 모델의 사전 지식만으로 쓴 이유는 근거로 인정하지 않는다. |

## Human-in-the-Loop 두 곳

| 위치 | 누가 답하는가 | 무엇을 받는가 | 답에 따른 이동 |
| --- | --- | --- | --- |
| **HITL ①** `collect_conditions` (personal_agent 서브그래프의 첫 Node) | 그 개인 에이전트의 사용자 한 명 | planner가 만든 공통 질문에 대한 답, 필수 조건과 양보 가능한 선호 | 답을 받으면 같은 서브그래프의 `agent`로 가서 검색을 시작한다. |
| **HITL ②** `hitl_review` (부모 그래프) | 참여자 각자 | 후보 세 곳과 근거를 보고 누른 승인하기 또는 거부하기, 거부했다면 사유 | 승인이 참여 인원의 50%를 초과한 후보가 있으면 `advance`, 없으면 `reflect`. |

두 곳 모두 `interrupt(payload)`로 멈추고, Checkpointer가 방 하나에 대응하는 `thread_id`의 State를 보관하며, 답은 `Command(resume=답)`으로 돌려준다. 재개하면 멈췄던 Node가 처음부터 다시 실행되므로 두 Node 모두 interrupt만 담고, 검색이나 LLM 호출은 다른 Node에 둔다.

## 끼어들기 (멈추지 않는 사람의 개입)

HITL 두 곳과 달리 그래프가 사람을 기다리지 않는다. 토론(debate) · 심판(judge) · 승인 대기(hitl_review) 중에 참여자가 자기 개인 에이전트에게 글로 말을 걸면, 그 입력이 State를 고치고 흐름을 supervisor로 되돌린다.

| 무엇을 할 수 있나 | State에 일어나는 일 |
| --- | --- |
| 조건 고치기 (한도 바꾸기, 꼭 지켜요 ↔ 양보 가능해요, 더하기, 빼기) | `conditions`의 내 조건이 바뀐다. 더한 조건은 후보마다 다시 검증한다. 나와 있던 심판의 판단과 승인 기록은 버리고 토론을 다시 연다. 끼어든 사람의 에이전트가 먼저 말한다. |
| 이렇게 말해 달라고 부탁하기 | 부탁을 `notes`에 쌓고 토론을 다시 연다. 에이전트는 항목이 끝날 때까지 그 부탁을 따른다. |
| 주장 강도 · 말투 바꾸기 | 그 뒤의 발언부터 바뀐다. 말투만 바꾸면 판단은 그대로 둔다. |

끼어들 수 있는 횟수는 항목마다 참여자당 3번이고, 다시 계획해도 다시 채워지지 않는다. 글을 쓰는 동안에는 대화를 잠시 멈춰 두고(한 번에 8초씩, 합쳐서 90초까지), supervisor가 토론을 끝내기 전에는 "덧붙일 말이 있으면 지금 말해 달라"고 알린 뒤 10초를 기다린다. 화면에 대화가 남아 있는데 판단이 먼저 끝나 버리는 일을 막기 위해서다.

## Description

1. **전체 흐름은 fixed workflow다.** 여행지 → 숙소 → 음식 순서는 이미 정해져 있으므로 바깥 loop는 Planning이 아니라 고정된 순차 흐름이고, State의 `item_index`가 현재 항목을 가리킨다. 앞 항목의 확정 결과(`confirmed`)가 다음 항목의 입력이 된다. 확정한 여행지가 숙소의 검색 범위가 되고, 확정한 숙소의 위치가 음식 검색에 쓰인다.

2. **planner**는 방장이 설정한 여행 테마, 지금까지의 `confirmed`, 누적된 `reflections`를 읽고 현재 항목에서 모든 참여자가 답할 공통 질문을 Structured Output으로 만든다. Goal은 고정이므로 planner는 기준을 새로 만들지 않는다. 대신 심판이 절충할 때 무엇을 양보시킬 수 있는지 알 수 있도록 필수 조건과 양보 가능한 선호를 구분해 묻는다. 재시도일 때는 쌓인 교훈을 모두 이어 붙여 Prompt에 넣고 같은 실수를 반복하지 않게 질문을 바꾼다.

3. **supervisor**는 토론 진행자다. 누구에게 무엇을 시킬지, 토론을 더 할지 같은 **과정**만 결정하고, 무엇을 추천할지 같은 **내용** 판단은 judge에게 맡긴다. 하는 일은 세 가지다.
   - **research 배정.** 이번 시도의 후보가 아직 없으면 LLM을 부르지 않고 규칙으로 research를 연다. 참여자 수는 실행해 봐야 알 수 있으므로, supervisor 뒤 Conditional Edge의 Routing Function이 참여자 수만큼 `Send("personal_agent", {참여자, 질문, mode: research})`의 list를 반환한다.
   - **쟁점 추출.** research 결과가 모이면 같은 장소를 하나로 합쳐 `pool`을 만들고, 어느 후보가 누구의 어떤 조건과 충돌하는지를 `issues`로 정리한다(검증표 위의 규칙, LLM을 부르지 않는다). 쟁점마다 당사자, 즉 그 후보를 낸 참여자와 조건이 충돌하는 참여자를 적는다.
   - **debate 진행과 종료.** 토론은 병렬이 아니라 **한 번에 한 명**이 말하지만, 순서는 supervisor가 정하지 않는다. supervisor는 토론을 열고(첫마디를 뗄 사람만 고른다. 앞 항목에서 더 많이 양보한 참여자가 있으면 그 사람), 라운드가 끝날 때마다 쟁점을 다시 뽑아 더 진행할 것이 없으면 끼어들 시간을 준 뒤 judge로 넘긴다. 누가 다음에 말할지는 정해 두지 않는다. 차례가 끝날 때마다 대리인마다 '지금 말하고 싶은 정도'를 재고 그 크기만큼의 확률로 다음 사람을 뽑는다: 방금 지목받은 사람은 대꾸하고 싶고, 오래 조용했거나 아직 한마디도 안 한 사람은 끼어들고 싶고, 주장 강도가 높은 사람은 더 자주 끼어든다. 방금 말한 사람이 한마디 더 얹을 수도 있다(연달아 두 번까지). 말풍선 사이와 차례 사이의 틈도 그때그때 다르다.

   `personal_agent` Node는 Graph에 하나만 등록한다. research에서는 `Send`로 참여자 수만큼 병렬 실행하고, debate에서는 한 차례에 한 명만 실행한다. 개인 에이전트는 일을 마치면 Regular Edge로 항상 supervisor에게 돌아온다.

4. **personal_agent의 조건 입력 (HITL ①).** research mode로 호출된 개인 에이전트는 검색보다 먼저 `collect_conditions` Node에서 `interrupt(공통 질문)`으로 멈춰 자기 사용자의 조건을 입력받는다. 받은 답은 `conditions: Annotated[dict, operator.or_]`에 `{참여자: 조건}`으로 반환해 부모 State에서 한 dictionary로 합쳐진다. 개인 에이전트 N개가 병렬로 멈추므로 대기 중인 interrupt도 N개이고, 전원이 답해야 research가 끝난다. 재계획으로 질문이 바뀌면 research가 다시 열리므로 조건도 다시 묻는다. debate mode에서는 이미 조건이 있으므로 이 Node를 건너뛴다.

5. **personal_agent의 검색.** 조건을 받은 뒤의 내부는 표준 Tool loop다: agent(Tool이 bind된 LLM) → `tools_condition` → tools(ToolNode: web_search) → 다시 agent. 검색 결과(ToolMessage)를 LLM이 읽어야 하므로 web_search 뒤에는 반드시 agent로 돌아온다. 사용자의 조건으로 여행지/숙소/음식 후보를 찾으며 Wikivoyage, The Hotel Guru, Mapcarta를 서칭한다(allowed_domains). 병렬 Worker들이 같은 key에 쓰므로 결과는 `candidates: Annotated[list, operator.add]`에 list로 담아 반환한다. 각 후보에는 출처 URL과 item·attempt·참여자 tag를 붙인다. 출처는 G2와 G3의 근거가 되고, tag는 항목과 재시도 사이에 후보가 섞이지 않게 한다. 에이전트가 무엇을 검색했고 무엇을 찾았는지는 한 줄씩 기록해 **그 에이전트의 사용자에게만** 실시간으로 보여 준다(조사 과정 화면). 모인 후보는 모든 참여자의 조건에 대해 충족 · 위반 · 미확인으로 검증해 검증표(`matrix`)에 남기고, 토론과 심판은 이 검증표에 있는 사실만 근거로 쓴다.

6. **debate (단체 대화방의 말싸움)**는 별도 Node가 아니라 supervisor가 여는 라운드다. 발표를 돌아가며 하는 것이 아니라 서로의 말을 읽고 받아치는 대화여야 하므로, 한 차례에 한 에이전트만 `personal_agent`(mode: debate)로 실행한다. 그 에이전트는 자기 사용자의 조건, 후보별 검증 결과, **내가 마지막으로 말한 뒤 상대가 한 말**, 상대가 바라는 것, 사용자가 남긴 부탁을 받고 다음을 반환한다(Structured Output).
   - `messages`: 말풍선 1~3개. 메신저처럼 한두 문장씩 끊어 쓴다. 조건을 목록으로 소개하지 않고, 설정 이름 · 숫자 · "(꼭 지켜요)" 같은 꼬리표를 말에 넣지 않는다. 사용자가 정한 주장 강도와 말투(예: "부산 사투리를 쓰는 웃긴 개그맨")로 말한다.
   - `to`와 `move`: 누구의 말에 답하는지와 이번 말로 한 일. move는 attack(상대 후보의 약점을 찌른다) · persuade(상대가 바라는 것을 내 후보도 채운다고 설득한다) · propose(거래나 제3의 후보를 낸다) · concede(양보한다) · ask(어디까지 괜찮은지 묻는다) · hold(버틴다) 중 하나다. 같은 수를 되풀이하지 않고 공격 → 설득 → 거래로 바꿔 간다.
   - `pick`과 `card`: 말을 마친 뒤 미는 후보, 대화방에 사진 · 지도 카드로 붙일 후보.
   - `lookup`: 반박에 필요한 사실이 검증표에 없으면 그 자리에서 검색할 질문. 이때는 agent ⇄ tools loop를 한 번 돌아 web_search 결과를 읽고 다시 말한다. 카드에 붙일 사진도 Tool(image_search)로 찾는다.

   쓴 말풍선은 한꺼번에 내보내지 않고 `speak` Node가 읽는 시간만큼 간격을 두어 하나씩 내보내며, 그 사이 화면에는 "입력 중" 표시가 보인다. 개인 에이전트는 주장마다 이유를 대고, 상대의 이유가 사실에 맞고 납득되면 양보한다: 잃는 것이 양보 가능해요 조건이나 아직 확인되지 않은 것뿐이면 고집하지 않고 상대가 미는 곳으로 `pick`을 바꾼다. 말로 합의했으면 모두의 `pick`을 그 한 곳으로 맞춘다(모두의 pick이 같아야 합의다). 다만 자기 사용자의 꼭 지켜요 조건은 스스로 포기하지 않는다. 그것을 내려놓게 하는 절충은 심판이 제안하고 참여자가 승인으로 정한다. supervisor는 ① 모두 같은 후보를 밀거나 ② 한 라운드 동안 미는 후보가 하나도 바뀌지 않았거나 ③ 모두 버티기만 하거나 ④ `debate_round == max_rounds`이면 토론을 끝낸다. 한 라운드에서 한 사람이 받아칠 수 있는 횟수에는 상한을 둔다. 풀리지 않은 쟁점은 미해결로 표시해 judge에게 넘긴다.

7. **judge(심판 에이전트)**는 후보를 만든 개인 에이전트와 분리된 독립 평가자다. 가장 먼저 **토론이 어떻게 끝났는지로 분기**한다.
   - **summarize (대화로 합의했다).** 모든 개인 에이전트가 같은 후보를 밀며 끝났으면 심판은 중재하지 않고 **정리만** 한다. 1순위는 합의한 곳이고(조건표의 점수가 더 높은 후보가 있어도 바꾸지 않는다), 절충 방식은 '대화로 합의한 곳'이다. 새 절충안이나 맞교환을 설계하지 않고 compromise 검색도 하지 않는다. 어떤 이유로 합의에 이르렀는지와 대화에서 실제로 주고받기로 한 것만 정리하고, 2 · 3순위는 합의가 승인받지 못했을 때의 대안으로만 붙인다. 심판이 다른 곳을 1순위로 내면 한 번 더 묻고, 그래도 다르면 합의한 곳을 1순위로 옮긴다.
   - **mediate (맞선 채 끝났다).** 미는 곳이 서로 다른 채 토론이 끝났을 때만 심판이 절충안을 설계한다. 아래의 공정성 계산 · compromise · 맞교환 · 한 번 더 묻기는 모두 이 분기의 일이다. 이때도 대화에서 대리인들이 서로 동의한 거래가 있으면 뒤집지 않고 그 거래에 나온 후보 가운데서 1순위를 고른다.

   mediate 분기에서 심판은 목소리 큰 쪽이 아니라 가장 덜 억울한 답을 찾는 중재자다. 서브그래프의 `evaluate` Node는 먼저 LLM 없이 **공정성 계산**을 한다. 후보마다 참여자별 만족도(꼭 지켜요는 2점, 양보 가능해요는 1점, 미확인은 절반)를 구하고, 꼭 지켜요를 깨는 수가 적은 곳 → 이미 양보한 사람의 조건을 또 깨지 않는 곳 → 가장 아쉬운 사람의 만족도가 높은 곳(최소 만족 최대화) → 평균 만족도가 높은 곳 순으로 줄을 세운다. 모든 사람에게 더 나은 후보가 따로 있는 후보(지배당하는 후보)도 표시한다. LLM은 이 계산과 조건, 검증표, 미해결 쟁점, 토론 기록(누가 무엇을 양보하고 어떤 거래를 제안했는지)을 읽고 조율 가능 여부를 판정한다.
   - **compromise.** 꼭 지켜요끼리 정면으로 부딪혀 지금 후보로는 누군가 포기해야 하면, 둘을 함께 채우는 곳을 web_search Tool loop로 한 번 더 찾는다(예: 바다와 역사가 맞서면 둘 다 있는 도시). 찾은 후보는 실재와 조건을 검증한 것만 후보에 넣고 다시 판단한다.
   - **select_top3.** 최종 후보 세 곳과 후보별 이유, 이유마다 인용한 검증 결과를 낸다. 2 · 3순위는 1순위와 성격이 다른 대안으로 고른다. 1순위의 **절충 방식**(모두의 꼭 지켜요를 지킨다 / 서로 조금씩 내려놓는다 / 이번에 양보하고 다음에 돌려받는다 / 새로 찾은 절충 후보)과 **맞교환**(누가 무엇을 내려놓고 대신 무엇을 얻는가)을 함께 낸다.
   - **양보의 이월.** 확정된 곳 때문에 누가 무엇을 내려놓았는지는 다음 항목으로 넘어간다. 다음 항목에서 그 사람의 에이전트가 먼저 말하고, 심판은 비슷한 후보끼리는 그 사람의 조건을 더 지키는 쪽을 앞에 둔다. "이번에 양보하면 숙소는 먼저 챙겨 준다"는 약속이 실제로 지켜진다.
   - **한 번 더 묻기.** 심판이 낸 1순위가 지배당하는 후보이거나 공정한 1순위보다 꼭 지켜요를 더 많이 깨면, 그 사실을 짚어 한 번 더 판단하게 한다. 그래도 같은 순서를 내면 이유와 함께 받아들인다. 결정 근거는 복합적이므로 AI의 판단에 맡기되, 인용할 수 있는 근거는 State 안의 것으로 제한한다.

8. **Goal 점검 (G2·G3).** `select_top3`가 세 후보를 G2·G3에 비추어 `goal_met`을 함께 반환한다. G1은 사람이 눌러 봐야 알 수 있으므로 여기서 판정하지 않는다. 부모 Graph의 Conditional Edge는 `goal_met`이 True이면 `hitl_review`로, False이면 사람에게 묻지 않고 바로 `reflect`로 보낸다. 미달 사유(어느 Goal이 왜 깨졌는지)도 함께 넘긴다.

9. **hitl_review (HITL ②, G1 점검).** `interrupt(payload)`로 후보 세 곳, 순위마다의 이유, 반영한 조건과 절충한 점, 사람별 만족도, 맞교환을 참여자에게 보여 주고, 각자가 후보마다 승인하기 또는 거부하기를 누른다. 뒤의 Routing Function이 승인 수를 세어 참여 인원수의 50%를 초과해 승인받은 후보가 있으면 `advance`로 보낸다. 그런 후보가 여럿이면 승인 수가 가장 많은 것을, 동률이면 심판 순위가 높은 것을 확정한다. 50%를 초과한 후보가 없으면 거부 사유와 함께 `reflect`로 간다.

10. **reflect(Reflexion).** 거부 사유 또는 Goal 미달 사유를 말로 된 교훈 한 줄로 바꿔 `reflections: Annotated[list[str], operator.add]`에 누적하고 `retry_count`를 1 올린다. `retry_count < max_retries`이면 planner로 돌아가 거부를 반영한 새 plan을 세운다. 한도에 도달하면 과반 승인 없이 확정하는 것은 G1에 어긋나므로, 확정하지 않고 미합의 사유를 방장에게 보고하며 종료한다. 가장 최근 비평만 덮어쓰는 Reflection과 달리 성찰 기록 전체를 다음 시도에서 다시 읽는다.

11. **advance.** 확정안을 `confirmed: Annotated[dict, operator.or_]`에 저장하고 `item_index`를 1 올리며 `retry_count`와 `debate_round`를 초기화한다. counter 증가는 Edge가 아니라 Node가 update로 반환한다. 뒤의 Conditional Edge가 `item_index < 3`이면 planner로, 3이면 END로 보낸다. 여행지, 숙소, 음식이 모두 확정되면 3번의 loop가 끝난다.

12. **모델.** judge는 높은 모델, personal_agent는 중간 모델을 쓰는 배치를 권한다. judge는 여러 사람의 조건과 토론 전체를 읽고 절충을 설계해야 하고, 개인 에이전트는 참여자 수만큼, 토론에서는 차례마다 호출되므로 비용과 Latency가 중요하기 때문이다. supervisor는 쟁점 추출과 발언자 지목을 검증표 위의 규칙으로 하므로 LLM을 부르지 않는다.

## State

| key | 형태와 Reducer | 쓰는 Node |
| --- | --- | --- |
| `theme`, `participants` | 덮어쓰기 | 시작 입력 |
| `item_index`, `retry_count`, `debate_round` | 덮어쓰기 | advance, reflect, supervisor |
| `questions` | 덮어쓰기 | planner |
| `pool`, `issues` | 덮어쓰기 | supervisor |
| `conditions` | `Annotated[dict, operator.or_]` | personal_agent의 collect_conditions (병렬) |
| `candidates` | `Annotated[list, operator.add]` | personal_agent (병렬), judge의 compromise |
| `matrix` | 덮어쓰기 (후보 × 조건의 검증 결과) | verify, judge의 compromise |
| `debate_log` | `Annotated[list, operator.add]` | personal_agent의 debate (한 차례씩), 끼어들기 안내 |
| `turns`, `last`, `picks`, `notes` | 덮어쓰기 (다음 발언자, 방금 차례의 지목 · move, 에이전트마다 미는 후보, 사용자의 부탁) | supervisor, personal_agent, 끼어들기 |
| `final_candidates`, `method`, `deals`, `goal_met` | 덮어쓰기 | judge |
| `votes` | 덮어쓰기 | hitl_review |
| `reflections` | `Annotated[list[str], operator.add]` | reflect |
| `confirmed` | `Annotated[dict, operator.or_]` | advance |

병렬로 실행되는 Node가 같은 step에 같은 key를 update하면 Reducer가 없을 때 `InvalidUpdateError`가 나므로, 개인 에이전트가 쓰는 세 key에는 모두 Reducer를 둔다. 서브그래프는 부모와 이름이 같은 Shared Key로만 값을 주고받고, 개인 에이전트의 `messages`처럼 서브그래프에만 있는 key는 부모 State에 나타나지 않는다.

## 강의 근거

*Agentic Design Patterns 요약집 + 예상 문제집*의 절 번호 기준이다.

| 설계 요소 | 강의 절 |
| --- | --- |
| 병렬 결과를 모으는 Reducer(operator.add, operator.or_), Node는 update만 반환 | §2.4 State · §2.5 Reducer |
| `goal_met`, 승인 비율, `item_index`에 따른 분기 | §2.6 Conditional Edge |
| personal_agent와 judge를 서브그래프로 분리, Shared Key | §2.8 Subgraph |
| agent ⇄ ToolNode loop, `tools_condition`, planner·supervisor·judge의 Structured Output | §3.3 Tool · §3.4 Structured Output |
| 여행지 → 숙소 → 음식의 고정 순서, 앞 결과가 다음 입력 | §4.1 Prompt Chaining · §5.5 Planning |
| research 여부를 State로 정하는 규칙 기반 분기 | §4.2 Routing |
| research에서 참여자 수만큼 같은 Node를 실행하는 `Send` (토론은 서로의 말을 읽어야 하므로 순차) | §4.3 Parallelization · §4.5 Send |
| 고정 Goal, `goal_met`과 승인 비율로 점검 | §5.1 Goal Setting & Monitoring |
| 생성(개인 에이전트)과 평가(judge)의 분리, loop의 정지 조건 | §5.2 Reflection |
| 교훈을 list로 누적해 다음 시도에서 재사용 | §5.3 Reflexion |
| `interrupt`, Checkpointer와 thread_id, `Command(resume)`, 재개 시 Node 재실행 | §5.4 HITL |
| 분석 → 병렬 Worker → 성찰 → 사람 검토의 조합 | §5.6 Pattern Integration |
| supervisor가 과제(쟁점)와 발언자를 배정하고 결과를 받아 다음 단계를 결정, 평가는 judge로 분리 | §6.3 Supervisor Pattern |

## 구현과의 대응

실제 서비스([travel_app/graph.py](../../travel_app/graph.py))는 위 설계를 그대로 따르되, 웹 서비스라서 두 가지를 다르게 구현한다.

- **Checkpointer 대신 방 저장소.** 방 하나가 State이고 방 코드가 `thread_id`다. `interrupt` 대신 사람을 기다리는 곳에서 그래프 실행을 끝내고, 입력이 오면 저장된 방 상태에서 다음 Node를 골라(`step_of`) 이어 간다. 재시작해도 같은 자리에서 이어진다.
- **토론의 한 차례 = Node 실행 한 번.** `personal_agent`(말을 쓴다) → `speak`(말풍선을 하나씩 내보낸다)를 되풀이하고, 간격은 스레드를 재우지 않고 다음 실행 시각으로 저장한다.

| 설계의 Node | 구현 |
| --- | --- |
| planner | `Workflow.planner` |
| supervisor (research 배정 · 쟁점 추출 · 토론 열기와 닫기) | `Workflow.research`(Send × N) · `Workflow.verify` · `Workflow.supervisor` · `decisions.find_issues` |
| personal_agent (collect_conditions) | 조건 입력 화면과 [actions.py](../../travel_app/actions.py)의 `form` · `chat` · `summarize` · `submit` |
| personal_agent (research: agent ⇄ tools) | `Workflow.build_personal_agent` · `research_agent` · `research_tools` |
| personal_agent (debate) | `Workflow.personal_agent` · `Workflow.speak` · `Workflow.next_speaker` |
| 끼어들기 | actions.py의 `intervene` · `hold`, store.py의 `reopen_debate` |
| judge (분기 · evaluate · compromise · select_top3 · Goal 점검) | [judge.py](../../travel_app/judge.py)의 `case_for`(mode) · `analysis_for` · `second_thought` · `settle` · `goal_check`, `Workflow.judge` · `Workflow.find_compromise`, `decisions.fairness` |
| hitl_review | 승인 / 거부 화면과 actions.py의 `vote`, `decisions.tally` |
| reflect · advance | `Workflow.reflect` · `Workflow.advance` |
