# 0.2 只读恢复引擎开发记录

## 实现选择

第一阶段先移植事故中实际使用的 JBD2 legacy CRC32 v1，拒绝未明确支持的 feature，且镜像输入只允许普通文件。相较事故脚本，去掉固定 UUID、设备名、4 KiB / 32768 blocks per group 等假设。识别完整 descriptor/data/commit 的校验和，处理循环回绕与 revocation；选择历史 extent 子节点时只沿连续已验证的历史事务回溯，无法验证则拒绝，不从现有盘块补猜。当前分配状态来自 on-disk bitmap，禁止 replay。块组描述符、inode、位图、extent 和目录叶块按已支持格式进行局部校验；缺失 inode/bitmap/extent 校验的旧文件系统可以生成阻塞的候选计划，不允许内容预览。

## 测试证据

C fixture 使用 libext2fs 构造 32 MiB ext4 镜像，创建真实普通文件、目录和 extent，保存删除前元数据，然后通过库截断文件、释放 inode 并保留原数据块。Python 测试以独立 CRC32 参考实现构造 Journal。测试同时检查真实 ext4 元数据 CRC32C、旧 GDT CRC16、1/2/4 KiB 几何、内部 journal extent 映射、稀疏文件和深度为1的 extent 树、历史目录叶块、故障注入、SHA256 及输入镜像在只读操作前后不变。没有运行内核挂载或 journal replay，没有使用真实用户数据。

## 尚未解决的问题

历史事务可能被覆盖，旧 GDT/历史 inode 表布局变化会影响推断；generation 有重用/零值风险；当前 bitmap 不证明历史内容未被覆盖；journal CRC v1 不覆盖 revoke 的全部信息；journal 扫描未做所有 ext4 特性组合验证，且只支持一部分 inode 和目录情形。历史目录项只包含 inode 号，不能直接确认 generation 或全路径。多候选冲突需要整批评估。恢复引擎没有进行新 inode 分配、目录重建、元数据 checksum 写回、COW 或 fsck 检查。下一阶段应优先创建使用真实 Linux 内核生成的多版本 Journal 测试集，然后再引入 libext2fs writer。

## 格式参考

- Linux kernel ext4 Journal (JBD2): https://docs.kernel.org/filesystems/ext4/journal.html
- Linux kernel ext4 group descriptors: https://docs.kernel.org/filesystems/ext4/group_descr.html
- Linux kernel JBD2 recovery code: https://github.com/torvalds/linux/blob/master/fs/jbd2/recovery.c
- 本地 libext2fs 头文件和实际生成的测试镜像；Python 测试的 CRC32 参考实现与正式模块使用不同算法路径。
