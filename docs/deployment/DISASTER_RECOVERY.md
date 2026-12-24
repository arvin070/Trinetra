# Backup and disaster recovery (Module 17)

## What must be protected

| Asset | Location | Loss impact |
|---|---|---|
| Database (all cases, sealed evidence originals, analyses, audit journal, accounts) | `deploy/var/data/trinetra.sqlite3` (+ `-wal`, `-shm` while running) | Total, unless backed up |
| Evidence keyring | `deploy/secrets/evidence_keys` | Sealed evidence becomes **permanently unreadable** |
| Backup keyring | `deploy/secrets/backup_keys` | Backups become unreadable |
| Audit key | `deploy/secrets/audit_key` | The audit history and custody checkpoints become unverifiable; identity HMACs change |
| `.env`, compose files, version | Repository and host | Recreatable |

**Keys are not in backups, by design.** Escrow the three keys separately: an offline safe, an HSM or vault, or a
split between two custodians. Test their recovery as part of the restore drill.

## Backup procedure

```bash
docker compose --profile ops run --rm backup     # create + full verification, into deploy/var/backups/
```

**What a backup is:**
* A consistent online snapshot, so the API keeps running.
* Sealed with AES-256-GCM under the backup keyring.
* An HMAC-signed manifest: database digest, counts, migrations, audit head, every evidence digest.
* Mode 0600 and never overwritten.
* Audited as `BACKUP_CREATED`.

Evidence originals inside the backup are already sealed with the evidence keys.

**Schedule:** at least daily (cron or a systemd timer), and before every upgrade or migration
(`scripts/trinetra_migrate.py apply` takes its own backup).

**Retention and off-site copies:** copy `deploy/var/backups/*.zip` to separate storage, ideally immutable or WORM.
The files are encrypted, but treat them as sensitive. Retain backups according to your evidence-retention policy, and
do not keep them longer than a disposition decision allows.

## Restore procedure

1. **Stop the stack:** `docker compose down`.
2. **Verify the backup without changing anything:**
   ```bash
   docker compose --profile ops run --rm --entrypoint python backup scripts/trinetra_backup.py verify /backups/<file>.zip
   ```
   Expect `"valid": true`, `"audit_chain": true` and `"evidence_verified": <n>`.
3. **Restore.** The current database is kept as `*.pre-restore-<time>`:
   ```bash
   docker compose --profile ops run --rm --entrypoint python backup \
     scripts/trinetra_backup.py restore /backups/<file>.zip /data/trinetra.sqlite3
   ```
4. **Start the stack:** `docker compose up -d`, and confirm `/health/ready` and the Command Centre.
5. **Record the restore** (who, when, which backup, why) in the case management system. A restore does not create
   a TRINETRA audit entry for itself: the restored journal ends at the backup point. Record the gap.

**What restoration verifies before it swaps the file:**
1. The manifest signature (backup key).
2. Authenticated decryption.
3. The database SHA-256.
4. SQLite `integrity_check`.
5. Row counts against the manifest.
6. The complete HMAC audit chain (audit key).
7. **Every evidence original**, decrypted with the evidence keyring and re-hashed against its recorded SHA-256.

Any failure aborts the restore before the live file is touched.

## Disaster scenarios

| Scenario | Recovery |
|---|---|
| Host lost | 1. Provision a new host. 2. `git clone`. 3. Restore `deploy/secrets/` from escrow. 4. `deploy/setup.sh` keeps the existing secrets. 5. Copy the latest backup into `deploy/var/backups`. 6. Restore (above). 7. `docker compose up -d` |
| Database corrupted | `/health/ready` fails; restore the latest verified backup |
| Bad upgrade or migration | Restore the pre-migration backup (`scripts/trinetra_migrate.py rollback --backup …`), then deploy the previous version |
| Suspected tampering | Run `GET /cases/{c}/verification/custody/verify`, integrity verification and `scripts/trinetra_backup.py verify` against the latest backups. Preserve the current file for forensics before restoring. |
| Evidence key lost | Sealed originals cannot be recovered. Analyses and records remain, but integrity verification of originals fails. **Prevent this through escrow.** |

## Recovery limitations

* **Recovery point:** the last backup. Transactions after it are lost; there is no continuous log shipping for SQLite
  here. For a smaller recovery point, schedule backups more often or add WAL shipping (for example Litestream).
  Neither has been validated with TRINETRA.
* **Recovery time:** restoring and verifying a 10 MB backup with 5 evidence items took seconds in validation.
  Verification re-hashes every original, so the time grows with the total evidence size, which was not measured at
  scale.
* **Gap in history:** the restored audit journal ends at the backup point. Actions after it are not in TRINETRA;
  reconstruct them from external records.
* **Scope:** a backup is the TRINETRA database only. Keys, `.env` and certificates are recovered from escrow and the
  repository.
* **Validated here:** create, verify, restore into a scratch file, and the tamper, wrong-key and overwrite tests
  (M15 tests and the M17 deployment validation). A full host-loss rebuild was not exercised.
