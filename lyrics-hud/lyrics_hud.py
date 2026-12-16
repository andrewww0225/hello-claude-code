"""Lyrics HUD - a small floating, click-through synced-lyrics window.
Python standard library only.

Song + playback position come from Windows' media controls (the media flyout
you see when pressing a volume key), read by smtc_feed.ps1. Works with Pear
Desktop (YouTube Music desktop app) and YouTube Music in Edge; no API server.
Lyrics come from LRCLIB (https://lrclib.net); when it has no synced lyrics,
NetEase Cloud Music is tried next. Japanese lyrics get small kana readings
(furigana) above the kanji, from the analyzer built into Windows (yomi.ps1).

Drag the dotted grip in the top-right corner to move it (right-click it for a menu).
Hover over the cover for previous / play-pause / next buttons.
Global hotkeys:
  Ctrl+Alt+L  show / hide the drag grip
  Ctrl+Alt+H  hide / show
  Ctrl+Alt+P  play / pause
  Ctrl+Alt+B  previous song              Ctrl+Alt+N  next song
  Ctrl+Alt+]  lyrics 0.25 s earlier      Ctrl+Alt+[  lyrics 0.25 s later
  Ctrl+Alt+=  bigger text                Ctrl+Alt+-  smaller text
  Ctrl+Alt+Q  quit
"""
from __future__ import annotations

import bisect
import ctypes
import ctypes.wintypes as wt
import difflib
import functools
import json
import logging
import os
import queue
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request

LRCLIB = os.environ.get("LYRICS_HUD_LRCLIB", "https://lrclib.net")
NETEASE = os.environ.get("LYRICS_HUD_NETEASE", "https://music.163.com")
USER_AGENT = "lyrics-hud/1.0"
HERE = os.path.dirname(os.path.abspath(__file__))
FEED_SCRIPT = os.path.join(HERE, "smtc_feed.ps1")
YOMI_SCRIPT = os.path.join(HERE, "yomi.ps1")
ENGLISH_LIST = os.path.join(HERE, "katakana_en.tsv")
FEED_OVERRIDE = os.environ.get("LYRICS_HUD_FEED")  # test only: a .py that prints fake sessions
SETTINGS_PATH = os.environ.get("LYRICS_HUD_SETTINGS", os.path.join(HERE, "settings.json"))
LOG_PATH = os.path.join(HERE, "lyrics_hud.log")
DEFAULTS = {"x": None, "y": 60, "width": 760, "alpha": 0.80, "offset": 0.0,
            "font_size": 20, "show_grip": True,
            "auto_hide": True,         # hide when the player is closed
            "hide_after": 10,          # ...after this many seconds
            "hide_when_paused": False, # also hide that long after a pause
            "music_apps_only": True,   # follow YouTube Music only, not other players/videos
            "furigana": True}          # small kana readings above kanji in Japanese lyrics
# App ids that are YouTube Music: Pear Desktop, and the YouTube Music web app in Edge.
YTM_APP_HINTS = ("youtube-music", "cinhimbnkkaeohfgghhklpknlkffjgod")

log = logging.getLogger("lyrics_hud")

# ---------------------------------------------------------------- lyrics ---
_TIME = re.compile(r"\[(\d+):(\d{1,2}(?:[.:]\d+)?)\]")
_WORD_TIME = re.compile(r"<\d+:\d+(?:[.:]\d+)?>")
_OFFSET = re.compile(r"^\[offset:\s*([+-]?\d+)\s*\]$", re.I)


def parse_lrc(text: str) -> list[tuple[float, str]]:
    """LRC text -> sorted [(seconds, line)]. Handles multiple stamps per line,
    [offset:ms] and enhanced <mm:ss.xx> word stamps."""
    out: list[tuple[float, str]] = []
    shift = 0.0
    for raw in (text or "").splitlines():
        s = raw.strip()
        m = _OFFSET.match(s)
        if m:
            shift = int(m.group(1)) / 1000.0
            continue
        stamps = _TIME.findall(s)
        if not stamps:
            continue
        words = _WORD_TIME.sub("", _TIME.sub("", s)).strip()
        for mm, ss in stamps:
            out.append((int(mm) * 60 + float(ss.replace(":", ".")), words))
    out.sort(key=lambda p: p[0])
    return [(t - shift, w) for t, w in out]


def line_index(times: list[float], pos: float) -> int:
    """Index of the line showing at `pos` seconds, -1 before the first line."""
    return bisect.bisect_right(times, pos) - 1


def _split_artists(s: str) -> list[str]:
    parts = re.split(r"\s*(?:&|,|、|/|\bfeat\.?|\bft\.?|\bx\b|和)\s*", (s or "").lower())
    return [p.strip() for p in parts if p.strip()]


def artist_similarity(a: str, b: str) -> float:
    pa, pb = _split_artists(a), _split_artists(b)
    if not pa or not pb:
        return 0.0
    return max(difflib.SequenceMatcher(None, x, y).ratio() for x in pa for y in pb)


SYNC_TOLERANCE = 4.0  # seconds of track-length difference still OK for synced lyrics

# Japanese written in Latin letters ("watashi no koto"): words made only of Japanese
# syllables, plus some words that are common in Japanese and not in English.
_ROMAJI_WORD = re.compile(r"(?:(?:[kgnhbpmr]y|[kgszjtdnhbpmrywf]|sh|ch|ts|kk|ss|tt|pp|ssh|tch|cch)?[aiueoāīūēō]|n(?![aiueo]))+")
_ROMAJI_COMMON = frozenset("wa ga wo ni mo de kara made nai watashi boku kimi anata ore kono sono ano "
                           "koto mono desu shite shita iru ita itta yo ne nani dare doko".split())


def is_romaji(lines) -> bool:
    text = " ".join(w for _, w in lines).lower()
    if re.search(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7a3]", text):
        return False
    words = re.findall(r"[^\W\d_]+", text)
    hits = sum(1 for w in words if _ROMAJI_WORD.fullmatch(w))
    return len(words) >= 5 and hits >= 0.6 * len(words) and len(_ROMAJI_COMMON.intersection(words)) >= 3


def original_only(lines):
    """Some lyrics carry romaji or a translation as a second line at the same time,
    which would replace the Japanese line at once. Keep the Japanese one."""
    if not is_japanese(lines):
        return lines
    best = {}
    for t, w in lines:
        rank = 0 if _KANA.search(w) else 1 if re.search(_KANJI, w) else 2 if w else 3
        if t not in best or rank < best[t][0]:
            best[t] = (rank, w)
    return [(t, w) for t, (_, w) in best.items()]


def pick_best(results, artist: str, duration: float, need_artist: bool = False):
    """Choose the best LRCLIB result. Returns (kind, record) or (None, None).
    kind: 'synced' | 'instrumental' | 'plain'."""
    rank = {"synced": 0, "instrumental": 1, "plain": 2}
    best, best_key = (None, None), None
    for r in results or []:
        sim = artist_similarity(artist, r.get("artistName", ""))
        if need_artist and sim < 0.5:
            continue
        dd = abs((r.get("duration") or 0) - duration) if duration else 0.0
        if r.get("syncedLyrics") and dd <= SYNC_TOLERANCE:
            kind = "synced"
        elif r.get("instrumental"):
            kind = "instrumental"
        elif r.get("plainLyrics") or r.get("syncedLyrics"):
            kind = "plain"  # no timing, or timing from a different-length version
        else:
            continue
        key = (rank[kind], dd, -sim)
        if best_key is None or key < best_key:
            best, best_key = (kind, r), key
    return best


def http_json(url, *, timeout=8.0):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read()
    return json.loads(body) if body else None


def lrclib_search(params: dict):
    return http_json(f"{LRCLIB}/api/search?{urllib.parse.urlencode(params)}") or []


