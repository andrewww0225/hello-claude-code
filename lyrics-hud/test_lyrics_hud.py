"""Unit tests on fake data (no network, no window). Run: py -m unittest -v"""
import unittest
from unittest import mock

import lyrics_hud as h


class ParseLrc(unittest.TestCase):
    def test_basic_multi_stamp_offset_and_word_stamps(self):
        text = "[ar:x]\n[offset:+500]\n[00:05.00][00:20.50]副歌\n[00:01.2]第一行\n[00:10.00]<00:10.00>逐<00:10.50>字\n[00:12.00]\n"
        got = h.parse_lrc(text)
        self.assertEqual([w for _, w in got], ["第一行", "副歌", "逐字", "", "副歌"])
        self.assertAlmostEqual(got[0][0], 0.7)   # 1.2 - 0.5 offset
        self.assertAlmostEqual(got[-1][0], 20.0)

    def test_empty(self):
        self.assertEqual(h.parse_lrc(""), [])
        self.assertEqual(h.parse_lrc("no stamps here"), [])


class LineIndex(unittest.TestCase):
    def test_positions(self):
        times = [1.0, 5.0, 9.0]
        self.assertEqual(h.line_index(times, 0.5), -1)
        self.assertEqual(h.line_index(times, 1.0), 0)
        self.assertEqual(h.line_index(times, 8.99), 1)
        self.assertEqual(h.line_index(times, 100), 2)


def rec(i, artist, dur, synced=True, plain=True, instrumental=False):
    return {"id": i, "artistName": artist, "duration": dur, "instrumental": instrumental,
            "syncedLyrics": "[00:01.00]a" if synced else None, "plainLyrics": "a" if plain else None}


class PickBest(unittest.TestCase):
    def test_prefers_synced_with_closest_duration(self):
        kind, r = h.pick_best([rec(1, "YOASOBI", 250, synced=False), rec(2, "YOASOBI", 243),
                               rec(3, "YOASOBI", 241)], "YOASOBI", 240)
        self.assertEqual((kind, r["id"]), ("synced", 3))

    def test_far_duration_is_only_plain(self):
        kind, r = h.pick_best([rec(1, "A", 300)], "A", 240)
        self.assertEqual(kind, "plain")

    def test_artist_required_in_loose_search(self):
        self.assertEqual(h.pick_best([rec(1, "Someone Else", 240)], "YOASOBI", 240, need_artist=True),
                         (None, None))
        kind, _ = h.pick_best([rec(1, "Ado & YOASOBI", 240)], "YOASOBI", 240, need_artist=True)
        self.assertEqual(kind, "synced")

    def test_instrumental(self):
        kind, _ = h.pick_best([rec(1, "A", 240, synced=False, plain=False, instrumental=True)], "A", 240)
        self.assertEqual(kind, "instrumental")


class FindLyrics(unittest.TestCase):
    def test_falls_through_to_loose_query(self):
        calls = []

        def fake(params):
            calls.append(params)
            return [rec(7, "Artist", 200)] if "q" in params else []

        res = h.find_lyrics("Song", "Artist", 200, search=fake)
        self.assertEqual(res["kind"], "synced")
        self.assertEqual(res["source"], "LRCLIB #7")
        self.assertEqual(calls[0], {"track_name": "Song", "artist_name": "Artist"})

    def test_plain_fallback_and_none(self):
        res = h.find_lyrics("S", "A", 200, search=lambda p: [rec(1, "A", 200, synced=False)])
        self.assertEqual(res["kind"], "plain")
        self.assertEqual(h.find_lyrics("S", "A", 200, search=lambda p: [])["kind"], "none")

    def test_search_error_does_not_crash(self):
        def boom(p):
            raise OSError("offline")
        self.assertEqual(h.find_lyrics("S", "A", 200, search=boom)["kind"], "none")


def ne(i, name, artist, dur):
    return {"id": i, "name": name, "artist": artist, "duration": dur}


NE_LRC = "[00:00.50]作词 : 某人\n[00:01.00]作曲 : 某人\n[00:05.00]第一句\n[00:09.00]鼓起勇气说：你好\n[00:13.00]第三句\n"


