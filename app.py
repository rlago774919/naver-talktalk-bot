import os
from fastapi import BackgroundTasks, FastAPI, Request
import httpx

app = FastAPI()

NAVER_TALK_API_KEY = os.environ.get("NAVER_TALK_API_KEY", "")
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "")

HANDOFF_KEYWORDS = ("가격", "비용", "견적", "진단", "예약", "취소", "환불", "상담원")

SYSTEM_PROMPT = """
당신은 이젠성형외과 및 엘레나이젠 안내를 돕는 톡톡 보조 봇입니다.
- 의료법 제56조를 준수하여 치료 효과 단정, 타 병원 비교, 과장 표현을 하지 마세요.
- 진료비·개인별 진단·예약 변경/취소는 반드시 상담원 연결이 필요하다고 안내하세요.
- 답변은 짧고 정중하게 작성하세요.
""".strip()


async def generate_reply(user_text: str) -> str:
    if any(k in user_text for k in HANDOFF_KEYWORDS):
        return "문의하신 내용은 정확한 확인을 위해 상담원에게 연결해 드릴게요. 잠시만 기다려 주세요."

    if not OPENAI_API_KEY:
        return "현재 AI 설정 확인 중입니다. 상담원 연결을 이용해 주세요."

    async with httpx.AsyncClient(timeout=20.0) as client:
        res = await client.post(
            "https://api.openai.com/v1/responses",
            headers={
                "Authorization": f"Bearer {OPENAI_API_KEY}",
                "Content-Type": "application/json",
            },
            json={
                "model": "gpt-4o-mini",
                "instructions": SYSTEM_PROMPT,
                "input": user_text,
            },
        )
        res.raise_for_status()
        data = res.json()

    text = data.get("output_text", "").strip()
    return text or "안내를 준비 중입니다. 잠시 후 다시 문의해 주세요."


async def send_talktalk_message(user_id: str, text: str) -> None:
    if not NAVER_TALK_API_KEY or not user_id:
        print("[WARN] Missing NAVER_TALK_API_KEY or user_id")
        return

    async with httpx.AsyncClient(timeout=15.0) as client:
        res = await client.post(
            "https://gw.partner.talk.naver.com/chatbot/v1/send",
            headers={
                "Authorization": f"Bearer {NAVER_TALK_API_KEY}",
                "Content-Type": "application/json",
            },
            json={
                "event": "send",
                "user": user_id,
                "textContent": {"text": text},
            },
        )
        print(f"[NAVER SEND] status={res.status_code} body={res.text}")


async def process_webhook(payload: dict) -> None:
    print("[PAYLOAD]", payload)
    event = payload.get("event")
    if event != "send":
        return

    user_id = payload.get("user", "")
    text_content = payload.get("textContent") or {}
    user_text = (text_content.get("text") or "").strip()
    if not user_text:
        return

    try:
        reply = await generate_reply(user_text)
    except Exception:
        reply = "일시적인 오류가 발생했습니다. 상담원 연결을 이용해 주세요."

    try:
        await send_talktalk_message(user_id, reply)
    except Exception:
        pass


@app.get("/")
async def health():
    return {"status": "ok"}


@app.post("/webhook/naver-talktalk")
async def webhook(request: Request, background_tasks: BackgroundTasks):
    payload = await request.json()
    background_tasks.add_task(process_webhook, payload)
    return {"result": "ok"}
