"""Knowing who is talking from their voice, on this box only (nothing is sent anywhere).

A speaker model (sherpa-onnx, on the CPU) turns a recording into a voiceprint: a vector that is
close for the same voice and far for others. Each person's prints come from their kept chat
answers, "learn my voice" recordings, and commands SARA was sure about (app.voiceid.prints).
A new recording is compared with them while it is being transcribed (app.voiceid.match): she is
sure, unsure between a few people (she asks, when it matters), or doesn't know the voice.
"""

from app.voiceid.engine import enabled, listen
from app.voiceid.match import VoiceMatch, hear

__all__ = ["VoiceMatch", "enabled", "hear", "listen"]
