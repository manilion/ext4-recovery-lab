# ext4-recovery-lab

**0.5.0rc1 — offline recovery research preview / 离线恢复研究预览版**

A command-line toolkit for inspecting retained ext4/JBD2 metadata, planning recovery candidates, exporting candidate content, and experimenting with metadata-only relinking on an isolated image clone. It grew out of a multi-terabyte accidental-deletion incident. It is not a production undelete utility or a repair tool for live disks.

面向 ext4 大规模误删除的统一命令行工具。通过历史 inode、extent 与目录项分析尚可恢复的文件，在隔离镜像副本中重建文件引用，尽量复用原数据块。另提供 DSM 文件完整性审计及块差异证据归档。

> **Safety boundary / 安全边界：** all image inputs must be immutable, offline regular files starting at the ext4 partition's first byte. No raw block devices, journal replay, live mounts, automatic repair, original-image writes or `apply` command. Preserve an independent backup first. `simulate` writes only to a newly created private image clone. Passing local checks does not prove historical file contents are intact.

## Why this project exists / 项目起源与适用场景

This project originated in a real Synology DSM accidental-deletion incident in December 2026. A package uninstall unexpectedly traversed unrelated mounted ext4 volumes. A case-specific recovery workflow restored 4,926 files with a combined logical size of approximately 2.686 TiB, without copying all recovered payload blocks to another disk.

- **Confirmed cause:** RR Manager 4.0-8's data-cleanup phase continued after configuration-path resolution failed with a permission error. The resulting empty path caused recursive cleanup to start at the system working directory (the filesystem root), crossing mounted volumes. The uninstall returned success despite many deletion errors.
- **Possible upstream trigger:** an App Mover 4.2.104 restore-path defect could merge package-private directories into their shared parent directories and change parent permissions. The incident log confirms permission denials on shared package directories; the causal link to App Mover remains a hypothesis, not a proven fact.
- **Recovery scenario:** large ext4 files deleted through filesystem metadata operations, limited spare storage, retained JBD2 history, and payload extents that may still contain original data. The case workflow used historical inode/extent mapping, allocation checks, isolated COW rehearsals, metadata reconstruction, directory/name evidence and independent filesystem checks.

本项目起源于 2026 年 12 月的一次群晖 DSM 大规模误删除事故。RR Manager 4.0-8 在卸载清理数据时遇到路径解析权限错误，未能安全停止，导致递归清理越界至系统根目录及其他挂载卷。App Mover 4.2.104 的恢复路径错误可能造成公共套件目录权限异常，是疑似上游触发条件，尚未证实完整因果关系。

实际案例通过设备专用恢复流程恢复了 4,926 个文件（约 2.686 TiB 逻辑容量）。本工具旨在把这套历史元数据分析、空间冲突检查、隔离演练及数据块复用方法通用化，特别适用于没有足够额外空间完整复制数 TB 数据的恢复研究。它不是已验证的 TB 级原盘写回产品。

[Incident case study / 事故案例与恢复方法](docs/incident-case-study.md)

## Install / 安装

Linux, Python 3.8+ (CI runtime checks have passed on Python 3.8, 3.10 and 3.12). Analysis uses only the Python standard library. Clone simulation additionally requires a C compiler, libext2fs headers/libraries and e2fsprogs.

```sh
# Debian / Ubuntu development VM
sudo apt install python3 python3-venv build-essential libext2fs-dev e2fsprogs
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install .
ext4-recovery --version
ext4-recovery doctor
```

Without installation use `python3 ext4-recovery` from the source directory. No root privileges are required for ordinary image analysis or simulation. Do not execute the internal C helper directly; it trusts the caller to provide an already-isolated clone fd.

## Start with a synthetic example

```sh
python3 scripts/demo.py --output /tmp/ext4-demo
```

Creates a new 32 MiB fixture in a new directory, with real libext2fs metadata and a **synthetic** historical journal, then analyzes and exports a known deleted file. Add `--simulate` only when e2fsck is available. The demo never opens an existing disk or image for writing.

## Command reference

| Command | Purpose |
|---|---|
| `doctor` | Local dependency report; no mount or device probes |
| `analyze image` | Filesystem geometry and features |
| `analyze journal` | Retained committed JBD2 history, checksum v1/v2/v3 |
| `index create` / `info` / `transactions` / `events` / `check-source` | Local, reusable SQLite inventory of journal transactions and block events |
| `analyze directory-history` | Historical directory leaves at an explicit sequence |
| `analyze paths` | Bounded historical path evidence from the root at one sequence |
| `plan image` | Candidate inode/extent mappings and allocation/conflict checks |
| `preview inode` | SHA256 of current candidate logical bytes |
| `export` | Export a selected candidate to a new regular file |
| `simulate` / `simulate-batch` | Relink one or more files on a fresh isolated image clone |
| `delta create` / `delta verify` | Archive and verify exact block-level changes without writing an image |
| `audit scan` / `audit compare` | DSM inventory and exact-version baseline comparison |
| `analyze timeline`, `analyze extent-node`, `analyze directory-block`, `plan extents` | Standalone exported metadata/TSV research tools |

