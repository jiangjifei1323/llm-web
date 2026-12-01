"""统一消息流请求模型。"""

from pydantic import BaseModel, Field

from .chat import ChatMessage


class MessageStreamRequest(BaseModel):
    message: str = Field(min_length=1, max_length=8000)
    history: list[ChatMessage] = Field(default_factory=list, max_length=40)
    conversation_id: str | None = None
