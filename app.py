from datetime import datetime, time, timedelta, timezone
import logging
import os
from fastapi import BackgroundTasks, FastAPI, Request
import httpx

app = FastAPI()
logger = logging.getLogger("uvicorn.error")

KST = timezone(timedelta(hours=9))

NAVER_TALK_API_KEY = os.environ.get("NAVER_TALK_API_KEY", "").strip()
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
NAVER_TALK_SEND_URL = "https://gw.talk.naver.com/chatbot/v1/event"
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3-flash-preview").strip()

HANDOFF_KEYWORDS = ("가격", "비용", "견적", "진단", "예약", "취소", "환불", "상담원")

SYSTEM_PROMPT = """
당신은 이젠성형외과 및 엘레나이젠 안내를 돕는 톡톡 보조 봇입니다.
- 의료법 제56조를 준수하여 치료 효과 단정, 타 병원 비교, 과장 표현을 하지 마세요.
- 진료비·개인별 진단·예약 변경/취소는 반드시 상담원 연결이 필요하다고 안내하세요.
- 운영시간 안내 시 아래 기준만 정확히 답하세요. (추측 금지)
  * 화~금: 10:00 ~ 18:30 (점심시간 13:00 ~ 13:30)
  * 토요일: 10:00 ~ 16:00 (점심시간 없음)
  * 일·월요일, 공휴일: 휴무
- 진료 일정은 변동될 수 있으니 정확한 예약·방문 확인은 상담원 연결을 안내하세요.
- 답변은 짧고 정중하게 작성하세요.
""".strip()


def is_ai_active_now() -> bool:
    now = datetime.now(KST)
    weekday = now.weekday()  # 월=0, 화=1, 수=2, 목=3, 금=4, 토=5, 일=6
    t = now.time()

    # 화~금 (1~4)
    if weekday in (1, 2, 3, 4):
        in_morning = time(10, 0) <= t < time(13, 0)
        in_afternoon = time(13, 30) <= t < time(18, 30)
        return not (in_morning or in_afternoon)

    # 토요일 (5) - 점심시간 없음
    if weekday == 5:
        in_saturday = time(10, 0) <= t < time(16, 0)
        return not in_saturday

    # 일요일(6), 월요일(0) - 휴무이므로 하루 종일 AI 작동
    return True


async def generate_reply(user_text: str) -> str:
    if any(k in user_text for k in HANDOFF_KEYWORDS):
        return "문의하신 내용은 정확한 확인을 위해 상담원에게 연결해 드릴게요. 잠시만 기다려 주세요."

    if not GEMINI_API_KEY:
        logger.warning("[GEMINI] GEMINI_API_KEY is empty")
        return "현재 AI 설정 확인 중입니다. 상담원 연결을 이용해 주세요."

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"
    async with httpx.AsyncClient(timeout=25.0) as client:
        res = await client.post(
            url,
            headers={
                "x-goog-api-key": GEMINI_API_KEY,
                "Content-Type": "application/json",
            },
            json={
                "system_instruction": {"parts": [{"text": SYSTEM_PROMPT}]},
                "contents": [{"role": "user", "parts": [{"text": user_text}]}],
            },
        )
        logger.info(f"[GEMINI] status={res.status_code} body={res.text[:500]}")
        res.raise_for_status()
        data = res.json()

    candidates = data.get("candidates") or []
    parts = ((candidates[0].get("content") or {}).get("parts") or []) if candidates else []
    text = "".join(p.get("text", "") for p in parts if isinstance(p, dict)).strip()
    return text or "안내를 준비 중입니다. 잠시 후 다시 문의해 주세요."


async def send_talktalk_message(user_id: str, text: str) -> None:
    if not NAVER_TALK_API_KEY or not user_id:
        logger.warning(f"[NAVER SEND] missing key or user_id: user_id={user_id}")
        return

    async with httpx.AsyncClient(timeout=15.0) as client:
        res = await client.post(
            NAVER_TALK_SEND_URL,
            headers={
                "Authorization": NAVER_TALK_API_KEY,
                "Content-Type": "application/json;charset=UTF-8",
            },
            json={
                "event": "send",
                "user": user_id,
                "textContent": {"text": text},
            },
        )
        logger.info(f"[NAVER SEND] status={res.status_code} body={res.text}")


async def process_webhook(payload: dict) -> None:
    event = payload.get("event")
    if event != "send":
        logger.info(f"[SKIP] event={event}")
        return

    user_id = payload.get("user", "")
    text_content = payload.get("textContent") or {}
    user_text = (text_content.get("text") or "").strip()
    if not user_text:
        logger.info("[SKIP] empty user_text")
        return

    if not is_ai_active_now():
        logger.info("[AI SKIP] business hours silent mode (09:30 ~ 19:00 KST)")
        return

    try:
        reply = await generate_reply(user_text)
    except Exception as e:
        logger.error(f"[GEMINI ERR] {repr(e)}")
        reply = "일시적인 오류가 발생했습니다. 상담원 연결을 이용해 주세요."

    try:
        await send_talktalk_message(user_id, reply)
    except Exception as e:
        logger.error(f"[NAVER ERR] {repr(e)}")


@app.get("/")
async def health():
    return {"status": "ok"}


@app.post("/webhook/naver-talktalk")
async def webhook(request: Request, background_tasks: BackgroundTasks):
    payload = await request.json()
    logger.info(f"[RAW] {payload}")
    background_tasks.add_task(process_webhook, payload)
    return {"result": "ok"}
