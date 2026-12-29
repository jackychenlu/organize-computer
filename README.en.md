<div align="center">

<h1>organize-computer 🧹</h1>

<p align="center">
  <img src="https://img.shields.io/badge/python-3.12%2B-3776ab?style=for-the-badge" alt="python: 3.12+">
  <img src="https://img.shields.io/badge/system-mainly%20Windows-0078d4?style=for-the-badge" alt="system: mainly Windows">
  <img src="https://img.shields.io/badge/deletes%20files-never-2c7a4b?style=for-the-badge" alt="deletes files: never">
  <img src="https://img.shields.io/badge/license-MIT-30363d?style=for-the-badge" alt="license: MIT">
</p>

<h3>English | <a href="README.md">繁體中文</a></h3>

See <b>what is eating your disk</b>, then clean up in a way <b>you can undo</b>.

<br>

![Scanning a made-up home folder: the size of each folder, then the largest files](docs/images/scan.png)

<i>The folders and files in the pictures are made up. The program's messages are in Traditional Chinese:<br>here, the space used and the file and folder counts come first, then 最大檔案 (largest files) and 快照 (the snapshot file).</i>

</div>

## Features 🎯

- [x] **One zone at a time**: scans follow the zones in `config/zones.yaml`. Each zone is written to disk before the next one starts, and nothing runs in parallel, so memory use stays within limits
- [x] **Preview before anything moves**: every move starts as a plan for you to confirm
- [x] **Quarantine, not deletion**: cleaning moves things to a quarantine folder and records where they came from, so they can be restored
- [x] **Rules are data**: what counts as junk and what to keep is in config files, not in the code
- [x] **See what took the space**: compare two scans to list the folders that grew
- [x] **Find duplicate files** by comparing their contents, not just their names

| Command | What it does | Touches your files? |
| :-- | :-- | :-- |
| `scan` | Scans a zone and writes a snapshot | No |
| `growth` | Compares two snapshots | No |
| `duplicates` | Finds files with identical contents | No |
| `stale` | Lists large folders that haven't changed in a long time | No |
| `plan` | Makes a cleanup plan from your rules | No |
| `quarantine apply`, `restore` | Moves things into quarantine, or back where they were | Yes, but only after you have seen the list and typed `yes` |

This tool has no way to delete files.

## How it works 🧭

```mermaid
flowchart LR
    Z["zones.yaml<br>where to scan"] --> S["scan"]
    S --> P["Snapshot"]
    P --> G["growth<br>what got bigger"]
    P --> T["stale<br>not touched for long"]
    P --> L["plan<br>cleanup plan"]
    R["rules.yaml<br>keep list and rules"] --> L
    L --> Y{"You check it<br>and type yes"}
    Y --> Q["Quarantine<br>on the same drive"]
    Q -.->|"restore"| O["Back where it was"]
```

## Requirements 📦

| You need | What for |
| :-- | :-- |
| Python 3.12 or later | Older versions can't recognise Windows junctions and would count things twice, so the program refuses to run |
| PyYAML | The only dependency. Reads the config files |

It is made mainly for Windows, but runs on Linux too. The picture above was taken on Linux.

## Installation 🚀

```bash
git clone https://github.com/jackychenlu/organize-computer.git
cd organize-computer
pip install -r requirements.txt
```

## Setup 📝

The zones to scan are in `config/zones.yaml`. The public version ships with examples, so change them to match your own drives:

```yaml
zones:
  - id: c-home            # zone id, used on the command line (must be unique)
    name: Home folder     # display name
    paths: ["~"]          # folders to scan (absolute paths, ~ means your home folder)
    depth: 1              # how many levels of subfolders to add up
    exclude: ["~/AppData"]  # folders to skip entirely (optional)
```

Delete the zones you don't need, and add other drives (D:, E: and so on) in the same format.

## Usage 🎮

### Scanning

```bash
python -m organize_computer.scan                      # list all zones
python -m organize_computer.scan c-appdata-local      # scan one zone
python -m organize_computer.scan c-home c-windows     # scan several, still one at a time
```

Results go to `data/snapshots/<zone>_<time>.json` (not in version control) and contain:

- The total size, file count, folder count, time taken and permission errors for each root folder
- The size of subfolders down to `depth` levels (`depth` is set in zones.yaml)
- The 50 largest files (change this with `--top-files`)

Other options: `--config <path>` uses another config file, and `--out <folder>` sets where snapshots go.

### Seeing what took the space

```bash
python -m organize_computer.growth                    # every zone: latest snapshot against the one before
python -m organize_computer.growth c-home --days 30   # compare with a snapshot at least 30 days old
python -m organize_computer.growth --min-mb 500       # only list changes of 500 MB or more (default 100)
```

`growth` compares two snapshots of the same zone. It lists folders that grew, shrank, appeared or
disappeared, and large files that are new to the list or got bigger. It only reads snapshots and never touches the disk,
so if you scan regularly, you can find out right away why a drive suddenly filled up.
When the two scans didn't cover the same ground (depth, exclusions, or the number of items that couldn't be read), it says so, because the differences may be off.

### Finding duplicate files

```bash
python -m organize_computer.duplicates c-home              # files of 10 MB or more with identical contents
python -m organize_computer.duplicates c-home d-data       # compare two zones together
python -m organize_computer.duplicates c-home --min-mb 100
```

