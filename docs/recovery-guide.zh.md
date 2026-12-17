---
title: "ext4 原地误删除恢复：Journal、COW 演练与分阶段写回"
tags: [NAS, DSM, ext4, data-recovery, incident-response]
date:
status: "已完成案例恢复；通用方法须针对文件系统特性重新验证"
---

# ext4 原地误删除恢复知识手册

## 0. 核心思想与适用边界

本案例在缺少与全部数据等容量的额外磁盘时，通过 ext4 历史元数据识别尚未覆盖的数据块，在独立 COW 快照中重建文件引用并检查文件系统，再受控写回原分区，实现大量数据原地恢复。不是把全部文件复制到另一块盘，也不是简单取消 inode 删除标记。

**原地恢复是高风险的例外方案。优先选择完整只读镜像和独立目标盘。** 当源盘故障、数据持续写入、元数据证据不足、关键 extent 重叠、快照损坏或无法验证回滚材料时，不应执行原地写回。对于不可替代的数据，优先镜像或专业恢复。下面的技术手册是决策流程，不是可直接对任意硬盘运行的一键修复脚本。

## 1. 案例概要与限制

实际案例在两个独立的 ext4 数据卷中恢复约 2.7 TiB、近五千个普通文件；逻辑容量不等于经过全量哈希验证的内容。完成离线文件系统检查、分阶段路径及属性归位，随后恢复读写。未完整恢复 ACL、xattr、ctime/crtime，也没有执行全量分片验证。

## 2. 第一现场：阻止二次损失

1. 停止下载、SMB、索引、缩略图、容器及所有可能访问目标分区的服务。禁止自动挂载、自动修复、TRIM/discard、格式化或创建新文件系统。不要在故障盘上保存日志和脚本。
2. 保存当前挂载、设备 UUID、容量、时间和账户信息。优先记录原始日志及轮转压缩日志；避免仅检查当前空日志。
3. **先正常卸载，再设置块设备只读。** 如果文件系统仍处于读写挂载状态，直接设置块设备只读可能使 dirty page、journal commit 和卸载过程失败。本案确实曾出现历史 JBD2 I/O 错误；不能断定它们完全来自硬盘硬件。
4. 如需查看，使用 ext4 的 `ro,noload`（不回放 journal），并以块设备只读为额外保护。未清洁卸载时此视图可能不一致。不要把它当作已经修复的文件系统。
5. 如 SMART 或内核出现新的 I/O 错误、介质重试、掉盘或 CRC 快速增长，优先用独立目标盘镜像（例如有 mapfile 的 GNU ddrescue），不要反复扫描原盘。

只读检查示例（设备名须自行核实，不能复制本案编号）：

```sh
cat /proc/mounts
cat /proc/mdstat
blkid
lsblk -o NAME,TYPE,SIZE,FSTYPE,UUID,MOUNTPOINT
# 对已确认的 ATA 盘读取 SMART；不启动自检
smartctl -d sat -a /dev/CONFIRMED_DISK
```

群晖未必提供 lsblk、debugfs、dumpe2fs、e2image 等命令；工具缺失不是进行写操作的理由。优先在独立 Linux 环境准备兼容工具，不在源盘上安装套件。不能在挂载中的 ext4 上运行修复模式 e2fsck。

## 3. 证据保存：为恢复和根因调查建立两条独立链路

将以下数据写到另一块健康磁盘或系统卷，并计算 SHA-256、记录时间、来源设备与 UUID；重要材料另存一份到 Mac/独立介质。

| 类型 | 内容 |
|---|---|
| 文件系统 | 超级块、group descriptor、inode/block bitmap、journal 原始数据、extent 节点、目录块；优先完整镜像 |
| 运行环境 | mountinfo、设备映射、分区表、扇区大小、SMART、内核日志 |
| 操作日志 | DSM `synopkg.log`、`rm.log`、`packages/*.log*`、systemd、scheduler |
| 身份权限 | 相关 UID/GID、ACL/挂载选项、套件配置与脚本（敏感配置不公开） |
| 外部名称索引 | 备份、媒体库、文件清单、本地 torrent/resume 元数据 |
| 审计材料 | 计划、原块备份、新块数据、写回日志、每阶段检查结果 |

本案最重要的是 `rr-manager.log.1.xz`，未压缩当前日志为空。`rm.log` 只能捕获部分 rm 调用，并不能覆盖 find/unlink/rmdir。不要从日志中缺少 rm 就推断没有删除。

## 4. Journal 和历史 inode 重建

### 4.1 解析 ext4 格式

