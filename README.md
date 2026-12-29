<div align="center">

<h1>organize-computer 🧹</h1>

<p align="center">
  <img src="https://img.shields.io/badge/python-3.12%2B-3776ab?style=for-the-badge" alt="python: 3.12+">
  <img src="https://img.shields.io/badge/%E7%B3%BB%E7%B5%B1-Windows%20%E7%82%BA%E4%B8%BB-0078d4?style=for-the-badge" alt="系統: Windows 為主">
  <img src="https://img.shields.io/badge/%E5%88%AA%E9%99%A4%E6%AA%94%E6%A1%88-%E4%B8%8D%E6%9C%83-2c7a4b?style=for-the-badge" alt="刪除檔案: 不會">
  <img src="https://img.shields.io/badge/%E6%8E%88%E6%AC%8A-MIT-30363d?style=for-the-badge" alt="授權: MIT">
</p>

看清楚<b>硬碟被什麼吃掉</b>，再用<b>可以還原</b>的方式清理。

<br>

![掃描一個虛構的家目錄：各資料夾的大小，以及最大的檔案](docs/images/scan.png)

<i>圖裡的資料夾和檔案都是虛構的。</i>

</div>

> A small Python tool that scans disk usage zone by zone (one zone at a time,
> bounded memory), writes JSON snapshots, and lists large folders that have not
> been touched in a long time as cleanup candidates. Cleanup is planned from
> rules, confirmed by you, and moved to a quarantine folder that can be
> restored. It can also compare two snapshots to show what grew, and list
> duplicate files. It never deletes your files.

## 功能特色 🎯

- [x] **一次一區**：掃描依 `config/zones.yaml` 分區，一區掃完寫檔再掃下一區，不平行，避免撞記憶體上限
- [x] **先預覽再執行**：任何搬移都先產生計畫讓你確認
- [x] **隔離取代刪除**：清理時先移到隔離區並記錄原路徑，可還原
- [x] **規則即資料**：什麼是垃圾、什麼要保留寫在設定檔，不寫死在程式
- [x] **看空間是被誰吃掉的**：比較兩次掃描，列出變大的資料夾
- [x] **找重複檔案**：比對內容，不是只看檔名

| 指令 | 作用 | 會動到檔案嗎 |
| :-- | :-- | :-- |
| `scan` | 掃描一區，寫出快照 | 不會 |
| `growth` | 比較兩份快照 | 不會 |
| `duplicates` | 找內容相同的檔案 | 不會 |
| `stale` | 列出大而久沒動的資料夾 | 不會 |
| `plan` | 依規則產生清理計畫 | 不會 |
| `quarantine apply`、`restore` | 搬進隔離區、搬回原位 | 會，要你看過清單、輸入 `yes` 才動 |

這個工具沒有刪除檔案的功能。

## 運作方式 🧭

```mermaid
flowchart LR
    Z["zones.yaml<br>要掃哪些地方"] --> S["scan"]
    S --> P["快照"]
    P --> G["growth<br>誰變大了"]
    P --> T["stale<br>久沒動的"]
    P --> L["plan<br>清理計畫"]
    R["rules.yaml<br>保留清單和規則"] --> L
    L --> Y{"你看過<br>輸入 yes"}
    Y --> Q["隔離區<br>同一個磁碟"]
    Q -.->|"restore"| O["搬回原位"]
```

## 環境需求 📦

| 需要 | 用途 |
| :-- | :-- |
| Python 3.12 以上 | 更舊的版本認不出 Windows 的 junction，會重複計算，所以程式會直接停下 |
| PyYAML | 唯一的相依套件，讀設定檔 |

主要針對 Windows，Linux 也能執行，上面的圖就是在 Linux 上拍的。

## 安裝 🚀

```bash
git clone https://github.com/jackychenlu/organize-computer.git
cd organize-computer
pip install -r requirements.txt
```

## 設定 📝

掃描分區寫在 `config/zones.yaml`（公開版附的是範例，請改成自己的磁碟配置）：