### Offline analysis

```sh
ext4-recovery analyze image filesystem.img
ext4-recovery analyze journal filesystem.img > transactions.json
ext4-recovery plan image filesystem.img > candidates.json
ext4-recovery analyze paths filesystem.img --sequence 50 --inode 11
ext4-recovery preview inode filesystem.img --inode 11 --sequence 50
ext4-recovery export filesystem.img --inode 11 --sequence 50 \
    --output recovered-file.bin --expected-sha256 TRUSTED_ORIGINAL_SHA256
```

The numeric IDs above are fixture examples. Select actual IDs from the candidate report, and replace the placeholder hash with a trusted historical digest (or omit the option if none exists). The commands that read history accept `--journal journal.bin` for a separately exported journal. A matching UUID is necessary but does not establish that the image and journal are from the same capture. Prefer the internal journal when possible.

`candidate_only` means the implemented local checks passed. `blocked` means some allocation state is unknown, the inode is ambiguous/reused, blocks overlap, checksums are unavailable, or filesystem/journal state is not clean. Some invalid candidates are rejected entirely. A free block today does not establish that its contents were never overwritten. `sha256_preview` is a digest of candidate bytes now, not a historical authenticity claim. Sparse holes and unwritten extents are logically zero-filled. Export requires a new output file, and checks its contents before publication.

`analyze paths` traverses retained directory leaves from historical root inode 2 without using present-day blocks to fill missing history. Historical paths can be incomplete. Dirents do not store inode generation; name evidence must be reviewed manually. Raw component names are retained as hex. HTree index blocks are not reconstructed.

### Persistent journal inventory / 可复用 Journal 索引

```sh
ext4-recovery index create filesystem.img --output history.sqlite
ext4-recovery index info history.sqlite
ext4-recovery index transactions history.sqlite --since 1700000000 --limit 100
ext4-recovery index events history.sqlite --block 12345 --limit 100
ext4-recovery index events history.sqlite --sequence 50
ext4-recovery index check-source filesystem.img --index history.sqlite
```

- Create scans and validates retained transactions once, then writes a new private SQLite database (mode 0600, no overwrite). It includes transaction timestamps, sequence and contiguous-chain start, tagged physical blocks, journal positions, revoke events, rejection counts and source fingerprint: SHA256 of the declared logical journal bytes, filesystem UUID and geometry. It stores no payloads or names. The default event limit is 2 million; `--max-events` permits up to 10 million. Index creation still uses the in-memory journal parser and hashes the entire declared journal once after scanning.
- Queries need only the database; no image re-read. Times use UTC Unix seconds (`--since` inclusive, `--until` exclusive). Transactions are ordered by commit time; events by unsigned numeric sequence and block (not chronological across wrap). Use `next_offset` as `--offset` for pagination. `events` requires a block or sequence; `--limit` permits 1–10,000.
- `--journal journal.bin` is also supported by create and check-source. Check-source re-hashes the logical journal and checks the stored geometry without reparsing transactions. It does **not** verify database rows or bind the full image. Only use index files you created locally, in a private directory. The index is not a signed or complete history; do not publish it because UUIDs, locations and timestamps may be sensitive.
- Recovery, export, plan and simulation **always revalidate the original offline image and journal**. No index import or trust path exists. Historical lookup during that scan now uses binary search over per-block events, restricted to physically contiguous chains and stopped by revokes, with uint32 wrap handling.

适合本次事故中反复查询删除时间、事务号、inode 表或 extent 所在物理块的场景。索引建立后不必再次读取原始镜像即可查询已识别的事务与块事件；真正恢复仍须重新验证镜像，不能用数据库直接写回磁盘。

### Metadata-only clone simulation

```json
[
  {"inode": 11, "sequence": 50, "name": "恢复/电影 A.bin"},
  {"inode": 12, "sequence": 50, "name": "恢复/电影 B.bin"}
]
```

```sh
ext4-recovery simulate-batch filesystem.img --journal journal.bin \
    --plan batch.json --output recovered.img > simulation.json
ext4-recovery delta create filesystem.img recovered.img --output blocks.delta
ext4-recovery delta verify filesystem.img blocks.delta
```

