# v0.4 批次恢复设计与限制

本轮把旧单文件原型重构为统一的批次引擎，命令行保持向后兼容。

## 批次安全边界

- 明确输入候选 inode、提交 sequence、目标安全 basename、可选的可信历史 SHA256；不信任用户提供的物理映射。重新解析 Journal；当前候选如果有任何冲突警告则拒绝。比对选定版本和发现的唯一映射。
- Python 阶段检查整个批次的物理区间（包括同一文件的重复区间）、目标名称与 inode 唯一性、逻辑容量上限，随后计算预览摘要。只允许 clean、支持 checksum 的已支持 ext4 镜像。
- C helper 只通过继承的 fd 打开私有普通文件副本，再独立验证当前 inode generation、dtime、链接数、位图、目标名与 extent 边界。先全批次保留旧数据块及准确的历史空闲 inode，避免后续任何新元数据占用它们，然后逐文件构建 extent 和目录入口。失败时丢弃整个临时副本。禁止直接调用 helper 修改原始设备或原始镜像。
- Python 再核验每个文件的 inode checksum、generation、逻辑/物理映射、块位图、目录项、逻辑 SHA256、物理块逐字节内容以及全镜像差异摘要。完整性检查不通过时不发布输出。全镜像差异报告并非已验证的元数据写回白名单，不能作为实际原盘补丁。
- `e2fsck -fn` 在私有副本的前后两个阶段均要求退出码0，缺少工具默认退出。`--allow-no-fsck` 只能用于合成实验；若存在检查器，失败不能绕过。测试环境暂时没有独立检查器，不声称已通过。

## 普通文件 COW

Linux `FICLONE` ioctl 显式请求 reflink，共享源文件数据块，后续写入私有副本才发生 COW。需要源和输出目录在支持的宿主文件系统；不支持即中止，不会隐式转成完整副本。当前运行环境实际调用返回 EOPNOTSUPP；无 fallback 测试通过，真实 reflink 成功路径跳过。仍会完整读取源、克隆及输出用于逐字节和哈希审计。不是对原始块设备的 dm-snapshot，不支持活盘，不可直接用于 TB 级磁盘。

## 测试证据

新 fixture 通过 libext2fs 创建 32 MiB 真实 ext4 元数据，写入普通文件和带6个 extent 的稀疏文件，在同一历史 inode 表块中保存两个旧 inode，随后删除两个文件。合成 CRC32 Journal 封装旧表块与历史 extent 节点；不是真实内核事务。断言两个文件都重新出现，复用原 inode、数据物理映射和已知内容摘要。反序恢复、第二文件摘要不符、重复 inode/名称、底层物理范围冲突、fsck 失败、reflink 不支持等路径分别测试。详细运行输出见 TEST-RESULTS.txt。

## 尚未覆盖

真实内核 Journal；v2/v3；原路径自动重建、HTree 根目录、ACL/xattrs、原始权限/时间、硬链接；真实 reflink 成功；dm-snapshot 块设备；可审计的断点原地写回。项目未提交 GitHub。

参考：https://man7.org/linux/man-pages/man2/FICLONE.2const.html ，https://man7.org/linux/man-pages/man8/e2fsck.8.html
