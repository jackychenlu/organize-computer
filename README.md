# organize-computer

分區掃描、整理、清理個人電腦檔案的工具。

## 原則

1. **一次一區**：掃描依 `config/zones.yaml` 分區，一區掃完寫檔再掃下一區，不平行，避免撞記憶體上限。
2. **先預覽再執行**：任何搬移／刪除都先產生計畫讓人確認。
3. **隔離取代刪除**：清理時先移到隔離區並記錄原路徑，可還原。
4. **規則即資料**：什麼是垃圾、什麼要保留寫在設定檔，不寫死在程式。

## 掃描

```bash
python -m organize_computer.scan                      # 列出所有分區
python -m organize_computer.scan c-appdata-local      # 掃一區
python -m organize_computer.scan c-home c-windows     # 依序掃多區（仍是一次一區）
```

結果寫到 `data/snapshots/<區>_<時間>.json`（不進版控），內容包含：

- 每個根目錄的總大小、檔案數、資料夾數、耗時、權限錯誤數
- 前 `depth` 層子資料夾的大小（`depth` 在 zones.yaml 設定）
- 最大的 50 個檔案（`--top-files` 可調）

### 掃描的限制

- 不跟隨 symlink／junction，避免繞回自己或重複計算。
- 硬連結會重複計算，`C:\Windows`（WinSxS）的數字會偏高。
- 沒有權限的資料夾會略過並計入錯誤數；用系統管理員身分執行可以看到更多。

## 測試

```bash
python -m pytest -q
```
