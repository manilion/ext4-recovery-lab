# Contributing / 开发约定

This is an experimental data-recovery project. Use generated fixtures, not a real NAS or an irreplaceable disk. A PR must add a deterministic regression case for new parsers, recovery operations or safety fixes. Preserve the distinction between historical metadata, present-day allocation, candidate content and externally verified original content.

Run the test suite, strict release check with e2fsck installed, and the separate disposable-VM kernel Journal integration test. Do not mock a successful fsck. Use expected failure tests for truncated data, unknown checksums/features, reused inodes, overlapping blocks and existing output names. Source hashes must remain unchanged in clone tests.

Keep Python dependencies minimal, use libext2fs for native metadata operations, and never turn the internal C helper into a public raw-device interface. Version the interchange schemas and maintain explicit resource limits. Avoid adding incident-specific UUIDs, inode IDs, disk names, personal paths, full logs, torrents, resume files, raw data blocks, tokens or backups to the repository. Review `git diff --cached` before every commit.
