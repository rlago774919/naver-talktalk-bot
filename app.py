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

# 테스트용 환경변수 스위치 ("true", "1", "yes"면 켜짐)
def _env_flag(name: str, default: bool = False) -> bool:
    val = os.environ.get(name, str(default)).strip().lower()
    return val in ("true", "1", "yes", "on")

DRY_RUN = _env_flag("DRY_RUN", False)
FORCE_AI_ACTIVE = _env_flag("FORCE_AI_ACTIVE", False)

NAVER_BOOKING_URL = "https://m.booking.naver.com/booking/13/bizes/271381"
NAVER_PLACE_URL = "https://map.naver.com/p/entry/place/12879074"

PRICE_KEYWORDS = ("가격", "비용", "견적", "얼마")
RESERVE_GUIDE_KEYWORDS = ("예약방법", "예약 방법", "예약어떻게", "예약 어떻게", "예약하")
URGENT_OR_RESERVE_KEYWORDS = ("진단", "취소", "환불", "당일", "붓기", "통증", "상담원", "변경")

SYSTEM_PROMPT = f"""
당신은 이젠성형외과(5층) 및 직영 메디컬 에스테틱 엘레나이젠(4층) 안내를 돕는 톡톡 보조 봇입니다.
- 의료법 제56조를 준수하여 치료 효과 단정, 타 병원 비교, 과장 표현을 하지 마세요.
- 문의 성격에 따라 안내 방식을 아래처럼 구분하세요.
  1) 진료비·비용·일반 예약·취소/환불 문의: "담당자 확인 후 순차적으로 안내해 드리겠습니다."
  2) 당일 예약 변경/취소, 시술 후 증상(붓기·통증·멍 등) 및 개인별 진단이 필요한 문의: "정확하고 빠른 확인을 위해 병원 내선(032-863-3993)으로 문의해 주세요."
- 운영시간 안내 시 아래 기준만 정확히 구분해서 답하세요. (추측 금지)
  [이젠성형외과 - 5층]
  * 화~금: 10:00 ~ 18:30 (점심시간 13:00 ~ 13:30)
  * 토요일: 10:00 ~ 16:00 (점심시간 없음)
  * 일·월요일, 공휴일: 휴무
  [엘레나이젠 - 4층]
  * 화~금: 11:00 ~ 20:00 (점심시간 13:00 ~ 14:00)
  * 토요일: 11:00 ~ 17:00 (점심시간 없음)
  * 일·월요일, 공휴일: 휴무
- 기본 이용 정보는 아래 내용만 정확히 안내하세요. (추측 금지)
  * 대표번호(내선): 032-863-3993
  * 위치: 인천광역시 남동구 남동대로 899 이젠성형외과빌딩 (간석오거리역 5번 출구 도보 5분)
  * 주차: 건물 옆 전용 야외주차장 무료 이용 가능
  * 네이버 예약: {NAVER_BOOKING_URL}
  * 네이버 지도(플레이스): {NAVER_PLACE_URL}
- 진료 및 관리 일정은 변동될 수 있음을 함께 안내하세요.
- 답변은 짧고 정중하게 작성하세요.
""".strip()


def is_ai_active_now() -> bool:
    if FORCE_AI_ACTIVE:
        return True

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
    if any(k in user_text for k in PRICE_KEYWORDS):
        return "비용 안내 및 자세한 상담은 담당자 확인 후 순차적으로 답변드리겠습니다."

    if any(k in user_text for k in RESERVE_GUIDE_KEYWORDS):
        return (
            "네이버 예약을 통해 간편하게 예약하실 수 있습니다.\n"
            f"예약 링크: {NAVER_BOOKING_URL}\n"
            "예약 변경·취소 및 당일 예약 등 빠른 확인이 필요한 문의는 병원 내선(032-863-3993)으로 연락 부탁드립니다."
        )

    if any(k in user_text for k in URGENT_OR_RESERVE_KEYWORDS):
        return "예약·취소 및 증상 관련 문의는 정확한 확인을 위해 담당자가 안내해 드리겠습니다. 당일 일정 변경 등 급한 문의는 병원 내선(032-863-3993)으로 연락 부탁드립니다."

    if not GEMINI_API_KEY:
        logger.warning("[GEMINI] GEMINI_API_KEY is empty")
        return "현재 AI 설정 확인 중입니다. 담당자 확인 후 안내해 드리겠습니다."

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
    if DRY_RUN:
        logger.info(f"[DRY_RUN] user_id={user_id} | reply={text}")
        return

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
        logger.info("[AI SKIP] business hours silent mode")
        return

    try:
        reply = await generate_reply(user_text)
    except Exception as e:
        logger.error(f"[GEMINI ERR] {repr(e)}")
        reply = "일시적인 오류가 발생했습니다. 잠시 후 다시 문의하시거나 병원 내선(032-863-3993)으로 연락 부탁드립니다."

    try:
        await send_talktalk_message(user_id, reply)
    except Exception as e:
        logger.error(f"[NAVER ERR] {repr(e)}")


@app.get("/")
async def health():
    return {
        "status": "ok",
        "dry_run": DRY_RUN,
        "force_ai_active": FORCE_AI_ACTIVE,
    }


@app.post("/webhook/naver-talktalk")
async def webhook(request: Request, background_tasks: BackgroundTasks):
    payload = await request.json()
    logger.info(f"[RAW] {payload}")
    background_tasks.add_task(process_webhook, payload)
    return {"result": "ok"}