`duplicates` reads the disk directly and narrows things down in steps: size, then the start and end of the file, then the SHA-256 of
the whole file. It shows how much you would save by keeping one of each, and writes the full list to `data/duplicates/` (not in version control).
It doesn't move or delete anything. Identical contents don't mean a file isn't needed, since two programs may each need their own copy,
so which one to keep is up to you. Cloud placeholder files are not read (that would download them),
and hard links count once. Large files have to be read in full, so the first run takes a while.

![Two videos with identical contents found. Keeping only one would save 120 MB](docs/images/duplicates.png)

### Finding large folders you haven't touched

```bash
python -m organize_computer.stale --days 180          # list candidates from the latest snapshots
python -m organize_computer.stale --days 90 --min-mb 500
```

`stale` only reads snapshots and never touches the disk. A modified time only tells you whether something was written recently, not
whether it is being used (some programs only read), so the result is a list of candidates for you to judge.

### Making a cleanup plan

```bash
python -m organize_computer.plan                      # use the latest snapshot of every zone
python -m organize_computer.plan c-appdata-local      # just one zone
```

`plan` picks candidates from the snapshots using `config/rules.yaml`, checks each one on the disk, writes the plan to
`data/plans/<zone>_<time>.json` (not in version control) and prints a summary. It only reads the disk, and moves or deletes nothing.

![A cleanup plan: three old installers that haven't changed in a long time. Moving them would free 1.2 GB from these folders](docs/images/plan.png)

The rules file has two parts. The public version ships with examples, so change them to suit you:

```yaml
keep:                       # keep list, wins over every rule
  - "~/Documents"
  - "**/.git"

rules:
  - id: old-installers      # rule id (must be unique)
    type: file              # dir (folder) or file
    paths: ["~/Downloads/**"]        # matching any one of these is enough
    extensions: [".exe", ".iso"]     # file extensions, only for file (optional)
    min_mb: 100             # minimum size (optional)
    older_than_days: 180    # minimum days since last modified (optional)
    reason: Old installers in the Downloads folder    # written into the plan
```

- **All** the conditions in a rule have to match. A folder's modified time is that of the newest file inside it.
- Path patterns have to start with an absolute path, `~` or `**`. `*` and `?` match within one level, and `**` matches any number of levels.
- Items on the keep list, anything inside them and any folder that contains them are never included.
  The same goes for folders under `exclude` in the zone settings.
- If the rules file has a field it doesn't know, or `keep` is missing, no plan is made, so that a typo can't widen a rule.
- Items with contents that can't be read, items with cloud placeholder files, and links are left out. The plan's `skipped` part says why.
- It can only match what is in the snapshot: folders down to `depth` levels, and the N largest files (`--top-files`).

Other options: `--rules <path>` sets the rules file, and `--snapshots <folder>` and `--out <folder>` set where to read and write.

### Quarantine and restore

First set the quarantine folders in `config/quarantine.yaml`, one on each drive:

```yaml
dirs:
  - "~/.organize-computer/quarantine"
  - "D:/.organize-computer/quarantine"
```

```bash
python -m organize_computer.quarantine apply data/plans/<plan file>.json   # lists the items, moves them only if you type yes
python -m organize_computer.quarantine list                               # see which batches are in quarantine
python -m organize_computer.quarantine restore <batch>                     # lists the items, moves them back only if you type yes
```

- You can open the plan in an editor first and remove anything you don't want moved, then run `apply`.
- `apply` checks the keep list and the current state again. Anything that changed after the plan was made isn't moved.
- Items only move to a quarantine folder on the **same drive**. If that drive has none, they stay where they are.
- Each batch has its own folder and a `manifest.json` with the original path, size, time, plan and matching rule.
- If any item fails, it stops. Whatever was already moved can go back with `restore`.
- When restoring, if anything already exists at even one original path, nothing in the batch is restored, so nothing gets overwritten.
- Quarantined files are still on the same drive. When you're sure you don't need them, delete that batch's folder from quarantine yourself. Only then is the space freed.

### Limits of scanning

- Symlinks and junctions are not followed, so it can't loop back or count things twice.
- Hard links are counted more than once, so the figure for `C:\Windows` (WinSxS) is too high.
- Folders you have no permission for are skipped and counted as errors. Running as administrator shows more.
- Sizes are the space really used on disk. For sparse files, NTFS-compressed files and OneDrive cloud placeholders,
  that is the actual usage, and the nominal size is recorded separately in the snapshot's `logical` field.

## FAQ 🤔

### ❓ I quarantined things, but there's no more free space

The files are still on the same drive. When you're sure you don't need them, delete that batch's folder from quarantine yourself.

### ❓ The figure for `C:\Windows` is higher than it should be

Hard links are counted more than once, and WinSxS has a lot of them.

### ❓ Some folders aren't scanned

Folders you have no permission for are skipped and counted as errors. Running as administrator shows more.

### ❓ Can it clean up by itself, without asking every time?

No. `apply` and `restore` always need you to look at the list and type `yes`.

## Development 🛠️

```bash
pip install pytest
python -m pytest -q
```

The tests only build made-up folder trees in a temporary folder and never touch your real disk. GitHub Actions runs them on Windows and Linux.

## License 📄

MIT License, see [LICENSE](LICENSE).
