# Installing and updating

Every way to make a Helix Boot stick and keep it current: the Linux scripts, the one-file
downloads and desktop apps for Linux and Windows.

## The ways in

**Linux.** Needs Python 3.11+ and `sudo`; nothing to `pip install`.
That means Python 3.11.4 or newer: Ventoy's archive is only unpacked with the
safe extraction those versions have. Keep the stick plugged in until it's done.

```fish
git clone https://github.com/Commanderx-code/helix-boot
cd helix-boot

./helix check        # latest version of everything (no downloads)
./install.sh           # download + verify, pick a stick, type its name to confirm
```

Keep it current later:

```fish
./refresh.sh                    # update the stick in place
./refresh.sh --upgrade-ventoy   # …and the Ventoy boot loader too
./theme.sh --menu               # change how the boot menu looks
./check.sh                      # read the stick back: any damaged or missing files?
```

`./install.sh --test` tests a stick before filling it: it writes the stick
full, reads it all back and only then copies the tools on. That finds a stick
that is failing, or a fake with less room than it says, before you rely on it.
It is slow (the whole stick is written twice). An update tells you when a stick
has gone a month without a check.

**Linux, one file.** Or skip the clone: download **`HelixBoot.sh`** from
[Releases](https://github.com/Commanderx-code/helix-boot/releases), put it in a
folder of its own, then `chmod +x HelixBoot.sh && ./HelixBoot.sh`. A menu offers
Install, Update, Change a stick's look, Check for tool updates and Check a stick
for damage; `./HelixBoot.sh --help` lists the rest. Your
`local.toml` and `byo/` folder live next to it, and a pack beside it is used
with no downloads.

**Linux, first run from a script.** Run `bash bootstrap.sh` to download and verify
the current release's `HelixBoot.sh`, then open its menu. Later runs reuse the
installer in `${XDG_DATA_HOME:-$HOME/.local/share}/helix-boot/installer/`.
The script also uses an existing `HelixBoot.sh` beside it and passes arguments
such as `install` or `refresh` through.

**Linux, in a window.** Download **`HelixBoot-linux-x86_64`** from
[Releases](https://github.com/Commanderx-code/helix-boot/releases), put it in a
folder of its own, then `chmod +x HelixBoot-linux-x86_64 && ./HelixBoot-linux-x86_64`.
It is the same window as the [Windows app](install.md#the-windows-app): pick the stick, then
Install or Update, with Look, Check stick and Repair stick beside them. Run it
as your normal user. It asks for your password, in your desktop's own dialog,
only to install Ventoy and to repair a filesystem. From a clone it is
`python3 linux/helix_gui.py`, which needs Tk (`tk` on Arch, `python3-tk` on
Debian and Ubuntu). `./HelixBoot-linux-x86_64 --add-launcher` puts it in your
applications menu.

![The Helix Boot window on Linux](linux-app.png)

**Windows.** Download **`HelixBoot.exe`** from
[Releases](https://github.com/Commanderx-code/helix-boot/releases), put it
in a folder of its own and run it (see [below](install.md#the-windows-app)).

<a id="checking-a-download"></a>**Checking a download.** Every release has a `SHA256SUMS` file, and GitHub
records that the files were built from this repository by its own workflow.
To check, run `sha256sum -c SHA256SUMS` (on Windows,
`Get-FileHash HelixBoot.exe` and compare). With the GitHub CLI you can also run
`gh attestation verify HelixBoot.exe --repo Commanderx-code/helix-boot`.
Windows SmartScreen may still warn, because the `.exe` isn't code-signed yet.
The [code signing policy](code-signing.md) says how signed releases are
made, and has the privacy policy: what the app contacts, and what it changes
on your PC.

<a id="secure-boot"></a>**Secure Boot.** With *Secure Boot support* ticked (it is by default), the stick
starts with Secure Boot on. The first time on each PC, a blue screen says
*Verification failed: Security Violation*. That is expected, and is done once:

1. Press Enter on **OK**, then any key within 10 seconds.
2. Choose **Enroll key from disk**, then **VTOYEFI**, then
   **ENROLL_THIS_KEY_IN_MOKMANAGER.cer**.
3. Choose **Continue**, then **Yes**, then **Reboot**. The Helix menu opens.

Some tools still need Secure Boot turned off in the PC's firmware settings:
[which ones](tools.md#secure-boot).

**From a stick.** Every Helix Boot stick carries both apps in its `HelixBoot`
folder, so a stick can be updated, or its look changed, from any PC: run
`HelixBoot.exe` on Windows, or `bash HelixBoot.sh` on Linux.

**From a pack.** Already have a pack zip? No clone needed:
`unzip pack.zip 'installer/*'`, then `installer/install.sh`, or on Windows run
`installer\HelixBoot.exe` from beside the zip
([details](packs.md)).

## The Windows app

The same window runs on Linux (`HelixBoot-linux-x86_64`), where a stick is a mount point and
not a drive letter and Repair stick runs `fsck`.

<img src="windows-app.png" alt="The Helix Boot app on Windows" width="560">

`HelixBoot.exe` asks for admin rights, because installing Ventoy writes
to the disk.

1. Pick the USB stick from the drop-down. Only USB/SD disks are listed, never
   the one Windows is running from; a stick that already has Ventoy is picked
   for you.
2. **Install** erases the stick (you type its disk number to confirm), installs
   Ventoy and copies everything on. Tick **Install tests the stick first** to
   have it written full and read back before that (slow, but it finds a failing
   or fake stick). **Update** refreshes a stick you already
   have and keeps your files, including tools this PC has no copy of. It first
   shows what it will copy, remove and keep, and asks before changing anything.
3. **Look…** changes the selected stick's look: a preset theme, the
   icons, your own background (with a slider to darken it) and splash, with a
   preview of the boot menu. Nothing changes until **Apply to the stick**.
   **Save look…** keeps the look, with your own pictures and icons, in a small
   zip. **Load look…** puts it back, or onto another stick.
4. **Check stick** reads the whole stick back and compares every boot image and
   app with what was put there, so it finds a stick that's going bad. It needs
   no downloads. The next Update copies again whatever it finds damaged. If
   files go bad again after that, it tells you to replace the stick. An update
   reminds you when a stick has gone a month without a check.
5. **Repair stick** has Windows repair the stick's filesystem (`chkdsk /f`),
   for when an update or a check says it is damaged. It asks first.
6. **Tools…** is a list of every tool to tick, by category: what goes on the
   stick, without editing `local.toml`. It applies from the next Update.
7. **Eject**, beside Refresh, flushes what was written and ejects the stick, so
   it is safe to unplug.

![The Tools window: every tool to tick, by category](tools-window.png)

Check stick also watches the programs you add to the stick yourself, portable
apps for one. It remembers what each was and tells you when one has changed
since the last check: expected if you updated it, a warning if you didn't.

Some antivirus programs stop a few tools being written. ProduKey is one, which
is why it is off unless you tick it in **Tools…**. With such a tool ticked, the
app says so before an install and offers to leave it out; otherwise it is
tried, skipped if blocked, and named at the end.

The app keeps itself current too. When it starts it looks for a newer Helix
Boot and asks whether to get it, and **Check for update** under the version
number does that whenever you click it. The new program is downloaded from the
release, checked against the checksum GitHub records for it, and takes the
place of the one that is running; close the window and start it again.

Under the title the app says whether newer versions of your tools are out. It
looks at most every 6 hours, because GitHub limits how often a PC that isn't
signed in may ask. `check_for_updates = false` under `[settings]` in
`local.toml` turns that off; the [privacy policy](code-signing.md#privacy-policy)
lists everything the app contacts.

A stick is recognised whatever you have named its main partition: it is known
by Ventoy's own small `VTOYEFI` partition.

It uses the same engine as the Linux scripts: the same tool list, checksums,
theme and menu. Like the Linux scripts, Install and Update add a few lines to
Ventoy's own boot script on the stick, for the splash and for the two keys in
the menu's bottom row that open a power menu (L) and start Memtest86+ (F1).
If Windows won't let the app at Ventoy's partition, the stick starts as Ventoy
does and the row shows those keys as Ventoy has them, Language and Help. Your `local.toml` and `byo/` folder live next to the `.exe`, and
downloads are cached in `%LOCALAPPDATA%\HelixBoot`. The command line
works too: `HelixBoot.exe --help`.

**Tools from** chooses where Install and Update get the tools. *The internet*
downloads the free tools fresh; your own paid tools come along only if their
files are in the `byo` folder beside the `.exe`. *A pack* copies everything
from a pack zip with no downloads, your own tools included, and a pack next to
the `.exe` is chosen for you. From the command line, add
`--pack helix-boot-<version>-<date>.zip` to `--install` or `--update`; `--look E:\`
opens the Look window, or changes the look with `--theme`, `--icons` and so on
(`--export-look` / `--import-look` save and load one). `--check E:\` checks a
stick, and `--updates` lists the tools with newer versions.

**Get latest pack** in the Windows and Linux windows downloads the public
HelixPack from the Files page, or reuses files from a supported ZIP you already
have. It selects the verified result for Install or Update stick. In the Linux
terminal menu, choose **Download or update a public HelixPack**, or use
`./HelixBoot.sh install --online-pack` for a new stick and
`./HelixBoot.sh refresh --online-pack --from Helix.zip` for an existing one.

**The friends pack** is a private pack ([what it holds](packs.md#the-friends-pack)).
It needs a user name and password for the private part of the Files site, and
none is published there now. The command line still has it: on Linux,
`./install.sh --friends-pack`, `./refresh.sh --friends-pack` or
`./HelixBoot.sh friends-pack`; on Windows, `HelixBoot.exe --friends-pack`,
which asks for the sign-in in a dialog, not in the terminal.

**My private pack** is my own whole stick as one file, behind a sign-in that
only I have. **Get latest pack** asks **Get the public pack?**; answering no gets
this one. In the Linux terminal menu it is item 8. From the command line:
`--my-pack` on `./install.sh`, `./refresh.sh` or `HelixBoot.exe`, or
`./HelixBoot.sh my-pack`. With an older one here, chosen beside it or downloaded
before, only the files that changed are downloaded and the rest is copied from
it; that needs room for both. The result is always checked against the checksum
on the server. An interrupted download resumes, and a pack already here that is
the current one isn't downloaded again.

Each sign-in is remembered and asked again if rejected. `HelixBoot.exe
--forget-sign-in` clears both; on Linux, `--forget-sign-in` on `./install.sh`,
`./refresh.sh` or `./HelixBoot.sh online-pack` does. That option is command-line
only, with no button.
The Linux installer now checks for a USB stick before downloading a pack, so
nothing large is fetched with no stick to write it to. On Debian, tools in
`sbin` folders are now found for a normal user.