# ------------------------------------------------------------- NetEase ---
# Second source, tried only when LRCLIB has no synced lyrics. Unofficial API:
# if it changes or blocks us, lookups just fall back to LRCLIB's result.
_LCMAP_SIMPLIFIED, _LCMAP_TRADITIONAL = 0x02000000, 0x04000000
_KANA = re.compile(r"[぀-ヿ]")
_CREDIT = re.compile(r"^\s*(?:作词|作詞|作曲|编曲|編曲|词|詞|曲|制作人|製作人|制作|製作|监制|監製|出品|发行|發行|"
                     r"混音|母带|母帶|录音|錄音|和声|和聲|吉他|贝斯|貝斯|鼓|键盘|鍵盤|弦乐|弦樂|配唱|人声|人聲|"
                     r"OP|SP|ISRC|Lyrics?|Lyricist|Compose[rd]?|Arrange[rd]?|Produce[rd]?|Mix(?:ed|ing)?|"
                     r"Master(?:ed|ing)?|Vocals?)(?:\s+by)?\s*(?:/[^:：]{1,12})?\s*[:：]", re.I)


def zh_convert(text: str, simplified: bool) -> str:
    """Traditional <-> Simplified Chinese via Windows (character by character,
    so e.g. 后 stays 后). Returns the text unchanged if Windows can't do it."""
    if not text:
        return text
    try:
        f = ctypes.windll.kernel32.LCMapStringEx
        f.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_wchar_p, ctypes.c_int,
                      ctypes.c_wchar_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
        flag = _LCMAP_SIMPLIFIED if simplified else _LCMAP_TRADITIONAL
        n = f("zh-CN", flag, text, len(text), None, 0, None, None, None)
        buf = ctypes.create_unicode_buffer(n + 1)
        return buf.value if n and f("zh-CN", flag, text, len(text), buf, n, None, None, None) else text
    except (AttributeError, OSError):
        return text


def clean_netease_lines(lines: list[tuple[float, str]]) -> list[tuple[float, str]]:
    """Drop credit lines (作词 : …) and show Chinese lyrics in Traditional
    characters. Lyrics with kana are Japanese and are left as they are."""
    lines = [(t, w) for t, w in lines if not _CREDIT.match(w)]
    if any(_KANA.search(w) for _, w in lines):
        return lines
    return [(t, zh_convert(w, simplified=False)) for t, w in lines]


def netease_get(path: str, params: dict):
    req = urllib.request.Request(f"{NETEASE}{path}?{urllib.parse.urlencode(params)}",
                                 headers={"User-Agent": USER_AGENT, "Referer": "https://music.163.com/"})
    with urllib.request.urlopen(req, timeout=8.0) as r:
        return json.loads(r.read() or b"null")


def netease_search(q: str) -> list[dict]:
    d = netease_get("/api/search/get", {"s": q, "type": 1, "limit": 50}) or {}
    return [{"id": s.get("id"), "name": s.get("name") or "", "duration": (s.get("duration") or 0) / 1000,
             "artist": " & ".join(a.get("name") or "" for a in s.get("artists") or [])}
            for s in (d.get("result") or {}).get("songs") or []]


def netease_lyric(song_id) -> str:
    d = netease_get("/api/song/lyric", {"id": song_id, "lv": 1}) or {}
    return (d.get("lrc") or {}).get("lyric") or ""


def _title_similarity(a: str, b: str) -> float:
    a, b = re.sub(r"\s+", "", a.lower()), re.sub(r"\s+", "", b.lower())
    if a and b and (a in b or b in a):
        return 1.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def netease_artists(artist: str) -> list[str]:
    """Other spellings of an artist NetEase knows about (natori -> なとり)."""
    d = netease_get("/api/search/get", {"s": artist, "type": 100, "limit": 10}) or {}
    names = [[a.get("name") or ""] + list(a.get("alias") or []) for a in (d.get("result") or {}).get("artists") or []]
    return [n[0] for n in names if artist.strip().lower() in [x.strip().lower() for x in n]]


def netease_find(title: str, artist: str, duration: float, romaji=None, search=netease_search,
                 lyric=netease_lyric, artists=netease_artists, same=None) -> dict | None:
    """Synced lyrics from NetEase, or None. A result must match the artist, the
    title and (when known) the track length, so a cover or another song is skipped.
    `romaji`: lines of the same song in Latin letters, if we have them. Then the
    title may differ (Osmanthus / 金木犀), because the lyrics themselves are compared."""
    same = same or same_song
    s_title, s_artist = zh_convert(title, True), zh_convert(artist, True)
    names = [artist, s_artist]
    queries = [f"{s_title} {s_artist}", f"{title} {artist}", s_title]
    if romaji:
        try:
            other = artists(artist)
        except Exception as e:
            log.warning("NetEase artist %r failed: %s", artist, e)
            other = []
        names += other
        queries = [f"{s_title} {s_artist}"] + [n for n in other if n not in names[:2]] + [artist]
    seen, cands = set(), []
    for q in dict.fromkeys(queries):
        try:
            results = search(q)
        except Exception as e:
            log.warning("NetEase search %r failed: %s", q, e)
            continue
        for r in results:
            if r["id"] in seen:
                continue
            seen.add(r["id"])
            a_sim = max(artist_similarity(n, r["artist"]) for n in names)
            t_sim = max(_title_similarity(title, r["name"]), _title_similarity(s_title, r["name"]))
            dd = abs(r["duration"] - duration) if duration and r["duration"] else 0.0
            if a_sim >= 0.5 and dd <= SYNC_TOLERANCE and (t_sim >= 0.6 or (romaji and duration)):
                cands.append(((t_sim < 0.6, dd, -t_sim, -a_sim), r))
        if cands and not romaji:
            break
    for _, r in sorted(cands, key=lambda c: c[0])[:8 if romaji else 3]:
        try:
            lines = clean_netease_lines(parse_lrc(lyric(r["id"])))
            if sum(1 for _, w in lines if w) < 3:  # want real lines, not just "纯音乐"
                continue
            if romaji and not same(lines, romaji):
                continue
        except Exception as e:
            log.warning("NetEase lyric %s failed: %s", r["id"], e)
            continue
        return {"kind": "synced", "lines": lines, "source": f"NetEase #{r['id']}"}
    return None


def find_lyrics(title: str, artist: str, duration: float, alt_title: str = "",
                search=lrclib_search, fallbacks=()) -> dict:
    """Returns {'kind': synced|plain|instrumental|none, 'lines': [...], 'source': str}.
    `fallbacks` are other sources (like netease_find) tried in order when LRCLIB
    has no synced lyrics; LRCLIB's plain/instrumental result is used only after them.
    Romaji is used only if no source has the song in Japanese script."""
    strict = [{"track_name": title, "artist_name": artist}]
    loose = [{"q": f"{title} {artist}"}, {"q": title}]
    if alt_title and alt_title != title:
        strict.append({"track_name": alt_title, "artist_name": artist})
        loose.append({"q": alt_title})
    fallback, romaji = (None, None), None
    for params, need_artist in [(p, False) for p in strict] + [(p, True) for p in loose]:
        try:
            results = [(r, original_only(parse_lrc(r.get("syncedLyrics") or ""))) for r in search(params) or []]
        except Exception as e:  # one failed query should not stop the others
            log.warning("LRCLIB search %s failed: %s", params, e)
            continue
        for want_romaji in (False, True):
            group = [r for r, lines in results if is_romaji(lines) == want_romaji]
            kind, rec = pick_best(group, artist, duration, need_artist)
            if kind == "synced":
                res = {"kind": "synced", "lines": original_only(parse_lrc(rec["syncedLyrics"])),
                       "source": f"LRCLIB #{rec.get('id')}"}
                if not want_romaji:
                    return res
                romaji = romaji or res
            elif kind and fallback[0] is None:
                fallback = (kind, rec)
    for other in fallbacks:
        try:
            res = other(title, artist, duration, romaji["lines"] if romaji else None)
        except Exception as e:
            log.warning("%s failed: %s", getattr(other, "__name__", other), e)
            continue
        if res and not is_romaji(res["lines"]):
            return res
        romaji = romaji or res
    if romaji:
        return romaji
    kind, rec = fallback
    if kind is None:
        return {"kind": "none", "lines": [], "source": ""}
    return {"kind": kind, "lines": [], "source": f"LRCLIB #{rec.get('id')}"}


