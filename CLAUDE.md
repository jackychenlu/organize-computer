# organize-computer

分區掃描、整理、清理個人電腦檔案的工具（Python）。原則與用法見 `README.md`。

## 指令

```bash
python -m pytest -q                                  # 測試（用暫存目錄，不碰真磁碟）
python -m organize_computer.scan                     # 列出分區（config/zones.yaml）
python -m organize_computer.scan <區 id>             # 掃一區，快照寫到 data/snapshots/
python -m organize_computer.stale --days 180         # 從最新快照列出大而久沒動的資料夾
```

## 安全邊界（每條都有後果，不可違反）

1. **Claude 不直接搬移或刪除使用者的檔案**。清理功能一律走「產生計畫 → 使用者確認 → 移到隔離區並記錄原路徑」，不寫直接刪除的程式路徑
2. 掃描與 `stale` 只讀，可以直接跑；任何會改磁碟的指令（之後加的整理、清理、還原）執行前先問使用者
3. 掃描一次一區、不平行（README 原則 1）；`C:\Windows`、`C:\` 整碟這類大區跑之前先告知會花多久
4. `data/` 的快照含個人檔案路徑：不進 git、不貼到對話以外的地方
5. 規則（垃圾、保留清單）寫在 `config/`，不寫死在程式

## 慣例

- 新功能附測試，測試只在 `tmp_path` 下建假目錄
- symlink／junction 不跟隨（README「掃描的限制」）；新的走訪程式碼維持同樣行為

## 跨專案共用設定

埠分配、Tailscale（serve／funnel）這類整台開發機共用的設定，統一記在 shared-runner repo
（github.com/nexora-teddy/shared-runner，clone 在與本 repo 同層的 `shared-runner` 目錄）：`workspace/CLAUDE.md` 是索引，
細節在 `docs/ports.md`、`docs/tailscale.md`。其他專案的埠、機器上的 Tailscale 設定去那裡查，不要在本專案另存副本。

- 本專案：目前沒有固定埠
- 要新增服務埠、改預設埠（compose／`.env.example` 的預設值）、改 tailscale serve／funnel，或改專案設定裡引用的 tailnet 網址：
  先在 shared-runner 開分支改文件、開 PR 申請，PR 合併後才改本專案設定與機器上的 tailscale
  （流程見 shared-runner `workspace/CLAUDE.md`「異動流程」）；只在自己的 `.env` 臨時覆寫埠避開衝突不用申請
