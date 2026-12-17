# v0.3：独立镜像原地元数据重建（历史设计说明；当前实现见 batch-notes.zh.md）

## 实现

1. 重新从指定历史 Journal 事务获取候选，不信任外部任意 extent 列表。
2. 校验 inode generation、CRC、当前块位图、文件系统 clean 状态；拒绝重复历史映射和候选区间冲突。
3. 对源镜像完整复制到输出目录内的私有临时目录。源文件通过只读 fd 打开，文件类型和大小受限；禁止 symlink/设备输入。用户负责保证源离线且没有其他写入进程。
4. 在 Linux 上编译本地 C helper，传递独立副本的 fd；libext2fs 重新检查历史 inode 和位图，先保留所有候选数据块，然后分配 inode、逐逻辑块构建 extent、维护 i_blocks 和块组统计，并添加新的根目录项。不会调用写入候选文件内容的 API。
5. 重新打开副本，通过 Python 分析器核验 inode、分配位图、extent 及目录叶块校验和。按原物理位置逐字节比对候选数据块（包括 unwritten 区间），计算恢复文件逻辑内容 SHA256，并生成全镜像块差异摘要。
6. 默认要求独立 e2fsck 前后均无错误，才会发布独立副本。缺少 e2fsck 时仅允许显式选择合成实验模式。

## 当前局限

- 仅 Linux、普通镜像、小规模完整副本，未实现 dm-snapshot、FUSE 或原设备写回。
- 单文件、新的非索引根目录项；文件模式 0600，不恢复旧属主、时间、ACL、扩展属性、硬链接及目录树。允许 inode 编号被新文件重新使用，但 generation 不同。
- JBD2 仅支持既有 v1 CRC32 分析器能力；不能识别所有真实 ext4 Journal 格式，未测试真实内核删除事务。
- 目前的候选/结构校验不是完整 fsck；没有独立 fsck 的结果不得作为生产恢复镜像使用。
- 块差异清单是审计信息，不是已经验证的写回补丁；不保证所有变化块都属于元数据，也不提供回滚承诺。
- 当前 free 不保证没有历史覆盖。恢复后的 hash 与预览相同只证明本次重建未改变候选内容；有可信历史摘要才能验证原始内容。
- 逐块 extent 构建是正确性优先的原型，TB 级数据必须后续优化为按区间构建，并完成多文件数据块全局预留。

## 参考实现资料

- https://kernel.googlesource.com/pub/scm/fs/ext2/e2fsprogs/+/refs/heads/master/lib/ext2fs/extent.c
- https://kernel.googlesource.com/pub/scm/fs/ext2/e2fsprogs/+/8f46874df411b1b879087c26654ae77d765eb00f/doc/libext2fs.texinfo
- https://docs.kernel.org/filesystems/ext4/journal.html

只使用 libext2fs 公共 API 编写新的 helper，未包含 e2fsprogs 源码或二进制、原事故磁盘数据。尚未选定项目许可证，未发布 GitHub。
