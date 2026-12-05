"""Fake data sources for testing the HUD without music playing.

  py mock_sources.py lrclib   -> fake LRCLIB on http://127.0.0.1:26999
  py mock_sources.py feed     -> prints fake Windows media sessions (used via LYRICS_HUD_FEED)

  set LYRICS_HUD_LRCLIB=http://127.0.0.1:26999
  set LYRICS_HUD_FEED=<path to this file>   (the HUD runs it with "feed" mode by default)
"""
import json
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DURATION = 40
LRC = "\n".join(f"[00:{i * 3:02d}.00]" + ("" if i % 4 == 3 else  # every 4th line: interlude
                                          f"測試歌詞第 {i + 1} 行 — 這是一段用來檢查換行與字型的句子")
                for i in range(13))


class Lrclib(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        body = json.dumps([{"id": 1, "trackName": "測試歌曲", "artistName": "Mock Artist",
                            "duration": DURATION, "instrumental": False, "plainLyrics": "x",
                            "syncedLyrics": LRC}], ensure_ascii=False).encode()
        self.send_response(200 if self.path.startswith("/api/search") else 404)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


APP = "com.github.th-ch.youtube-music"


def feed():
    """Fake sessions. Until the first playback command: plays 8 s, pauses 12 s,
    repeat (to test auto-hide). Commands on stdin ("next <app>" etc.) then
    change the song number / pause state, and are appended to the file named
    by LYRICS_HUD_MOCK_LOG if set."""
    import os
    import threading
    sys.stdout.reconfigure(encoding="utf-8")  # the HUD reads the feed as UTF-8
    start = time.time()
    st = {"song": 1, "paused": None, "start": start}  # paused None = automatic cycle

    def read_commands():
        for raw in sys.stdin.buffer:
            line = raw.decode("utf-8").strip()
            if os.environ.get("LYRICS_HUD_MOCK_LOG"):
                with open(os.environ["LYRICS_HUD_MOCK_LOG"], "a", encoding="utf-8") as f:
                    f.write(f"{time.time():.2f} {line}\n")
            cmd, _, app = line.partition(" ")
            if app != APP:
                continue
            if cmd == "next":
                st["song"], st["start"] = st["song"] + 1, time.time()
            elif cmd == "prev":
                st["song"], st["start"] = max(1, st["song"] - 1), time.time()
            elif cmd == "playpause":
                st["paused"] = not st["paused"] if st["paused"] is not None else True

    threading.Thread(target=read_commands, daemon=True).start()
    while True:
        # snapshot taken once per loop of the song, like Windows does on track start
        loop_start = st["start"] + ((time.time() - st["start"]) // DURATION) * DURATION
        if st["paused"] is None:  # each 20 s: playing for 8 s, then paused for 12 s
            status = "Playing" if (time.time() - start) % 20 < 8 else "Paused"
        else:
            status = "Paused" if st["paused"] else "Playing"
        s = {"app": APP, "title": f"測試歌曲 {st['song']}", "artist": "Mock Artist",
             "album": "", "status": status, "pos": 0.0, "end": DURATION, "updated": loop_start}
        print(json.dumps([s], ensure_ascii=False), flush=True)
        time.sleep(0.3)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "lrclib":
        ThreadingHTTPServer(("127.0.0.1", 26999), Lrclib).serve_forever()
    else:
        feed()
