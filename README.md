# organize-computer

分區掃描、整理、清理個人電腦檔案的工具（Python，主要針對 Windows）。

> A small Python tool that scans disk usage zone by zone (one zone at a time,
> bounded memory), writes JSON snapshots, and lists large folders that have not
> been touched in a long time as cleanup candidates. Cleanup is planned from
> rules, confirmed by you, and moved to a quarantine folder that can be
> restored. It can also compare two snapshots to show what grew, and list
> duplicate files. It never deletes your files.

## 原則

1. **一次一區**：掃描依 `config/zones.yaml` 分區，一區掃完寫檔再掃下一區，不平行，避免撞記憶體上限。
2. **先預覽再執行**：任何搬移／刪除都先產生計畫讓人確認。
3. **隔離取代刪除**：清理時先移到隔離區並記錄原路徑，可還原。
4. **規則即資料**：什麼是垃圾、什麼要保留寫在設定檔，不寫死在程式。

掃描（`scan`）、變動比對（`growth`）、重複檔案（`duplicates`）、過期資料夾清單（`stale`）
與清理計畫（`plan`）都是**唯讀**的。
只有隔離區的 `apply` 與 `restore` 會搬移檔案，而且都要你看過清單、輸入 `yes` 才會動。
這個工具沒有刪除檔案的功能。

## 安裝

需求：Python 3.12 以上，唯一相依套件是 PyYAML。更舊的 Python 認不出 Windows 的
junction，掃描時會走進去而重複計算，所以程式會直接停下。

```bash
git clone https://github.com/jackychenlu/organize-computer.git
cd organize-computer
pip install -r requirements.txt
```

## 設定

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

## 使用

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

## 測試

```bash
pip install pytest
python -m pytest -q
```

測試只在暫存目錄建假的目錄樹，不碰真磁碟。GitHub Actions 會在 Windows 與 Linux 上各跑一次。

## 授權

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