class NetEase(unittest.TestCase):
    def test_skips_covers_and_other_songs_then_cleans_credits(self):
        results = [ne(1, "告白气球 (Live)", "路人甲", 215), ne(2, "晴天", "周杰伦", 216),
                   ne(3, "告白气球", "周杰伦", 300), ne(4, "告白气球", "周杰伦", 215.5)]
        asked = []
        res = h.netease_find("告白氣球", "周杰倫", 215, search=lambda q: results,
                             lyric=lambda i: asked.append(i) or NE_LRC)
        self.assertEqual(asked, [4])  # wrong artist, wrong title, wrong length are never fetched
        self.assertEqual(res["source"], "NetEase #4")
        words = [w for _, w in res["lines"]]
        self.assertEqual(words, ["第一句", "鼓起勇氣說：你好", "第三句"])  # credits gone, Traditional

    def test_japanese_is_not_converted_and_too_short_is_rejected(self):
        jp = "[00:01.00]作詞：Ayase\n[00:05.00]沈むように溶けてゆくように\n[00:09.00]二人だけの空が広がる夜に\n[00:13.00]会いたい\n"
        res = h.netease_find("夜に駆ける", "YOASOBI", 261, search=lambda q: [ne(9, "夜に駆ける", "YOASOBI", 261)],
                             lyric=lambda i: jp)
        self.assertEqual([w for _, w in res["lines"]][2], "会いたい")  # not turned into 會
        self.assertIsNone(h.netease_find("S", "A", 200, search=lambda q: [ne(1, "S", "A", 200)],
                                         lyric=lambda i: "[00:01.00]纯音乐，请欣赏\n"))

    def test_network_errors_mean_no_result(self):
        def boom(*a):
            raise OSError("blocked")
        self.assertIsNone(h.netease_find("S", "A", 200, search=boom))
        self.assertIsNone(h.netease_find("S", "A", 200, search=lambda q: [ne(1, "S", "A", 200)], lyric=boom))

    def test_lrclib_first_then_fallback_then_lrclib_plain(self):
        synced = {"kind": "synced", "lines": [(1.0, "x")], "source": "NetEase #1"}
        lrclib_synced = lambda p: [rec(1, "A", 200)]
        lrclib_plain = lambda p: [rec(2, "A", 200, synced=False)]
        called = []
        other = lambda *a: called.append(a) or synced
        self.assertEqual(h.find_lyrics("S", "A", 200, search=lrclib_synced, fallbacks=(other,))["source"], "LRCLIB #1")
        self.assertEqual(called, [])                       # LRCLIB had it: NetEase not asked
        self.assertEqual(h.find_lyrics("S", "A", 200, search=lrclib_plain, fallbacks=(other,)), synced)
        self.assertEqual(h.find_lyrics("S", "A", 200, search=lrclib_plain, fallbacks=(lambda *a: None,))["kind"], "plain")

    def test_zh_convert(self):
        self.assertEqual(h.zh_convert("告白氣球 周杰倫", True), "告白气球 周杰伦")
        self.assertEqual(h.zh_convert("", True), "")


ROMAJI = ("[00:01.00]Nee, daarin, watashi no koto, hontou ni aishite kuremasu ka?\n"
          "[00:05.00]Ootomatikku na kiken shingou, odori kurutte mo, zenzen ii yo\n")


