# Incident case study / 事故案例与恢复方法

## Scope and evidence / 范围与证据

In December 2026 a Synology DSM 7.4.1 system suffered unintended recursive deletion across two mounted ext4 data volumes. This account is a sanitized summary of the original package, uninstall log, filesystem deletion timestamps and recovery manifests. Raw incident logs, filenames, disk identifiers, torrent metadata and private file contents are deliberately excluded.

| Finding / 结论 | Evidence status / 证据状态 |
|---|---|
| RR Manager 4.0-8 data cleanup encountered a path resolution permission failure and traversed unrelated volumes | Confirmed from package code and uninstall log |
| Cleanup ran 18:43:08–18:45:29, NAS local time on 2026-12-16 | Confirmed from log |
| Disk deletion windows fell within the same cleanup interval | Corroborated by historical inode deletion timestamps |
| App Mover 4.2.104 restore-path defect could overwrite shared parent-directory permissions | Plausible trigger; wrong restore layout and isolated copy behavior observed, actual causal chain not proven |
| Hardware failure caused the deletion | Not supported by the evidence |

## Failure mechanism / 事故原因

RR Manager's uninstall data-cleanup logic did not fail closed when resolving its package configuration directory failed. An empty path caused an unintended recursive traversal of the filesystem root and its mounted volumes. Permission restrictions prevented many deletions, but did not protect all unrelated directories. The uninstall reported success. Correct package cleanup should stop on any resolution error, verify canonical package-owned paths, restrict mount traversal and propagate cleanup failures.

App Mover had a separate restore-path issue: a package-name directory level could be omitted. Preserving attributes while copying a package-private directory into a shared parent can alter that parent's access permissions. The RR Manager log reports permission denials involving shared package directories. Whether App Mover was the specific cause of those denials cannot be proven from the retained evidence. Earlier installation, uninstallation and manual directory cleanup operations are additional possible factors.

两个问题需独立修复：恢复工具不得覆盖套件公共父目录属性；卸载工具必须在路径解析失败时安全停止。即使上游目录权限已经异常，也不应触发跨卷递归删除。

## Recovery scenario / 原地恢复场景

The original incident involved approximately 2.686 TiB of logical file data across 4,926 recovered files. There was insufficient spare capacity for a full payload copy. The case-specific workflow exploited retained historical metadata and reuse of still-available payload extents, rather than copying all file contents into newly allocated blocks.

1. Freeze writes, preserve logs and capture metadata from offline devices. Avoid journal replay on evidence.
2. Extract historical JBD2 transactions, inode versions and directory entries. Check inode generations, extent mappings, allocation bitmaps and conflicts.
3. Build a global recovery plan and reserve candidate payload blocks before allocating new metadata.
4. Rehearse on isolated COW snapshots; verify filesystem structures independently and compare sampled or known file contents.
5. In the actual case only, perform controlled offline metadata writeback with before/after block evidence and readback verification.
6. Reconstruct names and directory trees from historical records and external references; restore supported attributes and quarantine uncertain leftovers.
7. Validate offline, then return the volumes to normal service.

| Case outcome | Value |
|---|---:|
| Volume 1 recovered files | 3,139 |
| Volume 2 recovered files | 1,787 |
| Total recovered files | 4,926 |
| Total logical size | 2,750.815 GiB (~2.686 TiB) |

The case result does not constitute a full byte-for-byte authenticity guarantee: only selected contents were checked against historical references; some metadata and naming evidence remained incomplete. No full content hash verification was performed for all files.

## Relationship to this toolkit / 与本项目的关系

The original case used device-specific scripts and procedures. This repository generalizes the analysis, planning, export, isolated clone relinking, block delta verification and integrity audit. The current public research preview works on offline regular-file images with explicit safety limits. Real-kernel and independent fsck tests have passed for a small CI fixture, but TB-scale device-mapper COW, HTree reconstruction, raw-device writeback, interruption recovery and full case replay are still future work. Never use these case results as a claim that the current release can safely restore 2.686 TiB on a live disk.

Private historical journals and block archives are valuable for future local regression tests, but may contain names, file contents or credentials; do not commit them to this repository. See [the recovery handbook](recovery-guide.zh.md) for broader methodology and [the release gate](RELEASE-GATE.md) for current limitations.
