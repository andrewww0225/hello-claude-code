"""Builds katakana_en.tsv (katakana word -> English word) from JMdict.

  py build_katakana.py <jmdict-eng-*.json.tgz>

Get the file from https://github.com/scriptin/jmdict-simplified/releases ("jmdict-eng-<version>.json.tgz",
not the "common" one). Only needed to refresh the list; the HUD just reads the .tsv.
JMdict is the property of the Electronic Dictionary Research and Development Group,
used under CC BY-SA 4.0: https://www.edrdg.org/edrdg/licence.html
"""
import difflib
import itertools
import json
import os
import re
import sys
import tarfile

from lyrics_hud import kana_to_romaji, split_katakana, to_hiragana

KATAKANA = re.compile(r"[ァ-ヺ][ァ-ヺー]+")
KANJI = re.compile(r"[㐀-鿿々]")
MAX_LEN = 14  # longer ones are nearly all technical terms


def classes(s: str) -> str:
    """Consonants by rough sound class; vowels, w and y dropped."""
    table = {**dict.fromkeys("szjcx", "S"), **dict.fromkeys("kgq", "K"), **dict.fromkeys("td", "T"),
             **dict.fromkeys("pbvfh", "P"), **dict.fromkeys("mn", "N"), **dict.fromkeys("rl", "R")}
    return re.sub(r"(.)\1+", r"\1", "".join(table.get(c, "") for c in s))


def english_keys(word: str) -> set:
    """One word can sound several ways: ch in echo / cheap, g in angel / girl."""
    out = set()
    for ch, g, wh, th in itertools.product("sk", "jg", "wh", "st"):
        s = re.sub(r"[^a-z]", "", word.lower())
        for pat, to in [(r"tion|sion|cian", "shn"), (r"ture", "cha"), (r"ph", "f"), (r"igh", "i"), (r"^kn", "n"), (r"^wr|rh", "r"),
                        (r"wh", wh), (r"ck", "k"), (r"tch|sh", "s"), (r"ch", ch), (r"th", th), (r"c(?=[eiy])", "s"), (r"c", "k"),
                        (r"x", "ks"), (r"dg(?=[eiy])", "j"), (r"g(?=[eiy])", g), (r"r(?![aeiouy])", ""), (r"re$", "")]:
            s = re.sub(pat, to, s)
        out.add(classes(s))
    return out


def kana_keys(kana: str) -> set:
    r = kana_to_romaji(kana)
    s = re.sub(r"ch|sh|ts", "s", r)
    t = re.sub(r"ch|ts|j", "t", r).replace("sh", "s")  # チケット ticket, ラジオ radio
    return {classes(s), classes(t)}


def alike(kana: str, english: str, abbreviation: bool, everyday: bool) -> float:
    best = 0.0
    for k, e in itertools.product(kana_keys(kana), english_keys(english)):
        if k == e:
            best = max(best, 1.0 if k or len(english) <= 4 else 0.0)
        elif k and e and abbreviation and e.startswith(k):
            best = max(best, 0.9)
        elif k and e:
            score = difflib.SequenceMatcher(None, k, e).ratio()
            best = max(best, score if everyday or min(len(k), len(e)) > 3 or score >= 0.85 else 0.0)
    return best


def forms(kana: str, gloss: str, abbreviation: bool, vocabulary: set) -> list:
    """Spellings to try for one meaning: to keep -> keep, cups -> cup, enjoying -> enjoy."""
    text = re.sub(r"^(to|the|an?) ", "", re.sub(r"\s*\([^)]*\)", "", gloss).strip())
    words = text.split()
    if not re.fullmatch(r"[A-Za-z][A-Za-z' .-]*", text) or len(words) > 3:
        return []
    out = []
    if len(words) == 1:
        if text.endswith("s") and not text.endswith("ss") and kana[-1] not in "スズツヅ" and text[:-1] in vocabulary:
            out.append(text[:-1])
        for end in ("ing", "ment"):
            if text.endswith(end) and kana[-1] not in "グト":
                out += [w for w in (text[:-len(end)], text[:-len(end)] + "e") if w in vocabulary]
    return out + [text] + (words if abbreviation and len(words) > 1 else [])