class Romaji(unittest.TestCase):
    def test_detection(self):
        self.assertTrue(h.is_romaji(h.parse_lrc(ROMAJI)))
        for other in ["I can make it to the top, no one is here to save me tonight", "ねえ ダーリン watashi no koto wa kimi ni",
                      "我聽見雨滴落在青青草地", "Te quiero mucho mi amor, no me dejes solo", "Geudaereul saranghae naneun neoreul", ""]:
            self.assertFalse(h.is_romaji([(0.0, other)]), other)

    def test_japanese_script_is_preferred_and_romaji_is_the_last_resort(self):
        latin = dict(rec(1, "natori", 219), syncedLyrics=ROMAJI)
        jp = dict(rec(2, "natori", 221), syncedLyrics="[00:01.00]ねぇ、ダーリン")
        net = {"kind": "synced", "lines": [(1.0, "ねぇ、ダーリン")], "source": "NetEase #1"}

        def find(results, other):
            return h.find_lyrics("Puppet", "natori", 219, search=lambda p: results, fallbacks=(lambda *a: other,))["source"]
        self.assertEqual(find([latin, jp], net), "LRCLIB #2")  # even though romaji fits the length better
        self.assertEqual(find([latin], net), "NetEase #1")
        self.assertEqual(find([latin], None), "LRCLIB #1")

    def test_finds_the_japanese_version_under_another_title_and_artist(self):
        songs = {"Osmanthus natori": [ne(1, "Osmanthus", "Kiho", 276.906)],     # same title and length, other song
                 "なとり": [ne(2, "ターミナル", "なとり", 277.0), ne(3, "金木犀", "なとり", 276.851),
                          ne(4, "劇場", "なとり", 240.674)]}
        asked = []

        def find(romaji, same=lambda lines, r: lines[0][1] == "歌3"):
            asked.clear()
            return h.netease_find("Osmanthus", "natori", 276.77, romaji, search=lambda q: songs.get(q, []),
                                  lyric=lambda i: asked.append(i) or f"[00:01.00]歌{i}\n[00:02.00]の\n[00:03.00]は\n",
                                  artists=lambda a: ["なとり"], same=same)
        self.assertEqual(find([(1.0, "romaji")])["source"], "NetEase #3")
        self.assertNotIn(1, asked)  # other artist
        self.assertNotIn(4, asked)  # other length
        self.assertIsNone(find([(1.0, "romaji")], same=lambda *a: False))  # lyrics differ: not used
        self.assertIsNone(find(None))  # nothing to compare with: title must match
        self.assertEqual(asked, [])

    def test_second_language_at_the_same_time_is_dropped(self):
        japanese = "[00:01.00]無敵の笑顔で\n[00:02.00]天才的\n[00:03.00](You're my savior)\n[00:04.00]\n"
        romaji = "[00:01.00]Muteki no egao de\n[00:02.00]Tensaiteki\n[00:03.00](You're my savior)\n[00:04.00]\n"
        want = h.parse_lrc(japanese)
        for text in (japanese + romaji, romaji + japanese):  # either one may come first
            got = h.find_lyrics("アイドル", "YOASOBI", 213, search=lambda p, text=text: [
                {"id": 1, "artistName": "YOASOBI", "duration": 213, "syncedLyrics": text}])
            self.assertEqual(got["lines"], want)
        chinese = [(1.0, "我聽見雨滴"), (1.0, "I hear the rain"), (2.0, "青青草地")]
        self.assertEqual(h.original_only(chinese), chinese)  # other songs are left alone

    def test_kana_to_romaji(self):
        self.assertEqual(h.kana_to_romaji("きょうしゃしんちゃんじゃふぁティ"), "kyoushashinchanjafati")
        self.assertEqual(h.sound_key("Nee, Dāarin, hontou wo"), h.sound_key(h.kana_to_romaji("ねえ、ダーリン、ほんとうを")))

    def test_same_song_compares_the_sound(self):  # really runs yomi.ps1
        romaji = h.parse_lrc(ROMAJI)
        self.assertTrue(h.same_song([(1.0, "ねぇ、ダーリン、私のこと、本当に愛してくれますか？"),
                                     (5.0, "オートマティックな危険信号、踊り狂っても、全然いいよ")], romaji))
        self.assertFalse(h.same_song([(1.0, "沈むように溶けてゆくように"), (2.0, "二人だけの空が広がる夜に")], romaji))
        self.assertFalse(h.same_song([], romaji))


