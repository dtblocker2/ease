import asyncio, queue, threading
import sounddevice as sd
from kokoro_onnx import Kokoro

import os
BASE = os.path.dirname(os.path.abspath(__file__))

kokoro = Kokoro(
    os.path.join(BASE, "kokoro-v1.0.onnx"),
    os.path.join(BASE, "voices-v1.0.bin"),
)

q = queue.Queue()

async def speak(text):
    stream = kokoro.create_stream(
        text, voice="af_heart", speed=1.0, lang="en-us"
    )
    async for samples, sample_rate in stream:
        sd.play(samples, sample_rate)
        sd.wait()

def worker():
    while True:
        text = q.get()
        asyncio.run(speak(text))
        q.task_done()

threading.Thread(target=worker, daemon=True).start()

print("Type text and press Enter. Ctrl+C to quit.")
while True:
    q.put(input("> "))