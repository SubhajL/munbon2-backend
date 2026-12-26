# Phase 3B W1-S4 backup, export and archive

## W1-S4a contract lock · 2026-12-24

The owner approved DREP munbon2-backend-3B-W1-S4-20261224-r1 §§2–10 for S4a through local commit and four security checks, including F4 creation and F5 switch here only. Base and immutable preservation source 37700d521f841693e420cc3416ab788293053f95 (PR #249). The SSH main ref and origin/main matched. Branch feat/w1-s4a-c1-inventory in /private/tmp/munbon2-backend-w1-s4a began clean. The prior W1-S3 log remains intact. The primary at dab16304 retains the August pointer. No remote delivery or operations authorized.

Current Codex session (OpenAI, precise model variant and effort unavailable) owns T1–T8, production, verification and disposition. RepoPrompt unavailable. Targeted Git and file reads covered both pointers, repository policy, register, supersession index, context, Makefile, scanner and hygiene hold. No nested rules apply. F1 tools/dev/c1_inventory.py is the sole production path. F2 tests/dev/test_c1_inventory.py and F3 docs/operations/C1_ARCHIVE_HOLD.md own acceptance and the operator call site. Only these and F4/F5 may change.

R1–R8 lock the two immutable snapshots, 59 exact paths and 25,657,354 bytes checked against the private appendix, canonical manifest v1, byte verification, redacted CLI and permanent hold. Use raw Git blobs, trusted Git with bounded children and an allowlisted environment (existing scanner helpers inherit unrelated variables). Require descriptor-relative private publication with exclusive creation and atomic no-replace linking, even with concurrent writers. Only a local trusted operator and trusted repository are in scope. No tenant, service, database, migration, network, execution of held files, extraction, archive or deletion. Keep all other paths, tags, release and acceptance evidence unchanged. Control-plan aggregation and S4b–e remain separate. Production and file security require fresh Tier 1 and Tier 2 before commit.

## RED

With the §5 interpreter and suite, ran python -m pytest -q "$SUITE" -k test_c1_<selector> separately for source, selection, bytes, publish, verify, process, cli, runbook. All exited 1. Failed case counts were 1, 6, 1, 2, 1, 2, 1, 2 respectively. The importable stub raised NOT_IMPLEMENTED or returned 1 instead of the specified CLI result. The runbook was missing. No fixture or collection failure. Test and stub snapshots and per-selector evidence retained privately outside Git.

## Candidate verification scope

All eight §5 selectors passed separately (16 cases) after implementation. Two further probes reproduced acceptance of a noncanonical path spelling and malformed unselected Git size. Original option text and tree metadata are now checked before normalization and filtering. Both regressions pass. Removing the length comparison or single-link guard in memory caused its new test to fail as intended. Four edge cases passed together. npm ci installed the PM2 development dependencies in this worktree only and reported 13 existing dependency advisories (1 low, 4 moderate, 6 high, 2 critical). No dependency or lock change is authorized. Retain the audit for separate maintainer assessment.

## R1 review and verified remediation

The original five-file digest was 17b0dfaf908c283d3d645c9c8d796c617544e50d4e32bcbb75d41ee28b6cde4e. Each of three runs passed 20 focused, 145 planning/dev, PM2 lint and verify with 99 tests. Security passed 1461. Initial operations result was 844 passed and one missing import. The negative DSN test imports asyncpg and the local water-planning core before validation. Python 3.13 has no matching 0.29.0 wheel here. Scratch-only asyncpg 0.30.0 plus the tracked core import path passed all 845 with the specified interpreter. A separate Python 3.11 venv with pinned asyncpg 0.29.0 and SQLAlchemy 2.0.23 passed that exact negative test. No service dependencies or database changed. The ledger matched and validated. Both real outputs matched independently and were removed.

Fresh Pi-Bolt packet bd56c9b2c4f27ccf7663873b340f66e8b6cd0ecbe2a4c4a47a7e835fd500e954 covered R1–R8, F1–F5, the exact changes, calls and supplied evidence. Tier 1 used the g2-check substitute (no /code-review workflow) on openai-codex/gpt-6.2-sol max. Claude Code 2.1.348 isolated status showed loggedIn=false and authMethod=none. Mandatory Tier 2 used a single fresh openai-codex/gpt-6.2-astra high subscription fallback, same-family assurance without cross-family independence. Both exited 0, normal stop, settled without abort or tool errors, with confirmed effort and full static coverage of the three lenses. Astra rated implementation coverage PARTIAL and reported adverse findings on the full packet. Neither reviewer certified runtime evidence. No planner reused. No separate Tier 3 selected for the offline tool.

Primary verified and batched these findings before implementation. R1 references below use original lines.

- Tier 1 HIGH 1–2, F1 lines 223–269. Fixed observed replacement and verification races. Tests forced a foreign temp after sync, target rebinding, new hard link, chmod and directory rename. Cooperating callers now lock the private directory. Check opened and named identities, links, permissions and timestamps through use and only unlink a demonstrably owned temp. Trusted operator custody remains essential against hostile same-UID changes between syscalls.
- Tier 1 HIGH 3 and Tier 2 HIGH 2 and MEDIUM 4, F2 lines 372–393. Fixed. Synthetic nested pytest reproduced leaked markers for count, state and malformed output, a timeout diagnostic and a FIFO hang. The real test now bounds descriptor reads, checks the private file first and suppresses rewritten private comparisons and exception context. Added an oversized input and positive control.
- Tier 1 MEDIUM 4, F1 lines 194–212. Fixed observed directory drift and explicitly bound the selected worktree, Git directory and common directory. Preserve the empty-directory and ancestor checks. The test with relocated metadata already failed closed on the original nonempty-directory guard. The trusted operator must use new exclusive directories outside any externally designated location. Arbitrary external configuration of unrelated repositories cannot be globally enumerated.
- Tier 1 MEDIUM 5, F1 lines 70–107. Fixed. A synthetic child left a surviving helper before the change. Use a separate process group and kill on failure. Require explicit Git no-lazy-fetch support with protocols denied. Unsupported installations fail closed.
- Tier 1 MEDIUM 6 and Tier 2 MEDIUM 3, F1 lines 97–144 and 199–231. Fixed. Reproduced an operational 128 and malformed type being reported as source mismatch, malformed header acceptance and incorrect I/O classification. Quiet verification distinguishes unavailable objects. Generic errors remain Git or I/O failures.
- Tier 1 MEDIUM 7 and Tier 2 HIGH 1, F3 lines 14–24. Fixed the demonstrated ambient repository redirect. The runbook derives the physical path of the current directory and the CLI validates it. This hardens the shell example while retaining the exact pinned source. The regression exercises the actual shell line with two synthetic repositories.
- Tier 1 MEDIUM 8, F1 lines 289–310. Fixed. Broken stdout now exits 4 quietly. A failed output device cannot receive JSON. Reverify any ambiguous publication.

R2 evidence remains private. The first regression batch had 18 expected failures and two passes. The refined helper test confirmed the helper started and survived before remediation. The other pass was the independently guarded nonempty metadata layout. Scoped checks passed after fixes. R2 is limited to the corrective delta and its callers.

## Review (2026-12-24 13:19:41 +0700) - W1-S4a R2 working tree

### Reviewed
- SubhajL/munbon2-backend, feat/w1-s4a-c1-inventory, parent 37700d521f841693e420cc3416ab788293053f95. F1–F5 manifest 33fe82a99c15e9071353b16d536573d7a739851aa7b92e7e321c480c2452a098 before lifecycle-only redaction and this disposition. A preliminary classifier hit on shell wording in F4 prompted rewording. The freeze guard detected the edit and I restarted all repetitions.
- Used Git status including ignored files, unstaged and cached diff inspection, complete untracked source, corrective patches, hashes and protected tree checks. RepoPrompt and Auggie unavailable. Targeted file reads confirmed F3 → F1 main → source and both snapshots → raw encoding → private publication or verification. No service, tenant, dependency manifest or schema changed.
- Three runs each passed python -m pytest -q tests/dev/test_c1_inventory.py (41), tests/planning/ tests/dev/ (166), npm --prefix infra/pm2 run lint and run verify (99). Security with default SIGHUP passed 1461. Six §9 ops modules passed 845 using the recorded isolated import path. Campaign ledger comparison and validation passed. Two real manifests matched and verified, 10 runbook cases passed and 59/59 matched the private appendix. Removed both scratch manifests and their empty directories.
- R2 packet 00f48ce5d6464bcf99af8ca6fcb9099e853df5604c8b88f05de3a99356e1a73c. Fresh read-only Tier 1 openai-codex/gpt-6.2-sol max using g2-check and Tier 2 openai-codex/gpt-6.2-astra high after renewed isolated Claude status loggedIn false and authMethod none. One fallback attempt, same family as author. Both exited 0, effort verified, normal stop and settled, no abort, errors or tool calls. Both covered contract, adversarial and merged wiring lenses on the fix delta and callers. Static inspection only. No specialist selected. Neither confirmed all contract corrections.

### Findings
- CRITICAL and HIGH — None open from R1 or newly reported in R2. Review confirmed the observed inode, read-drift, disclosure and ambient Git cases were corrected under trusted operator custody.
- MEDIUM, Tier 1 M1 and Tier 2 cleanup LOW — Accepted, unresolved. F1 lines 100–111 can signal a group after reaping its leader on nonzero exit. A simulated lifecycle showed wait, signal, wait. No actual PID reuse was attempted. Keep identity pinned until cleanup and assert no signal after reap.
- MEDIUM, Tier 1 M2 and Tier 2 framing LOW — Accepted, unresolved. F1 lines 353–361 split newline-containing metadata paths. Resolution exceptions may escape redaction. A synthetic embedded newline returned GIT_FAILURE. Query each path separately, remove only the record terminator and test resolution failures with synthetic markers.
- MEDIUM, Tier 1 M3 and Tier 2 classification — Accepted, unresolved. F1 lines 219–244 and 257–309. Injected link denial gave UNSAFE_PATH instead of IO_FAILURE. A locked directory with a complete result gave UNSAFE_PATH instead of EXISTS. Separate custody, contention, publication and readback errors. Test both cases and same-size readback failure.
- MEDIUM, Tier 1 M4 — Accepted, unresolved. F1 lines 100–103 and 128–139 treat quiet HEAD status 1 like the missing pin. Distinguish the missing-source probe and test unavailable HEAD after successful pin resolution.
- MEDIUM, Tier 2 provenance — Accepted, unresolved. F3 lines 16–19. A synthetic directory ending in newline resolved to a different sibling after shell substitution. Require physical identity or reject the spelling and add a two-sibling regression.
- MEDIUM, Tier 2 output — Accepted, unresolved. F1 lines 335–348. Help started with closed stdout returned 0 and emitted nothing. Reject an absent output stream and test both help and normal modes.
- MEDIUM, Tier 2 lifecycle locator — Fixed in this disposition. Removed both private scratch locators from F4.

### Open Questions / Assumptions
- The two-round review limit is reached. Local commit withheld under the owner's instruction to stop on unresolved findings. The current implementation owner retains the open corrections pending a scoped extension. No waivers or automatic extra round.
- Operator custody and Git no-lazy-fetch capability remain prerequisites. The metadata and oversized-input tests also have other rejection paths. Isolate those assertions in the correction batch.

### Recommended Tests / Validation
- Lock the above regressions, rerun §§7 and 9 with three affected repetitions and obtain fresh independent confirmation limited to the corrections. The base scan returned 2660 blocked rows and zero errors. Staged comparison and all four post-commit checks remain pending.

### Rollout Notes
- Retain this uncommitted worktree. Archive and deletion hold active. No remote delivery or operations. Primary status matched the read-only baseline. Existing acceptance evidence and both fallback tags remain untouched.

## Owner-authorized R3 · corrective scope

The owner explicitly authorized one R3 correction and scoped independent confirmation round before local commit and four security gates. The retained five files, the clean index, primary status and SSH main at 37700d521f841693e420cc3416ab788293053f95 matched at pickup. Current session retains implementation and test ownership. The six R2 findings govern this batch. Reserve the group identity through cleanup, separate the exact pin from HEAD errors, preserve metadata path bytes and reject resolution failures quietly, distinguish custody from publication failures, validate physical checkout identity and reject absent output before any write. Preserve prior tests and add independent checks for the size and metadata guards. No wider scope.

### R3 implementation and RED evidence

All 14 new cases failed on the retained R2 implementation with the §5 interpreter and suite. The selector joined reaped_group, missing_head, metadata_framing, metadata_binding, operation_failure, existing_during_lock, trailing_newline and absent_stdout with pytest -k or. The size probe now supplies matching oversized expected bytes to isolate the size limit. The metadata tests exercise both directories independently of contents.

The current session changed F1–F3 and this log. Observe final child status via waitid with WNOWAIT before any failure signal and reap only afterward. Only quiet failure for the exact pinned object maps to source mismatch. Query each metadata path separately, remove its terminal LF only and contain resolution errors. Separate directory custody and lock contention from file I/O. A failed publication readback remains distinct from a verification mismatch. The runbook checks directory identity before invoking the tool. Absent standard output stops the CLI with exit 4 before dispatch.

Focused GREEN passed all 14. The first complete run exposed two regressions in prior assertions. On this Mac a group with only an exited leader returned EPERM for both true and false executables. Limit that handling to the observed exited Darwin child. A missing directory name during the postcheck again returns UNSAFE_PATH. All eight related cases passed and the full suite passed 55/55. No assertions removed. Preserve the original 59-member hold and local-only authority.

## Review (2026-12-24 13:53:29 +0700) - W1-S4a R3 local working tree

### Reviewed
- SubhajL/munbon2-backend on feat/w1-s4a-c1-inventory at parent 37700d521f841693e420cc3416ab788293053f95. The five-file manifest before this review entry was 50a1196178c1c17ba3ccb983eb89b4e1ec21e7264b12758349e603dd679252ee. Compared the prior retained file hashes, corrective patches, untracked and ignored paths, index tree, current caller and all affected assertions. RepoPrompt and Auggie unavailable. Targeted reads covered F1–F5 and the §4 operator contract.
- Python 3.13.1 passed three consecutive runs of python -m pytest -q tests/dev/test_c1_inventory.py (55 each), planning and dev (180 each), and PM2 lint and verify (99 tests each). Python security with default SIGHUP passed 1461 and the six operations modules passed 845 with the R1 isolated dependencies. Ledger comparison and validation passed. Both real CLI runs produced identical private manifests and verified successfully. The independent Git oracle, 11 runbook tests and 59-member appendix check passed. Both generated results and empty directories were removed. The fresh base scanner returned 1 with 2660 blocked rows and zero errors, identical to the previous base report.
- Owner-authorized scoped confirmation used packet d524f608067a79334e0413bcdaf217c2fe6d311391041a3756ff6653e5033cf4. Fresh read-only Tier 1 g2-check substitute openai-codex/gpt-6.2-sol max and Tier 2 openai-codex/gpt-6.2-astra high each exited 0, normal stop, settled without abort, no tool calls or errors. Confirmed actual effort. Isolated Claude subscription status returned loggedIn false and authMethod none. One subscription fallback, shared OpenAI family with the current session. Both completed all three static lenses for all six corrections. Neither certified the whole candidate. No separate specialist selected.

### Findings
- CRITICAL and HIGH — No new findings. Prior R2 metadata framing, HEAD classification, checkout identity and absent stdout findings confirmed fixed. On the designated runtime, the original R2 signal ordering, link denial, lock contention and publication readback regressions also passed. The following remaining issues prevent full confirmation.
- MEDIUM, Tier 1 runtime compatibility — Accepted, blocking. F1 lines 101–134 call os.waitid without checking availability. On local macOS Python 3.11.12, the documented minimum, the command returned GIT_FAILURE and exit 4 on the same repository that passed with 3.13.1 and 3.13.5. The exception chain confirmed missing waitid followed by a permission error during cleanup. No raw traceback was observed in that run. Successful cleanup could expose the original AttributeError. Retain Python 3.11 support and identity-safe cleanup, then prove redacted behavior on missing capabilities.
- MEDIUM, Tier 2 inherited disposition — Accepted as a portability concern for the process-lifecycle correction. F1 lines 91–132 assume a waitable child on early timeout or overrun. An isolated local child inherited ignored SIGCHLD and remained waitable on the tested Mac. The possible auto-reap and group ID reuse on other runtimes was not reproduced. Do not signal any unrelated process to test this. Establish the prerequisite before spawning and cover the ignored disposition in a controlled child.
- MEDIUM, both tiers on verifier lookup — Confirmed behavior. F1 lines 271–284 and 325–350 reject a mode 000 result with IO_FAILURE when opening fails. Synthetic file remained unchanged. FN6 requires fail-closed behavior and the original tests allow either category. The previous UNSAFE_PATH distinction for demonstrably unsafe or missing names is worth preserving separately from permission errors during link, read or write operations. Add independent lookup and re-stat cases.

### Open Questions / Assumptions
- R3 was the last authorized confirmation round. The current-session owner retains the candidate and these findings. Do not lower the Python minimum, waive compatibility or infer another correction round. No staging or commit while compatibility is unresolved.

### Recommended Tests / Validation
- Verify the command under both 3.11 and 3.13, including the wait capability and signal cases, no group signals after reap, missing and unreadable verifier inputs, no changes to existing results and no raw diagnostic leakage. Retain the full §7 replay and §9 repetition and review requirements.

### Rollout Notes
- Keep the linked feature worktree, private evidence and original assets. No remote delivery, activation, archive or deletion. Staged scan, local commit and all four post-commit security checks remain pending.

## Owner-authorized R4 · compatibility and verification

The owner approved one scoped R4 correction and independent confirmation round, preserving Python 3.11, through local commit and four security gates on clearance. All five retained hashes, the primary status inventory, the active log and SSH main matched. The current session owns all edits. Preserve all prior assertions and protected paths.

Lock three corrections. Observe exit without reaping on macOS with a kqueue process event when waitid is unavailable. Require a supported wait strategy and normal SIGCHLD handling before spawn. Retain bounded cleanup and explicit child ownership. Classify missing and observably unsafe verifier names as UNSAFE_PATH, preserve real I/O failures, keep descriptor checks through the read and preserve all publication behavior. No runtime, external delivery or operational expansion.

### R4 acceptance and implementation

Python 3.11.12 and 3.13.1 each produced seven expected failures and two passing controls using the focused pytest selector wait_capabilities or ignored_sigchld or exit_before_registration or lookup_classification. The absent waitid and ignored disposition cases exposed the process assumptions. Missing verifier names and a mode 000 input were misclassified. A private in-memory mutation changing real file I/O errors to unsafe-path failures broke both controls as expected.

The current session implemented the two wait strategies in F1. The CLI requires default SIGCHLD and a supported strategy before spawning Git. Observe exit without releasing the PID, handle a pre-registration exit on Darwin, clean up the dedicated group before reaping, and preserve the actual exit status. On the kqueue path the exit event does not carry a reliable status, so group cleanup precedes status retrieval for every command. The verifier checks non-followed name metadata and then confirms the opened descriptor identity and privacy through comparison. F3 explains prerequisites. F2 retains all earlier cases.

Both interpreters passed 16 targeted cases including timeout, status and drift and all 64 focused tests. The Python 3.11 environment is private scratch. No change to package manifests, primary settings or the operational runtime.


## Review (2026-12-24 15:15:33 +0700) - W1-S4a R4 local working tree

### Reviewed
- SubhajL/munbon2-backend on feat/w1-s4a-c1-inventory at parent 37700d521f841693e420cc3416ab788293053f95. Five-file candidate manifest before this review entry was f6fdf1cb07b48cf63a5b6f7a51d32f082c8ae0439c9af248eff46612de8cfa7e (F1–F5, all mode 100644). All five file hashes matched the frozen R4 manifest and the working-tree status matched the pre-review snapshot.
- Verification on Python 3.11.12 (private scratch venv) passed 64/64 focused tests, dual real manifest replay with independent Git oracle (11/11) and 59/59 private appendix metadata match, and standalone inherited ignored SIGCHLD check returning exit 4 GIT_FAILURE with empty stderr. Verification on Python 3.13.1 passed three consecutive runs of tests/dev/test_c1_inventory.py (64/64 each), tests/planning/ tests/dev/ (189/189 each), npm --prefix infra/pm2 run lint (exit 0 each), and npm --prefix infra/pm2 run verify (10 suites / 99 tests each); dual real manifest replay with independent oracle (11/11) and 59/59 appendix match; standalone inherited ignored SIGCHLD check (exit 4 GIT_FAILURE, empty stderr); tests/security/ with default SIGHUP (1461/1461); six ops modules with isolated PYTHONPATH (845/845); campaign ledger comparison and validation (PASS campaign_ledger); and base secret scan at 37700d521f841693e420cc3416ab788293053f95 (exit 1, 2660 blocked rows, 0 errors). Runtime verification covers Darwin only; Linux is not runtime-qualified by this evidence.
- Scoped R4 independent confirmation used packet 025fd34a8cae9a2d48741054aeddf1dbd7eaf4247632a95b72bacdc936e15678. Fresh read-only Tier 1 (g2-check substitute) openai-codex/gpt-6.2-sol at max effort and Tier 2 openai-codex/gpt-6.2-astra at high effort each exited 0, stopped normally, settled with aborted=False, and reported zero tool errors. Isolated Claude Code status returned loggedIn=false and authMethod=none, triggering the single OpenAI subscription fallback; both reviewers share the OpenAI family with the Codex author (assurance limit noted; final disposition recorded in the Antigravity Gemini session). Both completed static inspection across contract, adversarial security/provenance, and combined wiring lenses for the three R3 corrections and their direct callers. Primary-owned runtime evidence was not independently re-executed by the reviewers.

### Findings
- CRITICAL, HIGH, and MEDIUM — None open. Both tiers confirmed all three R3 MEDIUM findings fixed within the stated standalone Darwin scope:
  1. Python 3.11 wait compatibility (tools/dev/c1_inventory.py:74-123,148-185; tests/dev/test_c1_inventory.py:828-839,860-875).
  2. Inherited SIGCHLD disposition refused before Popen (tools/dev/c1_inventory.py:74-76,139-179; tests/dev/test_c1_inventory.py:842-857).
  3. Verifier lookup UNSAFE_PATH vs IO_FAILURE classification (tools/dev/c1_inventory.py:322-347,387-421; tests/dev/test_c1_inventory.py:878-921).
- LOW (both tiers) — Publication post-link readback diagnostic changed. `publish_private` calls shared `_verify_at` (`tools/dev/c1_inventory.py:384,388-396`), so a manifest disappearing between directory listing and open now returns `UNSAFE_PATH` (exit 4) instead of R3's `IO_FAILURE` (exit 4). **Disposition: Noted, non-blocking.** Verified against source: both paths fail closed with exit 4, never overwrite an existing file, and loss of a newly linked file in an exclusive 0700 directory reflects custody loss. Left unchanged to preserve the frozen R4 candidate; optional follow-up if exact R3 diagnostic parity and a publisher-specific fault test are later desired.
- LOW (Tier 1) — `test_c1_process_exit_before_registration` (`tests/dev/test_c1_inventory.py:860-875`) relies on a post-EOF delay rather than deterministically forcing kqueue `EV_ERROR`/`ESRCH`. **Disposition: Noted, non-blocking.** Primary separately observed `ESRCH` on Darwin Python 3.11; optional future test hardening.
- LOW (Tier 2) — `docs/operations/C1_ARCHIVE_HOLD.md:9` describes helper cleanup without qualifying that known-successful `waitid` exits skip group signaling (`tools/dev/c1_inventory.py:97-99,174-179`) and refers to launcher `SIGCHLD` handling rather than the disposition visible to the CLI. **Disposition: Noted, non-blocking.** Optional future doc wording polish.

### Open Questions / Assumptions
- Trusted local operator, trusted standalone Git supporting `--no-lazy-fetch`, exclusive 0700 private temporary directories, and no competing child reaper or external mutation between syscalls remain prerequisites.
- Linux runtime qualification is not established by the Darwin test runs.
- Shared OpenAI model family between Codex author and both R4 reviewers is recorded as an assurance limit.

### Recommended Tests / Validation
- R4 clears local commit under the owner-authorized R4 scope. Proceed with staging F1–F5, staged whitespace check, base-pinned index secret scan and freeze verification, local Conventional Commit, and all four post-commit base-pinned security gates (diff pull_request, diff push, full-tree pull_request, and range scan).
- Optional non-blocking follow-ups: publisher-specific readback fault test / diagnostic parity, deterministic kqueue `ESRCH` unit test, and runbook paragraph precision.

### Rollout Notes
- Offline inventory and manifest-verification tool only. The 59-member (25,657,354-byte) Track C1 archive and deletion hold remains active.
- Dirty primary checkout at dab16304768fa9fd1e9ff8fea461886b6ea1488f, August Coding Log pointer, prior W1-S3 log, both fallback tags, and exact-SHA LOCAL-RC-1/P06-L evidence remain untouched.
- Stop after local commit and the four security gates. No push, PR, merge, tag, cloud operation, database access, asset deletion, or deployment is authorized.


## Review (2026-12-24 16:26:03 +0700) - W1-S4a LOW follow-ups

### Reviewed
- Owner requested Option 2 (address the three R4 non-blocking LOW follow-ups) then Option 1 (push branch and open PR; stop before admin merge).
- Base commit on branch feat/w1-s4a-c1-inventory: 2dd32281b556646a3058bc5a1e0c628796dcf7ea (parent 37700d521f841693e420cc3416ab788293053f95). Modified files: F1 tools/dev/c1_inventory.py (sha256 20e7997b3a213abc6328d0e6970b6d31d8b1839ceb7afc89893c5821d136856a), F2 tests/dev/test_c1_inventory.py (sha256 e279b4ef47fb922623e1a6da0b5d95eb0d50323d2cfbbeeefe72787e64440b49), F3 docs/operations/C1_ARCHIVE_HOLD.md (sha256 8a566b0a74efed026a15b3f9ae8a880c8efa3a750625c847e07d18d016aa30eb), and this log (F4). F5 .codex/coding-log.current unchanged.
- RED proof (both Python 3.13.1 and 3.11.12): `test_c1_publish_readback_faults[open-missing]` and `[restat-missing]` failed with `UNSAFE_PATH` instead of `IO_FAILURE` (2 failed, 3 passed, 64 deselected).
- Verification before R1 review (unchanged production F1 and runbook F3 bytes): Python 3.11.12 passed 69/69 focused tests and dual real manifest replay (11/11, 59 files / 25,657,354 bytes). Python 3.13.1 passed dual real manifest replay (11/11), 3 consecutive runs each of tests/dev/test_c1_inventory.py (69/69), tests/planning/ tests/dev/ (194/194), npm --prefix infra/pm2 run lint (exit 0), and npm --prefix infra/pm2 run verify (10 suites / 99 tests), plus tests/security/ with default SIGHUP (1,461/1,461), 6 ops modules with isolated PYTHONPATH (845/845), and campaign ledger validation (PASS campaign_ledger). After removing a trailing EOF blank line in F2, `git diff --check` passed and focused suite passed 69/69 on both 3.13.1 and 3.11.12.
- Verification after R1 test-tightening batch (F1 and F3 byte-identical): `git diff --check` passed; Python 3.13.1 passed 72/72 focused tests; Python 3.11.12 passed 72/72 focused tests; 6/6 in-memory mutation probes failed as intended (`named-missing`, `open-missing`, `open-error-missing`, `after-open-missing`, `restat-missing`, `lookup-error-return`, all `rc=1`). Runtime verification remains Darwin only; Linux is not runtime-qualified.
- Fresh read-only `g2-agy-qcheck` R1 reviewers (same Gemini family as session implementer; distinct frontier model for Tier 2, static review only):
  - Tier 1 (`g2-agy-check`, research subagent, Model `pro`): 0 CRITICAL, 0 HIGH, 1 MEDIUM, 2 LOW (all test-assertion tightening; F1 and F3 clean).
  - Tier 2 (research subagent, Model `Gemini Carbon (High)` / `gemini-4-carbon-high`): PASS, 0 CRITICAL, 0 HIGH, 0 MEDIUM, 1 non-blocking LOW (shared with Tier 1: covering all five `missing=missing` sites in `test_c1_publish_readback_faults`).
- Scoped R2 confirmation (Tier 1 research subagent, Model `pro`, fixed test delta only; F1 and F3 byte-identical): **No findings** — all 3 R1 findings (and Tier 2's shared LOW) resolved; zero new defects.

### Changes Made
- F1 `tools/dev/c1_inventory.py:329-418`: Added keyword `missing: str = "UNSAFE_PATH"` to `_named_file`, `_check_file`, and `_verify_at`; passed `missing="IO_FAILURE"` only from `publish_private`'s post-link readback (`:384`). Kept `errno.ELOOP` checked strictly before missing-name errors so symlinks stay `UNSAFE_PATH`, kept valid-file `PermissionError` as `IO_FAILURE`, and kept `verify_private` and pre-readback custody checks at default `UNSAFE_PATH`.
- F2 `tests/dev/test_c1_inventory.py:924-1104`: Added `test_c1_publish_readback_faults` (7 cases pinning all 5 `missing=missing` sites in `_verify_at` plus `open-eloop` and `valid-denied`) and `test_c1_process_kqueue_esrch_registration` (deterministic `EV_ERROR`/`ESRCH`, `ProcessLookupError`, and `EINVAL` cases asserting `maxevents`, bounded `timeout`, `SIGKILL`, `kqueue.close()`, `signal`-before-reap ordering on all 6 calls, and `wait()` status propagation including `SOURCE_MISMATCH`).
- F3 `docs/operations/C1_ARCHIVE_HOLD.md:9`: Clarified that the CLI checks the `SIGCHLD` disposition visible to the CLI (noting a parent's caught handler normally resets across `exec`) and qualified that group signaling occurs on timeout, overrun, nonzero exit, or unobserved exit status (skipped on a known-successful `waitid` exit).

### Findings
- R1 Tier 1 [MEDIUM] — `test_c1_process_kqueue_esrch_registration` did not assert signal-before-reap ordering on `SOURCE_MISMATCH` and `ProcessLookupError` calls. **Disposition: Fixed** (`assert_signal_before_reap()` now runs after all 6 calls; verified by `lookup-error-return` mutation probe and R2 confirm).
- R1 Tier 1 [LOW] / Tier 2 [LOW] — `test_c1_publish_readback_faults` did not individually pin `named-missing`, `open-error-missing`, and `restat-missing` (`after`). **Disposition: Fixed** (expanded to 7 cases covering all 5 `missing=missing` sites; verified by 5 mutation probes and R2 confirm).
- R1 Tier 1 [LOW] — Minor stub-assertion tightening (`maxevents`, `timeout`, `SIGKILL`, `close()`). **Disposition: Fixed** (asserted inline and confirmed in R2).
- R2 — **No findings.**

### Open Questions / Assumptions
- Shared Gemini model family between session implementer (Neon) and independent reviewers (`pro` / `Gemini Carbon (High)`) is recorded per `g2-agy-qcheck` policy.
- Same trusted-local, standalone Git (`--no-lazy-fetch`), exclusive mode-0700 directory, and Darwin-only runtime limits apply as in R4.

### Recommended Tests / Validation
- Stage F1–F4, run `git diff --cached --check`, base-pinned index secret scan against `37700d521f841693e420cc3416ab788293053f95`, commit, and run all four post-commit base-pinned security gates (`diff pull_request`, `diff push`, `full-tree pull_request`, `range` scan).

### Rollout Notes
- Push `feat/w1-s4a-c1-inventory` over SSH and open a PR against `main`. Stop before admin merge pending explicit owner authorization on the exact head SHA.
- Offline tool only; 59-member (25,657,354-byte) Track C1 archive and deletion hold remains active. Primary checkout, both fallback tags, and exact-SHA LOCAL-RC-1/P06-L evidence remain untouched.


## W1-S4b contract lock · 2026-12-24

The owner approved DREP `munbon2-backend-3B-W1-S4b-20261224-r1` (`§§0–10`) for `g2-agy-coding` through local commit, four base-pinned security gates, SSH push, and PR creation against `main` (stopping before merge). Base commit: `e29133f20f783ff76905d4fbca0046eb648e1d85` (PR #250 W1-S4a merge; SSH `refs/heads/main` and `origin/main` matched). Clean linked feature worktree: `/private/tmp/munbon2-backend-w1-s4b` on branch `feat/w1-s4b-backup-set-protocol`. Worktree `.codex/coding-log.current` already selects this log and remained unchanged. Primary checkout `/Users/subhajlimanond/dev/munbon2-backend` (`dab16304`, 147 status entries, August pointer) remained untouched.

Planning used active Antigravity Gemini Neon (Draft A & synthesis) plus a fresh read-only Draft B adversarial planner on `Gemini Carbon (High)` (`gemini-4-carbon-high`, shared Gemini model family recorded per `g2-agy-planning`). All 10 Draft B findings (`B1`–`B10`) were accepted into `R1`–`R8`, including removal of `iter_verified_member` (no streaming-before-verification), pre-pull first non-empty chunk + pre-commit `stream.finalize()`, `from None` redaction, context-managed `read_object` with bounded receipt recovery, NUL-delimited domain separation + `store_id` binding, strict UTC RFC3339 + distinct pair checks, and dynamic `urlunsplit` test canaries.

Candidate allowlist (`F1`–`F5`, zero dependency/lockfile changes, zero Track C1 or service changes):
- `F1` `tools/dev/w1_s4/__init__.py` (73 lines, sha256 `879ebb108cf73eb8f8a07fa3ef745d9cfe2f21413a2496fe5a75b515b12dc324`)
- `F2` `tools/dev/w1_s4/backup_set.py` (1,030 lines, sha256 `2164c336c94969863f573361c8fbbab5e62e6a51032e4b1cd58d68f425dc36be`)
- `F3` `tests/dev/test_w1_s4_backup_set.py` (1,636 lines, sha256 `1ae4bbcf49eb065c7be3de87b1a177df0394b2d56e2178400c69aaeff2c19aff`)
- `F4` `docs/operations/W1_S4B_BACKUP_SET_PROTOCOL.md` (60 lines, sha256 `bcd41325caa86aa868684bb58dc5728af6682dafb734787e750d8052f16646e0`)
- `F5` this Coding Log (append only)

### RED evidence

With `/Library/Frameworks/Python.framework/Versions/3.13/bin/python3` against the `NotImplementedError("W1-S4b stub")` scaffold and absent `F4`, all 8 selectors exited `1` with zero collection or import errors: `test_s4b_run_id_and_keys`, `test_s4b_capture_happy_path_and_trace`, `test_s4b_member_failure_and_retry`, `test_s4b_readback_integrity_and_substitution`, `test_s4b_concurrent_writers_and_lost_acks`, `test_s4b_read_pair_adversarial`, `test_s4b_redaction_and_metadata_validation` (`NotImplementedError: W1-S4b stub`), and `test_s4b_operations_doc_and_hygiene_contract` (`Missing protocol doc`).

### Implementation & verification matrix (Darwin only; Linux not runtime-qualified)

- Pre-R1 test-harness adjustments: gated the 2-thread `Barrier(2)` on `before_commit_barrier_key` (`munbon_dev`) so the winning thread proceeds past member 2; added `require_suppressed=False` in `_assert_no_canary` only for direct non-`except` validation raises (still enforcing `__cause__ is None` and `__context__ is None or __suppress_context__ is True`).
- Pre-R1 gates: Python 3.13.1 `8/8` focused selectors, `8/8` × 3, bare `pytest` `8/8`; Python 3.11.12 scratch venv `8/8` × 3; clean uncontended `tests/planning/ tests/dev/` `205/205` × 3 (an earlier run overlapped `npm ci`/Jest and hit one transient timeout in untouched `tests/dev/test_c1_inventory.py::test_c1_process_helper_timeout`); `npm --prefix infra/pm2 ci` (worktree-only, lockfile unchanged, 13 pre-existing dependency advisories retained unchanged) + `lint` and `verify` (10 suites / 99 tests × 3); `tests/security/` with default `SIGHUP` `1,461/1,461`; six `ops/` modules `844/845` under Python 3.13.1 + `1/1` `test_apply_bff_migration.py` under a private Python 3.11.12 scratch venv with pinned `asyncpg==0.29.0`, `sqlalchemy==2.0.23`, and `packages/water-planning-core/src` on `PYTHONPATH`; `campaign_ledger` byte-identical to `e29133f20f783ff76905d4fbca0046eb648e1d85` (`PASS campaign_ledger`).
- Post-R1 verification on final frozen `F1`–`F4`: Python 3.13.1 `9/9` × 3; bare `pytest` `9/9`; Python 3.11.12 private scratch venv `9/9` × 3 (venv removed on exit); clean uncontended `tests/planning/ tests/dev/` `206/206` × 3.

### Review (`g2-agy-qcheck` R1 & R2)

Both rounds used fresh read-only `research` subagents with zero write/network tools: Tier 1 (`g2-agy-check`, Model `pro`) and Tier 2 semantic review (Model `Gemini Carbon (High)` / `gemini-4-carbon-high`). Shared Gemini model family between the Gemini Neon implementer and both review tiers is recorded per `g2-agy-qcheck` policy.

- **R1:** Tier 1 reported `0 CRITICAL`, `0 HIGH`, `4 MEDIUM`, `4 LOW`; Tier 2 reported `0 CRITICAL`, `0 HIGH`, `4 MEDIUM`, `3 LOW` (zero findings from `_classify_blob` on `F1`–`F4`, `ruff` 0 errors, `mypy --strict` 0 errors on `F1`/`F2`). Accepted and batch-fixed:
  1. Guarded adapter property reads (`_read_store_id`, `_read_signer_identity`) wrapping `store.store_id`, `signer.algorithm`, and `signer.key_id` with `from None`.
  2. Added `len(collected) != stream.size_bytes` check in `_read_bounded_receipt`.
  3. Isolated capture vs. store exceptions (`stream_error`, `next(raw_iter)`, `stream.finalize()`, `signer.sign()`), finalized 0-byte capture streams before `EMPTY_MEMBER`, checked `len(first_chunk) > max_member_bytes` before `store.create_object`, and moved `_verify_pinned_object` outside `with capture.open_member(...)`.
  4. Hardened `key_mismatch_code=STORE_READ_FAILED`, `"api-key"`/`"access-key"` forbidden version markers, `type(database) is str`, and strict `type(...) is dict`/`list` in canonical JSON.
  5. Updated `F4` with exact `max_bytes` accumulator cap wording, `ReceiptVerifier` `(algorithm, key_id)` allowlist requirement, `pg_capture.py` non-empty plaintext verification, and unconditional `open_member.__exit__` child reaping on early abort.
  6. Added `test_s4b_r1_review_regressions`, `SyntheticCaptureProvider.assert_all_streams_closed()`, exact `ObjectStore` method allowlist, and expanded AST forbidden names.
- **R2 (scoped confirmation; 2-round cap honored, frozen `F1`–`F4` preserved):**
  - **Tier 2 (`Gemini Carbon (High)`): `PASS WITH LOW`** (`0 CRITICAL`, `0 HIGH`, `0 MEDIUM`, `2 LOW`). Confirmed all R1 findings fixed; noted non-blocking `LOW-R2-1` (optional trailing-chunk sentinel in streaming receipt cap sub-test `#4`) and `LOW-R2-2` (shared with Tier 1 below).
  - **Tier 1 (`pro`): `0 CRITICAL`, `0 HIGH`, `2 MEDIUM`, `3 LOW`.** Explicitly dispositioned as **non-blocking deferred follow-ups** for `W1-S4c` adapter integration (conforming adapters raise `CaptureError`/`StoreError`, never `BackupProtocolError`):
    - Deferred `MEDIUM`: isolating adversarial in-process `BackupProtocolError` subclasses raised directly by `capture.open_member`, chunk-0 pre-pull, or `ObjectStore` methods via a private internal sentinel exception (same as Tier 2 `LOW-R2-2`).
    - Deferred `LOW`: snapshotting `stream.size_bytes` once in `_read_bounded_receipt`; moving post-`create_object` `CreatedObject` field checks outside `with capture.open_member(...)`; minor `F3` precision tightenings (0-byte case closure/finalize assert, `access-key` case, `str` subclass test, descriptor check on `ObjectStore`, trailing-chunk sentinel in `#4`).
    - Also deferred from R1: `LOW-3` (`mypy` lambda inference annotations in `F3` only) and `T1-L4` (`_GENERATION_RE`/`_SOURCE_LABEL_RE` `".."` check, age secret-key prefix rejection in `_validate_recipient_or_key_id`).

### Boundary & rollout notes

- **Protocol verification only.** Synthetic tests in `F3` do **not** execute `pg_dump`/`pg_restore`, contact GCS, verify encryption/key custody, or prove database recoverability. `W1-S4c` (DB lab, GCS create-only/retention, KMS/signing, isolated restore) remains separate and requires its own DREP and owner authorizations.
- Track C1 archive and deletion hold (59 assets, `25,657,354` bytes pinned to `37700d521f841693e420cc3416ab788293053f95`), both fallback tags (`v0.9-dark-pm2-hardened`, `v0.9.1-dark-pm2-hardened`), exact-SHA `LOCAL-RC-1`/`P06-L` evidence, all 6 protected lockfiles, and the dirty primary checkout at `dab16304` remain untouched.
- Stop after push and PR creation; **no merge** is authorized here.


## W1-S4b follow-up polish (`fix/w1-s4b-r2-polish`) · 2026-12-24

PR #251 (`e70c0402c3395c47ae47d38ddf57ddcd532d128c`) merged to `main` at `30a6d25595877a5eb5115087c5becb664d21cfa1` (`2026-12-24T13:18:48Z`), and the user requested closing all remaining R1/R2 `MEDIUM` and `LOW` items. This follow-up PR runs from a clean linked feature worktree `/private/tmp/munbon2-backend-w1-s4b-polish` on branch `fix/w1-s4b-r2-polish` based on `30a6d25595877a5eb5115087c5becb664d21cfa1`. The merged `feat/w1-s4b-backup-set-protocol` worktree and local/remote branches were removed cleanly; `.codex/coding-log.current` stayed unchanged; primary checkout `/Users/subhajlimanond/dev/munbon2-backend` (`dab16304`, 147 status entries) remained untouched.

Modified files (only these 3 paths):
- `tools/dev/w1_s4/backup_set.py` (1,185 lines, sha256 `285759cbd888007e54c94c63af8410632aa7df18fc578f55c8f94d32d6fe317d`)
- `tests/dev/test_w1_s4_backup_set.py` (2,337 lines, sha256 `76f50e3a599b23d93cb197445b88030ea3e1ba14b35a0e7aaf0b4c9d26305575`)
- this Coding Log (append only)

### Changes & RED/GREEN verification (Darwin only; Linux not runtime-qualified)

- **RED:** Added `test_s4b_r2_polish_regressions` before editing `backup_set.py`; failed with expected behavioral RED (`AssertionError: RUN_CONFLICT != CAPTURE_FAILED`, exit `1`).
- **Implementation:** Closed every remaining R1/R2 `MEDIUM` and `LOW` item, plus all findings surfaced during polish R1/R2:
  1. Added private `_ProtocolAbort` sentinel so adapter-raised `BackupProtocolError` (and subclasses with arbitrary `args` or bogus `.code`) cannot spoof error codes or leak strings across `open_member`, `__enter__`, `__exit__`, chunk-0 pre-pull, `ObjectStore.create_object`/`read_object`, `stream.generation`, `created.generation`, or `MemberMetadata`.
  2. Converted `ObjectStore.store_id`, `ReceiptSigner.algorithm`/`key_id`, and `StoredObjectStream.key`/`generation`/`size_bytes` to read-only `@property` Protocol declarations, and matched `encode_canonical_json(obj: dict[str, Any]) -> bytes`.
  3. Replaced `with store.read_object(...)` in `_verify_pinned_object` and `_read_bounded_receipt` with explicit `cm.__enter__()` / `cm.__exit__(*exc_info_for_exit)` so truthy `__exit__` cannot swallow aborts, snapshotted `declared_size = stream.size_bytes` once, cleared `exc_info_for_exit` in `finally:`, preserved primary `body_error_code` over secondary `__exit__` errors, propagated `BaseException`, and passed a fresh traceback-free `(BackupProtocolError, marker, None)` marker at all 3 adapter `__exit__` sites.
  4. Enforced exact `type(metadata) is MemberMetadata`, `type(metadata.run_id) is str`, and `type(metadata.database) is str` in `_validate_member_metadata`, isolated `guarded_chunks()` errors via `stream_error_code`, checked `stream_error_code` / `finalize_completed` inside `try:` before `cm.__exit__`, moved `_validate_created_object` outside `open_member.__exit__`, and isolated receipt `store.create_object` in `capture_pair`.
  5. Hardened `".."` rejection in `generation` and `source_label`, case-insensitive `AGE-SECRET-KEY-` rejection in `_validate_recipient_or_key_id`, trailing `"\n"` / `str`-subclass / `read_pair` `store_id` checks, non-vacuous `FlippingSizeStream`, `RaisingCreatedObject`, `SwallowingReadStore` (asserting `failing_events == [(expected_fail_key, BackupProtocolError, None)]`), `SpoofGenStream`, `EvilMetadata`, `DirectOpenRaiseCapture`, `CleanupReraiseCapture`, `SwallowingExitCapture`, early-return `seen_exit_types`, secondary `RUN_CONFLICT` precedence, and `BaseException` propagation.
- **Verification on exact final bytes:**
  - `ruff check --no-cache` (`__init__.py`, `backup_set.py`, `test_w1_s4_backup_set.py`): `All checks passed!`
  - `mypy --explicit-package-bases --strict --python-version 3.11 --no-incremental --cache-dir=/dev/null`: `Success: no issues found in 3 source files`
  - Python 3.13.1 `tests/dev/test_w1_s4_backup_set.py`: `10/10` × 3; bare `pytest`: `10/10`
  - Python 3.11.12 (private scratch venv, auto-removed): `10/10` × 3
  - Clean uncontended `tests/planning/ tests/dev/` (Python 3.13.1): `207/207` × 3 (one earlier run had the known `0.5s` timing flake in untouched `tests/dev/test_c1_inventory.py::test_c1_process_helper_timeout`)
  - Pre-R2 unchanged-surface checks in this worktree: `infra/pm2` `npm ci` (lockfile unchanged; 13 pre-existing advisories) + `lint` & `verify` (`10 suites / 99 tests` × 3); `tests/security/` (default `SIGHUP`) `1,461/1,461`; `PASS campaign_ledger` (byte-identical to `30a6d25595877a5eb5115087c5becb664d21cfa1`).

### Review (`g2-agy-qcheck` Polish R1, R2 & R3)

All rounds used fresh read-only `research` subagents: Tier 1 (`g2-agy-check`, Model `pro`) and Tier 2 semantic review (Model `Gemini Carbon (High)` / `gemini-4-carbon-high`). Shared Gemini model family with Neon implementer recorded per `g2-agy-qcheck`.

- **Polish R1:** Tier 1 reported 2 `HIGH`, 2 `MEDIUM`, 2 `LOW`; Tier 2 reported 1 `HIGH` (truthy `read_object.__exit__`), 3 `MEDIUM`, 2 `LOW`. All accepted and batch-fixed in one pass.
- **Polish R2:** Both tiers confirmed all 6 R1 fix groups resolved (`0 CRITICAL`, `0 HIGH`); surfaced one shared item (Tier 1 `MEDIUM` / Tier 2 `LOW`: `_verify_pinned_object` and `_read_bounded_receipt` passing private `_ProtocolAbort` + live traceback instead of a fresh traceback-free `BackupProtocolError` marker to `cm.__exit__`) plus Tier 1 `LOW` (`SwallowingReadStore` assertions). Fixed via 2-site production edit + tightened `SwallowingReadStore` assertions.
- **Polish R3 (scoped confirmation):**
  - **Tier 1 (`pro`): `PASS / NO FINDINGS`**
  - **Tier 2 (`Gemini Carbon (High)`): `PASS — NO FINDINGS`**

### Boundary

- **Protocol verification only.** No `pg_dump`/`pg_restore`, GCS/cloud calls, KMS/encryption keys, DB access, Parquet export, deployment, or Track C1 upload/deletion. Track C1 hold (59 assets), 6 protected lockfiles, both fallback tags, exact-SHA `LOCAL-RC-1`/`P06-L` evidence, and dirty primary checkout (`dab16304`) remain untouched.
- Stop after SSH push and opening the polish PR against `main` (**no merge** authorized).

## W1-S4c-1 offline & disposable-container backup/restore adapters · 2026-12-25

- **DREP:** `munbon2-backend-3B-W1-S4c1-20261224-r1` (approved Options 1 & 2: clean worktree through local commit, 4 base-pinned security gates, SSH push, and open PR against `main`; **no merge** authorized).
- **Base / Worktree:** Clean linked worktree `/private/tmp/munbon2-backend-w1-s4c1` on branch `feat/w1-s4c1-offline-backup-restore` from `origin/main` = `cf2deb52e770f639b918e917074402430f167bbb` (PR #252 merge). Primary dirty checkout (`dab16304`), its `.codex/coding-log.current`, and frozen `tools/dev/w1_s4/backup_set.py` remain untouched.
- **Planning (Draft A + Draft B):** Draft A by Gemini Neon (High); independent Draft B by fresh read-only `research` subagent `Gemini Carbon (High)` (`gemini-4-carbon-high`, conversation `a9770a73-16bb-4a80-9b59-af3147656fec`, shared Gemini family noted). All 12 challenges (`C1`–`C12`) accepted and synthesized into the DREP.
- **Scope (`F1`–`F10`, zero third-party Python deps, Python 3.11+ stdlib):**
  - `tools/dev/w1_s4/crypto.py` (`F1`), `tools/dev/w1_s4/pg_capture.py` (`F2`), `tools/dev/w1_s4/gcs_store.py` (`F3`), `tools/dev/w1_s4/pg_restore_check.py` (`F4`), `tools/dev/w1_s4/backup_job.py` (`F5`), additive exports in `tools/dev/w1_s4/__init__.py` (`F6`).
  - `tests/dev/test_w1_s4c_adapters.py` (`F7`, hermetic offline + loopback `FakeGcsServer` + real `gpg 2.4.8` & `openssl 3.6.3`), `tests/dev/test_w1_s4c_disposable_lab.py` (`F8`, `W1_S4C_RUN_DOCKER_LAB=1` air-gapped `--network none` `timescale/timescaledb-ha@sha256:3a447f43...` PG 15 drill), `docs/operations/W1_S4C1_OFFLINE_BACKUP_RESTORE.md` (`F9`), and this log entry (`F10`).
- **TDD RED:** Scaffolded importable stubs `F1`–`F6` + authored `F7`–`F8`. `F7` failed `11 failed, 1 passed` (`NotImplementedError` / missing runbook; `test_t10` passed on stubs). `F8` failed on `sensor_data` seeding (`timescaledb` pre-installed in `template1`), fixed via `CREATE EXTENSION IF NOT EXISTS` and `TEMPLATE template0` for empty restore targets.
- **Verification on exact final bytes (post-R1 batch fix):**
  - `ruff check --no-cache tools/dev/w1_s4/ tests/dev/test_w1_s4c_adapters.py tests/dev/test_w1_s4c_disposable_lab.py`: `All checks passed!`
  - `mypy --explicit-package-bases --strict --python-version 3.11 --no-incremental --cache-dir=/dev/null`: `Success: no issues found in 9 source files`
  - Python `3.13.1`: offline (`test_w1_s4_backup_set.py` + `test_w1_s4c_adapters.py`) `27/27` × 3 PASSED; Docker lab (`W1_S4C_RUN_DOCKER_LAB=1`) `1/1` × 3 PASSED (`0 skipped`).
  - Python `3.11.12` (private scratch venv, auto-removed): offline `27/27` × 3 PASSED; Docker lab `1/1` × 3 PASSED (`0 skipped`).
  - Uncontended `tests/planning/ tests/dev/` (Python `3.13.1`): `223 passed, 1 skipped (env-gated F8)`, with the known transient `0.5s` shell-spawn deadline flake in untouched `tests/dev/test_c1_inventory.py::test_c1_process_helper_timeout` (rerun of `test_c1_inventory.py` passed `72/72` cleanly).
  - Unchanged-surface checks in this worktree (unchanged files verified empty diff): `infra/pm2` `npm ci` (`package-lock.json` unchanged) + `lint` & `verify` (`10 suites / 99 tests` × 3); `tests/security/` (default `SIGHUP`) `1,461/1,461`; `PASS campaign_ledger`.
- **Review (`g2-agy-qcheck` R1 & R2 Confirm):**
  - All rounds used fresh read-only `research` subagents: Tier 1 (`pro`) and Tier 2 (`Gemini Carbon (High)` / `gemini-4-carbon-high`, shared Gemini model family with Neon implementer recorded per `g2-agy-qcheck`).
  - **R1:** Tier 1 (`67e6bda4`) reported 4 `HIGH`, 9 `MEDIUM`, 2 `LOW` (including 5 real `scan_tracked_secrets._classify_blob` `blocked` findings); Tier 2 (`e32e80aa`) reported 0 `CRITICAL`, 5 `HIGH`, 6 `MEDIUM`, 1 `LOW`. All accepted and batch-fixed in one pass (`_PG_PW_ENV` / `_POSTGRES_PW_ENV` / `_SQL_ENC_PW` / `StaticTokenProvider.bearer_value`, GCS `308` missing `Range` fail-closed + full `5xx` `AmbiguousWriteError`, single-read recipient pubkey + `dir_fd` keyring/staging pinning + `isinstance(src, Path)`, cipher pinning & `--status-fd` overflow & strict single-session `\n` parser, `pg_capture` `gpg_in` busy-spin fix + pipe-close-before-wait + `TimeoutExpired` catch + single-use DB ordering, invalid `run_id` staging leak fix, `STAGING_FAILED` propagation via `last_staging_error`, `verification_queries` & `table_count >= 1` checks, `pg_available_extension_versions` exact match, `terminate_and_reap` inside `open_decrypt_context`, strict `backup_job.py` JSON config validation/allowlists, unconditional `T13(a)`, runbook `-I` fix, and R2 regression tests incl. `_classify_blob` `TOTAL=0`).
  - **R2 Confirm (scoped to `/private/tmp/munbon-s4c1-r1-to-r2.diff`, 2,685 lines):**
    - **Tier 1 (`pro`, `30a41266`): `PASS`** (`0 CRITICAL`, `0 HIGH`, `0 MEDIUM`, `TOTAL=0` secret-scan findings; 6 non-blocking `LOW` residual notes: `float()` `OverflowError` on >308-digit JSON ints, 0-byte `pubring.gpg` check, `os.rmdir` fallback, `DECRYPTION_KEY` ordering, duplicate JSON keys in `backup_job`, and direct unit coverage notes).
    - **Tier 2 (`Gemini Carbon (High)`, `1b9b5b02`): `PASS`** (`0 CRITICAL`, `0 HIGH`, `0 MEDIUM`; 2 non-blocking `LOW` test-isolation notes: `3.4.30` superstring fixture in `sub_bin`, co-failing fields in `bad_bool`/`bad_comp`).
- **Boundary:** **Offline / disposable-container verification only.** Does **not** certify live GCP/GCS durability, CMEK, retention policies, IAM/WIF, production database recoverability, scheduling, alerting, or production RPO/RTO (`W1-S4c-2`). All 59 Track C1 archive-hold assets, 6 protected lockfiles, both fallback tags, exact-SHA `LOCAL-RC-1`/`P06-L` evidence, and dirty primary checkout (`dab16304`) remain untouched.


## W1-S4c-2 Implementation, Live Non-Prod GCS Qualification & Review (2026-12-25)

- **DREP & Planning:** `munbon2-backend-3B-W1-S4c2-20261225-r1` (`g2-agy-planning`, Neon High Draft A + independent read-only `Gemini Carbon (High)` Draft B `0de62ea4-2d55-491e-9920-46750d68119e`, shared Gemini family noted). All 13 challenges (`C1`–`C13`: 5 `HIGH`, 4 `MEDIUM`, 4 `LOW`) accepted and synthesized. Owner approved defaults `1A + 2A + 3A` and DREP execution through local commit + 4 base-pinned security gates (stopping before push/PR/merge).
- **Provisioned Non-Prod GCP/GCS Foundation (owner-authorized):** Project `munbon-backups-nonprod` (`29216315896`, `asia-southeast1`), APIs `storage.googleapis.com` / `cloudkms.googleapis.com` / `iam.googleapis.com` / `iamcredentials.googleapis.com`, Cloud KMS CMEK `projects/munbon-backups-nonprod/locations/asia-southeast1/keyRings/munbon-backups-kr/cryptoKeys/gcs-backups-cmek` (GCS service agent authorized), GCS bucket `gs://munbon-backups-nonprod-db-29216315896` (`STANDARD`, UBLA, PAP `enforced`, CMEK default key, unlocked `2592000s` / 30d retention, **no Bucket Lock**, 7d soft delete), separate writer SA `munbon-backup-writer@munbon-backups-nonprod.iam.gserviceaccount.com` (`objectCreator` + `objectViewer` only, no delete/overwrite) and verifier SA `munbon-backup-verifier@munbon-backups-nonprod.iam.gserviceaccount.com` (`objectViewer` only), with `<operator-principal>` granted `roles/iam.serviceAccountTokenCreator` on both SAs (zero static JSON keys).
- **Scope (`F1`–`F11`, Python 3.11+ stdlib, zero third-party deps; `backup_set.py` & `test_w1_s4_backup_set.py` & `W1_S4C1_OFFLINE_BACKUP_RESTORE.md` frozen/untouched):**
  - `tools/dev/w1_s4/gcp_auth.py` (`F1`): `GceMetadataTokenProvider` (pinned `169.254.169.254` + opt-in loopback, `Metadata-Flavor: Google` request/response, `Accept-Encoding: identity`, strict JSON, lock-guarded monotonic cache) and `GcloudImpersonatedTokenProvider` (`gcloud auth print-access-token --impersonate-service-account=... --lifetime=...s --quiet`, allowlisted env, validated `gcloud_bin`, lock-guarded cache, redacted `StoreError` with `from None`).
  - `tools/dev/w1_s4/gcs_store.py` (`F2`): `GcsObjectGovernance`, `expected_kms_key_prefix` (`&kmsKeyName=` on init + `{prefix}/cryptoKeyVersions/[1-9][0-9]*` check), `require_object_retention` & `min_retention_seconds` (0..9 fractional-digit RFC 3339 + whole-second truncation math), `inspect_object_metadata`, pre-media pinned `read_object`, `_put_finalize` `StoreError` on governance failure & `Accept-Encoding: identity`, bounded digit regexes (`1..20` size/range, `1..128` generation), strict URL/port/ASCII-bearer checks.
  - `tools/dev/w1_s4/backup_job.py` (`F3`): strict XOR legacy env indirection vs `gcs.auth` (`env` / `gce_metadata` / `gcloud_impersonation`, no `gcloud_bin` in JSON), governance config fields, duplicate JSON key & `NaN`/`Infinity` & `OverflowError` hardening.
  - `tools/dev/w1_s4/crypto.py` (`F4`), `pg_capture.py` (`F5`), `pg_restore_check.py` (`F6`), `__init__.py` (`F7`): PR `#253` `LOW` hardening (`DECRYPTION_KEY` strictly pre-`BEGIN_DECRYPTION`, strict recovery keyring kind & `min_bytes=0` only for `pubring.gpg`/`trustdb.gpg`, `OverflowError` guard, `dir_fd` child unlink + `samestat` + `os.rmdir` without `shutil.rmtree`, `timeout_seconds` validation & `timeout_f` parity, additive `__all__`).
  - `tests/dev/test_w1_s4c_adapters.py` (`F8`), `tests/dev/test_w1_s4c2_live_gcs_lab.py` (`F9`), `docs/operations/W1_S4C2_LIVE_GCS_QUALIFICATION.md` (`F10`), and this log entry (`F11`).
- **TDD RED:** Observed 7/7 targeted RED failures before implementation (`NotImplementedError` on `gcp_auth` stubs, missing `GcsObjectGovernance` / `GcsStoreConfig` governance kwargs, `INVALID_CONFIG` on `gcs.auth`, uncaught `OverflowError` on `10**400`, missing `W1_S4C2_LIVE_GCS_QUALIFICATION.md`).
- **Review (`g2-agy-qcheck` R1 & R2 Confirm — fresh read-only subagents, shared Gemini family noted):**
  - **R1 Discovery:** Tier 1 (`pro`, `136a9bd7`) `PASS` (`0 CRITICAL`, `0 HIGH`, `5 MEDIUM`, `7 LOW`); Tier 2 (`Gemini Carbon (High)`, `aec971a7`) `FAIL` (`0 CRITICAL`, `1 HIGH`, `2 MEDIUM`, `1 LOW`). All accepted and batch-fixed in one pass (non-ASCII `>= 0x7F` bearer/`Location` validation preventing `UnicodeEncodeError` leak, `expires_in` `OverflowError`, 20-digit uint / 128-digit generation regex caps, pre-`urlsplit` control-char & `1..65535` port checks, `_put_finalize` `Accept-Encoding`/`Content-Encoding`, `read_object` chunked `size_bytes` fallback, `_build_store` constructor guard, `timeout_f` parity, `_validate_gcloud_bin` space support, `gcs.auth.mode == "env"`, monotonic refresh + `GOOGLE_APPLICATION_CREDENTIALS` passthrough, full keyring matrix + `dir_fd` symlink-swap test, 15-file scanner check + `.lower()` email guard, tightened live `403`/`match=`/PostGIS/TimescaleDB/CLI assertions, runbook simulated-hook wording).
  - **R2 Confirm (scoped to `/private/tmp/munbon-s4c2-r1-to-r2.diff`, 893 lines):** Tier 2 (`Gemini Carbon (High)`, `b4c98808`) **`PASS`** (`0 CRITICAL`, `0 HIGH`, `0 MEDIUM`, 1 non-blocking `LOW` note on unmatched IPv6 `[`); Tier 1 (`pro`, `fafd033a`) verified all production fixes (`0 CRITICAL`, `0 HIGH`) and flagged 1 test-only `MEDIUM` (pre-computing booleans before `assert` in `test_w1_s4c2_live_gcs_lab.py` so pytest never prints live bearers/passwords on failure) + 3 test-only `LOW` nits — applied strictly in `F8`/`F9` with zero production-file byte changes.
- **Final Verification (exact final candidate bytes):**
  - `ruff check --no-cache`: `All checks passed!` (`0` errors)
  - `mypy --explicit-package-bases --strict --python-version 3.11 --no-incremental --cache-dir=/dev/null`: `Success: no issues found in 11 source files`
  - Python `3.13.1`: offline (`test_w1_s4_backup_set.py` + `test_w1_s4c_adapters.py`) `33/33` × 3 PASSED (incl. 15-file `_classify_blob` `TOTAL=0`); offline PG 15 Docker lab (`W1_S4C_RUN_DOCKER_LAB=1`) `1/1` PASSED (`0 skipped`); live non-prod GCS + PG 15 Docker qualification (`W1_S4C2_RUN_LIVE_GCS_LAB=1` against `gs://munbon-backups-nonprod-db-29216315896`) **`1/1` × 3 PASSED** (`43.52s`, `43.25s`, `38.92s`, `0 skipped`).
  - Python `3.11.12` (auto-cleaned private scratch venv): offline `33/33` × 3 PASSED; offline PG 15 Docker lab `1/1` PASSED (`0 skipped`).
  - Unchanged-surface regression gates: `tests/planning/ tests/dev/` (`230 passed, 2 env-gated skipped`), `infra/pm2` (`npm ci`, lockfile unchanged, `lint` + `verify` `10 suites / 99 tests` × 3), `tests/security/` (default `SIGHUP`) `1,461/1,461`, `PASS campaign_ledger`.
- **Boundary:** **Non-production live GCS + disposable PG 15 qualification only.** Does **not** certify production DB recoverability, production RPO/RTO, Wave 2 GCE hosting, live backup scheduling, or external alerting (`2A` targets documented only; live cron/alerts remain OFF). Dirty primary checkout (`dab16304`), 59 Track C1 assets, 6 protected lockfiles, both fallback tags, and exact-SHA `LOCAL-RC-1`/`P06-L` evidence remain untouched.

## Implementation & Review (2026-12-26 +0700) - W1-S4d sanitized daily water-level Parquet export

- **DREP & Planning:** `munbon2-backend-3B-W1-S4d-20261226-r1` (`W1-S4d-DREP.md`, base `origin/main` = `78841305faaa71f36f05e4785f5ec7098649dc89`, worktree `/private/tmp/munbon2-backend-w1-s4d`, branch `feat/w1-s4d-sanitized-parquet-export`). Primary Draft A (`Gemini Neon (High)`) + independent Draft B adversarial review (`Gemini Carbon (High)`, `d39d009f`, shared Gemini model family) — 17/17 findings (`4 CRITICAL`, `8 HIGH`, `4 MEDIUM`, `1 LOW`) accepted and integrated. `.codex/coding-log.current` unchanged.
- **Files Changed (`F1`–`F6` only; all frozen `w1_s4` modules untouched):**
  - `tools/dev/w1_s4/parquet_io.py` (`F1`): zero-dependency deterministic Apache Parquet v1 writer & fail-closed Thrift Compact binary inspector (`PAR1`, `FileMetaData` v1, 6 `REQUIRED` columns, `ConvertedType.DATE` + `LogicalType.DATE`, `RLE` def/rep level encodings, `created_by="munbon-w1-s4d/1"`, 5 sorted allowlisted `key_value_metadata` keys, zero `Statistics`/`file_path`/`crc`, zero `-0.0`, negative `stddev` rejected, canonical varint/list/field-delta/window-bound/round-trip verification).
  - `tools/dev/w1_s4/export_daily.py` (`F2`): exact `Decimal` (`prec=50`, `ROUND_HALF_EVEN` `0.01`, `-0.00 -> 0.00`) aggregation, small-group & dominance suppression (`min_distinct_sensors=5`, `min_readings=10`, `max_single_sensor_share_bps=3500`, ceiling `4000`), strictly disjoint completed UTC days + create-only `day_claims/{YYYY-MM-DD}.json`, two-step `pg_catalog` `REPEATABLE READ READ ONLY` `PgExportSource` (`c.relkind IN ('r','p')`, `LIMIT`, strict `_DBNAME_RE` + host/user libpq guard, `SET LOCAL TIME ZONE 'UTC'`, `level_cm::text`), `validate_export_store_id` isolation, signer pre-flight + claim-first `publish_export` with Ed25519 receipts (`<= 65,536` B even at 366 max-width days), `read_and_verify_export`, `verify_offline_parquet_file`, atomic `publish_offline_export_dir` with rollback unlink, and redacted CLI `main`.
  - `tools/dev/w1_s4/__init__.py` (`F3`): additive imports & `__all__` only (`+90/-0` lines).
  - `tests/dev/test_w1_s4d_export_daily.py` (`F4a`, `T1`–`T7`, `T10`), `tests/dev/test_w1_s4d_disposable_lab.py` (`F4b`, `T8`, `W1_S4D_RUN_DOCKER_LAB=1`), `tests/dev/test_w1_s4d_pyarrow_interop.py` (`F4c`, `T9`, `W1_S4D_VERIFY_PYARROW=1`), `docs/operations/W1_S4D_SANITIZED_EXPORT.md` (`F5`), and this log entry (`F6`).
- **TDD RED:** Observed `8 failed in 0.90s` against stubs (`NotImplementedError` / missing runbook; fixed `token_provider=` kwarg on `GcsObjectStore` in test helpers).
- **Review (`g2-agy-qcheck` R1 & R2 Confirm — fresh read-only subagents, shared Gemini family noted):**
  - **R1 Discovery:** Tier 1 (`pro`, `86aab4a5`) `FAIL` (`0 CRITICAL`, `1 HIGH`, `6 MEDIUM`, `6 LOW`); Tier 2 (`Gemini Carbon (High)`, `7593385c`) `FAIL` (`0 CRITICAL`, `3 HIGH`, `1 MEDIUM`, `1 LOW`). All accepted findings batch-fixed in one pass (`_DBNAME_RE`/host/user libpq URI bypass guard, signer pre-flight + release-key probe + claim-first `publish_export` ordering + `AmbiguousWriteError` claim recovery + `CreatedObject` validation, two-step `pg_catalog` check with `c.relkind IN ('r','p')` + `LIMIT` + `stdin` close + `split("\n")`, canonical Thrift varint/list/field-delta/sorted-kv/window-bound/negative-stddev/round-trip checks, dead method removed, unconditional `validate_export_store_id` + `date.fromisoformat` + `rc >= sc` + `_GENERATION_RE` + `verifier.verify` guard in `_parse_and_authenticate_receipt`, `Decimal` bounds & `InvalidOperation` guard, `_validate_sensor_id` strip + C1 control rejection, `canary_candidates` incl. NULL rows, `too_large_code` parameterization, `publish_offline_export_dir` pre-check + rollback unlink, CLI pre-query validation + strict `_ISO_DATE_RE` + absolute key paths, `T4`/`T6`/`T7`/`T8` assertions & runbook receipt-origin note).
  - **R2 Confirm (scoped):** Tier 1 (`pro`, `8ceca239`) **`PASS`** (`0 CRITICAL`, `0 HIGH`, `0 MEDIUM`, 4 non-blocking `LOW` notes: receipt negative stddev / `>= 2^63`, host/user C1 controls, CLI `_build_source` before `_build_policy`, minor edge test cases); Tier 2 (`Gemini Carbon (High)`, `b2482536`) **`PASS`** (no findings).
- **Final Verification (exact final candidate bytes):**
  - `ruff check --no-cache`: `All checks passed!` (`0` errors)
  - `mypy --explicit-package-bases --strict --python-version 3.11 --no-incremental --cache-dir=/dev/null tools/dev/w1_s4/`: `Success: no issues found in 10 source files`
  - Python `3.13.1`: `tests/dev/test_w1_s4d_export_daily.py` `8/8` × 3 PASSED (`3.24s`/`3.17s`/`3.19s`, `0 skipped`, incl. `T10` `_classify_blob` `TOTAL=0`); `W1_S4D_RUN_DOCKER_LAB=1 tests/dev/test_w1_s4d_disposable_lab.py` `1/1` × 3 PASSED (`8.05s`/`4.88s`/`7.32s`, `0 skipped`).
  - Python `3.11.12` (auto-cleaned private scratch venv): offline `8/8` × 3 PASSED (`3.21s`/`3.13s`/`3.12s`, `0 skipped`); PG 15 Docker lab `1/1` PASSED (`7.44s`, `0 skipped`).
  - Unchanged-surface regression gates: pre-R1 `infra/pm2` (`npm ci`, lockfile unchanged, `lint` + `verify` `10 suites / 99 tests` × 3) & `tests/security/` (default `SIGHUP`) `1,461/1,461` passed; post-R1 `tests/planning/ tests/dev/` (`238 passed, 4 env-gated skipped`, `110.04s`) & `PASS campaign_ledger`.
  - Docker leak check: `0` lingering `munbon-w1s4*` containers.
- **Boundary:** **Offline/hermetic + disposable PG 15 lab qualification only.** Does **not** certify live GCP/GCS export buckets, production DB schemas/units/queries, live `pyarrow`/Google Colab runtime interoperability (`W1_S4D_VERIFY_PYARROW=1` unexecuted locally because `pyarrow` is absent), scheduling, or alerting (`W1-S4d-2` separate gate). Dirty primary checkout (`dab16304`), frozen `w1_s4` modules, 59 Track C1 assets, 6 protected lockfiles, both fallback tags, and exact-SHA `LOCAL-RC-1`/`P06-L` evidence remain untouched.