class Katakana(unittest.TestCase):
    TABLE = {"ラブ": "love", "ソング": "song", "アル": "Al", "バイト": "byte", "アルバイト": "", "メディア": "media"}

    def test_english_if_it_is_an_english_word_else_romaji(self):
        def look(s):
            return h.katakana_ruby(s, self.TABLE)
        self.assertEqual(look("メディア"), [("メディア", "media")])
        self.assertEqual(look("ラブソング"), [("ラブ", "love"), ("ソング", "song")])
        self.assertEqual(look("アルバイト"), [("アルバイト", "arubaito")])  # known not to be English: not Al + byte
        self.assertEqual(look("ダメダメ"), [("ダメ", "dame"), ("ダメ", "dame")])
        self.assertEqual(look("ッ"), [("ッ", "")])
        self.assertEqual(look("メディアー"), [("メディアー", "media")])  # with or without the last ー

    def test_romaji(self):
        for kana, want in [("チックタック", "chikkutakku"), ("コーヒー", "kōhī"), ("マッチャ", "matcha"), ("ウィ", "wi"),
                           ("シャボン", "shabon"), ("ヴァ", "va"), ("ティッ", "ti"), ("ー", "")]:
            self.assertEqual(h.romaji_of(kana), want, kana)

    def test_long_runs_can_wrap(self):
        pieces = [p for p, _ in h.katakana_ruby("ラ" * 20, {})]
        self.assertEqual("".join(pieces), "ラ" * 20)
        self.assertLessEqual(max(map(len, pieces)), h.MAX_PIECE)
        self.assertFalse([p for p, _ in h.katakana_ruby("ロウモーションインパーフェクション", {}) if p[0] in "ンーッェョ"])

    def test_known_words_are_picked_out_of_a_long_run(self):
        self.assertEqual(h.katakana_ruby("ズットズットメディアヨリモ", self.TABLE),
                         [("ズット", "zutto"), ("ズット", "zutto"), ("メディア", "media"), ("ヨリモ", "yorimo")])

    def test_a_line_keeps_its_text_and_its_kanji_readings(self):
        segs = h.add_latin([("荒", "あ"), ("らすメデ", ""), ("ィア、一ヶ月", ""), ("夜", "よる")], self.TABLE)
        self.assertEqual(segs, [("荒", "あ"), ("らす", ""), ("メディア", "media"), ("、一ヶ月", ""), ("夜", "よる")])

    def test_the_real_list(self):
        table = h.english_words()
        for kana, want in [("アンサー", "answer"), ("オートマティック", "automatic"), ("ナイト", "night"), ("ハート", "heart"),
                           ("パン", "pan"), ("ダメ", "dame"), ("アルバイト", "arubaito")]:
            self.assertEqual(h.katakana_ruby(kana, table), [(kana, want)])

    def test_missing_list_falls_back_to_romaji(self):
        h.english_words.cache_clear()
        try:
            with mock.patch.object(h, "ENGLISH_LIST", "no such file"), self.assertLogs(h.log, "WARNING"):
                self.assertEqual(h.katakana_ruby("アンサー", h.english_words()), [("アンサー", "ansā")])
        finally:
            h.english_words.cache_clear()


