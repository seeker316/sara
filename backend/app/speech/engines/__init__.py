"""Speech engines (text to speech), by the name used for `engine:` in models.yaml."""

from app.speech.base import SpeechEngine
from app.speech.engines.gemini_speech import GeminiSpeechEngine
from app.speech.engines.openai_speech import OpenAISpeechEngine
from app.speech.engines.piper import PiperEngine

ENGINES: dict[str, type[SpeechEngine]] = {
    "piper": PiperEngine,
    "openai_speech": OpenAISpeechEngine,
    "gemini_speech": GeminiSpeechEngine,
}
