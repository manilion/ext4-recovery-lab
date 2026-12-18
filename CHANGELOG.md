# Changelog

## Unreleased

- Reserve candidate data with whole-range bitmap checks and allocation accounting, then append complete extent records on the isolated clone instead of mapping every data block individually. Existing batch limits, mapping verification, source hashes and independent fsck remain in force.

- Persist a private, queryable SQLite journal transaction/block-event inventory with bounded results, source fingerprint checking and no recovery trust path.
- Replace linear historical-block walking with binary search constrained to physically contiguous sequence chains; test against the earlier algorithm across gaps, revokes and wrap.

- Bounded journal read-ahead and contiguous internal-journal extent reads, retaining transaction validation and read-only input requirements.

- Record the actual deletion incident, suspected upstream permission trigger and metadata-only recovery use case; distinguish case-specific results from this toolkit's validation.
- JBD2 rejection diagnostics and checksummed zero-UUID tag compatibility. All four baseline CI jobs passed at `2d94ca7` (including real kernel journal and independent e2fsck).

## 0.5.0rc1

- Installable Python package, versioned CLI and dependency doctor.
- JBD2 v2/v3 CRC32C superblock, descriptor, tag payload, revoke and commit validation; retains v1 support. Historical completeness remains uncertain.
- Bounded historical root-to-entry path evidence and explicit single-file export with hash/readback checks.
- Clone batch simulation supports reviewed UTF-8 relative paths and creates missing non-indexed directories after global payload reservation; rejects symlinks, traversal and prefix conflicts.
- Exact block-delta archive creation/verification without applying changes; independent source and reconstructed image hashes.
- Reject non-clean journal state for recovery candidates, retain offline regular-file and independent-fsck defaults.
- Add strict local release check, CI tests for independent fsck and real kernel Journal, synthetic demo and safety/release documents. Those CI checks were pending at the initial import; see Unreleased for subsequent results.

## 0.4 preview

Batch reservation/relink, copy and explicit reflink clone modes, per-file and full-image verification. No raw-device writeback.

## 0.3 preview

Single-file metadata relink on private image clone using libext2fs.

## 0.2 preview

Read-only ext4/JBD2 v1 image analysis, historical inode and extent candidates, bitmap checks and content hash preview.