```yaml
zones:
  - id: c-home            # 分區代號，指令列用它指定掃哪一區（不可重複）
    name: 家目錄           # 顯示名稱
    paths: ["~"]          # 要掃的根目錄（絕對路徑，可用 ~ 代表家目錄）
    depth: 1              # 彙總到第幾層子資料夾
    exclude: ["~/AppData"]  # 整個跳過的資料夾（可省略）
```

不需要的分區刪掉即可；其他磁碟（D:、E:…）照同樣格式往下加。

## 使用 🎮

### 掃描

```bash
python -m organize_computer.scan                      # 列出所有分區
python -m organize_computer.scan c-appdata-local      # 掃一區
python -m organize_computer.scan c-home c-windows     # 依序掃多區（仍是一次一區）
```

結果寫到 `data/snapshots/<區>_<時間>.json`（不進版控），內容包含：

- 每個根目錄的總大小、檔案數、資料夾數、耗時、權限錯誤數
- 前 `depth` 層子資料夾的大小（`depth` 在 zones.yaml 設定）
- 最大的 50 個檔案（`--top-files` 可調）

其他選項：`--config <路徑>` 指定別的設定檔，`--out <目錄>` 指定快照輸出目錄。

### 看空間是被誰吃掉的

```bash
python -m organize_computer.growth                    # 每一區：最新快照跟前一份比
python -m organize_computer.growth c-home --days 30   # 跟至少 30 天前的快照比
python -m organize_computer.growth --min-mb 500       # 變動 500MB 以上才列（預設 100）
```

`growth` 比對同一區的兩份快照，列出變大、變小、新出現和不見的資料夾，以及新進清單或變大的
大檔案。它只讀快照、不碰磁碟，所以平常固定掃一次，之後硬碟突然滿了就能直接查。
兩次掃描的範圍不同（深度、排除清單、讀不到的項目數）時會提醒，因為差額可能不準。

### 找重複檔案

```bash
python -m organize_computer.duplicates c-home              # 找 10MB 以上、內容相同的檔案
python -m organize_computer.duplicates c-home d-data       # 兩區一起比對
python -m organize_computer.duplicates c-home --min-mb 100
```

`duplicates` 直接讀磁碟，依「大小 → 頭尾 → 整個檔案的 SHA-256」逐步比對，列出每組只留一份
可以省多少，完整清單寫到 `data/duplicates/`（不進版控）。它不搬移也不刪除檔案：內容相同不代表
用不到，兩個程式可能各需要一份，要留哪一份請自己判斷。雲端佔位檔不會讀（讀了會觸發下載），
硬連結只算一個。大檔案要整個讀過，第一次跑會花一段時間。

![找到兩個內容相同的影片，只留一份可以省 120 MB](docs/images/duplicates.png)

### 找大而久沒動的資料夾

```bash
python -m organize_computer.stale --days 180          # 從最新快照列出候選
python -m organize_computer.stale --days 90 --min-mb 500
```

`stale` 只讀快照、不碰磁碟。修改時間只能代表「最近有沒有寫入」，不能代表
「有沒有在用」（例如只讀不寫的程式），所以結果是候選清單，要人判斷。

### 產生清理計畫

```bash
python -m organize_computer.plan                      # 用每一區最新的快照
python -m organize_computer.plan c-appdata-local      # 只看一區
```

`plan` 依 `config/rules.yaml` 從快照挑出候選，再到磁碟上逐項確認現況，把計畫寫到
`data/plans/<區>_<時間>.json`（不進版控）並印出摘要。它只讀磁碟，不搬移也不刪除任何檔案。

![清理計畫：三個很久沒動的舊安裝檔，搬走後可以少 1.2 GB](docs/images/plan.png)

規則檔有兩段，公開版附的是範例，請改成自己的需求：

```yaml
keep:                       # 保留清單，優先於所有規則
  - "~/Documents"
  - "**/.git"

rules:
  - id: old-installers      # 規則代號（不可重複）
    type: file              # dir（資料夾）或 file（檔案）
    paths: ["~/Downloads/**"]        # 符合其中一個即可
    extensions: [".exe", ".iso"]     # 副檔名，只能用在 file（可省略）
    min_mb: 100             # 至少多大（可省略）
    older_than_days: 180    # 至少幾天沒修改（可省略）
    reason: 下載資料夾裡的舊安裝檔    # 會寫進計畫
```

