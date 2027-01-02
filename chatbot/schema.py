"""브라우저 → /api/chat 요청 본문의 모양."""

from typing import Literal

from pydantic import BaseModel, Field

from config import CONFIG


class Message(BaseModel):
    role: Literal["user", "assistant"]   # system · tool 은 서버만 만든다 (안내문이나 도구 결과를 꾸며 보내지 못하게)
    content: str
    images: list[str] | None = None    # base64 이미지 (접두어 없음, Ollama 형식 그대로)
    picture: dict | None = None        # 이 답변에서 그린 그림의 도구 인자 (서버가 done 이벤트로 준 것을 그대로 돌려받는다)


class ChatRequest(BaseModel):
    messages: list[Message] = Field(min_length=1)         # 지금 대화의 전체 기록. 마지막이 이번 질문
    model: str = Field(CONFIG.ollama.model, max_length=200)   # 답할 모델 (화면 메뉴의 "모델", chatbot/models.py)
    think: bool = True                                    # 추론 과정 받기
    reflect: bool | None = None                           # 답변 점검 (None → config.json 의 agent.reflect)
    session_id: str | None = Field(None, max_length=64)  # 대화 id (DB 저장용). 없으면 저장 안 함
    request_id: str | None = Field(None, max_length=64)  # 이 질문의 id. 끊긴 답변을 이어 받을 때 쓴다
    switches: dict[str, bool] = {}                        # 서버 이름 → 화면 스위치 켜짐 여부
