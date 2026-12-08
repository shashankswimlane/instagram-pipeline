from fastapi import APIRouter, HTTPException

from core import GroqVisionService
from schemas import ChatFollowupRequest, ChatFollowupResponse

router = APIRouter(prefix="/api", tags=["Chat Services"])

@router.post("/chat-followup", response_model=ChatFollowupResponse)
async def chat_followup(req: ChatFollowupRequest):
    """Multi-turn conversational Q&A endpoint retaining visual memory context of video analysis."""
    try:
        groq_service = GroqVisionService()
        # Groq's free tier caps input at ~7k tokens/min: resend only the last 4 turns, each bounded.
        recent = [type(h)(role=h.role, content=h.content[:1500]) for h in req.history[-4:]]
        reply_text = groq_service.chat_followup(
            filename=req.filename,
            question=req.question,
            initial_analysis=req.initial_analysis,
            history=recent
        )
        return ChatFollowupResponse(status="success", reply=reply_text)
    except Exception as e:
        if getattr(e, "status_code", None) == 429:
            raise HTTPException(status_code=429, detail="Groq rate limit reached (tokens per minute or per day). Wait a few minutes and try again.")
        raise HTTPException(status_code=500, detail=f"Groq Chat Error: {str(e)}")