- 同一條規則的條件要**全部**符合。資料夾的修改時間看底下最新的檔案。
- 路徑樣式要以絕對路徑、`~` 或 `**` 開頭。`*` 與 `?` 只比對一層，`**` 比對任意多層。
- 符合保留清單的項目、它底下的東西，以及包含它的資料夾，都不會列入。
  分區設定裡 `exclude` 的資料夾也一樣。
- 規則檔有不認得的欄位或缺少 `keep` 就不產生計畫，避免打錯字讓規則變寬。
- 有讀不到的內容、含雲端佔位檔，或本身是連結的項目不列入，計畫的 `skipped` 會寫原因。
- 只比對得到快照裡有的東西：前 `depth` 層的資料夾，和最大的 N 個檔案（`--top-files`）。

其他選項：`--rules <路徑>` 指定規則檔，`--snapshots <目錄>`、`--out <目錄>` 指定輸入與輸出位置。

### 隔離與還原

先在 `config/quarantine.yaml` 設定隔離區位置，每個磁碟各放一個：

```yaml
dirs:
  - "~/.organize-computer/quarantine"
  - "D:/.organize-computer/quarantine"
```

```bash
python -m organize_computer.quarantine apply data/plans/<計畫檔>.json   # 列出項目，輸入 yes 才搬
python -m organize_computer.quarantine list                            # 看隔離區裡有哪些批次
python -m organize_computer.quarantine restore <批次>                   # 列出項目，輸入 yes 才搬回原位
```

- 計畫檔可以先用編輯器打開，把不想搬的項目刪掉再執行 `apply`。
- `apply` 會再檢查一次保留清單與現況。產生計畫後有變動的項目不搬。
- 項目只會搬到**同一個磁碟**的隔離區。那個磁碟沒有設定隔離區時，項目留在原處。
- 每批有自己的資料夾與 `manifest.json`，記錄原路徑、大小、時間、計畫與命中的規則。
- 任何一項失敗就停下，已搬的可以用 `restore` 搬回去。
- 還原時只要有一項的原路徑已經有東西，就整批不還原，不會覆蓋。
- 隔離後檔案還在同一個磁碟上。確定不需要時，請自己刪除隔離區裡那一批的資料夾，空間才會釋放。

### 掃描的限制

- 不跟隨 symlink／junction，避免繞回自己或重複計算。
- 硬連結會重複計算，`C:\Windows`（WinSxS）的數字會偏高。
- 沒有權限的資料夾會略過並計入錯誤數；用系統管理員身分執行可以看到更多。
- 大小以「實際佔用磁碟」計算：稀疏檔、NTFS 壓縮檔、OneDrive 雲端佔位檔
  會取實際佔用大小，帳面大小另外記在快照的 `logical` 欄位。

## 常見問題 🤔

### ❓ 隔離之後，空間沒有變多

檔案還在同一個磁碟上。確定不需要時，請自己刪除隔離區裡那一批的資料夾。

### ❓ `C:\Windows` 的數字比實際大

硬連結會重複計算，WinSxS 特別明顯。

### ❓ 有些資料夾掃不到

沒有權限的資料夾會略過，並計入錯誤數。用系統管理員身分執行可以看到更多。

### ❓ 可以自動清理，不用每次確認嗎？

不行。`apply` 和 `restore` 一定要你看過清單、輸入 `yes`。

## 開發 🛠️

```bash
pip install pytest
python -m pytest -q
```

測試只在暫存目錄建假的目錄樹，不碰真磁碟。GitHub Actions 會在 Windows 與 Linux 上各跑一次。

## 授權 📄

MIT License，見 [LICENSE](LICENSE)。

## English summary

organize-computer scans a personal computer's disk usage zone by zone
(defined in `config/zones.yaml`), writing JSON snapshots of directory sizes,
file counts and the largest files. `growth` compares two snapshots to show what
ate the space, and `duplicates` lists files with identical content (read-only).
Cleanup is planned from rules and
previewed first; after you confirm, items are moved to a quarantine folder on
the same drive and can be restored. Nothing is ever deleted. Snapshots and plans
contain personal paths and are gitignored. MIT licensed.