读取超级块、block size、inode size、每组 inode/block 数、descriptor size、64bit / metadata_csum / extent / flex_bg 等特性。必须按实际文件系统布局解析，不可硬编码 4 KiB、32 字节 group descriptor 或特定 inode table 位置。遇到不支持的 feature（例如 bigalloc、inline data、加密或特殊校验算法）停止自动写回。

### 4.2 JBD2 日志

原始 journal（本案每盘约 1 GiB）需要独立保留。JBD2 块头和事务字段使用大端，ext4 元数据通常小端。解析 descriptor、data、commit、revoke 及循环序号，处理校验和与转义标记；不能把简单按物理位置找到的块都当成最新记录。仅使用有充分事务一致性证据的历史块，保留来源序号、提交时间和物理块号。内部 journal 通常对应特殊 inode，外部 journal 则需单独确认。普通 ordered 模式主要记录元数据，并不会保存完整旧文件内容。

### 4.3 识别删除生命周期

按删除时间、inode、generation、历史版本建立记录。关联删除前最后可信的非空 inode、目录项和 extent 树；注意 inode 重用、硬链接、目录重命名、不同删除批次、orphan 和截断。不能只从最新 dtime 判断文件大小。按秒聚合删除记录可以重建事故时间窗，但 dtime 不是执行进程 PID，也不等于成功恢复记录数。

本案生成的中间表：`deleted-inodes.tsv`、`recoverable-inodes.tsv`、`extent-map.tsv`、`extent-check.tsv`、`name-candidates.tsv`、`recovered-names.tsv`，以及 journal commit 和生命周期表。每行都需要可追溯来源。

### 4.4 数据块完整性预检

遍历 extent root 和外部 index/leaf 块（extent magic 0xf30a），核对逻辑/物理范围、长度、未初始化标志、文件大小、稀疏区间、校验和与边界。把映射与当前 block bitmap、所有存活文件 extent、其他恢复候选及文件系统元数据区间交叉核对：

- 当前已分配的块可能已被新文件复用；除非有充分的同一数据证据，否则视为冲突，不能抢占。
- 当前空闲块并不证明内容仍是原文件；仍需内容校验。
- 同一候选的逻辑/物理重叠、缺失 extent 节点、超范围、非法元数据引用全部拒绝。
- 稀疏洞与 unwritten extent 不能当成有效数据读取；最后块按 EOF 截断。
- 预检结果必须按 inode/generation 和完整 extent 列表记录，不仅仅统计文件大小。

## 5. COW 隔离演练：先验证设计，再修改原盘

本案通过 device-mapper snapshot 与独立系统卷上的 COW 文件进行可写演练，两盘各约 8 GiB COW。COW 大小不是固定推荐值，取决于元数据写入量及 chunk 数。监控 `dmsetup status`、snapshot 有效性和容量，接近溢出立即停止。若需要保留快照视图，所有 origin 写入必须经过正确的 snapshot-origin 机制；禁止直接改写底层 origin 后仍假定 COW 可回滚。

独立完整镜像/克隆仍是更可靠的恢复方式。COW 不是备份，也不是跨环境复用的完整磁盘镜像。

演练顺序：

1. 原盘未挂载并受只读保护。为每块盘创建独立 COW，仅对快照视图操作。保留原始分区身份、扇区范围与初始校验信息。
2. 少量试点：小文件、大文件、多个 extent、深层 extent 树、稀疏文件各选样本。检查恢复内容与文件系统一致性。
3. 预分配恢复目标文件/目录或新 inode，避免使用已经被占用的原 inode。**禁止先正常分配并写满与丢失文件等容量的文件**，以免覆盖待恢复数据块。
4. 仅在未挂载的测试文件系统上以经过审计的工具重建 inode/extent 引用、block/inode bitmap、引用计数与校验和。正确处理 extent 元数据块、group descriptor、free counts、目录 HTree/metadata_csum。不同实现可能采用不同的 inode 构造方式，不能直接抄写本案的设备特定脚本。
5. 先创建隔离恢复树 `recovered-batch` / `recovered-tree`，不覆盖任何存活路径；记录 original inode → new inode → 路径映射。
6. 对快照离线运行 e2fsck 检查，修正仅在快照上演练。发现结构错误时停止扩批，排查具体原因；不把 fsck 自动修复当成恢复算法。
7. 验证文件可读、内容证据、extent 映射无冲突、原有文件未受损；快照和元数据写回计划通过门槛后才进入下一阶段。