class Furigana(unittest.TestCase):
    def test_reading_goes_only_over_the_kanji(self):
        self.assertEqual(h.word_ruby("溶け", "とけ"), [("溶", "と"), ("け", "")])
        self.assertEqual(h.word_ruby("食べ物", "たべもの"), [("食", "た"), ("べ", ""), ("物", "もの")])
        self.assertEqual(h.word_ruby("二人", "ふたり"), [("二人", "ふたり")])
        self.assertEqual(h.word_ruby("メディア", "めでぃあ"), [("メディア", "")])
        self.assertEqual(h.word_ruby("走る", "らん"), [("走る", "らん")])  # reading does not line up
        self.assertEqual(h.word_ruby("フェンス越し", "ふぇんすごし"), [("フェンス", ""), ("越", "ご"), ("し", "")])

    def test_loanwords_get_katakana(self):
        self.assertEqual(h.word_ruby("珈琲", "こーひー"), [("珈琲", "コーヒー")])
        segs = h.line_ruby("煙草と洋燈と夜", [("煙草", "たばこ"), ("と", "と"), ("洋", "ひろし"), ("燈", "とう"),
                                           ("と", "と"), ("夜", "よる")])
        self.assertEqual(segs, [("煙草", "タバコ"), ("と", ""), ("洋燈", "ランプ"), ("と", ""), ("夜", "よる")])

    def test_repeat_sign_repeats_the_reading(self):
        self.assertEqual(h.line_ruby("磊々と", [("磊", "らい"), ("々", "くりかえし"), ("と", "と")]),
                         [("磊々", "らいらい"), ("と", "")])
        self.assertEqual(h.line_ruby("々", [("々", "くりかえし")]), [("々", "")])

    def test_line_text_is_never_changed(self):
        line = "「夜」 に Hello 溶ける"
        segs = h.line_ruby(line, [("夜", "よる"), ("missing", "x"), ("に", "に"), ("溶ける", "とける")])
        self.assertEqual("".join(t for t, _ in segs), line)
        self.assertEqual([s for s in segs if s[1]], [("夜", "よる"), ("溶", "と")])
        self.assertEqual(h.line_ruby("夜", []), [("夜", "")])

    def test_only_japanese_songs_are_analyzed(self):
        def never(texts):
            raise AssertionError("should not be called")
        self.assertEqual(h.find_ruby([(1.0, "我聽見雨滴落在青青草地"), (2.0, "你の溫柔像羽毛")], never), {})
        self.assertEqual(h.find_ruby([(1.0, "Hello"), (2.0, "")], never), {})
        asked = []
        got = h.find_ruby([(1.0, "夜に"), (2.0, ""), (3.0, "夜に")],
                          lambda t: asked.append(t) or [[("夜", "よる"), ("に", "に")]])
        self.assertEqual(asked, [["夜に"]])  # repeated lines once, empty lines never
        self.assertEqual(got, {"夜に": [("夜", "よる"), ("に", "")]})

    def test_wrapping(self):
        big, small = (lambda s: 10 * len(s)), (lambda s: 5 * len(s))
        rows = h.layout_ruby([("心", "こころ"), ("のなか", "")], big, small, 1000)
        self.assertEqual(rows, [[(0, 15, "心", "こころ"), (15, 30, "のなか", "")]])  # wide reading makes room
        rows = h.layout_ruby([("ああ", ""), ("世界", "せかい"), ("はい", "")], big, small, 35)
        self.assertEqual([[p[2] for p in r] for r in rows], [["ああ"], ["世界", "は"], ["い"]])
        rows = h.layout_ruby([("I love you", "")], big, small, 60)
        self.assertEqual([[p[2] for p in r] for r in rows], [["I love "], ["you"]])  # words stay whole

    def test_setting_off_or_analyzer_failure_keeps_the_plain_lyrics(self):
        song = {"kind": "synced", "lines": [(1.0, "夜に")], "source": "x"}
        s, ruby = sess(PEAR, "s", "Playing"), {"夜に": [("夜", "よる"), ("に", "")]}

        def boom(lines):
            raise OSError("no analyzer")
        for on, find, want in [(True, lambda lines: ruby, ruby), (True, boom, None), (False, boom, None)]:
            st = h.State()
            st.furigana = on
            st.feed(s)
            with mock.patch.object(h, "find_lyrics", lambda *a, **k: song), mock.patch.object(h, "find_ruby", find):
                h.fetch_lyrics(st, s)
            self.assertEqual((st.lyrics["lines"], st.lyrics.get("ruby")), (song["lines"], want))

    def test_windows_analyzer(self):  # really runs yomi.ps1
        got = h.windows_yomi(["二人だけの空", "Hello", "夜"])
        self.assertEqual(len(got), 3)
        self.assertEqual(got[0][0], ("二人", "ふたり"))
        self.assertEqual(got[2], [("夜", "よる")])


PEAR = "com.github.th-ch.youtube-music"


def sess(app, title, status, pos=0.0, updated=2e9, end=200.0, artist="A"):
    return {"app": app, "title": title, "artist": artist, "status": status,
            "pos": pos, "updated": updated, "end": end}


