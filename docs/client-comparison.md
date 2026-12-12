# PORT22 for Windows · SFTP client comparison

**Keep both folders, the destination and live progress visible together.** When something fails, put the reason and the next safe action beside the affected file. This matters most when a long folder transfer stops with only a few files left.

## What the other clients do well

In Capterra’s October 2026 snapshots, [FileZilla](https://www.capterra.com/p/231513/FileZilla/), [WinSCP](https://www.capterra.com/p/234587/WinSCP/reviews/) and [Cyberduck](https://www.capterra.com/p/188500/Cyberduck/reviews/) each scored 4.7/5 overall. Reviews cover multiple protocols and environments. They help select peers but cannot establish Windows SFTP reliability.

| Client | Strong workflow | Design choice for PORT22 |
| --- | --- | --- |
| FileZilla | Its [queue](https://filezillapro.com/docs/v3/features-v3/transfer-queue/) separates failures and successes and records direction, paths and failure reason. [Directory comparison](https://filezillapro.com/docs/v3/features-v3/local-remote-files/) highlights size or date differences and links navigation. | Prioritise a failed-only view with retry. Offer a read-only differences filter before copying. Keep linked navigation optional so browsing one side never changes the destination unexpectedly. |
| WinSCP | [Commander](https://winscp.net/eng/docs/ui_commander) keeps local and remote folders side by side. [Temporary files and reconnect](https://winscp.net/eng/docs/resume) protect an existing target during transfer. Resuming with a changed source can mix versions. | Label Upload and Download explicitly. Stage the copy beside its target, check its length, then publish safely. Restart incomplete files unless the existing bytes and source version can be verified. |
| Cyberduck | [Bookmarks](https://docs.cyberduck.io/cyberduck/bookmarks/) save a nickname and start folder. Its [transfer window](https://docs.cyberduck.io/cyberduck/transfer/) remembers jobs after reopening and offers skip and rename choices. | Restore both folders per site. Show unfinished work when reconnecting to that account and server. Offer Keep both for collisions and show the proposed filename before copying. |

## Preserve the Chromebook experience

The [original PORT22](https://github.com/smartdevuk/PORT22#transfer-files) already combines a live 12-second trace, directional markers and per-file progress. Keep the graph driven by actual bytes, with readable rates and a reduced-motion option. Separate the current rate from the last batch average. Distinguish **Resume batch** from **Restart file** so people know how much work remains.

## What passed in the Windows 1.1.0 build

All 82 automated tests passed on Windows x64. With a local SFTP server, 20 different files had a read in progress at the same time on one connection. A second server configuration allowed only three channels. In both tests all 25 files matched their sources byte for byte. This checks concurrency and correctness. Throughput depends on the server, network and storage.

The multi-tab tests used two independent servers, then two connections to the same saved site. Files moved on both tabs at once. Pausing, resuming or closing one tab left the other transfer running. Separate tests covered simultaneous copies to the same path, saved panel sizes, live activity and file searches.

All 231 application files matched between the installer and portable ZIP. The extracted app passed startup and second-instance checks using a temporary profile. Another 39 checks exercised modules from the packaged executable with the build environment's interpreter.

## What passed in the Windows 1.0.0 build

On a Windows x64 desktop, 49 automated tests passed with a temporary SFTP server bound to the loopback interface. The large round trip matched SHA-256 hashes after uploading and downloading 1,000 files. Additional tests covered interrupted uploads and downloads, forced process exits, a changed source, changed host keys, short reads, rejected writes, a single-channel server and conflicts during the final rename. The SSH agent test used a simulated agent. The desktop tests exercised folder bookmarks, filtering, Explorer-style drops and the guard against copying while editing a path.

The installer payload matched all 231 files in the portable ZIP. Startup and second-instance activation passed using the extracted executable. Six further loopback checks ran against the packaged Python modules using the development environment's interpreter. The live packaged window opened, but UI automation timed out before it could start a transfer. Installer shortcuts and uninstall behaviour have not been exercised on a clean PC.

PORT22's Differences view checks metadata one level at a time and leaves the two paths independent. WinSCP offers byte-level resume in supported cases. PORT22 instead restarts the affected file and retains completed siblings. That choice can cost extra time on very large files. The other clients were reviewed from documentation and ratings. No head-to-head speed or usability result is claimed.

## How to measure an improvement

These are proposed tests. No comparative runs or user studies are reported here. Record each build, use identical Windows hardware, SFTP server, account and network conditions, and reset test folders between runs.

| Scenario | Pass criterion |
| --- | --- |
| Return to a saved site, upload three files, then download one | Rotate client order across eight participants. Aim for zero wrong destinations and a median completion time at least 15% below the fastest peer, with no increase in errors. |
| Interrupt a 1 GiB replacement at 10%, 50% and 95%, then reopen | Repeat each point five times per direction. The previous file stays intact until publication. All final SHA-256 hashes match. No completed sibling is sent twice. |
| Copy 1,000 files, including Unicode names, empty folders and collisions | Compare the final tree and file hashes against a manifest. No silent overwrite or omission. Report Windows-incompatible names individually. |
| Reconnect after changing the test server’s host key | Block authentication and queued transfers until the new fingerprint is independently verified, following [host identity verification guidance](https://winscp.net/eng/docs/ssh_verifying_the_host_key). |
| Browse during a transfer at 1366 × 768 and 125% scaling | Paths, direction, progress and recovery controls remain accessible by keyboard. With motion disabled, rates remain legible and return to zero when idle. |
