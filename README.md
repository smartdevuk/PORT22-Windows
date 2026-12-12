<img src="assets/port22.png" alt="PORT22" width="80">

# PORT22 for Windows

Move files between your PC and an SFTP server, see what differs before you copy, and follow every transfer on a live graph. Based on [PORT22 for Chromebook and Linux](https://github.com/smartdevuk/PORT22).

**[Download the Windows x64 installer](https://github.com/smartdevuk/PORT22-Windows/releases/download/v1.1.0/PORT22-1.1.0-windows-x64-setup.exe)** · [Portable ZIP](https://github.com/smartdevuk/PORT22-Windows/releases/download/v1.1.0/PORT22-1.1.0-windows-x64-portable.zip) · [SHA-256 checksums](https://github.com/smartdevuk/PORT22-Windows/releases/download/v1.1.0/SHA256SUMS.txt)

![Two live connection tabs, a transfer graph and individual file progress while downloading folders](docs/media/workspace.png)

[Watch the 13-second demo](https://github.com/smartdevuk/PORT22-Windows/raw/refs/heads/main/docs/media/transfer.mp4) · [All transfers](docs/media/transfers.png) · [File details](docs/media/details.png)

<details>
<summary>See two tabs downloading at once, resizing and switching between live transfers</summary>

![PORT22 switching tabs, widening the activity panel and monitoring each batch](docs/media/transfer.gif)

</details>

The workspace screenshots and demo show real transfers over two SSH connections to a local test server. Speeds on your connection will vary.

## Install

Use an x64 PC running Windows 10 or 11. Python and Qt are included. This release is unsigned, so Windows may show an unknown publisher warning. Download from [Releases](https://github.com/smartdevuk/PORT22-Windows/releases) and check the file against the published SHA-256 value.

- **Installer** — Close PORT22, run the setup file and follow the prompts. The installer adds PORT22 to your Start menu and offers a desktop shortcut. It installs under `%LOCALAPPDATA%\Programs\PORT22` for your Windows account.
- **Portable ZIP** — Extract the entire ZIP and open `PORT22\PORT22.exe`. Keep the supporting files beside it. Both versions use the same per-user settings.
- **Uninstall** — Remove PORT22 from Windows Settings → Apps. Your saved connections, bookmarks, host keys and transfer history stay in `%LOCALAPPDATA%\PORT22`.

## Updates

Open **Preferences → Check for updates** to compare your version with the [latest stable GitHub release](https://github.com/smartdevuk/PORT22-Windows/releases/latest). To check on launch, tick **Check for updates when PORT22 starts** and click **Save**. This is off by default. A newer version adds **Update available** to the sidebar. Checking sends no connection profiles, keys or transfer history to GitHub.

Choose **Download update** to get the Windows x64 installer. PORT22 verifies its size and SHA-256 against the GitHub release. Finish or pause transfers, then select **Close and install** and confirm. Follow the installer prompts to keep using your saved connections. For a portable copy, choose **Release notes** and extract the new ZIP to a fresh folder.

![Update settings in Preferences](docs/media/preferences.png)

## Connect

**Using a PuTTY key?** In version 1.0.1 or later, leave **SSH private key** selected, click **Browse**, choose the `.ppk` file and click **Save and connect**. PORT22 reads the key in memory and prompts for its passphrase only if encrypted. No conversion or agent setup is needed. To upgrade from 1.0.0, close PORT22 and run the new installer. Your saved profiles are preserved.

1. Choose **New connection**. Enter a name, hostname or IP address, username and port. The default port is 22.
2. Choose a sign-in method below. Optionally enter a remote folder such as `/var/www`. Otherwise PORT22 opens the last remote folder for that connection, starting with the server home.
3. Click **Save and connect**. On the first connection, compare the SHA-256 fingerprint with a trusted server console or administrator before accepting it. A changed host key blocks the connection. Verify the change independently before updating the corresponding entry in `%LOCALAPPDATA%\PORT22\known_hosts`.

| Sign-in method | What to do |
| --- | --- |
| SSH private key | Browse to a [PuTTY PPK v2 or v3](https://www.puttyssh.org/0.83/htmldoc/AppendixC.html), OpenSSH or PEM private key. Ed25519, RSA and ECDSA are supported. |
| SSH agent | Use a key already loaded in PuTTY Pageant or the Windows OpenSSH agent. Pageant takes priority when running. |
| Password | Enter the password when you connect. The password stays in memory during the session for reconnects. |

Settings include hostnames, usernames, file paths and the selected key path. PORT22 does not save passwords, passphrases or the contents of private keys.

[![Saved server list with search and connection options](docs/media/connections.png)](docs/media/connections.png)

## Work across connections

Start a download, then choose **New tab** and connect to another saved server. For a second independent connection to the current server, click **+ Same server**. Each tab has its own file panes, SSH session, queue, conflict decisions and speed display. Switching tabs keeps every transfer running. Closing a busy tab asks to pause just that tab.

**Preferences → Simultaneous files per tab** accepts 1–20 files. The default is **8**, and upgrades keep a saved limit. A tab runs one batch at a time. Two tabs can therefore transfer up to 16 files at once with the default settings. Folder scans share SSH channels with file copies. Servers can limit the number of channels or connections. If a server refuses extra channels, PORT22 continues with the available ones. Changes apply to new batches or after pausing and resuming.

When two tabs target the same file, one waits and checks the destination again before applying its conflict rule. For uploads this coordination uses the hostname, port and remote path. Avoid using different aliases to write to the same server path at once.

## Work with files

- **Choose both folders.** Use the folder button beside the local address to pick a drive or folder. Enter a path and press Enter to open it. An unconfirmed path blocks transfers between panes. Press Esc to cancel the edit.
- **Bookmark the pair.** Press Ctrl+D and give both folders one name. Reopen the pair from **Bookmarks** for that connection.
- **Check differences.** Choose **Differences** to show entries unique to either side, type mismatches and files with different sizes or modification times. The comparison uses exact names, works one level at a time and leaves both paths unchanged. Matching metadata cannot prove identical content.
- **Copy.** Select files or folders and choose **Upload** or **Download**. You can drag between panes, or drop files from File Explorer on the remote pane to upload into the open remote folder. Double-clicking a file queues it. Double-clicking a folder opens it.
- **Manage.** Right-click to create a folder, rename an item, copy full paths or open the local folder in Explorer. **Permissions** changes Unix permissions for selected remote items.
- **Choose how to handle duplicates.** The default skips just this file. **Keep both** suggests a numbered copy. You can also overwrite based on size or modification time and remember the rule for a batch or session. Closing the prompt pauses the batch.
- **Copy a tree.** Empty folders and dotfiles are included even when dotfiles are hidden. Existing directories merge and extra destination files stay in place. Links, junctions and special files are skipped. Windows-incompatible names and conflicting case variants are reported so you can rename them.

## Monitor and recover

**File activity** shows paths, sizes, percentages and the folder being scanned. Scroll back through up to 256 recent file starts, or hover over a row for its full path. The graph covers the last 12 seconds for that tab and switches to the batch average when copying stops. Retries count toward throughput. Turn off animation in **Preferences**.

- **Resize panels.** Drag the grips between the panes, graph, activity list and queue. PORT22 remembers the proportions. Double-click a grip to reset it, or use **Activity** to hide the graph and file list while browsing.
- **Watch another transfer.** Open **Transfers** for all tabs. Choose a connection above the graph or click **Watch** beside its running batch.
- **Find a file.** Choose **Details** on a batch and search by file or folder name. Switch between active, waiting, completed, skipped, failed, removed or all items. Select a failed row to see the error.

![Both running batches with live speed, remaining time, destination and controls](docs/media/transfers.png)

![Transfer details showing folder discovery and several active files using sample data](docs/media/details.png)

PORT22 starts copying as it discovers files. Totals can grow during a folder scan. Copies are staged beside the destination, checked for expected length and source changes, then renamed. Replacing a remote file requires the server's POSIX rename extension. Unsupported replacement fails with the previous file still in place.

If a connection drops, PORT22 retries transient errors. After restarting the app, reconnect to the same server and select **Transfers → Resume batch**. Completed files stay completed. A partial file starts again from byte zero. **Failed transfers only** filters batches with errors. **Details** shows failed paths, and **Retry failed** requeues failed entries. **Queue** lets you find and remove waiting items. Clearing completed history leaves files in place.

## Keyboard shortcuts

| Keys | Action |
| --- | --- |
| Ctrl+1 / Ctrl+2 / Ctrl+3 | Connections / Workspace / Transfers |
| Ctrl+T / Ctrl+W | Choose a server for a new tab / close the current tab |
| Ctrl+Tab / Ctrl+Shift+Tab | Next / previous connection |
| Ctrl+N / Ctrl+D | New connection / bookmark the current folder pair |
| Ctrl+F / Ctrl+L | Filter the focused pane / edit its path |
| Ctrl+H | Show or hide dotfiles |
| Ctrl+Shift+N / F2 | Create a folder / rename the selection |
| F5 / Alt+Up | Refresh / go to parent folder |
| Enter / Ctrl+C in a file list | Open a folder or queue a transfer / copy selected paths |

## Develop and test

From the repository root in PowerShell with x64 Python 3.12 installed, run

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe port22\app.py
```

Run the test suite with the Windows Qt backend. The integration tests use a disposable server on 127.0.0.1, generated keys and temporary folders. The SSH agent is simulated. Forced disconnects can print expected socket reset messages.

```powershell
$env:QT_QPA_PLATFORM = 'windows'
$env:PORT22_TEST_FILES = '1000'
.\.venv\Scripts\python.exe -m unittest discover -s tests -p '*_test.py' -v
```

Build the executable, installer, ZIP and checksums in `dist\`. The build downloads and verifies a pinned NSIS archive on first use. Package verification requires 7-Zip and checks the extracted installer without installing it.

```powershell
.\build.ps1
.\.venv\Scripts\python.exe packaging\verify.py
.\.venv\Scripts\python.exe packaging\test_bundle.py
```

The last command exercises the connection, PuTTY key reader, updater, user interface and transfer modules embedded in the locally built executable, with the build environment's Python and libraries. It includes a complete key selection and download using a disposable encrypted PPK file, parallel connections, 20 simultaneous downloads and a server that accepts only three channels. Update tests simulate GitHub responses and the installer launch. Only use it on a trusted build.

See [the client comparison and test results](docs/client-comparison.md) for how FileZilla, WinSCP and Cyberduck informed the Windows version.

## Credits and licences

Adapted from [smartdevuk/PORT22 at a87fa35](https://github.com/smartdevuk/PORT22/tree/a87fa3549bc62029e1427134192fd6cb26d02c98). The PORT22 source retains its [MIT licence](LICENSE). The combined application includes [PyQt5 under the GNU GPL v3](https://www.riverbankcomputing.com/software/pyqt/intro). The packages include the application source, build scripts and third-party notices in `Source.zip` and `Licenses\`.
