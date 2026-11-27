// 키 없이 화면을 확인하기 위한 서버: 가짜 AI와 가짜 장소 데이터를 꽂고 띄운다.  실행: npm run mock
// 실제 서비스와 달리 대리인의 말은 "발언 지시"가 그대로 나온다. 화면과 흐름만 볼 때 쓴다.
for (const k of ['ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'OPENAI_API_KEY', 'GEMINI_API_KEY', 'GOOGLE_MAPS_API_KEY', 'GOOGLE_PLACES_API_KEY', 'SERPAPI_API_KEY', 'SERPAPI_KEY']) process.env[k] = '';
const { setAiMock } = await import('../server/ai.js');
const { setPlacesMock } = await import('../server/places.js');
const { setHotelsMock } = await import('../server/hotels.js');
const { aiMock, placesMock, hotelsMock } = await import('./fixtures.js');
const slow = (fn, ms) => async (...a) => { await new Promise((r) => setTimeout(r, ms)); return fn(...a); };
setAiMock(slow(aiMock(), Number(process.env.MOCK_AI_MS ?? 400)));
setPlacesMock(placesMock());
if (process.env.MOCK_HOTELS !== '0') setHotelsMock(hotelsMock()); // MOCK_HOTELS=0: 숙박 요금 조회가 꺼진 서버를 흉내 낸다
await import('../server/index.js');
