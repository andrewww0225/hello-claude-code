# Lyrics HUD

一個浮在遊戲上方的小視窗，會跟著音樂同步顯示歌詞：左邊是專輯／單曲封面（不透明、圓角），右邊是歌詞，整體是半透明深色的圓角卡片。滑鼠可以直接點穿卡片，不會擋到遊戲操作。
- 右上角的點點把手：拖曳可以移動位置
- 右下角的斜線把手：往左右拖可以調寬度，往上下拖可以把字和封面一起放大或縮小
- 對任一個把手按右鍵會開選單
- 滑鼠移到封面上，會浮出「上一首／播放暫停／下一首」三個按鈕，移開就消失。只有按鈕出現的時候，那一小塊才會擋住點擊。
- 播日文歌時，正在唱的那一行會在漢字上方標小字讀音。
- 播放控制只會送給 YouTube Music，不會動到 Edge 或其他播放器。

只用 Python 內建功能，不需要另外安裝套件。圓角效果需要 Windows 11。

正在播哪首歌、播到第幾秒，都是從 Windows 的媒體控制介面讀的（就是按音量鍵時跳出來的那個媒體小視窗）。所以 YouTube Music 桌面版（Pear Desktop）和 Edge 裡的 YouTube Music 都能用，**不需要開 API Server 外掛**。
（Pear 3.12 的 API Server 回報的播放秒數有 bug，一直是 0，見 pear-devs/pear-desktop#4741。）

## 使用方式
- **開機自動啟動**：開始功能表的「啟動」資料夾裡有一個 `Lyrics HUD` 捷徑（`%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup`）。不想讓它開機自動跑，刪掉這個捷徑就好。
- **自動隱藏**：YouTube Music 開始播歌就會出現，暫停時會留著，關掉 App 10 秒後自動隱藏。暫停時想先收起來，按 Ctrl+Alt+H。
- **只跟著 YouTube Music**：只看 YouTube Music 桌面版，Edge 裡的影片或其他播放器在播放時都不會讓它跳出來。
- 手動啟動：`pyw "C:\Claude Code\lyrics-hud\lyrics_hud.py"`（已經開著的話不會再多開一個）
- 遊戲的顯示模式要設成「無邊框視窗」或「視窗化」。如果是獨佔全螢幕，懸浮視窗會被遊戲蓋掉。

## 設定（settings.json，改完要重新啟動程式）
| 設定 | 預設 | 說明 |
|---|---|---|
| `auto_hide` | `true` | 關掉 YouTube Music 後自動隱藏 |
| `hide_after` | `10` | 關掉多少秒後隱藏 |
| `hide_when_paused` | `false` | 改成 `true` 的話，暫停時也會在 `hide_after` 秒後隱藏 |
| `music_apps_only` | `true` | 只跟著 YouTube Music；改成 `false` 會跟著任何正在播放的程式 |
| `furigana` | `true` | 日文歌詞的漢字上方標小字讀音 |
| `alpha` | `0.8` | 卡片的不透明度（封面一律不透明） |

## 快捷鍵（任何時候都能用）
| 按鍵 | 功能 |
|---|---|
| Ctrl+Alt+L | 顯示／隱藏右上角的拖曳把手 |
| Ctrl+Alt+H | 隱藏／顯示 |
| Ctrl+Alt+P | 播放／暫停 |
| Ctrl+Alt+B / N | 上一首／下一首（B、N 左右相鄰；不用 `,` 是因為中文輸入法的 Ctrl+Alt+, 是開符號鍵盤） |
| Ctrl+Alt+] / [ | 歌詞提早／延後 0.25 秒 |
| Ctrl+Alt+= / - | 字放大／縮小 |
| Ctrl+Alt+Q | 結束 |

## 檔案
- `lyrics_hud.py`：主程式
- `smtc_feed.ps1`：讀取 Windows 媒體資訊，也負責把播放控制指令送給 YouTube Music（主程式會自動在背景執行它）
- `yomi.ps1`：查日文漢字的讀音（主程式會自動執行它）
- `test_lyrics_hud.py`：用假資料跑的單元測試（`py -m unittest -v`）
- `mock_sources.py`：假的媒體資訊和假的 LRCLIB，沒放音樂時也能測試視窗
- `settings.json`：位置、字體大小、時間調整（程式會自動產生）
- `lyrics_hud.log`：錯誤紀錄

## 歌詞來源
1. **LRCLIB**：先找這裡。
2. **網易雲音樂**：LRCLIB 沒有時間軸歌詞時才會去找。中文、日文歌通常比較齊全。
   - 歌手、歌名、歌曲長度都要對得上才採用，翻唱版或同名的別首歌會跳過。歌名會先轉成簡體再搜尋，因為網易雲的資料是簡體。
   - 開頭的「作詞：」「編曲：」這類製作名單會濾掉。
   - 中文歌詞會轉成繁體字，但是一個字一個字轉，偶爾會轉錯（例如「后來」不會變成「後來」）。有假名的日文歌詞不會轉換。
   - 這不是官方開放的 API，哪天格式改了或被擋，就只會用 LRCLIB 的結果，不會影響其他功能。

日文歌如果抓到的是羅馬拼音版，會繼續到網易雲找日文原文。歌手和歌名的寫法可能不同（例如 natori〈Osmanthus〉是 なとり〈金木犀〉），所以會把歌詞的發音跟羅馬拼音比對，確定是同一首才採用。兩邊都只有羅馬拼音才會用它，這時沒有漢字，也就沒有小字讀音。

有些日文歌詞在同一個時間點同時放了原文和羅馬拼音（或翻譯），這種只會留下日文那一行。

兩邊都找不到時，會顯示「找不到這首歌的歌詞」。

## 日文歌詞的小字讀音
- 歌詞照原文顯示，正在唱的那一行會在漢字和片假名上方標小字，平假名和英文不標。
- 片假名是英文單字時標英文，例如「メディア」標 media、「ラブソング」標 love song；不是的話標羅馬字母，例如「ダメ」標 dame、「アルバイト」（來自德文）標 arubaito。
- 英文來自 `katakana_en.tsv` 對照表，沒收錄的英文字會標成羅馬字母，同音字也可能標成另一個字。
- 漢字的讀音平常用平假名；漢字寫的是外來語時用片假名，例如「珈琲」標 コーヒー、「煙草」標 タバコ。比較少見的外來語可能沒認出來，會標成平假名。
- 下一行的預覽字太小，所以不標。
- 讀音來自 Windows 內建的日文分析功能（`yomi.ps1`），不用裝套件，歌詞也不會為了查讀音送到網路上。
- 只有日文歌會標；中文歌就算歌詞裡夾了幾個「の」也不會標。
- 讀音是電腦判斷的，遇到有多種唸法的字可能跟實際唱的不同（例如「明日」會標 あす，但歌手可能唱 あした）。
- 歌詞會先出現，讀音大約晚 1～2 秒補上。

## 資料來源
`katakana_en.tsv` 是用 `build_katakana.py` 從 [JMdict](https://www.edrdg.org/wiki/index.php/JMdict-EDICT_Dictionary_Project)（經由 [jmdict-simplified](https://github.com/scriptin/jmdict-simplified)）整理出來的。JMdict 的著作權屬於 Electronic Dictionary Research and Development Group（EDRDG），依 [CC BY-SA 4.0](https://www.edrdg.org/edrdg/licence.html) 授權使用，`katakana_en.tsv` 也採用同一個授權。要更新時，下載新版的 `jmdict-eng-*.json.tgz`，再執行 `py build_katakana.py <檔案路徑>`。
