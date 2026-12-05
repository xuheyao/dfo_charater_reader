# DFO Reader

本地 DFO 角色資源閱讀器，支援角色／職業選擇、衣櫃搭配、原始姿勢瀏覽、可解析技能錄製預覽，以及只保存來源參照的本機動作工程。介面使用繁體中文。

目前版本：**0.6.6**。已測試環境為 Windows x64、CPython 3.12.10。

## 下載與開啟

在 [Releases](https://github.com/xuheyao/dfo_charater_reader/releases/latest) 下載 `dfo-reader-v0.6.6-windows-x64-portable.zip`。

1. 完整解壓至可寫入的資料夾。
2. 雙擊 `DFO Reader.vbs`，或執行 `Start Reader.cmd`。套件已含 Python 與必要套件。
3. 在程式中選擇自己已有的 DFO 來源資料夾，勾選要讀取的角色，等待載入。
4. 如需桌面捷徑，可執行同資料夾的 `Create Desktop Shortcut.cmd`。

也可用命令列指定來源位置：

```bat
runtime\pythonw.exe main.pyw --root "D:\Games\DFO"
```

程式啟動後才讀取使用者選定的來源；下載套件本身不含角色、技能或遊戲圖片。

## 可以做什麼

- 按角色、職業選擇來源，依需要載入，查看支援的 NPK／IMG 圖片與圖層。
- 衣櫃可切換部位、顯隱、樣式與已保存搭配；原始姿勢可使用獨立的職業服裝模板。
- 動作列表與原始姿勢保持並排；姿勢每頁 4 欄 × 8 列，背景預備目前姿勢表的縮圖。
- 查看有可解析來源的技能錄製與效果；技能說明、原生圖示和已歸屬的 Wiki 參考分別保留來源標示。
- 原始姿勢支援數字 Enter 定位、連續巡覽、Ctrl／Shift 選取，以及複製至「我的動作」。
- 本機動作工程可編排來源索引、圖層參照與使用者時長；時間軸可折疊／隱藏圖層。
- 可多開視窗，並設定合作式記憶體目標與有界磁碟快取。

## 資料與已知限制

遊戲來源只讀取與渲染。程式不提供遊戲素材導出、來源寫回或重新封包。本機搭配與動作工程保存來源參照和使用者參數，不把遊戲原圖寫入工程。

預設本機資料位於 `%LOCALAPPDATA%\DFOReader`。渲染快取預設上限 10 GiB、最多 65536 筆；使用中的圖片保持固定，只有未被引用的項目可回收。多開視窗預設共用 5 GiB 記憶體目標，這是合作式載入管控，並非 Windows 強制 RAM 上限。

目前客戶端的部分 `Script.pvf` 格式仍不支援；完整原生技能樹、K 位置、ANI 時間與通用原生渲染引擎尚未還原。原始姿勢巡覽是圖庫預覽；REP 是觀測到的錄製取樣，不能視作原作者 ANI 關鍵幀。未知時間、缺少資源或不支援關係會保留診斷。

部分技能圖示仍缺少可核對的映射。Wiki 參考快取由各使用者本機保存，本倉庫和下載套件不附帶其圖片；另一台電腦不會自動擁有既有快取。職業服裝示例也不等於已核實的官方默認服裝。

## 從原始碼執行

安裝 Windows x64 的 Python 3.12，再於倉庫根目錄執行：

```bat
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe main.pyw
```

需要指定來源時，在最後一行加上 `--root "D:\Games\DFO"`。程式本身不需要安裝在遊戲目錄中。

可選擇組成可攜式目錄。以下命令下載並校驗固定版本的官方 Python，並把必要套件放進 `vendor`；執行後即可使用附帶的 VBS／CMD 啟動器：

```bat
.venv\Scripts\python.exe tools\prepare_runtime.py
.venv\Scripts\python.exe -m pip install --target vendor -r requirements.txt
```

這些命令需要網路，並應在 Windows x64、Python 3.12 環境下執行。第三方元件的重建工具鏈與依賴請依各上游來源說明。

## 測試

測試使用人工產生的資料與獨立格式樣本，不需要遊戲安裝。安裝上述依賴後，在倉庫根目錄執行：

```bat
set QT_QPA_PLATFORM=offscreen
.venv\Scripts\python.exe -m unittest discover -s tests -v
```

0.6.6 的既有完整離線驗證為 **429／429 通過**。此 GitHub 版保留同版程式與測試，僅整理公開文件、套件內容並移除五段說明文字中的內部任務識別碼；映射、資源摘要守衛、解析與渲染邏輯保持一致。公開套件另核對原始檔、解壓啟動及必要格式樣本。

## 目錄與授權

| 位置 | 內容 |
|---|---|
| `dfo_reader/` | 讀取、渲染、衣櫃、動作工程與 Qt 介面 |
| `tests/` | 人工資料與回歸測試 |
| `research/` | 必要格式參考、上游授權與獨立 PVF／ANI 樣本 |
| `tools/` | 固定版本 Python 準備與桌面捷徑工具 |
| `licenses/` | 第三方完整授權、來源清單與元件通知 |

程式以 **GNU GPL version 3 only** 發行，見 [LICENSE.txt](LICENSE.txt)。格式參考與執行時元件的來源、版本和條款見 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。同版第三方來源壓縮檔隨 Release 提供；重新分發可攜版時，請保留授權通知與對應來源取得方式。

程式授權不涵蓋 DFO 遊戲美術、商標或其他第三方內容；這些權利仍屬原權利人。