def english_of(kana: str, word: dict, vocabulary: set, everyday: bool) -> str:
    """The English word this entry comes from, or "". Everyday words get a looser
    comparison: their results were all read through once, see FIXES."""
    best, best_score = "", 0.0
    for sense in word["sense"]:
        if "on-mim" in sense["misc"]:
            return ""
        for src in sense["languageSource"]:
            if src["lang"] == "eng" and src["text"] and "(" not in src["text"]:
                return src["text"]
        foreign = any(src["lang"] != "eng" for src in sense["languageSource"])
        abbr = "abbr" in sense["misc"]
        for g in sense["gloss"]:
            for o in forms(kana, g["text"], abbr, vocabulary):
                score = alike(kana, o, abbr, everyday)
                if score >= (0.95 if foreign and not everyday else 0.75) and score > best_score + 1e-9:
                    # an abbreviation stands for the whole phrase: パソコン personal computer
                    best, best_score = (g["text"] if abbr and " " in g["text"] and "(" not in g["text"]
                                        and len(g["text"]) <= 20 and o == g["text"].split()[0] else o), score
    return best


# Words songs use a lot where the rules above pick a wrong or odd word. "" = show romaji.
FIXES = dict(line.split("=") for line in """
ナイト=night|リズム=rhythm|バイバイ=bye-bye|テーマ=theme|ビール=beer|ホーム=home|マジ=|ネタ=|カラス=|ネズミ=|チラシ=|メンツ=
ダントツ=|フリーター=|ウンチ=|プリン=pudding|シャボン=|イット=it|レジ=register|キャラ=character|リモコン=remote control
セクハラ=sexual harassment|ワープロ=word processor|ハンバーグ=hamburg steak|チャレンジ=challenge|マージン=margin|メイク=makeup
メーク=makeup|バイト=|プロポーズ=propose|プロデュース=produce|リラックス=relax|リサイクル=recycle|ギャンブル=gamble|トラブル=trouble
グルメ=gourmet|プロ=pro|アップ=up|ハーフ=half|アナ=|ワン=one|ワンワン=|ニャンニャン=|アイ=|ラム=|ドイツ=|イギリス=|ユーモア=humor
サイン=sign|スペル=spell|ノート=note|マイク=mic|ベロ=|ミイラ=|クリスマス=Christmas|ラップ=rap|ライブ=live|レス=|タン=|グー=|コネ=
テク=|メカ=|モノクロ=monochrome|シンクロ=sync|ヨット=yacht|チャック=|アベック=|フライ=fry|ロマン=romance|コンプレックス=complex
ハイテンション=high tension|ウォッカ=vodka|ジャイアント=giant|チェンジ=change|クール=cool|ベイビー=baby|ベイベー=baby|ベイベ=baby
オーバー=over|トランス=trance|マニアック=maniac|キウイ=kiwi|タタキ=|カゴ=|ストリップ=strip|サプリ=supplement|カキコ=|エコ=eco|メール=mail
トーク=talk|タフ=tough|ラフ=rough|チョーク=chalk|ルーツ=roots|キッズ=kids|グッズ=goods|ガッツ=guts|ニーズ=needs|ウイルス=virus|ウィルス=virus
イマイチ=|グール=ghoul|スマホ=smartphone|デビュー=debut|ブーケ=bouquet|バレエ=ballet|エキサイト=excite|グラマー=glamour|リーマン=|ベア=|クルス=
グッバイ=goodbye|ビート=beat|マリア=Maria|ソー=so|セルフ=self|ウィー=we|ヒー=he|イズ=is|イエス=yes|カム=come|ワナ=wanna|ドント=don't
ネヴァー=never|ネバー=never|フォーエバー=forever|フォーエヴァー=forever|レッツ=let's|サン=sun|レイン=rain|ラバー=lover|ロック=rock|ベース=bass
ウォーク=walk|ナウ=now|ヒア=here|ゲット=get|ライズ=rise|シャイン=shine|グロー=glow|ソルト=salt|サンデー=Sunday|ワルツ=waltz|アイズ=eyes
スロウ=slow|スロウモーション=slow motion|ノーセンキュー=no thank you|ハグ=hug|クライ=cry|ティアーズ=tears|バラード=ballad|ヘイ=hey|ウォー=war|ラン=run|ソーリー=sorry|アイム=I'm|ユア=your|ゼア=there
グランプリ=grand prix|トラバーユ=|マック=Mac|パリ=Paris|エスプリ=esprit|ビーズ=beads|ヒレ=|ピリ=|ハーフタイム=half time|レシーブ=receive
""".replace("\n", "|").strip("|").split("|"))


