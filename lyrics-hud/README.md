# Lyrics HUD

一個浮在遊戲上方的小視窗，會跟著音樂同步顯示歌詞：左邊是專輯／單曲封面（不透明、圓角），右邊是歌詞，整體是半透明深色的圓角卡片。滑鼠可以直接點穿卡片，不會擋到遊戲操作。
- 右上角的點點把手：拖曳可以移動位置
- 右下角的斜線把手：往左右拖可以調寬度，往上下拖可以把字和封面一起放大或縮小
- 對任一個把手按右鍵會開選單

只用 Python 內建功能，不需要另外安裝套件。圓角效果需要 Windows 11。

正在播哪首歌、播到第幾秒，都是從 Windows 的媒體控制介面讀的（就是按音量鍵時跳出來的那個媒體小視窗）。所以 YouTube Music 桌面版（Pear Desktop）和 Edge 裡的 YouTube Music 都能用，**不需要開 API Server 外掛**。
（Pear 3.12 的 API Server 回報的播放秒數有 bug，一直是 0，見 pear-devs/pear-desktop#4741。）

## 使用方式
1. 啟動：`pyw "C:\Claude Code\lyrics-hud\lyrics_hud.py"`
2. 遊戲的顯示模式要設成「無邊框視窗」或「視窗化」。如果是獨佔全螢幕，懸浮視窗會被遊戲蓋掉。
3. 如果同時有好幾個程式在放音樂，會優先顯示正在播放的那個；同樣在播放時，優先顯示 YouTube Music。

## 快捷鍵（任何時候都能用）
| 按鍵 | 功能 |
|---|---|
| Ctrl+Alt+L | 顯示／隱藏右上角的拖曳把手 |
| Ctrl+Alt+H | 隱藏／顯示 |
| Ctrl+Alt+] / [ | 歌詞提早／延後 0.25 秒 |
| Ctrl+Alt+= / - | 字放大／縮小 |
| Ctrl+Alt+Q | 結束 |

## 檔案
- `lyrics_hud.py`：主程式
- `smtc_feed.ps1`：讀取 Windows 媒體資訊（主程式會自動在背景執行它，只讀不寫）
- `test_lyrics_hud.py`：用假資料跑的單元測試（`py -m unittest -v`）
- `mock_sources.py`：假的媒體資訊和假的 LRCLIB，沒放音樂時也能測試視窗
- `settings.json`：位置、字體大小、時間調整（程式會自動產生）
- `lyrics_hud.log`：錯誤紀錄

歌詞來源是 LRCLIB。Pear 內建歌詞外掛在那邊找不到的歌，這邊通常也找不到。