- Manually select candidate inode/sequence pairs and relative UTF-8 output paths. Optional `expected_sha256` must be a trusted historical digest. Absolute paths, empty components, `.`/`..`, controls, existing destinations, symbolic-link parents, duplicate names/inodes and file/directory conflicts are rejected.
- Before creating any directory or extent tree, the batch reserves every selected payload block and inode. The clone is checked before and after by `e2fsck -fn` (exit 0 required). It also checks logical contents, physical mappings, bitmap allocation, checksums, directory entries and full image hashes. A failed operation does not publish an output clone. No original bytes are written by this tool. The native helper is an implementation detail, not a security sandbox.
- New files use mode 0600 and new directories 0700. Original UID/GID, mode, ACLs, xattrs, timestamps, hard links and original path identity are not restored automatically. Existing parent directories must have supported, non-indexed, checksum-valid directory structures.
- The native clone writer checks and reserves physical block ranges, then inserts full extent records (including unwritten extents), rather than calling the mapping API once per data block. The same safety limits and independent checks still apply.
- Default image/aggregate logical data limit: 256 MiB; explicit `--max-image-bytes` can increase it. Additional limits: 1000 files, 100000 extent ranges and 1048576 payload blocks per batch, 1024 UTF-8 bytes / 16 components per path. This is not yet a multi-terabyte writeback engine.
- `--clone-mode reflink` requests Linux FICLONE. If unavailable, it fails rather than falling back to full copy. Reflink still reads the full images for audit. Device-mapper snapshots are not implemented. Ordinary `copy` is the default.
- `--allow-no-fsck` is an explicit **synthetic-test exception**, not a production mode. If e2fsck is present, failures cannot be bypassed. Do not use the exception with irreplaceable data.
- Block-delta archives hold `manifest.json`, `before.bin` and `after.bin`. Verification reconstructs the result hash in memory, checks each before-image block and both whole-image hashes. No block writes or apply operation. The archive is neither a cryptographic signature nor an authorized metadata-only patch, and may contain private content. Keep it local, never upload actual recovery archives as GitHub fixtures.

### DSM audit

```sh
ext4-recovery audit scan --output ./inventory
ext4-recovery audit compare --current current.jsonl \
    --baseline baseline.jsonl --output ./diff
```

Requires the same DSM platform, build and update identity in both inventories. This is an inventory comparison, not a system repair or a snapshot of a live system. Review scan errors and intentional RR customizations separately. See [the Chinese recovery handbook](docs/recovery-guide.zh.md) for the actual incident methodology, including COW safety and controlled writeback prerequisites.

## Compatibility and status

Supported parsing scope: ext4 with 1/2/4 KiB blocks, supported 32/64-bit group descriptors, extents, metadata checksums and retained internal JBD2 history. Modern CRC32C v2/v3 and legacy CRC32 v1 records are validated using the supported formats. CRC v1 revoke records have no per-block checksum; v2/v3 checksums do not prove all preceding transaction records survived in a historical ring. Encrypted/inline/unknown layouts, external journal devices, fast commits, unsupported checksum modes and incompatible features are rejected. The engine is not a complete filesystem checker. The source must be offline and stable; reading may affect host access times.

Local tests use libext2fs-created metadata and synthetic journals with independently generated checksums, including corrupt records, reused inodes, sparse files, Unicode paths, and recovery-clone/delta verification. The local environment lacks independent e2fsck/mke2fs and supported reflink. Real kernel journal integration and independent fsck passed all four jobs in [CI run 50105593593](https://github.com/manilion/ext4-recovery-lab/actions/runs/50105593593) at commit `2d94ca7`. This validates the tested small fixture, not arbitrary journals or multi-terabyte recovery. See [release status](docs/RELEASE-GATE.md) and `TEST-RESULTS.txt`.

```sh
python3 -m unittest discover -s tests -v
python3 scripts/release-check.py --require-fsck
# Only on an isolated disposable Linux VM (creates its own loop-backed fixture):
bash scripts/test-kernel-journal.sh
```

## Roadmap / 后续

1. Keep the independent e2fsck and real kernel journal CI gates green; expand the real-kernel fixture matrix and test reflink success on an appropriate filesystem.
2. Expand historical directory tree evidence, indexed directory handling and journal retention cases; benchmark large batch extent construction.
3. Design a safe, genuinely scalable COW backend and resumable validated metadata plan. No production device writeback until independent testing, failure injection, backup and rollback requirements are satisfied.

This public development repository contains a research preview, not a production release. No public licensing decision has been made; public visibility alone does not grant an open-source license. Third-party libext2fs is used as a separately installed system dependency, not vendored. See [CONTRIBUTING](CONTRIBUTING.md) and [SECURITY](SECURITY.md).

## Technical references

- Linux kernel ext4 journal specification: https://docs.kernel.org/filesystems/ext4/journal.html
- Linux ext4 on-disk structures: https://docs.kernel.org/filesystems/ext4/
- e2fsck manual: https://man7.org/linux/man-pages/man8/e2fsck.8.html
- reflink: https://man7.org/linux/man-pages/man2/FICLONE.2const.html
