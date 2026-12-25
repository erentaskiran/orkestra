# The desktop window

The window shows what the loops of ork do, and lets you answer what they ask. It is for Linux on x86-64, with Wayland or X11. The [releases](https://github.com/erentaskiran/orkestra/releases) have it in three forms, each with the version in its name.

| Your system | File |
|---|---|
| Ubuntu 22.04 or newer, Debian 12 or newer | `orkestra-desktop_<version>_amd64.deb` |
| Fedora | `orkestra-desktop-<version>-1.x86_64.rpm` |
| Others with glibc 2.35 or newer, or no root | `orkestra-desktop-<version>-linux-x86_64.tar.gz` |

Take one form, not two: a copy in your home directory hides the one of the system in the menu.

## Install

Download the file and `SHA256SUMS` into one folder, and check the file there:

```bash
sha256sum -c --ignore-missing SHA256SUMS
```

Then, in the same folder, one of these:

```bash
sudo apt install ./orkestra-desktop_*_amd64.deb       # Ubuntu, Debian
sudo dnf install ./orkestra-desktop-*.x86_64.rpm      # Fedora
tar xf orkestra-desktop-*-linux-x86_64.tar.gz && orkestra-desktop-*/install   # others
```

The menu then has the entry **ork**. The packages also bring what `ork loop` needs from the system: git, Python, `bubblewrap`, `socat` and `curl`, and a Vulkan driver for the window. The archive goes to `~/.local/lib/orkestra-desktop`, needs no root, and prints a command when something is missing. Where the desktop gives a window no title bar, as GNOME does, the window draws its own: drag it to move, click it twice to maximise. When no window comes, start the program in a terminal; it says why.

The first start opens the setup when ork has no work on this machine yet: seven steps from the system packages to the first task. The window installs the ork that it brought into `~/.local`, but not when it finds another one; then it says which. It asks before anything that costs money, and shows commands that need `sudo` for you to run. Later, `Ctrl+K` and "Show the setup of ork" opens it again. [Setup](setup.md) has the same without the window.

For an update, do the same with the newer file. The window does not look for updates. When it brings a newer ork than the one it installed, it offers that in a line at the top. It may be open meanwhile; the next start is the new one. The archive replaces and removes only what it made itself: it stops and names the files when `~/.local/lib/orkestra-desktop` has others or changed ones in it, and keeps and names a menu entry or icon that you changed.

## Licences

The folder `licenses/` beside the program has `LICENSE` of orkestra itself, `third-party.txt` with every Rust crate in the program, its licence, its text and its source, `rust-library.html` for the library of Rust, and the licences of the two fonts. That is `/usr/lib/orkestra-desktop/licenses`, also reachable as `/usr/share/doc/orkestra-desktop/licenses` (Ubuntu, Debian) or `/usr/share/licenses/orkestra-desktop` (Fedora), and `~/.local/lib/orkestra-desktop/licenses` for the archive.

## Remove

```bash
sudo apt remove orkestra-desktop                      # Ubuntu, Debian
sudo dnf remove orkestra-desktop                      # Fedora
~/.local/lib/orkestra-desktop/install --remove        # the archive
```

**On Fedora this also removes `gh`, `socat` and whatever else came with the package**, when nothing else needs it. A runner that is still on needs them: without `socat` no step starts, and without `gh` nothing reaches GitHub. To go on with ork without the window, keep them:

```bash
sudo dnf remove --no-autoremove orkestra-desktop
sudo dnf mark user bubblewrap curl gh git socat       # else a later dnf autoremove takes them
```

On Ubuntu and Debian they stay until you run `apt autoremove`. `sudo apt-mark manual bubblewrap curl gh git socat` keeps them for good.

One file of your own stays: `~/.local/state/orkestra-desktop/window.json`, with the theme and the answers that you have not sent. ork itself, its database and its service are not touched; [Setup](setup.md#install-update-uninstall) says how to remove those.