# ----------------------------------- readings above kanji (furigana) ---
# A lyric line with readings is a list of (text, reading); reading "" = none shown.
_KANJI = r"[\u3400-\u9fff\uf900-\ufaff\u3005\u3006]"
_KANJI_RUN = re.compile(f"({_KANJI}+)")
_TOKEN = re.compile(r"[^\W\u3000-\u9fff\uf900-\ufaff]+[^\w\s\u3000-\u9fff]*\s*|.", re.S)


# Loanwords written in kanji: their reading goes in katakana. Readings with a long
# vowel mark (珈琲 = こーひー) are recognised without being listed here.
LOANWORDS = {"煙草": "タバコ", "硝子": "ガラス", "倶楽部": "クラブ", "釦": "ボタン", "浪漫": "ロマン",
             "頁": "ページ", "瓦斯": "ガス", "麺麭": "パン", "檸檬": "レモン", "燐寸": "マッチ", "襯衣": "シャツ",
             "洋燈": "ランプ", "洋杯": "コップ", "洋琴": "ピアノ", "卓子": "テーブル", "基督": "キリスト",
             "弗": "ドル", "糎": "センチ", "瓩": "キログラム", "雲呑": "ワンタン",
             "亜米利加": "アメリカ", "英吉利": "イギリス", "仏蘭西": "フランス", "独逸": "ドイツ", "伊太利": "イタリア",
             "巴里": "パリ", "倫敦": "ロンドン", "上海": "シャンハイ", "北京": "ペキン", "香港": "ホンコン", "釜山": "プサン"}


def to_katakana(s: str) -> str:
    return "".join(chr(ord(c) + 0x60) if "\u3041" <= c <= "\u3096" else c for c in s)


def to_hiragana(s: str) -> str:
    return "".join(chr(ord(c) - 0x60) if "\u30a1" <= c <= "\u30f6" else c for c in s)


def is_japanese(lines) -> bool:
    """Real Japanese, not a Chinese song with a decorative の here and there."""
    text = "".join(w for _, w in lines)
    kana, kanji = len(_KANA.findall(text)), len(re.findall(_KANJI, text))
    return kana > 0 and kana >= 0.15 * (kana + kanji)


def word_ruby(word: str, yomi: str) -> list[tuple[str, str]]:
    """('溶け', 'とけ') -> [('溶', 'と'), ('け', '')]: readings only over the kanji,
    in hiragana, or in katakana when the kanji stand for a loanword (珈琲, コーヒー)."""
    parts = [p for p in _KANJI_RUN.split(word) if p]
    if not yomi or not re.search(_KANJI, word):
        return [(word, "")]
    loan = word in LOANWORDS or "ー" in yomi  # native readings are never written with ー
    show = to_katakana if loan else to_hiragana
    pat = "".join("(.+?)" if _KANJI_RUN.fullmatch(p) else re.escape(to_hiragana(p)) for p in parts)
    m = re.fullmatch(pat, to_hiragana(yomi))
    if not m:  # the reading does not line up with the word: put it over all of it
        return [(word, show(yomi))]
    got = iter(m.groups())
    return [(p, show(next(got)) if _KANJI_RUN.fullmatch(p) else "") for p in parts]


def fix_words(words) -> list[tuple[str, str]]:
    """Repair what the analyzer gets wrong: loanwords cut in two (洋|燈 -> 洋燈, ランプ)
    and a lone 々, read as the sign's own name (磊|々 -> 磊々, らいらい)."""
    out, i = [], 0
    while i < len(words):
        for n in (3, 2, 1):
            text = "".join(w[0] for w in words[i:i + n])
            if text in LOANWORDS:
                out.append((text, LOANWORDS[text]))
                i += n
                break
        else:
            word, yomi = words[i]
            if word == "々":
                prev = out[-1] if out else ("", "")
                if len(prev[0]) == 1 and re.match(_KANJI, prev[0]):
                    out[-1] = (prev[0] + word, prev[1] * 2)
                else:
                    out.append((word, ""))
            else:
                out.append((word, yomi))
            i += 1
    return out


def line_ruby(line: str, words) -> list[tuple[str, str]]:
    """Analyzer words -> readings for the whole line; never changes the line's text."""
    segs, at = [], 0
    for word, yomi in fix_words(words):
        i = line.find(word, at) if word else -1
        if i < 0:
            continue
        if i > at:
            segs.append((line[at:i], ""))
        segs += word_ruby(word, yomi)
        at = i + len(word)
    if at < len(line):
        segs.append((line[at:], ""))
    return segs


# Katakana: the English word it comes from, or else its sound in Latin letters.
_KATAKANA_RUN = re.compile(r"([\u30a1-\u30f4\u30f7-\u30fa][\u30a1-\u30f4\u30f7-\u30fa\u30fc]*)")
_MACRON = dict(zip("aiueo", "āīūēō"))
MAX_PIECE = 8  # kana per piece when a long run is only sounds, so it can still wrap


@functools.lru_cache(maxsize=None)
def english_words() -> dict:
    """katakana_en.tsv as {katakana: English}; "" = known, but not English."""
    try:
        with open(ENGLISH_LIST, encoding="utf-8") as f:
            return dict(line.rstrip("\n").split("\t", 1) for line in f if "\t" in line and line[0] != "#")
    except OSError as e:
        log.warning("no English word list: %s", e)
        return {}


def split_katakana(kana: str, table: dict, most: int = 3) -> list[tuple[str, str]]:
    """[(katakana, English)] if the whole run is English words, else []:
    ラブソング -> ラブ love, ソング song. The fewest, longest words win."""
    if kana in table:
        return [(kana, table[kana])] if table[kana] else []
    other = kana[:-1] if kana[-1:] == "ー" else kana + "ー"  # モラリティ is also written モラリティー
    if len(kana) > 3 and table.get(other):
        return [(kana, table[other])]
    best = []
    for i in range(len(kana) - 2, 1, -1) if most > 1 else ():
        if table.get(kana[:i]) and kana[i] not in "ーッンァィゥェォャュョ":
            rest = split_katakana(kana[i:], table, most - 1)
            if rest and (not best or len(rest) + 1 < len(best)):
                best = [(kana[:i], table[kana[:i]])] + rest
    return best


def romaji_of(kana: str) -> str:
    """Hepburn romaji to read along with: チックタック -> chikkutakku, コーヒー -> kōhī."""
    s = to_hiragana(kana)
    for pair, latin in (("うぃ", "wi"), ("うぇ", "we"), ("うぉ", "wo"), ("いぇ", "ye")):
        s = s.replace(pair, latin)
    out, double = "", False
    for part in re.split("([っー])", s):
        if part == "っ":
            double = True
        elif part == "ー":
            out = out[:-1] + _MACRON.get(out[-1:], out[-1:])
        elif part:
            r = kana_to_romaji(part)
            if double and r[0] not in "aiueo":
                r = ("t" if r.startswith("ch") else r[0]) + r
            out, double = out + r, False
    return out


