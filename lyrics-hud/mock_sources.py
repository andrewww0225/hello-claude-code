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


def feed():
    sys.stdout.reconfigure(encoding="utf-8")  # the HUD reads the feed as UTF-8
    start = time.time()
    while True:
        # snapshot taken once per loop of the song, like Windows does on track start
        loop_start = start + ((time.time() - start) // DURATION) * DURATION
        # each 20 s: playing for 8 s, then paused for 12 s (to test auto-hide)
        status = "Playing" if (time.time() - start) % 20 < 8 else "Paused"
        s = {"app": "com.github.th-ch.youtube-music", "title": "測試歌曲", "artist": "Mock Artist",
             "album": "", "status": status, "pos": 0.0, "end": DURATION, "updated": loop_start}
        print(json.dumps([s], ensure_ascii=False), flush=True)
        time.sleep(0.3)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "lrclib":
        ThreadingHTTPServer(("127.0.0.1", 26999), Lrclib).serve_forever()
    else:
        feed()
