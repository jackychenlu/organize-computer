# organize-computer

分區掃描、整理、清理個人電腦檔案的工具（Python）。原則與用法見 `README.md`。

## 指令

```bash
python -m pytest -q                                  # 測試（用暫存目錄，不碰真磁碟）
python -m organize_computer.scan                     # 列出分區（config/zones.yaml）
python -m organize_computer.scan <區 id>             # 掃一區，快照寫到 data/snapshots/
python -m organize_computer.growth                   # 比對最新兩份快照，列出哪些資料夾變大
python -m organize_computer.duplicates <區 id>       # 找內容相同的檔案，清單寫到 data/duplicates/
python -m organize_computer.stale --days 180         # 從最新快照列出大而久沒動的資料夾
python -m organize_computer.plan [區 id]             # 依 config/rules.yaml 產生清理計畫，寫到 data/plans/
python -m organize_computer.quarantine list          # 列出隔離區的批次
python -m organize_computer.quarantine apply <計畫>  # 會搬檔案：輸入 yes 才搬到隔離區
python -m organize_computer.quarantine restore <批次>  # 會搬檔案：輸入 yes 才還原
```

## 安全邊界（每條都有後果，不可違反）

1. **Claude 不直接搬移或刪除使用者的檔案**。清理功能一律走「產生計畫 → 使用者確認 → 移到隔離區並記錄原路徑」，不寫直接刪除的程式路徑
2. 掃描、`growth`、`duplicates`、`stale`、`plan` 與 `quarantine list` 只讀，可以直接跑；任何會改磁碟的指令（`quarantine apply`、`quarantine restore`）執行前先問使用者，不要代替使用者輸入 yes
3. 掃描一次一區、不平行（README 原則 1）；`C:\Windows`、`C:\` 整碟這類大區跑之前先告知會花多久
4. `data/` 的快照與計畫含個人檔案路徑：不進 git、不貼到對話以外的地方
5. 規則（垃圾、保留清單）寫在 `config/`，不寫死在程式

## 慣例

- 新功能附測試，測試只在 `tmp_path` 下建假目錄
- symlink／junction 不跟隨（README「掃描的限制」）；新的走訪程式碼維持同樣行為

## 公開版注意事項

- 本 repo 準備公開：不要把個人磁碟路徑、主機名、個人工具設定（如 `.claude/settings.json`）提交進來
- `config/` 的 `zones.yaml`、`rules.yaml`、`quarantine.yaml` 只放範例路徑；個人化設定留在本機，不要 commit