本案例的技术脚本原件在 NAS `/safe-storage/recovery/` 和本地 `recovery-full-review.tar.gz` 中，包括 `pilot-ext4-undelete*.py`、`batch-ext4-undelete*.py`、`check-ext4-extents.py`、`rebuild-ext4-tree-disk*.py`、`repair-ext4-htree-disk1*.py`、`prepare-disk*-writeback.py`、`writeback-disk*.py` 和 `resume-disk*-writeback.py`。它们针对当时 UUID、文件系统布局、证据和块状态生成，**不是通用工具，不得直接重跑到当前已恢复读写的磁盘上**。

## 6. 从快照受控写回原盘

这是风险最高的一步。只有独立恢复盘不足、原盘健康、快照验证成功、完整写回前镜像或逐块原值备份可用、且用户明确接受风险时才考虑。

- 生成逐块差异计划，明确允许写入的元数据范围、原字节/哈希、新字节/哈希、操作顺序。排除仍需保留的 journal 原始副本和所有存活数据块。保存独立原始块备份。
- 同一时间仅操作一块盘。卸载 origin 和快照，核对 UUID、容量、sector size、设备 holders、无其他 mount；冻结所有自动挂载与写入。按实际映射关系处理设备只读标志，不强拆其他系统映射。
- 逐块写回前验证原值仍匹配；意外变化立即中止。严格按计划写入、fsync、逐块读回核验、记录完成位置；恢复中断时通过原/新哈希确定状态，不能盲目重新执行整个批次。
- 发生异常时停止，保持离线，以已保存的原值和计划评估回滚；不要把已部分写回的分区立即挂载使用。
- 完成后离线 e2fsck 检查，必要修复必须基于独立备份、明确错误和演练结果。再以 ro,noload 查看目录、文件内容和存活文件。不要在挂载中 fsck。

原地写回时每个命令和检查条件都依赖本机状态，因此本手册故意不提供可无条件执行的原盘块写入命令。

## 7. 文件路径与内容识别：证据分级

恢复数据块不代表恢复原文件名。ext4 目录项可能在 slack 或历史目录块中保留；名称恢复要关联 parent inode、`.`/`..`、generation 和事务顺序。历史路径可能已被重命名或复用，必须处理冲突、目录循环和路径越界。

| 证据等级 | 示例 | 操作 |
|---|---|---|
| 强 | 原始历史目录链 + inode/generation，或 torrent 分片哈希充分匹配 | 进入可审核 rename 计划 |
| 中 | 多个独立线索一致，如历史路径、文件头、大小、时间 | 人工审查后归位 |
| 弱 | 仅同大小、扩展名、单个片段或相似名称 | 保留候选，不自动重命名 |
| 未识别 | 无可靠名称、残缺数据、多个候选 | `_unplaced` 隔离，不丢弃 |

Torrent v1 元数据可以提供逻辑文件路径、大小和 SHA-1 piece hashes。多文件 torrent 的分片可跨文件边界，必须按整个 torrent 的连续字节流计算偏移，不可把任意分片当成单文件独立 hash。对边界分片需要相邻文件数据；仅采样匹配不能代表全量内容正确。只有所有相关分片完整校验，才可将该 torrent 标为完整验证。相同大小不能证明相同内容。

本案种子和 resume 备份仅在本地解析。私有 tracker URL、passkey、认证字段不上传、不写进公开 issue；导出的对照表仅保留必要路径、大小、匹配结论和统计。`.part` 文件不能仅因不匹配大小而删除，必须先确认不存在对应任务及恢复价值。

## 8. 分阶段恢复目录结构和属性

本案采用四阶段，每阶段均有明确计划、dry run、冲突检查、日志和 verify：

| 阶段 | 操作 | 案例结果 |
|---|---|---|
| A | 内容证据支持的重命名，不覆盖已有文件 | 393 个文件（Disk1 319、Disk2 74），约 660 GiB |
| B | 非 torrent 文件，使用历史目录及人工确认 | Disk2 80 个文件，约 9.79 GiB |
| C | 恢复普通文件的 UID/GID/mode/mtime/atime | 4,926 个文件 |
| D | 隔离缓存、恢复目录属性、主目录归位 | 94 个 root 缓存隔离；311 个目录属性更新；4 个顶层目录归位 |

关键约束：

