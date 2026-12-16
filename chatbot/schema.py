"""브라우저 → /api/chat 요청 본문의 모양."""

from pydantic import BaseModel, Field


class Message(BaseModel):
    role: str                          # "user" | "assistant"
    content: str
    images: list[str] | None = None    # base64 이미지 (접두어 없음, Ollama 형식 그대로)


class ChatRequest(BaseModel):
    messages: list[Message]                               # 지금 대화의 전체 기록
    think: bool = True                                    # 추론 과정 받기
    reflect: bool | None = None                           # 답변 점검 (None → config.json 의 agent.reflect)
    session_id: str | None = Field(None, max_length=64)  # 대화 id (DB 저장용). 없으면 저장 안 함
    switches: dict[str, bool] = {}                        # 서버 이름 → 화면 스위치 켜짐 여부
    sliders: dict[str, int] = {}                          # 서버 이름 → 화면 슬라이더 값