def katakana_ruby(run: str, table: dict) -> list[tuple[str, str]]:
    pieces = split_katakana(run, table)
    if pieces:
        return pieces
    half = run[:len(run) // 2]
    if len(half) > 1 and run == half * 2:  # ダメダメ, キラキラ
        return katakana_ruby(half, table) * 2
    if len(run) > MAX_PIECE:  # several words in a row: pick out the ones we know
        for size in range(len(run) - 1, 2, -1):
            for i in range(len(run) - size + 1):
                a, word, b = run[:i], run[i:i + size], run[i + size:]
                if table.get(word) and not re.match("[ァィゥェォャュョッーン]", b):
                    return ((katakana_ruby(a, table) if a else []) + [(word, table[word])]
                            + (katakana_ruby(b, table) if b else []))
    pieces = [""]
    for kana in re.findall(r".[ァィゥェォャュョッーン]*", run):
        if pieces[-1] and len(pieces[-1] + kana) > MAX_PIECE:
            pieces.append("")
        pieces[-1] += kana
    return [(p, romaji_of(p)) for p in pieces]


def add_latin(segs, table: dict) -> list[tuple[str, str]]:
    """Put English or romaji over the katakana in a line's plain pieces."""
    out, plain = [], ""
    for text, yomi in list(segs) + [("", "end")]:
        if not yomi:  # the analyzer may cut inside a katakana word: join first
            plain += text
            continue
        for part in _KATAKANA_RUN.split(plain):
            if _KATAKANA_RUN.fullmatch(part):
                out += katakana_ruby(part, table)
            elif part:
                out.append((part, ""))
        plain = ""
        if text:
            out.append((text, yomi))
    return out


def windows_yomi(texts: list[str]) -> list[list[tuple[str, str]]]:
    r = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                        "-File", YOMI_SCRIPT], input="\n".join(texts).encode("utf-8") + b"\n",
                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30,
                       creationflags=0x08000000)
    rows = r.stdout.decode("utf-8-sig").replace("\r", "").split("\n")[:-1]
    if len(rows) != len(texts):
        raise ValueError(f"expected {len(texts)} lines of readings, got {len(rows)}")
    return [[tuple(w.split("\x1f", 1)) for w in row.split("\x1e") if "\x1f" in w] for row in rows]


def find_ruby(lines, analyze=windows_yomi) -> dict:
    """{line text: [(text, reading), ...]} for a Japanese song, {} for any other."""
    if not is_japanese(lines):
        return {}
    texts = list(dict.fromkeys(w for _, w in lines if w))
    return {t: add_latin(line_ruby(t, words), english_words()) for t, words in zip(texts, analyze(texts))}


def layout_ruby(segs, measure, measure_ruby, wrap: int) -> list[list[tuple]]:
    """Break a line into rows of (x, width, text, reading), at most `wrap` px wide
    where possible. A kanji word and its reading are never separated."""
    rows, x = [[]], 0
    for text, yomi in segs:
        for tok in ([text] if yomi else _TOKEN.findall(text)):
            w = max(measure(tok), measure_ruby(yomi) if yomi else 0)
            if rows[-1] and x + (w if yomi else measure(tok.rstrip())) > wrap:
                rows.append([])
                x = 0
            last = rows[-1][-1] if rows[-1] else None
            if last and not yomi and not last[3]:  # join plain text back into one piece
                joined = last[2] + tok
                rows[-1][-1] = (last[0], measure(joined), joined, "")
                x = last[0] + measure(joined)
            else:
                rows[-1].append((x, w, tok, yomi))
                x += w
    return rows


# ------------------------------------------- same song, other script? ---
_KANA_ROMAJI = {k: c + v for c, row in {
    "": "あいうえお", "k": "かきくけこ", "g": "がぎぐげご", "s": "さしすせそ", "z": "ざじずぜぞ", "t": "たちつてと",
    "d": "だぢづでど", "n": "なにぬねの", "h": "はひふへほ", "b": "ばびぶべぼ", "p": "ぱぴぷぺぽ", "m": "まみむめも",
    "r": "らりるれろ"}.items() for k, v in zip(row, "aiueo")}
_KANA_ROMAJI.update({"し": "shi", "じ": "ji", "ち": "chi", "ぢ": "ji", "つ": "tsu", "づ": "zu", "ふ": "fu", "や": "ya",
                     "ゆ": "yu", "よ": "yo", "わ": "wa", "を": "o", "ん": "n", "ゔ": "vu", "っ": "", "ー": ""})
_SMALL_KANA = {"ぁ": "a", "ぃ": "i", "ぅ": "u", "ぇ": "e", "ぉ": "o", "ゃ": "ya", "ゅ": "yu", "ょ": "yo"}


def kana_to_romaji(s: str) -> str:
    out = ""
    for c in to_hiragana(s):
        if c in _SMALL_KANA:  # きゃ -> kya, しゃ -> sha, ふぁ -> fa
            out, small = out[:-1], _SMALL_KANA[c]
            out += small[-1] if out.endswith(("sh", "ch", "j")) else small
        else:
            out += _KANA_ROMAJI.get(c, c)
    return out


def sound_key(romaji: str) -> str:
    """Letters only, with the spelling differences between romaji styles removed."""
    s = romaji.lower().translate(str.maketrans("āīūēōâîûêô", "aiueoaiueo"))
    s = re.sub(r"[^a-z]", "", s).replace("wo", "o").replace("ou", "o")
    return re.sub(r"(.)\1+", r"\1", s)


def same_song(lines, romaji, analyze=windows_yomi) -> bool:
    """Do these Japanese lyrics sound like the given romaji lyrics? Measured on real
    songs: the same song shares over 0.9 of its 5-letter pieces, others 0.1 or less."""
    def pieces(text):
        key = sound_key(text)
        return {key[i:i + 5] for i in range(len(key) - 4)}
    texts = [w for _, w in lines if w]
    if not texts or not is_japanese(lines):
        return False
    kana = " ".join(yomi if yomi and re.search(_KANJI, word) else word
                    for words in analyze(texts) for word, yomi in words)
    a, b = pieces(kana_to_romaji(kana)), pieces(" ".join(w for _, w in romaji))
    return len(a & b) >= 0.5 * max(1, min(len(a), len(b)))


# ------------------------------------------------------- media sessions ---
def is_ytm(session: dict) -> bool:
    app = (session.get("app") or "").lower()
    return any(h in app for h in YTM_APP_HINTS)


def pick_session(sessions: list) -> dict | None:
    """Prefer a session that is playing, then YouTube Music over other apps."""
    cands = [s for s in sessions or [] if s.get("title")]
    if not cands:
        return None
    return max(cands, key=lambda s: (s.get("status") == "Playing", is_ytm(s)))


class Playback:
    """Position snapshot from Windows: `pos` seconds as of wall-clock `updated`."""

    def __init__(self, pos=0.0, updated=0.0, playing=False, end=0.0):
        self.pos, self.updated, self.playing, self.end = pos, updated, playing, end

    def now(self, wall=None) -> float:
        if not self.playing:
            return self.pos
        wall = time.time() if wall is None else wall
        p = self.pos + max(0.0, wall - self.updated)
        return min(p, self.end) if self.end > 0 else p


def is_active(loaded: bool, playing: bool, last_active, hide_when_paused: bool) -> bool:
    """A paused song keeps the HUD up, but only one that has played since the HUD was
    last hidden: a player that opens with a paused song does not make it pop up."""
    return loaded and (playing or (last_active is not None and not hide_when_paused))


def should_show(last_active, now: float, auto_hide: bool, hide_after: float) -> bool:
    """Auto-hide rule: visible while active (see is_active) and for `hide_after`
    seconds after; `last_active` is when that last was (None = not since start)."""
    if not auto_hide:
        return True
    return last_active is not None and now - last_active <= hide_after


VALID_TIME = 1e9  # LastUpdatedTime before 2001 means "not set"