- 相同文件系统内使用不覆盖目标的 rename，检查源文件实际 inode、大小、路径、目标不存在、父目录不是符号链接或越界；若已有目标，停止审查而非覆盖。
- 权限处理需考虑当前 UID/GID 是否与旧 DSM 套件账户一致。文件所有者不是删除权限的唯一因素；父目录写入和执行权限尤其关键。
- 目录属性应在子项操作完成后恢复，否则会再次改变时间戳。无法证明原属性的目录标明 inferred，不能声称完全原样。
- `chmod/chown/utime` 不等于恢复 ACL、xattr、ctime、crtime 或 Synology ACL。原始创建时间及全部扩展权限未完整恢复。本案 22 个目录属性存在推断成分。
- 以文件数、大小、路径、属性、inode 关系及冲突清单校验。目录归位和 fsck 成功不能替代内容校验。

## 9. 收尾、恢复使用和隔离清理

先备份未识别及缓存文件到独立卷，验证归档副本（SHA-256、文件数及属性清单）后，再清理数据盘上的恢复树。`recovered-batch` 只有确认没有剩余文件才可删除。对不明文件不做无证据丢弃。本案残留归档约 1 GiB；原始 journal、COW、块备份和证据仍保留。

手动恢复挂载前确认原路径为空、未被占用、设备 UUID 一致、journal 已通过离线检查。正常卸载后解除只读，再挂载为 rw。不要用 `umount -l/-f` 掩盖服务占用，也不要执行 `dmsetup remove_all` 或 `losetup -D`。只解除已验证属于恢复流程且没有 holders 的设备。

群晖原生挂载可能包含 `synoacl,nodelalloc` 等选项。手动 rw 挂载与原生自动挂载并非完全等价，后续应在维护窗口验证原生挂载、SMB 权限、套件账户访问和重启持久性。禁止让 DSM 将数据盘初始化成新卷。

Transmission 任务恢复应先停止服务、保护原始 torrent/resume、检查下载路径和 UID/GID、避免自动下载及改名；是否全量校验由用户权衡。本案选择先正常使用，异常再针对单个任务验证。恢复正常读写后新增数据可能覆盖尚未恢复的原始块，旧 COW 不再是可靠的直接回滚方案。

## 10. 根因调查与复盘

把原始 journal 的 dtime 分布与 DSM 日志统一时区，按秒对照 `preuninst`、`postuninst`、服务停止、权限错误、最终卸载成功。通过实际安装包静态审计，确认代码分支、配置用户和失败处理。日志显示 RR Manager 解析 etc 路径时报 Permission denied，接着 find 遍历系统根目录；不应将其他套件的卸载或磁盘故障误判为直接原因。

修复原则：路径解析失败必须停止；空值和非预期目录拒绝；引用所有路径；精确白名单；阻止跨挂载遍历（`-xdev` 单独不能阻止同设备 bind mount）；不吞掉错误。通过 mock 删除或无宿主挂载的隔离 VM 验证，不在生产 NAS 复现。

DSM 系统文件审计分三层：运行状态自检、当前文件清单/哈希、同型号同 build 同 update 的可信干净基线对比。前两层无法普遍发现已经消失的文件。原厂 PAT 解包树与 RR 实际补丁环境存在合法差异，不可批量覆盖系统文件。已挂载系统卷不运行修复性 fsck/btrfs check。

## 12. 核心检查点（每次恢复均应重新确认）

- [ ] 写入源已停止，原盘正常卸载并只读。
- [ ] 源设备身份、特性及健康状态已核实。
- [ ] 证据、原始 journal 和备份位于独立存储。
- [ ] 历史 inode 及 extent 有完整来源，无未解决冲突。
- [ ] COW/镜像试点与批量演练成功，离线检查通过。
- [ ] 写回计划有原值验证、回读核验、断点日志和可用回滚材料。
- [ ] 原有文件未被覆盖，所有恢复路径按证据分级。
- [ ] 属性、内容验证覆盖范围及未验证项明确记录。
- [ ] 残留归档后才清理；恢复正常挂载、权限与应用行为。
- [ ] 重要数据已独立备份；事故根因已修复或规避。

## 参考资料

- Linux ext4 管理文档（ro,noload 与 journal）：https://www.kernel.org/doc/html/latest/admin-guide/ext4.html
- ext4 JBD2 日志格式：https://docs.kernel.org/filesystems/ext4/journal.html
- ext4 文件系统结构：https://docs.kernel.org/filesystems/ext4/index.html
- Device-mapper snapshot：https://cdn.kernel.org/doc/html/latest/admin-guide/device-mapper/snapshot.html
- e2fsck 手册：https://man7.org/linux/man-pages/man8/e2fsck.8.html

本文依据本案实际恢复计划、原始安装包与日志、用户提供的最终检查输出及上述公开技术资料。未进行新的原盘读写、全量文件哈希或完整通用恢复工具验证。