class PickSession(unittest.TestCase):
    def test_playing_beats_paused_ytm(self):
        got = h.pick_session([sess(PEAR, "song", "Paused"), sess("MSEdge", "video", "Playing")])
        self.assertEqual(got["title"], "video")

    def test_ytm_beats_other_when_same_status(self):
        got = h.pick_session([sess("MSEdge", "video", "Paused"), sess(PEAR, "song", "Paused")])
        self.assertEqual(got["title"], "song")

    def test_empty_or_untitled(self):
        self.assertIsNone(h.pick_session([]))
        self.assertIsNone(h.pick_session([sess(PEAR, "", "Playing")]))


class PlaybackAndState(unittest.TestCase):
    def test_extrapolates_only_while_playing_and_clamps(self):
        self.assertAlmostEqual(h.Playback(50, 1000.0, True, 200).now(1002.5), 52.5)
        self.assertAlmostEqual(h.Playback(50, 1000.0, False, 200).now(1100.0), 50)
        self.assertAlmostEqual(h.Playback(195, 1000.0, True, 200).now(1100.0), 200)

    def test_state_song_change_seek_and_unset_time(self):
        st = h.State()
        self.assertTrue(st.feed(sess(PEAR, "s1", "Playing", pos=10, updated=1000.0), wall=1000.0))
        self.assertAlmostEqual(st.play.now(1003.0), 13.0)
        # same snapshot repeated: position keeps running from the original snapshot
        self.assertFalse(st.feed(sess(PEAR, "s1", "Playing", pos=10, updated=1000.0), wall=1004.0))
        self.assertAlmostEqual(st.play.now(1004.0), 14.0)
        # seek -> new snapshot
        st.feed(sess(PEAR, "s1", "Playing", pos=90, updated=1005.0), wall=1005.0)
        self.assertAlmostEqual(st.play.now(1006.0), 91.0)
        # Windows gave no valid timestamp -> use the time we received it
        st.feed(sess(PEAR, "s1", "Playing", pos=30, updated=0), wall=1010.0)
        self.assertAlmostEqual(st.play.now(1011.0), 31.0)
        # new song, lyrics already cached -> no new fetch
        st.set_lyrics(("s2", "A"), {"kind": "none", "lines": [], "source": ""})
        self.assertFalse(st.feed(sess(PEAR, "s2", "Playing"), wall=1012.0))
        self.assertEqual(st.lyrics["kind"], "none")

    def test_cover_art_kept_for_every_session(self):
        st = h.State()
        paused = dict(sess(PEAR, "song", "Paused"), art="UE5H", artSize=72)
        playing = sess("MSEdge", "video", "Playing")
        st.store_art([paused, playing])            # art arrives once, even for the session not shown
        st.feed(h.pick_session([paused, playing]))  # Edge video is the one displayed now
        self.assertEqual(st.key, ("video", "A"))
        self.assertEqual(st.art.get(("song", "A")), ("UE5H", 72))  # still there when the song resumes
        self.assertIsNone(st.art.get(("video", "A")))