def main(path: str):
    with tarfile.open(path) as t:
        member = next(m for m in t.getmembers() if m.isfile() and m.name.endswith(".json"))
        data = json.load(t.extractfile(member))
    native_common = set()  # hiragana spelling of everyday Japanese words, e.g. もの
    entries: dict[str, list] = {}
    vocabulary = {g["text"] for w in data["words"] for x in w["sense"] for g in x["gloss"]}
    vocabulary |= {g[3:] for g in vocabulary if g.startswith("to ")}
    for w in data["words"]:
        has_kanji = any(KANJI.search(k["text"]) for k in w["kanji"])
        for k in w["kana"]:
            if has_kanji and k["common"]:
                native_common.add(to_hiragana(k["text"]))
            if KATAKANA.fullmatch(k["text"]) and len(k["text"]) <= MAX_LEN:
                entries.setdefault(k["text"], []).append((not k["common"], has_kanji, w))
    found, rejected = {}, set()
    for kana, words in entries.items():
        words.sort(key=lambda x: x[0])  # everyday meanings first (stable: JMdict's own order after that)
        everyday = not words[0][0]
        english = english_of(kana, words[0][2], vocabulary, everyday)
        if not english and not everyday:  # a rare first meaning: any other one will do
            english = next((e for e in (english_of(kana, w[2], vocabulary, False) for w in words[1:]) if e), "")
        if english and not everyday and to_hiragana(kana) in native_common:
            english = ""  # モノ is 物 in a lyric, not "mono"
        english = FIXES.get(kana, english.strip("-"))
        if english:
            found[kana] = english
        else:
            rejected.add(kana)
    found.update((k, e) for k, e in FIXES.items() if e)
    # words the HUD can put together from shorter ones by itself need no line of their own
    lines = {}
    for kana in sorted(found, key=len):
        if " ".join(e for _, e in split_katakana(kana, lines)) != found[kana]:
            lines[kana] = found[kana]
    for kana in sorted(rejected | {k for k, e in FIXES.items() if not e}):  # "" = known not to be English: do not cut アルバイト into アル + バイト
        if split_katakana(kana, lines):
            lines[kana] = ""
    for kana, english in found.items():  # the "" lines may have undone a split made above
        if " ".join(e for _, e in split_katakana(kana, lines)) != english:
            lines[kana] = english
    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "katakana_en.tsv")
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        f.write(f"# Derived from JMdict ({data['dictDate']}), (c) Electronic Dictionary Research and Development Group, "
                "CC BY-SA 4.0, https://www.edrdg.org/edrdg/licence.html - this file is under the same licence.\n")
        for kana in sorted(lines):
            f.write(f"{kana}\t{lines[kana]}\n")
    print(f"{len(entries)} katakana words, {len(found)} English, {len(lines)} lines, {os.path.getsize(out)} bytes")


if __name__ == "__main__":
    main(sys.argv[1])
