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

The menu then has the entry **ork**. The packages also bring what `ork loop` needs from the system: git, Python, `bubblewrap`, `socat` and `curl`, and a Vulkan driver for the window. The archive goes to `~/.local/lib/orkestra-desktop`, needs no root, and prints a command when something is missing. Where the desktop gives a window no title bar, as GNOME does, the window draws its own: drag it to move, click it twice to maximise. When no window comes, start the program in a terminal; it says why. After a package that is `orkestra-desktop`, after the archive `~/.local/lib/orkestra-desktop/orkestra-desktop`.

The first start opens the setup when ork has no work on this machine yet: seven steps from the system packages to the first task. The window installs the ork that it brought into `~/.local`, but not when it finds another one; then it says which. It asks before anything that costs money, and shows commands that need `sudo` for you to run. Later, `Ctrl+K` opens the page of ork itself, with each of these steps. [Setup](setup.md) has the same without the window.

For an update, do the same with the newer file. The window does not look for updates. When it brings a newer ork than the one it installed, it offers that in a line at the top. It may be open meanwhile; the next start is the new one. When the ork on your machine is too old for the window, a page says how to update that one: with git when it came from there, else with the ork that the package brings. The archive replaces and removes only what it made itself: it stops and names the files when `~/.local/lib/orkestra-desktop` has others or changed ones in it, and keeps and names a menu entry or icon that you changed.

## Use it

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/window-inside-dark.png">
  <img src="images/window-inside-light.png" alt="The window with one work open, called Search finds words with a typo. Left of the line of now its lines of code run as strings from its plan on: thin while they are written, heavier after the tests, with a red cross where the review found a bug and two yellow strings that repair it. Right of the line stand its state, 8 tests pass, its cost, 6.50 dollars, and the code itself. Above it another work waits for a decision, and below it three more are at work.">
</picture>

The upright line is now, and the time stands on it. To its left the past flows as a river: each string is a line of code from the second it was written, and it gets heavier with each test, check and review that it survives. To its right stand the words: what each work does now, and its newest lines in the same weight. A merged work bends down into `main`, the ground, where its picture stays for 8 hours. Yellow was written just now, red has failed or ended, and the one dark field, or bright one in the dark colours, is a question that needs you.

Everything works with keys, and each key that is drawn can be clicked. What you give goes to ork after 8 seconds; until then `←` takes it back. Only a pause or a stop goes out at once; `←` then lets the works go on.

| Key | Does |
|---|---|
| `↑` `↓` | choose a work; in a work: scroll |
| `Enter` | do what is prepared, else open what is chosen; in a work: its whole change |
| `Esc` | back; it never changes what the agents do |
| `→` `x` `w` | prepare yes, no, or your own words for a question |
| `1` to `4` | choose an answer, a step of the pause, or what becomes of a work that ended |
| `←` | take back what is prepared, or what you did in the last 8 seconds |
| `n` | new work: a sentence or the number of an issue |
| `x` | take a waiting work out of the queue; put an ended one away |
| `p`, `Shift+p` | pause or stop all works, or only the chosen one |
| `d` | the day, and once more the last two weeks |
| `f` `t` | find code, words, titles or a number; go to a time |
| `PgUp` `PgDn` `Space` | the event before, the next one; play the past |
| `Ctrl+I` | in a work: what it was told, and its steps |
| `Ctrl+K` | ork itself: login, runner, projects, colours |
| `Ctrl+T` `Ctrl+Q` | dark or light; close the window |
| `?` | these keys |

The wheel goes through time on the left and through the list on the right; `Ctrl` and the wheel show more or less time.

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
