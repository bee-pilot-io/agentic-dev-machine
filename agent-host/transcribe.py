"""Sprachnachricht → Text, lokal mit faster-whisper (läuft im venv des Agent-Hosts).
Aufruf: venv/bin/python transcribe.py <audiodatei> [modell]"""
import sys
from pathlib import Path

from faster_whisper import WhisperModel

audio = sys.argv[1]
name = sys.argv[2] if len(sys.argv) > 2 else "large-v3-turbo"
model = WhisperModel(name, device="cpu", compute_type="int8", cpu_threads=8,
                     download_root=str(Path.home() / "agent-host" / "models"))
segments, _ = model.transcribe(audio, language="de", vad_filter=True, beam_size=5)
print(" ".join(s.text.strip() for s in segments).strip())
