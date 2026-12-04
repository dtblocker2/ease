import os
import re
import queue
import threading
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

import sounddevice as sd
from kokoro_onnx import Kokoro

BASE = os.path.dirname(os.path.abspath(__file__))
MODEL = os.path.join(BASE, "kokoro-v1.0.onnx")
VOICES = os.path.join(BASE, "voices-v1.0.bin")

# First letter(s) of the voice name -> language code
LANGS = {
    "af": "en-us", "am": "en-us", "bf": "en-gb", "bm": "en-gb",
    "ef": "es", "em": "es", "ff": "fr-fr", "hf": "hi", "hm": "hi",
    "if": "it", "im": "it", "jf": "ja", "jm": "ja",
    "pf": "pt-br", "pm": "pt-br", "zf": "cmn", "zm": "cmn",
}


def split_sentences(text):
    """Return (start, end) character spans, one per sentence/line."""
    spans, start = [], 0
    for m in re.finditer(r"(?<=[.!?])\s+|\n+", text):
        if text[start:m.start()].strip():
            spans.append((start, m.start()))
        start = m.end()
    if text[start:].strip():
        spans.append((start, len(text)))
    return spans


class ReaderApp:
    def __init__(self, root):
        self.root = root
        self.root.title("Kokoro Reader")
        self.root.geometry("760x560")
        self.kokoro = None
        self.flag = None  # stop flag of the current run

        # ---- top bar ----
        bar = ttk.Frame(root, padding=8)
        bar.pack(fill="x")

        ttk.Button(bar, text="Open .txt", command=self.open_file).pack(side="left")
        self.play_btn = ttk.Button(bar, text="Play", command=self.play, state="disabled")
        self.play_btn.pack(side="left", padx=(8, 0))
        self.stop_btn = ttk.Button(bar, text="Stop", command=self.stop, state="disabled")
        self.stop_btn.pack(side="left", padx=(4, 0))

        ttk.Label(bar, text="Voice").pack(side="left", padx=(16, 4))
        self.voice_var = tk.StringVar(value="af_heart")
        self.voice_box = ttk.Combobox(bar, textvariable=self.voice_var, width=12,
                                      values=["af_heart"], state="readonly")
        self.voice_box.pack(side="left")

        ttk.Label(bar, text="Speed").pack(side="left", padx=(16, 4))
        self.speed_var = tk.DoubleVar(value=1.0)
        ttk.Scale(bar, from_=0.6, to=1.4, variable=self.speed_var, length=120,
                  command=lambda v: self.speed_lbl.config(text=f"{float(v):.2f}x")
                  ).pack(side="left")
        self.speed_lbl = ttk.Label(bar, text="1.00x", width=6)
        self.speed_lbl.pack(side="left")

        # ---- text area ----
        frame = ttk.Frame(root, padding=(8, 0, 8, 0))
        frame.pack(fill="both", expand=True)
        self.text = tk.Text(frame, wrap="word", font=("Segoe UI", 13), undo=True,
                            padx=10, pady=10)
        scroll = ttk.Scrollbar(frame, command=self.text.yview)
        self.text.config(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.text.pack(side="left", fill="both", expand=True)
        self.text.tag_config("current", background="#ffe066", foreground="#000000")

        # ---- status ----
        self.status = tk.StringVar(value="Loading Kokoro model...")
        ttk.Label(root, textvariable=self.status, padding=8).pack(fill="x")

        threading.Thread(target=self.load_model, daemon=True).start()
        root.protocol("WM_DELETE_WINDOW", self.on_close)

    # ---------- model ----------
    def load_model(self):
        try:
            k = Kokoro(MODEL, VOICES)
            voices = sorted(k.get_voices())
        except Exception as e:
            self.root.after(0, lambda: self.status.set(f"Model error: {e}"))
            return
        self.kokoro = k

        def ready():
            self.voice_box.config(values=voices)
            if "af_heart" in voices:
                self.voice_var.set("af_heart")
            elif voices:
                self.voice_var.set(voices[0])
            self.play_btn.config(state="normal")
            self.status.set("Ready. Open a .txt file or paste text. "
                            "Click in the text to start from that point.")
        self.root.after(0, ready)

    # ---------- file ----------
    def open_file(self):
        path = filedialog.askopenfilename(filetypes=[("Text files", "*.txt"), ("All files", "*.*")])
        if not path:
            return
        data = None
        for enc in ("utf-8", "utf-8-sig", "cp1252"):
            try:
                with open(path, "r", encoding=enc) as f:
                    data = f.read()
                break
            except UnicodeDecodeError:
                continue
        if data is None:
            messagebox.showerror("Error", "Could not read that file.")
            return
        self.stop()
        self.text.delete("1.0", "end")
        self.text.insert("1.0", data)
        self.text.mark_set("insert", "1.0")
        self.status.set(f"Loaded {os.path.basename(path)}")

    # ---------- playback ----------
    def play(self):
        if self.kokoro is None or (self.flag and not self.flag.is_set()):
            return
        text = self.text.get("1.0", "end-1c")
        offset = len(self.text.get("1.0", "insert"))  # start from cursor
        spans = [s for s in split_sentences(text) if s[1] > offset]
        if not spans:
            self.status.set("Nothing to read from this point.")
            return

        voice = self.voice_var.get()
        speed = round(float(self.speed_var.get()), 2)
        lang = LANGS.get(voice[:2], "en-us")

        self.flag = flag = threading.Event()
        q = queue.Queue(maxsize=2)  # synthesize a little ahead of playback
        threading.Thread(target=self.producer, args=(text, spans, voice, speed, lang, q, flag),
                         daemon=True).start()
        threading.Thread(target=self.player, args=(q, flag), daemon=True).start()
        self.play_btn.config(state="disabled")
        self.stop_btn.config(state="normal")
        self.status.set("Reading...")

    def producer(self, text, spans, voice, speed, lang, q, flag):
        def put(item):
            while not flag.is_set():
                try:
                    q.put(item, timeout=0.2)
                    return
                except queue.Full:
                    pass

        for a, b in spans:
            if flag.is_set():
                break
            segment = text[a:b].strip()
            try:
                samples, sr = self.kokoro.create(segment, voice=voice, speed=speed, lang=lang)
            except Exception as e:
                put(("error", str(e)))
                break
            put(("audio", (a, b), samples, sr))
        put(None)

    def player(self, q, flag):
        error = None
        while not flag.is_set():
            try:
                item = q.get(timeout=0.2)
            except queue.Empty:
                continue
            if item is None:
                break
            if item[0] == "error":
                error = item[1]
                break
            _, (a, b), samples, sr = item
            self.root.after(0, self.highlight, a, b)
            sd.play(samples, sr)
            sd.wait()
        self.root.after(0, self.finished, flag, error)

    def highlight(self, a, b):
        self.text.tag_remove("current", "1.0", "end")
        self.text.tag_add("current", f"1.0+{a}c", f"1.0+{b}c")
        self.text.see(f"1.0+{a}c")

    def finished(self, flag, error):
        if self.flag is not flag:  # a newer run already started
            return
        flag.set()
        self.text.tag_remove("current", "1.0", "end")
        self.play_btn.config(state="normal")
        self.stop_btn.config(state="disabled")
        self.status.set(f"Error: {error}" if error else "Done.")

    def stop(self):
        if self.flag:
            self.flag.set()
        sd.stop()
        self.text.tag_remove("current", "1.0", "end")
        if self.kokoro is not None:
            self.play_btn.config(state="normal")
        self.stop_btn.config(state="disabled")
        self.status.set("Stopped.")

    def on_close(self):
        self.stop()
        self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    ReaderApp(root)
    root.mainloop()