class State:
    def __init__(self):
        self.lock = threading.Lock()
        self.key = None
        self.app = None  # app id of the session being followed (playback commands go here)
        self.title = self.artist = ""
        self.status = "讀取媒體資訊中…"
        self.lyrics = {"kind": "loading", "lines": [], "source": ""}
        self.times: list[float] = []
        self.play = Playback()
        self.raw = None
        self.cache: dict[tuple, dict] = {}
        self.furigana = True
        self.art: dict[tuple, tuple] = {}  # song key -> (base64 PNG cover, size px)

    def store_art(self, sessions: list):
        with self.lock:
            for s in sessions:
                if s.get("art"):
                    k = ((s.get("title") or "").strip(), (s.get("artist") or "").strip())
                    self.art[k] = (s["art"], int(s.get("artSize") or 0))

    def set_status(self, msg):
        with self.lock:
            self.status = msg

    def set_lyrics(self, key, res):
        with self.lock:
            self.cache[key] = res
            if key == self.key:
                self.lyrics = res
                self.times = [t for t, _ in res["lines"]]

    def feed(self, s: dict, wall=None) -> bool:
        """Update from one media session. Returns True if lyrics must be fetched."""
        wall = time.time() if wall is None else wall
        key = ((s.get("title") or "").strip(), (s.get("artist") or "").strip())
        with self.lock:
            self.status = None
            self.app = s.get("app") or None
            changed = key != self.key
            if changed:
                self.key, (self.title, self.artist) = key, key
                res = self.cache.get(key, {"kind": "loading", "lines": [], "source": ""})
                self.lyrics, self.times = res, [t for t, _ in res["lines"]]
                self.raw = None
            raw = (s.get("pos"), s.get("status"), s.get("updated"))
            if raw != self.raw:
                upd = float(s.get("updated") or 0)
                if upd < VALID_TIME:
                    upd = wall
                self.play = Playback(float(s.get("pos") or 0), upd,
                                     s.get("status") == "Playing", float(s.get("end") or 0))
                self.raw = raw
            return changed and key not in self.cache


def fetch_lyrics(st: State, s: dict):
    key = ((s.get("title") or "").strip(), (s.get("artist") or "").strip())
    try:
        res = find_lyrics(key[0], key[1], float(s.get("end") or 0), fallbacks=(netease_find,))
    except Exception as e:
        log.exception("lyrics lookup failed")
        res = {"kind": "error", "lines": [], "source": str(e)}
    st.set_lyrics(key, res)  # show the lyrics at once; readings follow a moment later
    try:
        ruby = find_ruby(res["lines"]) if st.furigana else {}
    except Exception as e:
        log.warning("no furigana for %s: %s", key, e)
        return
    if ruby:
        st.set_lyrics(key, dict(res, ruby=ruby))


def feed_command(art_px: int) -> list[str]:
    if FEED_OVERRIDE:
        return [sys.executable, FEED_OVERRIDE]
    return ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
            "-File", FEED_SCRIPT, "-ArtSize", str(art_px)]


MEDIA_COMMANDS = ("prev", "playpause", "next")


class FeedCtl:
    """Lets the UI restart the media feed (e.g. to get covers at a new size)
    and send it playback commands."""

    def __init__(self, art_px: int):
        self.art_px, self.proc, self.restarting = art_px, None, False
        self.music_only = True

    def send(self, cmd: str, app: str | None) -> bool:
        """Ask the feed to send prev / playpause / next to the session of `app`."""
        if cmd not in MEDIA_COMMANDS or not app or any(c in app for c in "\r\n"):
            return False
        p = self.proc
        if p is None or p.poll() is not None or p.stdin is None:
            return False
        try:
            p.stdin.write(f"{cmd} {app}\n".encode("utf-8"))
            p.stdin.flush()
            return True
        except (OSError, ValueError):  # feed just exited / is restarting
            return False

    def restart(self, art_px: int):
        if art_px == self.art_px:
            return
        self.art_px, self.restarting = art_px, True
        p = self.proc
        if p is not None and p.poll() is None:
            p.kill()


def feed_loop(st: State, stop: threading.Event, ctl: FeedCtl):
    while not stop.is_set():
        try:
            proc = subprocess.Popen(feed_command(ctl.art_px), stdout=subprocess.PIPE, stdin=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, creationflags=0x08000000)  # no window
        except OSError:
            log.exception("could not start media feed")
            st.set_status("無法讀取 Windows 媒體資訊")
            stop.wait(5)
            continue
        ctl.proc = proc
        for raw in proc.stdout:
            if stop.is_set():
                break
            try:
                sessions = json.loads(raw.decode("utf-8-sig"))
            except ValueError:
                continue
            sessions = sessions if isinstance(sessions, list) else [sessions]
            st.store_art(sessions)
            s = pick_session([x for x in sessions if is_ytm(x)] if ctl.music_only else sessions)
            if s is None:
                st.set_status("沒有正在播放的歌曲")
                continue
            if st.feed(s):
                threading.Thread(target=fetch_lyrics, args=(st, dict(s)), daemon=True).start()
        if proc.poll() is None:
            proc.kill()
        if ctl.restarting:  # asked for by the UI: restart at once, no error message
            ctl.restarting = False
            continue
        if not stop.is_set():
            st.set_status("媒體資訊中斷，重新連接中…")
            stop.wait(2)


# ----------------------------------------------------------------- win32 ---
user32 = ctypes.windll.user32
user32.GetParent.argtypes = [wt.HWND]
user32.GetParent.restype = wt.HWND
user32.GetWindowLongW.argtypes = [wt.HWND, ctypes.c_int]
user32.GetWindowLongW.restype = ctypes.c_long
user32.SetWindowLongW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_long]
user32.SetWindowLongW.restype = ctypes.c_long
user32.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int, ctypes.c_uint]
user32.RegisterHotKey.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_uint, ctypes.c_uint]
user32.GetCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]

GWL_EXSTYLE = -20
WS_EX_TRANSPARENT, WS_EX_TOOLWINDOW, WS_EX_LAYERED = 0x20, 0x80, 0x80000
WS_EX_NOACTIVATE = 0x08000000
HWND_TOPMOST = wt.HWND(-1)
SWP_FLAGS = 0x1 | 0x2 | 0x10  # NOSIZE | NOMOVE | NOACTIVATE
SWP_FRAMECHANGED = 0x20
MOD_ALT, MOD_CONTROL, MOD_NOREPEAT = 0x1, 0x2, 0x4000
WM_HOTKEY = 0x0312
HOTKEYS = {1: (0x4C, "lock"), 2: (0x48, "hide"), 3: (0xDD, "earlier"),
           4: (0xDB, "later"), 5: (0xBB, "bigger"), 6: (0xBD, "smaller"), 7: (0x51, "quit"),
           8: (0x50, "playpause"), 9: (0x42, "prev"), 10: (0x4E, "next")}  # P B N
# Not Ctrl+Alt+, or . : the Chinese IME uses Ctrl+Alt+, to open its symbol keyboard,
# and a registered hotkey would take it away.


