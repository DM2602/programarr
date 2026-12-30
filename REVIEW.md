# Programarr codebase review

## 1. Summary

The [original audit](https://github.com/DM2602/programarr/commit/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03) on 2026-12-29 identified 22 findings, including five carried forward from the previous review.
By [6f7ce59 on main](https://github.com/DM2602/programarr/commit/6f7ce59d9602f4cad9c45700fe1f65c84a5d9bfe), 21 were fixed, including all three High findings involving artwork loss and destructive mirror updates.
**SEC-08** ([#53](https://github.com/DM2602/programarr/issues/53)) is the only remaining finding. The dependency audit reported the Pillow advisory under a temporary exception, and a search of application code found no direct use of ImageMath.
This follow-up reconciles the original findings against merged changes, tracked issues and test results.

| Findings | Critical | High | Medium | Low | Nit | Total |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| At `ae72f84` | 0 | 3 | 9 | 6 | 4 | **22** |
| Fixed by `6f7ce59` | 0 | 3 | 9 | 5 | 4 | **21** |
| Remaining at `6f7ce59` | 0 | 0 | 0 | 1 | 0 | **1** |

### Follow-up verification

The 20 linked issues cover all 22 findings. Nineteen issues closed as completed. The finding entries below retain the original evidence, confidence, source locations and proposed fixes. Each entry links to its issue and identifies the fixing PR or its open status.

| Merged PR | Findings | Change verified |
| --- | --- | --- |
| [#40](https://github.com/DM2602/programarr/pull/40) | BUG-09, BUG-10 | Retire stale set reviews and preserve pending season changes. |
| [#41](https://github.com/DM2602/programarr/pull/41) | BUG-11, BUG-13 | Reject empty cron terms and keep unchanged schedules. |
| [#65](https://github.com/DM2602/programarr/pull/65) | BUG-06 | Protect mirror members when Plex identifiers disappear. |
| [#66](https://github.com/DM2602/programarr/pull/66) | BUG-04, BUG-05, BUG-07 | Protect replacement artwork and keep originals and backups separate across editions. |
| [#67](https://github.com/DM2602/programarr/pull/67) | BUG-08 | Apply shared exclusions to Plex library sources. |
| [#68](https://github.com/DM2602/programarr/pull/68) | BUG-12 | Serialize flow saves and preserve newer edits. |
| [#69](https://github.com/DM2602/programarr/pull/69) | PERF-01, PERF-02 | Index frequent lookups and bound detail queries to one page. |
| [#70](https://github.com/DM2602/programarr/pull/70) | TEST-01, CI-03, CLEAN-04 | Separate platform-specific tests, check schema drift and clean up temporary directories. |
| [#71](https://github.com/DM2602/programarr/pull/71) | CLEAN-01, CLEAN-02, CLEAN-03 | Share TMDB client logic, narrow warning filters and remove unused imports. |
| [#72](https://github.com/DM2602/programarr/pull/72) | PERF-03, SEC-09, CI-01 | Move folder scans off the event loop, default proxy trust to loopback and run security checks and linting in CI. |

I checked issue dispositions against the merged history with `git log` and inspected the affected code and regression tests with `git show` and `git diff`.
The [tested PR head](https://github.com/DM2602/programarr/actions/runs/52857109519) at `98ab6ea` and `main` at `6f7ce59` have identical files. All 651 Linux Python tests passed, along with the web and security jobs. The 81-step browser run at `98ab6ea` included the delayed-save regression.
The [security job on main](https://github.com/DM2602/programarr/actions/runs/52857721757) reported the advisory as ignored under the [version-specific exception](https://github.com/DM2602/programarr/blob/6f7ce59d9602f4cad9c45700fe1f65c84a5d9bfe/.github/security/pip-audit-exceptions.json) through 2027-02-01. The [Pillow pin](https://github.com/DM2602/programarr/blob/6f7ce59d9602f4cad9c45700fe1f65c84a5d9bfe/requirements.txt#L6) remains `13.0.0`. The exception allows CI to pass while #53 stays open.

### Reconciliation with the previous report

| Earlier IDs | Disposition at the original audit (ae72f84) |
| --- | --- |
| SEC-01, SEC-03 | Closed by [#26](https://github.com/DM2602/programarr/pull/26). Rechecked service settings, credential handling and external link restrictions. |
| SEC-02, SEC-05 | Closed by [#27](https://github.com/DM2602/programarr/pull/27). Login limits and response headers are present. See SEC-09 for the separate proxy configuration concern. |
| SEC-04, SEC-06 | Closed by [#29](https://github.com/DM2602/programarr/pull/29). Rechecked origin restrictions, image fetching, webhook header support and throttling. Plex still needs the documented URL token. |
| BUG-01, BUG-02, BUG-03, SEC-07, CI-02 | Closed by [#25](https://github.com/DM2602/programarr/pull/25). Rechecked node lookup, upstream error handling, address fallback, file safeguards and image pins. See TEST-01 for the portability of the new tests. |
| PERF-01, PERF-02, CLEAN-01, CLEAN-02 | Open at the audit. Subsequently fixed in #69 and #71. |
| CI-01 | Partially fixed in #25. The remaining checks landed in #72. |

### Original audit checks and results

The pre-merge checkout `6a2c10d` and squash merge `ae72f84` have the same Git tree (`f2114be`).
I checked that identity with `git rev-parse` and compared the branches with `git diff`. The review used a separate worktree, temporary databases and the repository's fake services.
Paths for throwaway outputs and temporary test directories are omitted from the commands below.

| Check | Observed result |
| --- | --- |
| `uv venv --python 3.13` and `uv pip install -r requirements-dev.txt` in an isolated environment | Python 3.13.14 on Windows. The second environment used Python 3.12.16 with the same direct pins. |
| `python -m pytest -q --tb=short` on 3.13 | **488 passed, 10 failed**, one warning. All failures are in TEST-01. GitHub's Linux Python and web checks passed on #25. |
| `python -m pytest -q -W default::DeprecationWarning --tb=short` on 3.12 | **488 passed, same 10 failures**, three warnings. See CLEAN-02. |
| `npm --prefix frontend ci --no-audit --no-fund`, `npm --prefix frontend run check` and `npm --prefix frontend run build` | All passed with Node 26.14.0 and npm 11.21.3. The project CI uses Node 22. |
| `python tests/e2e/run_e2e.py` with headless Chrome and the built frontend | **76 steps passed**, including links across 100 pages and phone layouts. |
| `python -m app.openapi` and `openapi-typescript frontend/openapi.json --default-non-nullable false` using the local binary | Fresh schema matched the committed JSON. Generated declarations matched `frontend/src/api/schema.d.ts` ignoring line endings. Both comparisons used scratch files. |
| `ruff check app tests --select F,E9` with Ruff 0.17.8 | Four reports. Two genuine unused imports (CLEAN-03). Both F811 reports at `tests/test_poster_links.py:60` and `tests/test_poster_links.py:78` refer to the imported pytest fixture `client`. Both tests ran. |
| `tsc -p frontend --noEmit --noUnusedLocals --noUnusedParameters` | No diagnostics. |
| `npm --prefix frontend audit --omit=dev --audit-level=high` and `npm --prefix frontend audit --json` | Zero reported advisories for both production and full dependency sets. |
| `pip-audit --disable-pip --no-deps -r requirements-dev.txt`, then `uv pip freeze` and the same scan on the resolved list | The first pass covered only three dev pins. The second checked all 39 installed packages, with one advisory and no skipped packages. Used pip-audit 2.10.1. See SEC-08. |
| `git fetch origin --tags`, `gitleaks git --log-opts="--all --full-history" --redact=100` and `git log --all -p --full-history --no-color` piped into `gitleaks stdin --redact=100` | Gitleaks 8.30.1 flagged nothing. The Git scanner reported 45 commits. The second pass included patch output across all local refs, with 47 commits reachable including merges. |
| Focused reproduction tests | Nine temporary pytest probes exercised the cases below using the local fixtures. A separate Playwright check delayed a simulated editor save. Probe files, logs, generated schema and screenshots are excluded from this PR. |
| Report verification | Checked finding IDs, severity counts, required fields, source paths and line ranges against the reviewed tree. `git diff --check` passed. `gitleaks dir --redact=100 REVIEW.md` flagged nothing. |
| Static review | Read the README, six guides, runtime and deployment configuration, workflows and existing report. Used `git grep`, a Python AST inventory and focused source reads to follow request, job, database, file and output paths. The test inventory found no obvious assertion-free `test_*` functions. |

Treat **any real secret ever committed as compromised**, even if it has since been removed. Revoke or rotate it, update its consumers and review access records.
See [GitHub's remediation guidance](https://docs.github.com/en/code-security/secret-scanning/working-with-secret-scanning-and-push-protection/remediating-a-leaked-secret).

## 2. Findings

### Critical

No Critical finding was confirmed.

### High

#### BUG-04 — Removing overlays can overwrite artwork replaced outside Programarr.

**Category** Bug · **Confidence** High · **Issue** [#44](https://github.com/DM2602/programarr/issues/44) · Fixed in [#66](https://github.com/DM2602/programarr/pull/66)

**Location** [`app/overlays/engine.py:95-104`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/overlays/engine.py#L95-L104), [`app/overlays/engine.py:142-148`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/overlays/engine.py#L142-L148), [`app/overlays/engine.py:254-277`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/overlays/engine.py#L254-L277), [`app/web/overlays.py:72-74`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/web/overlays.py#L72-L74)

**Description** The restore decision compares two stored hashes. A file can change after the last scan while those hashes still agree. The restore then writes the old original to the path without checking its current contents.

**Impact** The replacement can disappear without an archive copy. This can happen during the normal interval between folder scans.

**Evidence / reproduction** Enabled overlays on a fixture with three posters, replaced one drawn JPEG directly on disk, then ran `remove("1")` before another scan. It reported three restores. The replacement was gone and the file matched the old clean bytes.

**Recommended fix** Under the title lock, verify the current file against `drawn_sha1` before restore or redraw. On mismatch, rescan and preserve the replacement. Keep enough state for recovery if the file cannot be read. Test a replacement and a deletion between scan and remove.

#### BUG-05 — Drawing a second edition can delete the first edition’s clean original.

**Category** Bug · **Confidence** High · **Issue** [#45](https://github.com/DM2602/programarr/issues/45) · Fixed in [#66](https://github.com/DM2602/programarr/pull/66)

**Location** [`app/overlays/store.py:145-150`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/overlays/store.py#L145-L150), [`app/overlays/store.py:158-195`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/overlays/store.py#L158-L195), [`app/overlays/engine.py:98-102`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/overlays/engine.py#L98-L102), [`app/overlays/engine.py:272-277`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/overlays/engine.py#L272-L277)

**Description** Originals are grouped by library and external ID, while overlay state is per Plex slot. Saving one original prunes every other poster in the directory. Forgetting a slot can also prune files belonging to another slot.

**Impact** Removing overlays can leave an edition permanently stamped with old badges, with no clean original left in the overlay store.

**Evidence / reproduction** Created two movie records in one library with different files, the same TMDB ID and different artwork. Go live reported four writes and zero failures across the fixture. One of the two original paths was already missing. Removing overlays left a badge stamp on one edition.

**Recommended fix** Keep independent references per slot or use immutable, content-addressed originals. Delete a file only when no slot references it. Test both identical and distinct artwork on duplicate editions and flag lost originals during removal.

#### BUG-06 — A movie that loses its Plex identifiers can trigger destructive mirror removals.

**Category** Bug · **Confidence** High · **Issue** [#46](https://github.com/DM2602/programarr/issues/46) · Fixed in [#65](https://github.com/DM2602/programarr/pull/65)

**Location** [`app/posters/library.py:177-188`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/posters/library.py#L177-L188), [`app/flows/engine.py:223-240`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/flows/engine.py#L223-L240), [`app/flows/engine.py:278-305`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/flows/engine.py#L278-L305), [`app/flows/mdblist_output.py:107-111`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/flows/mdblist_output.py#L107-L111), [`app/flows/mdblist_output.py:146-165`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/flows/mdblist_output.py#L146-L165)

**Description** An active movie with no usable external ID resolves to `None`. The Plex source drops it, counts a failure and leaves the source complete unless an exception or a separate library error occurred. A mirror can then mistake an unresolved movie for a deliberate removal.

**Impact** A previously populated mirrored list can be emptied during a metadata gap. The media files themselves remain on disk.

**Evidence / reproduction** Mirrored a one-movie fake Plex library to MDBList, verified the item as present, removed the movie GUIDs in the Plex fixture and synced again. The movie still had `gone=0`. The next run returned `ok` with one removal and an empty list.

**Recommended fix** Count unresolved input rows before deduplicating editions. Mark that source incomplete and propagate the reason to every destructive output. Distinguish a successfully read empty library from a nonempty library with unresolved rows. Cover both in mirror tests.

### Medium

#### BUG-07 — Poster backup can restore another edition’s artwork.

**Category** Bug · **Confidence** High · **Issue** [#47](https://github.com/DM2602/programarr/issues/47) · Fixed in [#66](https://github.com/DM2602/programarr/pull/66)

**Location** [`app/posters/backup.py:32-44`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/posters/backup.py#L32-L44), [`app/posters/backup.py:55-78`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/posters/backup.py#L55-L78), [`app/posters/backup.py:235-263`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/posters/backup.py#L235-L263)

**Description** The backup key combines library, external ID and poster kind or season. Two Plex entries with the same identifier share that key. A later save removes the previous file, and restore picks the newest copy.

**Impact** The backup of one edition can be lost and a restore can silently install another edition’s artwork. This also affects libraries with overlays turned off.

**Evidence / reproduction** Saved different posters for two movie folders under the same library and TMDB ID. Both backup lookups returned the same path. Moved the first poster aside, rescanned and restored it. After stripping stamps, the restored image matched the second poster only.

**Recommended fix** Keep a stable edition discriminator in the backup index and an explicit mapping to each slot. Allow legacy ID-only recovery when it is unambiguous. Prompt for a choice if multiple editions match. Test deletion of one edition’s backup independently.

#### BUG-08 — Plex library sources pass excluded titles to MDBList.

**Category** Bug · **Confidence** High · **Issue** [#48](https://github.com/DM2602/programarr/issues/48) · Fixed in [#67](https://github.com/DM2602/programarr/pull/67)

**Location** [`app/flows/engine.py:278-305`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/flows/engine.py#L278-L305), [`app/flows/engine.py:583-587`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/flows/engine.py#L583-L587), [`app/flows/engine.py:635-638`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/flows/engine.py#L635-L638), [`app/media/normalize.py:68-80`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/media/normalize.py#L68-L80), [`docs/lists-and-flows.md:109-111`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/docs/lists-and-flows.md#L109-L111)

**Description** List sources use matched entries after normalization. The Plex source directly builds titles from media IDs, reports zero excluded entries and never checks the common exclusion policy.

**Impact** A user can explicitly exclude a title and still publish it on a managed list. Radarr and Sonarr have an additional check in their own output path.

**Evidence / reproduction** Added a global exclusion in the test world. `normalize.excluded(media_id)` returned true immediately after the Plex-to-MDBList run, yet the fake static list contained the excluded TMDB ID and the result reported one addition.

**Recommended fix** Apply the shared exclusion policy to resolved Plex IDs before creating output titles. Batch the lookup, record excluded counts and test global and synchronized exclusions across source types.

#### BUG-09 — An open set-change review can write artwork from a superseded set.

**Category** Bug · **Confidence** High · **Issue** [#38](https://github.com/DM2602/programarr/issues/38) · Fixed in [#40](https://github.com/DM2602/programarr/pull/40)

**Location** [`app/posters/binding.py:150-154`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/posters/binding.py#L150-L154), [`app/posters/binding.py:194-201`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/posters/binding.py#L194-L201), [`app/posters/binding.py:372-398`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/posters/binding.py#L372-L398), [`app/web/posters.py:352-355`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/web/posters.py#L352-L355)

**Description** Rebinding does not retire pending `set_changed` reviews. Acceptance checks the review kind, then applies its saved image references and advances the current binding’s snapshot without reconciling the source, set key or previous image.

**Impact** The detail page can name the new designer while a season actually has the old designer’s image. A stale decision can replace a later choice.

**Evidence / reproduction** Queued a season change under set A, bound the show to B, then accepted the still-open review. It reported one write. The binding still named B and the season slot now named A.

**Recommended fix** Retire obsolete changes on relink, unlink or a manual choice. At acceptance, recheck open status, source, set key and prior slot version under the same lock as the write. Return a stale-review message without changing the new snapshot.

#### BUG-10 — A later season change can silently evict an earlier pending review item.

**Category** Bug · **Confidence** High · **Issue** [#38](https://github.com/DM2602/programarr/issues/38) · Fixed in [#40](https://github.com/DM2602/programarr/pull/40)

**Location** [`app/posters/reviews.py:17-25`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/posters/reviews.py#L17-L25), [`app/posters/binding.py:333-338`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/posters/binding.py#L333-L338), [`app/posters/binding.py:353-365`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/posters/binding.py#L353-L365)

**Description** The check records notified versions per slot. The review store replaces the entire open payload for a title and kind, even when a later check only contributes new changes.

**Impact** The previous season disappears from Review and subsequent checks suppress it as already notified.

**Evidence / reproduction** Changed season 1 and checked the set, then changed season 2 and checked again. The same review ID went from season 1 alone to season 2 alone. Both slots were in `_notified` and a third check reported zero changes.

**Recommended fix** Merge pending changes by slot within the same binding, retaining other unresolved slots. Replace a slot’s proposal when its version changes and clear notifications on resolution. Test sequential updates before either is accepted.

#### BUG-11 — A trailing comma in a cron field widens it to every allowed value.

**Category** Bug · **Confidence** High · **Issue** [#39](https://github.com/DM2602/programarr/issues/39) · Fixed in [#41](https://github.com/DM2602/programarr/pull/41)

**Location** [`app/flows/schedule.py:47-67`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/flows/schedule.py#L47-L67), [`app/flows/schedule.py:94-112`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/flows/schedule.py#L94-L112), [`app/flows/schedule.py:149-159`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/flows/schedule.py#L149-L159)

**Description** The parser splits comma-separated terms and treats an empty term like a wildcard. Schedule validation accepts the resulting expression.

**Impact** A typo in a live schedule can turn a once-daily run into 60 runs in one hour, repeatedly contacting services and writing outputs.

**Evidence / reproduction** `normalise("0, 8 * * *")` succeeded. Its minute set had 60 entries, and the computed run after 08:00 was 08:01 the same day.

**Recommended fix** Reject empty terms before wildcard handling. Test leading, trailing and repeated commas, a missing step base and valid lists such as `0,30`.

#### BUG-12 — An earlier save response can discard newer flow settings.

**Category** Bug · **Confidence** High · **Issue** [#49](https://github.com/DM2602/programarr/issues/49) · Fixed in [#68](https://github.com/DM2602/programarr/pull/68)

**Location** [`frontend/src/features/flows/FlowEditor.tsx:407-418`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/frontend/src/features/flows/FlowEditor.tsx#L407-L418), [`frontend/src/features/flows/FlowEditor.tsx:676-699`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/frontend/src/features/flows/FlowEditor.tsx#L676-L699), [`frontend/src/features/flows/FlowEditor.tsx:710-725`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/frontend/src/features/flows/FlowEditor.tsx#L710-L725)

**Description** The editor accepts input while a save is in flight. The response unconditionally resets local settings to the submitted state. The revision guard only protects validation results.

**Impact** A changed name, schedule or enabled flag can disappear and the editor can show no unsaved changes.

**Evidence / reproduction** In local Chrome, saved “First edit” with Ctrl+S. Held the successful PUT response, typed “Second edit” and released the response. The field reverted to “First edit” and Save became disabled.

**Recommended fix** Capture the submitted revision and advance only the saved baseline on success. Preserve fields changed since submission, serialize overlapping saves and test a delayed response while typing.

#### PERF-01 — Hot lookups still scan unrelated history, items and open reviews.

**Category** Performance · **Confidence** High · **Issue** [#50](https://github.com/DM2602/programarr/issues/50) · Fixed in [#69](https://github.com/DM2602/programarr/pull/69)

**Location** [`app/db.py:24-36`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/db.py#L24-L36), [`app/db.py:61-72`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/db.py#L61-L72), [`app/posters/tasks.py:37-43`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/posters/tasks.py#L37-L43), [`app/posters/tasks.py:243-251`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/posters/tasks.py#L243-L251), [`app/posters/views.py:65-68`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/posters/views.py#L65-L68), [`app/overlays/engine.py:89-93`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/overlays/engine.py#L89-L93)

**Description** The last-write lookup uses a slot ID, title matching uses external IDs, and the library counts open reviews per item. Current indexes start with the history item, the library or the review status, respectively.

**Impact** Scanning all open reviews repeatedly compounds the cost of every library page. Finding the last action for a slot with no history can traverse the entire history table.

**Evidence / reproduction** On temporary schema 17 with 4,000 movies, 1,000 open reviews and 20,000 history rows, `EXPLAIN QUERY PLAN` showed `SCAN history`, `SCAN items` for the TMDB lookup and `reviews_status (status=?)`. Scratch indexes changed all three to keyed searches. Page 2 went from about 287 ms to 28 ms in one run.

**Recommended fix** Measure a migration adding `history(slot_id,id)`, `reviews(item_key,status)` and an active-item TMDB index. Evaluate TVDB and IMDb lookups against representative plans too. Include a migration test and measure write cost.

#### PERF-02 — The Library API materializes every matching title before paging.

**Category** Performance · **Confidence** High · **Issue** [#51](https://github.com/DM2602/programarr/issues/51) · Fixed in [#69](https://github.com/DM2602/programarr/pull/69)

**Location** [`app/web/posters.py:28-59`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/web/posters.py#L28-L59), [`app/posters/views.py:61-73`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/posters/views.py#L61-L73)

**Description** The full card query, including per-title counts, runs before the search, title sort and slice. Even the SQL-sorted “recently added” path fetches the entire result.

**Impact** Memory and synchronous work scale with library size for each page. Indexes alone do not bound that work.

**Evidence / reproduction** The page-2 probe returned 120 cards from 4,000 rows. The handler computes `total = len(rows)` before slicing. The SQL has no page limit. The same work remains after the scratch indexes in PERF-01.

**Recommended fix** Select a stable ordered page of keys plus a total count, then fetch card details only for those keys. Preserve accent folding, status filters and tie ordering with tests for searches and adjacent pages.

#### PERF-03 — Folder scans block the event loop while waiting for storage.

**Category** Performance · **Confidence** High · **Issue** [#52](https://github.com/DM2602/programarr/issues/52) · Fixed in [#72](https://github.com/DM2602/programarr/pull/72)

**Location** [`app/posters/tasks.py:218-225`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/posters/tasks.py#L218-L225), [`app/posters/library.py:118-122`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/posters/library.py#L118-L122), [`app/posters/library.py:387-409`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/posters/library.py#L387-L409), [`app/posters/library.py:446-451`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/posters/library.py#L446-L451), [`app/posters/library.py:474-483`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/posters/library.py#L474-L483)

**Description** The async folder job calls a synchronous loop for path discovery, stat and changed-file hashing. The app serves requests and runs jobs on the same event loop.

**Impact** A slow media mount delays unrelated requests, job progress, cancellation and scheduling for the duration of the scan.

**Evidence / reproduction** Injected a 5 ms wait into each of 20 simulated path lookups during `check_folders()`. A callback scheduled for 10 ms fired after about 111 ms. This measures blocking under injected latency, not production storage speed.

**Recommended fix** Read slot metadata in batches on the event loop. Move filesystem work to bounded worker threads and apply results on the loop after checking for intervening writes. Keep SQLite access on its owning thread.

### Low

#### BUG-13 — Saving an unrelated flow edit postpones the next interval run.

**Category** Bug · **Confidence** High · **Issue** [#39](https://github.com/DM2602/programarr/issues/39) · Fixed in [#41](https://github.com/DM2602/programarr/pull/41)

**Location** [`frontend/src/features/flows/FlowEditor.tsx:679-682`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/frontend/src/features/flows/FlowEditor.tsx#L679-L682), [`app/web/flows.py:162-169`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/web/flows.py#L162-L169), [`app/flows/store.py:88-97`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/flows/store.py#L88-L97), [`app/flows/schedule.py:142-144`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/flows/schedule.py#L142-L144)

**Description** The editor always sends schedule and enabled state. The store recalculates the deadline whenever either field is supplied, even if both are unchanged.

**Impact** Renaming a flow just before its run can defer it for nearly the full interval. Repeated saves can keep pushing it out.

**Evidence / reproduction** With a fixed clock, created an enabled six-hour flow at second 10,000. A rename at 31,599 with the identical schedule moved the deadline from 31,600 to 53,199. The browser save also shifted the deadline.

**Recommended fix** Compare normalized schedule and enabled state with their stored values. Preserve `next_run_at` for unchanged schedules and test a rename one second before the deadline.

#### SEC-08 — The pinned Pillow release has an advisory for an unused ImageMath operation.

**Category** Security · **Confidence** High · **Issue** [#53](https://github.com/DM2602/programarr/issues/53) · **Open**

**Location** [`requirements.txt:6`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/requirements.txt#L6), [`app/imaging.py:13`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/imaging.py#L13), [`app/overlays/draw.py:18`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/overlays/draw.py#L18)

**Description** pip-audit flagged `pillow==13.0.0` for [CVE-2026-137940](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9). The advisory concerns integer arithmetic through ImageMath. Its affected range includes this pin and it listed no patched version at review time.

**Impact** An application using the affected operation could terminate its image-processing worker. Programarr uses other Pillow APIs. I found no direct ImageMath call or evidence of a reachable crash here.

**Evidence / reproduction** The scan of the frozen Python environment returned this single advisory. A repository search for `ImageMath` returned no application references. No crash input was generated or run.

**Recommended fix** Track the upstream fix and review indirect usage before introducing ImageMath. Upgrade to a fixed release once available and rerun image, poster and overlay tests.

#### SEC-09 — Default proxy trust includes entire private networks.

**Category** Security · **Confidence** Medium · **Issue** [#54](https://github.com/DM2602/programarr/issues/54) · Fixed in [#72](https://github.com/DM2602/programarr/pull/72)

**Location** [`app/__main__.py:8-14`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/__main__.py#L8-L14), [`docker-compose.yml:9-17`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/docker-compose.yml#L9-L17), [`app/web/auth.py:57-61`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/web/auth.py#L57-L61), [`docs/remote-access.md:23-27`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/docs/remote-access.md#L23-L27)

**Description** Compose publishes the app port and leaves the proxy allowlist unset by default. The runtime then trusts forwarding metadata from broad private address ranges. The deployment guide already recommends narrowing it.

**Impact** **Suspected deployment impact.** On a shared network where clients reach the app directly, client attribution and scheme-dependent behavior may be unreliable. This depends on network topology. No authentication failure was demonstrated.

**Evidence / reproduction** Compared the Compose defaults, Uvicorn startup settings and client-address handling with [FastAPI’s proxy trust guidance](https://fastapi.tiangolo.com/advanced/behind-a-proxy/). No live endpoint was probed.

**Recommended fix** Default to loopback or an explicitly configured proxy. Provide a Compose example for an isolated proxy network and document the migration for current proxy users. Test both direct and proxied deployments.

#### TEST-01 — Ten test cases fail on Windows before the intended security checks complete.

**Category** Tests · **Confidence** High · **Issue** [#55](https://github.com/DM2602/programarr/issues/55) · Fixed in [#70](https://github.com/DM2602/programarr/pull/70)

**Location** [`tests/test_core.py:25-41`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/tests/test_core.py#L25-L41), [`tests/test_core.py:44-52`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/tests/test_core.py#L44-L52)

**Description** Two parameterizations require exact POSIX mode bits. All eight upload-path cases first attempt to create a symbolic link, even when the case only needs string validation.

**Impact** Windows contributors can get a failing suite and miss regressions in path validation. A Windows mode value alone does not establish who can access a file.

**Evidence / reproduction** Both tested Python versions reported mode 0666 instead of 0600 twice. Symlink setup failed eight times with Windows error 1314. The Linux check passed. See [Python’s Windows permission notes](https://docs.python.org/3.13/library/os.html#os.chmod).

**Recommended fix** Keep the exact mode assertion on POSIX and the key-content and cleanup assertions everywhere. Split the symlink case from the lexical cases. Skip only that case if the platform refuses symlink creation.

#### CI-01 — The checks workflow still omits Python advisory checks, secret scanning and Python linting.

**Category** CI/Build · **Confidence** High · **Issue** [#56](https://github.com/DM2602/programarr/issues/56) · Fixed in [#72](https://github.com/DM2602/programarr/pull/72)

**Location** [`.github/workflows/checks.yml:33-40`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/.github/workflows/checks.yml#L33-L40), [`.github/workflows/checks.yml:60-71`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/.github/workflows/checks.yml#L60-L71), [`.github/dependabot.yml:1-22`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/.github/dependabot.yml#L1-L22)

**Description** The previous report’s push-trigger and npm-audit gaps are closed. The Python job stops after pytest, while the dependency-update configuration covers container images.

**Impact** A new Python advisory or accidental credential can go unnoticed by the repository workflows. This does not establish whether the host provides separate security scanning.

**Evidence / reproduction** Read both workflows and the Dependabot config. The local package scan found SEC-08 and the local Ruff run found CLEAN-03. CI has no equivalent steps for those checks.

**Recommended fix** Start with a reviewable Python advisory report for the resolved environment, a narrow Ruff rule set and a redacted secret check. Record scoped, expiring exceptions. Avoid blocking unrelated changes on an advisory with no available fix.

#### CI-03 — The API types check misses drift between FastAPI and the committed schema.

**Category** CI/Build · **Confidence** High · **Issue** [#57](https://github.com/DM2602/programarr/issues/57) · Fixed in [#70](https://github.com/DM2602/programarr/pull/70)

**Location** [`.github/workflows/checks.yml:63-67`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/.github/workflows/checks.yml#L63-L67), [`frontend/package.json:10`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/frontend/package.json#L10), [`app/openapi.py:12-20`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/openapi.py#L12-L20)

**Description** The workflow regenerates TypeScript declarations from the checked-in JSON. It never regenerates the JSON from the Python routes.

**Impact** A route and its response model can change while both generated files stay stale together. Type checking the web client against that pair can still pass.

**Evidence / reproduction** Compared both generation steps separately. Both matched this revision. Only the second comparison is present in CI, so the finding is a coverage gap.

**Recommended fix** Generate OpenAPI into an isolated temporary directory in the Python job and compare parsed JSON with the committed document. Retain the existing TypeScript comparison.

### Nit

#### CLEAN-01 — The two TMDB clients duplicate authentication and diverge on throttling.

**Category** Maintainability · **Confidence** High · **Issue** [#58](https://github.com/DM2602/programarr/issues/58) · Fixed in [#71](https://github.com/DM2602/programarr/pull/71)

**Location** [`app/media/tmdb.py:35-71`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/media/tmdb.py#L35-L71), [`app/posters/sources/tmdb.py:14-44`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/posters/sources/tmdb.py#L14-L44)

**Description** Both modules independently select bearer or API-key authentication, build requests, enforce the service origin and parse JSON. One retries throttled requests and the other returns an error immediately.

**Impact** The same transient response can succeed for a list and fail for artwork. Changes to credentials and parsing require parallel edits.

**Evidence / reproduction** Compared both `_auth` implementations and request loops. The media helper allows three attempts despite its “Retries once” docstring. The poster helper has one attempt.

**Recommended fix** Share the auth and transport primitives. Keep domain-specific errors in thin adapters and make any intended differences in throttling explicit in tests.

#### CLEAN-02 — The global pytest warning filter hides a deprecated Pillow call in project tests.

**Category** Tests · **Confidence** High · **Issue** [#59](https://github.com/DM2602/programarr/issues/59) · Fixed in [#71](https://github.com/DM2602/programarr/pull/71)

**Location** [`pyproject.toml:13`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/pyproject.toml#L13), [`tests/test_overlays.py:32`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/tests/test_overlays.py#L32)

**Description** All ordinary deprecation warnings are suppressed, including those originating at project call sites.

**Impact** An upgrade can turn an unnoticed test dependency on a deprecated method into a hard failure.

**Evidence / reproduction** The explicit warning run surfaced the test’s `Image.Image.getdata` call, a FastAPI telemetry warning and the Starlette client warning. The normal 3.13 run still showed the Starlette-specific warning.

**Recommended fix** Update the affected test to the supported Pillow API and narrow ignores to known dependency messages. Keep the separately justified image-size warning policy independent.

#### CLEAN-03 — The grouped collection tests import two unused packages.

**Category** Maintainability · **Confidence** High · **Issue** [#60](https://github.com/DM2602/programarr/issues/60) · Fixed in [#71](https://github.com/DM2602/programarr/pull/71)

**Location** [`tests/test_grouped_collections.py:4-5`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/tests/test_grouped_collections.py#L4-L5)

**Description** The test module imports `httpx` and `pytest` without referencing either name.

**Impact** Unused imports add noise to lint results and obscure which fixtures and dependencies the tests use.

**Evidence / reproduction** Ruff reported two F401 diagnostics. Re-reading the module confirmed that neither import registers a fixture. The separately imported `client` fixture is used.

**Recommended fix** Remove the two imports in a dedicated cleanup and rerun the grouped collection tests.

#### CLEAN-04 — OpenAPI generation leaves an unused temporary directory on each invocation.

**Category** Maintainability · **Confidence** High · **Issue** [#61](https://github.com/DM2602/programarr/issues/61) · Fixed in [#70](https://github.com/DM2602/programarr/pull/70)

**Location** [`app/openapi.py:12-20`](https://github.com/DM2602/programarr/blob/ae72f84a7fd2b4d7d93b99e7013a9e317ea18f03/app/openapi.py#L12-L20)

**Description** The default argument to `os.environ.setdefault` eagerly calls `tempfile.mkdtemp` even if a data directory was provided. There is no matching cleanup.

**Impact** Repeated local schema generation accumulates directories. When the default path is used it may also retain disposable app state.

**Evidence / reproduction** With an explicit scratch data path, a single schema export increased the count of `programarr-openapi-*` directories from three to four. The extra directory remained after process exit.

**Recommended fix** Use a scoped `TemporaryDirectory` for the export and set the temporary data path before importing the app. Restore any prior environment settings on exit. Test success and exception cleanup.

## 3. Not covered / limitations

The scope and environment below describe the original audit. The follow-up checked the disposition of those findings without repeating the full audit or independently retesting every original probe.

- **Scope.** Programarr runs one Uvicorn worker, an async job scheduler and SQLite. FastAPI receives browser requests, webhooks and uploads. Service responses, flow definitions, environment settings and mounted media supply further input. The review followed these through matching and exclusions, flow outputs, Plex collections and Home, poster writes, backups, overlays and the typed React client. It sampled implementation paths across the repository. It does not certify every path or input combination.
- **Security.** Reviewed sign-in, request headers, proxy settings, cookie handling, webhook tokens, service origins, YAML loaders, file boundaries, SQL construction, external links, logging, error reporting and workflow permissions. Looked for unsafe evaluation, deserialization, shell use, permissive CORS, disabled certificate checks and direct HTML injection. The application uses library-based session signing and secure randomness. File hashes used for content identity were distinguished from credentials. No live penetration testing, credential validation or cryptanalysis was performed.
- **Deployment.** Reviewed the multi-stage Dockerfile, entrypoint, Compose files, health check, pinned images and workflows. The root entrypoint hands off to the configured user by default. Docker was unavailable. No container build, registry publication, ARM run or live proxy test was performed. I did not inspect repository-level security products or branch-protection settings.
- **Test boundaries.** No production accounts, media, network mounts or vendor services were exercised. Timing probes are single samples on temporary data with controlled latency. They establish mechanisms and are unsuitable for production capacity estimates. The repository has no configured Python type checker or standalone frontend unit-test runner. The extra static checks covered selected rules only.
- **History and dependencies.** Git scans cover reachable local branches and fetched tags, excluding deleted or unreachable objects, forks, private installations and hosted logs. Scanners cannot rule out unknown secrets or undisclosed vulnerabilities. Dependency results reflect the review-time databases and the Windows resolution of Python dependencies. Linux-only packages and OS image contents were outside that scan.

## 4. Suggested order of work

1. **SEC-08** — Review [#53](https://github.com/DM2602/programarr/issues/53) before the CI exception expires on 2027-02-01. Check the upstream advisory and indirect ImageMath usage, especially before introducing new image operations.
2. Once a fixed Pillow build is available, update the pin, remove the exception and run the resolved-package audit and the image, poster and overlay tests. Close #53 when the affected version is gone and the checks pass.