class AutoHide(unittest.TestCase):
    def test_rule(self):
        self.assertFalse(h.should_show(None, 100.0, True, 10))   # nothing played since start
        self.assertTrue(h.should_show(95.0, 100.0, True, 10))    # paused 5 s ago: still visible
        self.assertFalse(h.should_show(85.0, 100.0, True, 10))   # paused 15 s ago: hidden
        self.assertTrue(h.should_show(None, 100.0, False, 10))   # auto-hide off: always visible

    def test_stays_while_paused_and_hides_after_the_player_closes(self):
        class Fake:
            def __init__(self, **settings):
                self.st, self.last_active, self.auto_hidden = h.State(), None, True
                self.s = dict(h.DEFAULTS, **settings)

            def apply_style(self):
                pass

            def visible(self, at, status):
                """status: Playing, Paused, or None when the player is closed"""
                if status:
                    self.st.feed(sess(PEAR, "s", status))
                else:
                    self.st.status = "closed"
                with mock.patch.object(h.time, "monotonic", lambda: at):
                    h.Hud.update_auto_hide(self)
                return not self.auto_hidden

        hud = Fake()
        self.assertFalse(hud.visible(0, "Paused"))     # nothing played yet
        self.assertTrue(hud.visible(1, "Playing"))
        self.assertTrue(hud.visible(5000, "Paused"))   # paused for a long time
        self.assertTrue(hud.visible(5009, None))       # player closed 9 s ago
        self.assertFalse(hud.visible(5011, None))
        self.assertFalse(hud.visible(5012, "Paused"))  # opened again, not played yet
        self.assertTrue(hud.visible(5013, "Playing"))
        hud = Fake(hide_when_paused=True)
        self.assertTrue(hud.visible(1, "Playing"))
        self.assertTrue(hud.visible(10, "Paused"))
        self.assertFalse(hud.visible(12, "Paused"))

    def test_music_apps_only_filter_ignores_edge_video(self):
        sessions = [sess("MSEdge", "video", "Playing"), sess(PEAR, "song", "Paused")]
        picked = h.pick_session([x for x in sessions if h.is_ytm(x)])
        self.assertEqual(picked["title"], "song")
        self.assertIsNone(h.pick_session([x for x in [sessions[0]] if h.is_ytm(x)]))


class FeedCtlTest(unittest.TestCase):
    def test_restart_only_when_size_changes(self):
        class FakeProc:
            killed = False
            def poll(self): return None
            def kill(self): self.killed = True
        ctl = h.FeedCtl(72)
        ctl.proc = FakeProc()
        ctl.restart(72)
        self.assertFalse(ctl.proc.killed)
        ctl.restart(90)
        self.assertTrue(ctl.proc.killed)
        self.assertEqual((ctl.art_px, ctl.restarting), (90, True))

    def test_send_writes_one_command_line_to_the_feed(self):
        import io

        class FakeProc:
            def __init__(self): self.stdin = io.BytesIO()
            def poll(self): return None
        ctl = h.FeedCtl(72)
        self.assertFalse(ctl.send("next", PEAR))          # feed not running yet
        ctl.proc = FakeProc()
        self.assertTrue(ctl.send("next", PEAR))
        self.assertTrue(ctl.send("playpause", PEAR))
        self.assertEqual(ctl.proc.stdin.getvalue().decode(), f"next {PEAR}\nplaypause {PEAR}\n")
        # unknown command, no app, or an app id that would inject a second line: nothing sent
        self.assertFalse(ctl.send("stop", PEAR))
        self.assertFalse(ctl.send("next", None))
        self.assertFalse(ctl.send("next", "x\nnext MSEdge"))
        self.assertEqual(ctl.proc.stdin.getvalue().count(b"\n"), 2)

    def test_send_survives_a_closed_pipe(self):
        class Closed:
            class stdin:
                @staticmethod
                def write(b): raise OSError("pipe closed")
            def poll(self): return None
        ctl = h.FeedCtl(72)
        ctl.proc = Closed()
        self.assertFalse(ctl.send("next", PEAR))

    def test_state_remembers_which_app_to_control(self):
        st = h.State()
        st.feed(sess(PEAR, "song", "Playing"))
        self.assertEqual(st.app, PEAR)


class Controls(unittest.TestCase):
    def test_button_under_cursor(self):
        rect = (100, 50, 90)  # cover at x 100..189, y 50..139
        self.assertEqual(h.control_at(100, 50, rect), "prev")
        self.assertEqual(h.control_at(129, 90, rect), "prev")
        self.assertEqual(h.control_at(130, 90, rect), "playpause")
        self.assertEqual(h.control_at(160, 90, rect), "next")
        self.assertEqual(h.control_at(189, 139, rect), "next")
        for outside in [(99, 90), (190, 90), (150, 49), (150, 140)]:
            self.assertIsNone(h.control_at(*outside, rect))
        self.assertIsNone(h.control_at(0, 0, (0, 0, 0)))  # cover not placed yet


if __name__ == "__main__":
    unittest.main()