def control_at(px: int, py: int, rect) -> str | None:
    """Which cover button (prev / playpause / next, left to right) is under the
    cursor, or None when the cursor is outside the cover `rect` = (x, y, side)."""
    x, y, n = rect
    if n <= 0 or not (x <= px < x + n and y <= py < y + n):
        return None
    return MEDIA_COMMANDS[min(2, (px - x) * 3 // n)]


def hotkey_loop(q: queue.Queue, failed: list):
    for hid, (vk, name) in HOTKEYS.items():
        if not user32.RegisterHotKey(None, hid, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, vk):
            failed.append(name)
    msg = wt.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        if msg.message == WM_HOTKEY and msg.wParam in HOTKEYS:
            q.put(HOTKEYS[msg.wParam][1])


# -------------------------------------------------------------------- ui ---
FONT = "Microsoft JhengHei UI"
# Apple-style dark palette (system gray 6 card, secondary-label grays)
BG, FG, FG_DIM, FG_HEAD = "#1C1C1E", "#FFFFFF", "#8E8E93", "#8E8E93"
FG_RUBY = "#D1D1D6"
ART_BG, GRIP_BG, GRIP_DOT, GRIP_HOT = "#2C2C2E", "#2C2C2E", "#636366", "#E5E5EA"
CARD_BORDER = 0x003C3A3A           # COLORREF (0x00BBGGRR) of #3A3A3C
NO_BORDER = 0xFFFFFFFE             # DWMWA_COLOR_NONE
DWMWA_CORNER, DWMWA_BORDER = 33, 34
ROUND, ROUND_SMALL = 2, 3          # DWMWCP_ROUND (~8 px), DWMWCP_ROUNDSMALL (~4 px)
ART_PER_FONT = 3.6                 # cover side = font size x this (20 pt -> 72 px)
# playback buttons shown over the cover on hover: a dark veil with white icons
CTRL_BG, CTRL_FG, CTRL_FG_HOT, CTRL_HOT_BG = "#000000", "#D1D1D6", "#FFFFFF", "#48484A"
CTRL_ALPHA = 0.78
# icon font glyphs: Windows 11 filled icons, else the Windows 10 outline ones
ICON_FONTS = {"Segoe Fluent Icons": {"prev": "", "play": "", "pause": "", "next": ""},
              "Segoe MDL2 Assets": {"prev": "", "play": "", "pause": "", "next": ""}}


def load_settings() -> dict:
    s = dict(DEFAULTS)
    try:
        with open(SETTINGS_PATH, encoding="utf-8") as f:
            s.update({k: v for k, v in json.load(f).items() if k in DEFAULTS})
    except (OSError, ValueError):
        pass
    return s


def set_exstyle(hwnd, clickthrough: bool):
    ex = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
    ex |= WS_EX_LAYERED | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
    ex = ex | WS_EX_TRANSPARENT if clickthrough else ex & ~WS_EX_TRANSPARENT
    user32.SetWindowLongW(hwnd, GWL_EXSTYLE, ex)
    user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_FLAGS | SWP_FRAMECHANGED)


def round_corners(hwnd, corner: int, border: int):
    """Windows 11 anti-aliased rounded corners (ignored on Windows 10)."""
    try:
        dwm = ctypes.windll.dwmapi
        for attr, val in ((DWMWA_CORNER, corner), (DWMWA_BORDER, border)):
            v = ctypes.c_uint(val)
            dwm.DwmSetWindowAttribute(wt.HWND(hwnd), attr, ctypes.byref(v), 4)
    except OSError:
        pass


class Hud:
    """A translucent lyrics card (always click-through), an opaque cover window
    on its left, and two small grips (not click-through): top-right moves the
    card, bottom-right resizes it. While the mouse is over the cover, a button
    window (prev / play-pause / next) covers it; only then is that spot clickable."""

    def __init__(self, st: State, settings: dict, ctl: FeedCtl | None = None):
        import tkinter as tk
        self.tk, self.st, self.s, self.ctl = tk, st, settings, ctl
        self.keys: queue.Queue = queue.Queue()
        self.failed_keys: list = []
        # Ctrl+Alt+H / nothing playing (start hidden until music plays)
        self.manual_hidden, self.auto_hidden = False, bool(settings["auto_hide"])
        self.last_active = None
        self.toast, self.toast_until = "", 0.0
        self.last_render, self.next_topmost = None, 0.0
        self.drag = (0, 0)
        self.rs = None
        self.height = 1
        self.shown_art = None
        self.art_rect = (0, 0, 0)          # cover position on screen: x, y, side
        self.ctrl_shown, self.ctrl_drawn = False, None

        root = self.root = tk.Tk()
        root.title("Lyrics HUD")
        root.overrideredirect(True)
        root.configure(bg=BG)
        root.attributes("-alpha", settings["alpha"])
        sc = self.scale = root.winfo_fpixels("1i") / 96.0
        self.pad, self.gap = int(16 * sc), int(14 * sc)
        self.grip_px = int(20 * sc)

        # left: empty slot the opaque cover window sits on top of
        self.art_slot = tk.Frame(root, bg=BG, width=1, height=1)
        self.art_slot.grid(row=0, column=0, rowspan=3, padx=(self.pad, self.gap), pady=self.pad)
        # right: title, current line, next line
        self.head = tk.Label(root, bg=BG, fg=FG_HEAD, anchor="w", justify="left")
        self.cur = tk.Label(root, bg=BG, fg=FG, anchor="w", justify="left")
        self.nxt = tk.Label(root, bg=BG, fg=FG_DIM, anchor="w", justify="left")
        # takes the place of `cur` for Japanese lyrics: text with small readings above
        self.cur_cv = tk.Canvas(root, bg=BG, highlightthickness=0, bd=0, width=1, height=1)
        right = (0, self.pad + self.grip_px)
        self.head.grid(row=0, column=1, sticky="sw", padx=right, pady=(self.pad, 0))
        self.cur.grid(row=1, column=1, sticky="w", padx=right, pady=(int(2 * sc), int(2 * sc)))
        self.cur_cv.grid(row=1, column=1, sticky="w", padx=right, pady=(int(2 * sc), int(2 * sc)))
        self.cur_cv.grid_remove()
        self.nxt.grid(row=2, column=1, sticky="nw", padx=right, pady=(0, self.pad))
        root.grid_columnconfigure(1, weight=1)
        root.grid_rowconfigure((0, 2), weight=1)

        # cover: its own fully opaque window, so only the card is see-through
        self.art_win = tk.Toplevel(root)
        self.art_win.overrideredirect(True)
        self.art_win.configure(bg=ART_BG)
        self.art_lbl = tk.Label(self.art_win, bg=ART_BG, fg=GRIP_DOT, bd=0, compound="center")
        self.art_lbl.place(relx=0.5, rely=0.5, anchor="center")

        # playback buttons: a window over the cover, shown only while hovered
        import tkinter.font as tkfont
        fams = set(tkfont.families(root))
        self.icon_font = next((f for f in ICON_FONTS if f in fams), None)
        self.ctrl_win = tk.Toplevel(root)
        self.ctrl_win.overrideredirect(True)
        self.ctrl_win.configure(bg=CTRL_BG)
        self.ctrl_cv = tk.Canvas(self.ctrl_win, bg=CTRL_BG, highlightthickness=0, bd=0, cursor="hand2")
        self.ctrl_cv.pack(fill="both", expand=True)
        self.ctrl_cv.bind("<ButtonRelease-1>", self.on_ctrl_click)

        self.move_grip = self.make_grip(self.draw_move_icon, "fleur")
        self.size_grip = self.make_grip(self.draw_size_icon, "size_nw_se")
        mc, rc = self.move_grip[1], self.size_grip[1]
        mc.bind("<ButtonPress-1>", self.on_press)
        mc.bind("<B1-Motion>", self.on_drag)
        mc.bind("<ButtonRelease-1>", lambda e: self.save())
        rc.bind("<ButtonPress-1>", self.on_rpress)
        rc.bind("<B1-Motion>", self.on_rdrag)
        rc.bind("<ButtonRelease-1>", self.on_rrelease)

        self.menu = tk.Menu(root, tearoff=0)
        self.menu.add_command(label="隱藏把手（Ctrl+Alt+L 叫回來）", command=self.toggle_grip)
        self.menu.add_command(label="隱藏歌詞（Ctrl+Alt+H）", command=self.toggle_hide)
        self.menu.add_separator()
        self.menu.add_command(label="結束（Ctrl+Alt+Q）", command=self.quit)
        for c in (mc, rc):
            c.bind("<Button-3>", lambda e: self.menu.tk_popup(e.x_root, e.y_root))

        for w in (root, self.art_win, self.ctrl_win, self.move_grip[0], self.size_grip[0]):
            w.update_idletasks()
        self.hwnd = user32.GetParent(root.winfo_id())
        self.art_hwnd = user32.GetParent(self.art_win.winfo_id())
        self.ctrl_hwnd = user32.GetParent(self.ctrl_win.winfo_id())
        self.grip_hwnds = [user32.GetParent(g[0].winfo_id()) for g in (self.move_grip, self.size_grip)]
        round_corners(self.hwnd, ROUND, CARD_BORDER)
        round_corners(self.art_hwnd, ROUND_SMALL, NO_BORDER)
        round_corners(self.ctrl_hwnd, ROUND_SMALL, NO_BORDER)
        for h in self.grip_hwnds:
            round_corners(h, ROUND_SMALL, NO_BORDER)

        x = settings["x"]
        if x is None:
            x = (root.winfo_screenwidth() - int(settings["width"] * sc)) // 2
        self.x, self.y = int(x), int(settings["y"])
        self.relayout()
        self.apply_style()
        threading.Thread(target=hotkey_loop, args=(self.keys, self.failed_keys), daemon=True).start()
        root.after(50, self.tick)

    # --- building blocks
    def make_grip(self, draw, cursor):
        g = self.tk.Toplevel(self.root)
        g.overrideredirect(True)
        c = self.tk.Canvas(g, width=self.grip_px, height=self.grip_px, bg=GRIP_BG,
                           highlightthickness=0, cursor=cursor)
        c.pack()
        draw(c)
        c.bind("<Enter>", lambda e: c.itemconfigure("icon", fill=GRIP_HOT))
        c.bind("<Leave>", lambda e: c.itemconfigure("icon", fill=GRIP_DOT))
        return g, c

    def draw_move_icon(self, c):  # 2 x 3 dots
        r, step = max(1.4, 1.5 * self.scale), self.grip_px / 4
        for i in range(3):
            for j in range(2):
                cx, cy = step * (1.5 + j), step * (1 + i)
                c.create_oval(cx - r, cy - r, cx + r, cy + r, fill=GRIP_DOT, outline="", tags="icon")

    def draw_size_icon(self, c):  # three diagonal strokes, like a resize corner
        n, w = self.grip_px, max(1, round(1.3 * self.scale))
        for k in (0.30, 0.52, 0.74):
            c.create_line(n * k, n * 0.82, n * 0.82, n * k, fill=GRIP_DOT, width=w,
                          capstyle="round", tags="icon")

    def draw_controls(self, playing: bool, hot: str | None):
        c, n = self.ctrl_cv, self.art_px
        c.delete("all")
        glyphs = ICON_FONTS.get(self.icon_font)
        for i, cmd in enumerate(MEDIA_COMMANDS):
            cx, cy = n * (2 * i + 1) / 6, n / 2
            if cmd == hot:  # soft circle behind the button under the mouse
                r = n * 0.155
                c.create_oval(cx - r, cy - r, cx + r, cy + r, fill=CTRL_HOT_BG, outline="")
            col = CTRL_FG_HOT if cmd == hot else CTRL_FG
            name = ("pause" if playing else "play") if cmd == "playpause" else cmd
            big = cmd == "playpause"
            if glyphs:
                px = max(8, int(n * (0.2 if big else 0.15)))
                c.create_text(cx, cy, text=glyphs[name], fill=col, font=(self.icon_font, -px))
            else:  # no icon font: plain text arrows
                c.create_text(cx, cy, text={"prev": "◀◀", "next": "▶▶", "play": "▶", "pause": "❚❚"}[name],
                              fill=col, font=(FONT, -max(8, int(n * 0.14))))

    # --- layout / style
    def relayout(self):
        """Apply width + font size: fonts, cover size, text wrap width."""
        sc, f = self.scale, self.s["font_size"]
        self.width = int(self.s["width"] * sc)
        self.art_px = int(f * ART_PER_FONT * sc)
        self.font_cur = (FONT, f, "bold")
        self.font_msg = (FONT, max(10, int(f * 0.6)))
        self.head.configure(font=(FONT, max(9, int(f * 0.48))))
        self.nxt.configure(font=(FONT, max(9, int(f * 0.65))))
        import tkinter.font as tkfont
        self.ruby_base = tkfont.Font(root=self.root, font=self.font_cur)
        self.ruby_small = tkfont.Font(root=self.root, font=(FONT, max(8, int(f * 0.5))))
        self.wrap = max(80, self.width - self.art_px - 2 * self.pad - self.gap - self.grip_px)
        self.cur.configure(wraplength=self.wrap)
        self.nxt.configure(wraplength=self.wrap)
        self.art_slot.configure(width=self.art_px, height=self.art_px)
        self.blank = self.tk.PhotoImage(width=self.art_px, height=self.art_px)
        self.blank.put(ART_BG, to=(0, 0, self.art_px, self.art_px))
        self.art_lbl.configure(font=(FONT, max(10, int(f * 1.1))))
        self.ctrl_cv.configure(width=self.art_px, height=self.art_px)
        self.shown_art = None
        self.ctrl_drawn = None
        self.last_render = None

    @property
    def hidden(self) -> bool:
        return self.manual_hidden or self.auto_hidden

    def apply_style(self):
        # Tk's "-alpha" rewrites the extended style, so set every "-alpha" first
        self.root.attributes("-alpha", 0.0 if self.hidden else self.s["alpha"])
        self.art_win.attributes("-alpha", 0.0 if self.hidden else 1.0)
        set_exstyle(self.hwnd, True)     # card: clicks always go through to the game
        set_exstyle(self.art_hwnd, True)
        show = self.s["show_grip"] and not self.hidden
        for (g, _), h in zip((self.move_grip, self.size_grip), self.grip_hwnds):
            g.attributes("-alpha", 0.95 if show else 0.0)
            set_exstyle(h, not show)
        if self.hidden:
            self.ctrl_shown = False
        self.style_controls()
        self.last_render = None

    def style_controls(self):
        """Button window: visible + clickable while hovered, else invisible + click-through."""
        on = self.ctrl_shown and not self.hidden
        self.ctrl_win.attributes("-alpha", CTRL_ALPHA if on else 0.0)
        set_exstyle(self.ctrl_hwnd, not on)

    def place_children(self):
        # Computed from the size we set ourselves: right after a resize Tk's
        # winfo_* still report the old geometry, which pushed the cover outside
        # the card when it shrank (e.g. a one-character "♪" interlude line).
        h = self.height
        ax, ay = self.x + self.pad, self.y + max(self.pad, (h - self.art_px) // 2)
        self.art_win.geometry(f"{self.art_px}x{self.art_px}+{ax}+{ay}")
        self.ctrl_win.geometry(f"{self.art_px}x{self.art_px}+{ax}+{ay}")
        self.art_rect = (ax, ay, self.art_px)
        inset = int(6 * self.scale)
        gx = self.x + self.width - self.grip_px - inset
        self.move_grip[0].geometry(f"{self.grip_px}x{self.grip_px}+{gx}+{self.y + inset}")
        self.size_grip[0].geometry(f"{self.grip_px}x{self.grip_px}+{gx}+{self.y + h - self.grip_px - inset}")

    def raise_all(self):
        for h in [self.hwnd, self.art_hwnd, self.ctrl_hwnd] + self.grip_hwnds:  # later = on top
            user32.SetWindowPos(h, HWND_TOPMOST, 0, 0, 0, 0, SWP_FLAGS)

    def save(self):
        self.s["x"], self.s["y"] = self.x, self.y
        try:
            with open(SETTINGS_PATH, "w", encoding="utf-8") as f:
                json.dump(self.s, f, ensure_ascii=False, indent=2)
        except OSError:
            log.exception("could not save settings")

    def flash(self, text):
        self.toast, self.toast_until = text, time.monotonic() + 1.8

    def size_changed(self):
        self.relayout()
        if self.ctl is not None:
            self.ctl.restart(self.art_px)  # fetch covers again at the new size

    # --- actions
    def toggle_grip(self):
        self.s["show_grip"] = not self.s["show_grip"]
        self.apply_style()
        self.flash("已顯示把手" if self.s["show_grip"] else "已隱藏把手（Ctrl+Alt+L 叫回來）")
        self.save()

    def toggle_hide(self):
        self.manual_hidden = not self.manual_hidden
        self.apply_style()

    def update_auto_hide(self):
        with self.st.lock:
            loaded, playing = self.st.status is None, self.st.play.playing
        active = is_active(loaded, playing, self.last_active, self.s["hide_when_paused"])
        now = time.monotonic()
        if active:
            self.last_active = now
        auto = not should_show(self.last_active, now, self.s["auto_hide"], self.s["hide_after"])
        if auto:
            self.last_active = None
        if auto != self.auto_hidden:
            self.auto_hidden = auto
            self.apply_style()

    def media(self, cmd: str):
        """Send prev / playpause / next to the player the HUD is following."""
        with self.st.lock:
            app = self.st.app
        if not (self.ctl and self.ctl.send(cmd, app)):
            self.flash("沒有可以控制的播放器")

    def on_ctrl_click(self, e):
        n = self.art_px
        self.media(MEDIA_COMMANDS[max(0, min(2, e.x * 3 // max(1, n)))])

    def update_controls(self):
        """Show the buttons while the mouse is over the cover (not while resizing)."""
        pt = wt.POINT()
        hot = None
        if not self.hidden and not self.rs and user32.GetCursorPos(ctypes.byref(pt)):
            hot = control_at(pt.x, pt.y, self.art_rect)
        on = hot is not None
        if on != self.ctrl_shown:
            self.ctrl_shown = on
            self.style_controls()
        if on:
            with self.st.lock:
                playing = self.st.play.playing
            want = (playing, hot, self.art_px)
            if want != self.ctrl_drawn:
                self.draw_controls(playing, hot)
                self.ctrl_drawn = want

    def quit(self):
        self.save()
        self.root.destroy()

    def on_press(self, e):
        self.drag = (e.x_root - self.x, e.y_root - self.y)

    def on_drag(self, e):
        self.x, self.y = e.x_root - self.drag[0], e.y_root - self.drag[1]
        self.root.geometry(f"+{self.x}+{self.y}")
        self.place_children()

    def on_rpress(self, e):
        self.rs = (e.x_root, e.y_root, self.s["width"], self.s["font_size"], max(1, self.height))

    def on_rdrag(self, e):
        if not self.rs:
            return
        x0, y0, w0, f0, h0 = self.rs
        w = int(max(380, min(1800, w0 + (e.x_root - x0) / self.scale)))
        f = int(max(12, min(48, round(f0 * (h0 + e.y_root - y0) / h0))))  # taller = bigger text
        if (w, f) != (self.s["width"], self.s["font_size"]):
            self.s["width"], self.s["font_size"] = w, f
            self.relayout()

    def on_rrelease(self, e):
        self.rs = None
        self.size_changed()
        self.save()

    def handle_key(self, k):
        if k == "lock":
            self.toggle_grip()
        elif k == "hide":
            self.toggle_hide()
        elif k == "quit":
            self.quit()
            return False
        elif k in MEDIA_COMMANDS:
            self.media(k)
        elif k in ("earlier", "later"):
            self.s["offset"] = round(self.s["offset"] + (0.25 if k == "earlier" else -0.25), 2)
            self.flash(f"歌詞時間調整 {self.s['offset']:+.2f} 秒")
            self.save()
        elif k in ("bigger", "smaller"):
            self.s["font_size"] = max(12, min(48, self.s["font_size"] + (2 if k == "bigger" else -2)))
            self.size_changed()
            self.flash(f"字體大小 {self.s['font_size']}")
            self.save()
        return True

    # --- render loop
    def texts(self):
        st = self.st
        with st.lock:
            title, artist, status = st.title, st.artist, st.status
            lyr, times = st.lyrics, st.times
            pos, playing = st.play.now(), st.play.playing
        if time.monotonic() < self.toast_until:
            head = self.toast
        elif self.failed_keys:
            head = "部分快捷鍵被其他程式占用：" + "、".join(self.failed_keys)
        elif title:
            head = f"{title} · {artist}" + ("" if playing else "　⏸")
        else:
            head = "Lyrics HUD"
        if status:
            return head, status, "", True, None
        kind = lyr["kind"]
        if kind == "synced":
            lines = lyr["lines"]
            i = line_index(times, pos + self.s["offset"])
            cur = (lines[i][1] or "♪") if i >= 0 else "♪"
            nxt = lines[i + 1][1] if i + 1 < len(lines) else ""
            ruby = lyr.get("ruby")  # every line of a song with readings keeps the same height
            return head, cur, nxt, False, (ruby.get(cur) or [(cur, "")]) if ruby else None
        msg = {"loading": "找歌詞中…", "plain": "這首只找到純文字歌詞，沒有時間軸",
               "instrumental": "（純音樂）", "none": "找不到這首歌的歌詞",
               "error": "查歌詞時發生錯誤（網路？）"}.get(kind, "")
        return head, msg, "", True, None

    def draw_current(self, text, is_msg, ruby):
        """The current line: a plain label, or a canvas when the song has readings."""
        if not ruby:
            self.cur_cv.grid_remove()
            self.cur.grid()
            self.cur.configure(text=text, font=self.font_msg if is_msg else self.font_cur,
                               fg=FG_DIM if is_msg else FG)
            return
        c, big, small = self.cur_cv, self.ruby_base, self.ruby_small
        rows = layout_ruby(ruby, big.measure, small.measure, self.wrap)
        top, row_h = small.metrics("linespace"), small.metrics("linespace") + big.metrics("linespace")
        c.delete("all")
        inset = 2  # a Label's own border + padding, so this lines up with the title and next line
        for i, row in enumerate(rows):
            for x, w, piece, yomi in row:
                x += inset
                mid = x + w / 2
                if yomi:
                    c.create_text(mid, i * row_h, text=yomi, anchor="n", font=small, fill=FG_RUBY)
                    c.create_text(mid, i * row_h + top, text=piece, anchor="n", font=big, fill=FG)
                else:
                    c.create_text(x, i * row_h + top, text=piece, anchor="nw", font=big, fill=FG)
        c.configure(width=inset + max((r[-1][0] + r[-1][1] for r in rows if r), default=1), height=row_h * len(rows))
        self.cur.grid_remove()
        c.grid()

    def update_art(self):
        with self.st.lock:
            key = self.st.key
            art = self.st.art.get(key) if key else None
        # include the image itself: the cover can change while the song stays the same
        want = (key, art[1], hash(art[0])) if art else (key, None, None)
        if want == self.shown_art:
            return
        img = None
        if art:
            try:
                img = self.tk.PhotoImage(data=art[0])
            except self.tk.TclError:
                log.warning("cover art could not be decoded")
        if img is not None:
            self.art_img = img  # keep a reference or Tk drops the image
            self.art_lbl.configure(image=img, text="")
        else:
            self.art_lbl.configure(image=self.blank, text="♪")
        self.shown_art = want

    def tick(self):
        try:
            while True:
                if not self.handle_key(self.keys.get_nowait()):
                    return
        except queue.Empty:
            pass
        self.update_auto_hide()
        self.update_art()
        r = self.texts()
        if r != self.last_render:
            head, cur, nxt, is_msg, ruby = r
            self.head.configure(text=head)
            self.draw_current(cur, is_msg, ruby)
            self.nxt.configure(text=nxt)
            self.root.update_idletasks()
            # never shorter than the cover plus its margins
            self.height = max(self.root.winfo_reqheight(), self.art_px + 2 * self.pad)
            self.root.geometry(f"{self.width}x{self.height}+{self.x}+{self.y}")
            self.place_children()
            self.last_render = r
        self.update_controls()
        now = time.monotonic()
        if now >= self.next_topmost:  # games sometimes push themselves on top
            self.raise_all()
            self.next_topmost = now + 2.0
        self.root.after(50, self.tick)


def main():
    logging.basicConfig(filename=LOG_PATH, level=logging.WARNING, encoding="utf-8",
                        format="%(asctime)s %(levelname)s %(message)s")
    name = "Local\\lyrics-hud-" + ("test" if FEED_OVERRIDE else "single-instance")
    mutex = ctypes.windll.kernel32.CreateMutexW(None, False, name)
    if ctypes.windll.kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass
    st, stop = State(), threading.Event()
    ctl = FeedCtl(0)
    settings = load_settings()
    ctl.music_only = bool(settings["music_apps_only"])
    st.furigana = bool(settings["furigana"])
    hud = Hud(st, settings, ctl)
    ctl.art_px = hud.art_px
    threading.Thread(target=feed_loop, args=(st, stop, ctl), daemon=True).start()
    try:
        hud.root.mainloop()
    finally:
        stop.set()
        if ctl.proc is not None and ctl.proc.poll() is None:
            ctl.proc.kill()
        del mutex


if __name__ == "__main__":
    main()
