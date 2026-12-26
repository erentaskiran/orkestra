//! What the package promises, without building one: package/try.sh does that in fresh containers.

use std::fs;
use std::os::unix::fs::{PermissionsExt, symlink};
use std::path::{Path, PathBuf};
use std::process::{Command, Output, Stdio};
use std::sync::{Mutex, MutexGuard, PoisonError};

fn package() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("package")
}

fn read(path: impl AsRef<Path>) -> String {
    let path = path.as_ref();
    fs::read_to_string(path).unwrap_or_else(|e| panic!("{}: {e}", path.display()))
}

#[test]
fn the_release_is_built_with_the_rust_of_the_tests() {
    let toolchain = read(package().join("../rust-toolchain.toml"));
    let line = toolchain.lines().find(|l| l.starts_with("channel"));
    let channel = line.and_then(|l| l.split('"').nth(1)).unwrap();
    let script = read(package().join("ubuntu.sh"));
    assert!(
        script.contains(&format!(" rust-{channel}-x86_64-unknown-linux-gnu.tar.xz ")),
        "package/ubuntu.sh fetches another Rust than {channel}: change its name and its SHA-256"
    );
}

/// The second step of the setup is a line with curl. A recommendation can be left out without a word.
#[test]
fn both_packages_bring_every_program_of_the_setup() {
    let recipe = read(package().join("nfpm.yaml"));
    let depends: Vec<_> = recipe.split("    depends:\n").skip(1).collect();
    assert_eq!(depends.len(), 2);
    for part in depends {
        let needed = part.split("    recommends:").next().unwrap();
        for program in ["git ", "python3 ", "bubblewrap\n", "socat\n", "curl\n"] {
            assert!(needed.contains(&format!("      - {program}")), "{program}");
        }
    }
}

#[test]
fn both_packages_put_the_program_on_path() {
    let recipe = read(package().join("nfpm.yaml"));
    let link = "  - src: /usr/lib/orkestra-desktop/orkestra-desktop\n    dst: /usr/bin/orkestra-desktop\n    type: symlink\n  - ";
    assert!(recipe.contains(link));
}

/// The desktop finds name and icon of a window through its app id.
#[test]
fn the_menu_entry_belongs_to_the_window() {
    let main = read(package().join("../src/main.rs"));
    let id = main.split("app_id: Some(\"").nth(1).unwrap();
    let id = id.split('"').next().unwrap();
    let entry = read(package().join(format!("{id}.desktop")));
    for line in [format!("Icon={id}"), format!("StartupWMClass={id}")] {
        assert!(entry.lines().any(|l| l == line), "no {line}");
    }
    assert!(package().join(format!("{id}.svg")).is_file());
}

/// One test at a time: a program started by another thread would inherit the open file of a script
/// that is being written here, and the script could then not be started ("Text file busy").
static ALONE: Mutex<()> = Mutex::new(());

fn alone() -> MutexGuard<'static, ()> {
    ALONE.lock().unwrap_or_else(PoisonError::into_inner)
}

/// Where the install puts a copy together, and takes one apart.
const NEW: &str = ".orkestra-install.new";

struct Trial(PathBuf, #[allow(dead_code)] MutexGuard<'static, ()>);

fn said(output: &Output) -> String {
    let mut text = String::from_utf8_lossy(&output.stdout).into_owned();
    text.push_str(&String::from_utf8_lossy(&output.stderr));
    text
}

impl Trial {
    fn new(name: &str) -> Self {
        let alone = alone();
        let dir = std::env::temp_dir().join(format!("ork {name} {}", std::process::id()));
        fs::create_dir_all(dir.join("archive")).unwrap();
        fs::create_dir_all(dir.join("home")).unwrap();
        for file in ["install", "orkestra.desktop", "orkestra.svg"] {
            fs::copy(package().join(file), dir.join("archive").join(file)).unwrap();
        }
        fs::write(dir.join("archive/orkestra-desktop"), "one").unwrap();
        Self(dir, alone)
    }

    fn home(&self) -> PathBuf {
        self.0.join("home")
    }

    fn command(&self, script: &Path, args: &[&str]) -> Command {
        let mut command = Command::new(script);
        command
            .args(args)
            .env("HOME", self.home())
            .env_remove("XDG_DATA_HOME")
            .env_remove("XDG_STATE_HOME")
            .env_remove("SUDO_USER");
        command
    }

    fn run(&self, script: &Path, args: &[&str]) -> Output {
        self.command(script, args).output().unwrap()
    }

    fn script(&self) -> PathBuf {
        self.0.join("archive/install")
    }

    fn app(&self) -> PathBuf {
        self.home().join(".local/lib/orkestra-desktop")
    }

    fn beside(&self, end: &str) -> PathBuf {
        self.home()
            .join(format!(".local/lib/orkestra-desktop{end}"))
    }

    fn entry(&self) -> PathBuf {
        self.home()
            .join(".local/share/applications/orkestra.desktop")
    }

    fn icon(&self) -> PathBuf {
        let icons = ".local/share/icons/hicolor/scalable/apps/orkestra.svg";
        self.home().join(icons)
    }

    fn put(&self, path: &Path, text: &str) {
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        fs::write(path, text).unwrap();
    }

    fn install(&self, version: &str) -> String {
        fs::write(self.0.join("archive/orkestra-desktop"), version).unwrap();
        let output = self.run(&self.script(), &[]);
        assert!(output.status.success(), "{output:?}");
        said(&output)
    }

    /// Every path below the home, but for the folders that a home has anyway.
    fn all(&self) -> Vec<String> {
        let out = Command::new("find").arg(self.home()).output().unwrap();
        let home = self.home().display().to_string();
        let mut all: Vec<_> = said(&out)
            .lines()
            .map(|l| l.replacen(&home, "", 1))
            .filter(|l| !["", "/.local", "/.local/share"].contains(&l.as_str()))
            .collect();
        all.sort();
        all
    }

    /// Programs that count the steps of a script and end it, with `signal`, before step `at`.
    fn stopping(&self, signal: &str, at: usize) -> PathBuf {
        let folder = self.0.join("steps");
        fs::remove_dir_all(&folder).ok();
        fs::create_dir_all(&folder).unwrap();
        let count = folder.join("count");
        fs::write(&count, "").unwrap();
        for name in ["mkdir", "mv", "cp", "rm", "rmdir", "find", "awk", "touch"] {
            let real = ["/usr/bin", "/bin"].map(|d| Path::new(d).join(name));
            let real = real.iter().find(|p| p.is_file()).unwrap();
            let shim = folder.join(name);
            let text = format!(
                "#!/bin/sh\necho x >> '{c}'\nif [ $(wc -l < '{c}') -eq {at} ]; then kill -{signal} $PPID; exit 1; fi\nexec {r} \"$@\"\n",
                c = count.display(),
                r = real.display()
            );
            fs::write(&shim, text).unwrap();
            fs::set_permissions(&shim, fs::Permissions::from_mode(0o755)).unwrap();
        }
        folder
    }

    fn stopped(&self, args: &[&str], signal: &str, at: usize) -> Output {
        let steps = self.stopping(signal, at);
        let path = format!("{}:{}", steps.display(), std::env::var("PATH").unwrap());
        let mut command = self.command(&self.script(), args);
        command.env("PATH", path).output().unwrap()
    }
}

impl Drop for Trial {
    fn drop(&mut self) {
        fs::remove_dir_all(&self.0).ok();
    }
}

#[test]
fn the_archive_installs_updates_and_leaves_nothing() {
    let trial = Trial::new("install");
    let script = trial.0.join("archive/install");
    let app = trial.home().join(".local/lib/orkestra-desktop");
    fs::write(trial.0.join("archive/of the old version"), "").unwrap();
    let first = trial.run(&script, &[]);
    assert!(first.status.success(), "{first:?}");
    assert_eq!(read(app.join("orkestra-desktop")), "one");
    let entry = read(
        trial
            .home()
            .join(".local/share/applications/orkestra.desktop"),
    );
    let exec = format!("Exec=\"{}/orkestra-desktop\"", app.display());
    assert!(entry.lines().any(|l| l == exec), "{entry}");

    fs::write(trial.0.join("archive/orkestra-desktop"), "two").unwrap();
    fs::remove_file(trial.0.join("archive/of the old version")).unwrap();
    trial.put(&app.join("ork/__pycache__/x.pyc"), "of a start of ork");
    assert!(trial.run(&script, &[]).status.success());
    assert_eq!(read(app.join("orkestra-desktop")), "two");
    assert!(!app.join("of the old version").exists());

    let itself = trial.run(&app.join("install"), &[]);
    assert!(!itself.status.success());
    assert_eq!(read(app.join("orkestra-desktop")), "two");

    assert!(
        trial
            .run(&app.join("install"), &["--remove"])
            .status
            .success()
    );
    let left: Vec<_> = fs::read_dir(trial.home().join(".local/share"))
        .into_iter()
        .chain(fs::read_dir(trial.home().join(".local/lib")))
        .flatten()
        .collect();
    assert!(left.is_empty(), "{left:?}");
}

#[test]
fn removal_keeps_what_others_put_there() {
    let trial = Trial::new("others");
    let icons = trial
        .home()
        .join(".local/share/icons/hicolor/scalable/apps");
    fs::create_dir_all(&icons).unwrap();
    fs::write(icons.join("other.svg"), "").unwrap();
    let script = trial.0.join("archive/install");
    assert!(trial.run(&script, &[]).status.success());
    assert!(icons.join("orkestra.svg").is_file());
    assert!(trial.run(&script, &["--remove"]).status.success());
    assert!(!icons.join("orkestra.svg").exists());
    assert!(icons.join("other.svg").is_file());
}

#[test]
fn what_the_install_did_not_make_stops_it() {
    let trial = Trial::new("foreign");
    let lib = trial.home().join(".local/lib");
    for folder in [trial.app(), trial.beside(".old"), lib.join(NEW)] {
        let mine = folder.join("mine.txt");
        trial.put(&mine, "work of years");
        let before = trial.all();
        for args in [&[][..], &["--remove"]] {
            let output = trial.run(&trial.script(), args);
            assert!(!output.status.success());
            let path = folder.display().to_string();
            assert!(said(&output).contains(&path), "{output:?}");
            assert_eq!(trial.all(), before);
        }
        fs::remove_dir_all(&folder).unwrap();
    }
    let elsewhere = trial.home().join("elsewhere");
    trial.put(&elsewhere.join("mine.txt"), "");
    symlink(&elsewhere, trial.app()).unwrap();
    for args in [&[][..], &["--remove"]] {
        assert!(!trial.run(&trial.script(), args).status.success());
        assert!(elsewhere.join("mine.txt").is_file() && trial.app().is_symlink());
    }
}

#[test]
fn a_menu_entry_of_the_user_stays() {
    let trial = Trial::new("entry");
    let own = "[Desktop Entry]\nExec=/opt/mine\n";
    trial.put(&trial.entry(), own);
    trial.put(&trial.icon(), "my icon");
    let output = trial.run(&trial.script(), &["--remove"]);
    assert!(said(&output).contains("not installed"), "{output:?}");
    let said = trial.install("one");
    assert!(said.contains(&format!("kept    {}", trial.entry().display())));
    trial.install("two");
    assert!(trial.run(&trial.script(), &["--remove"]).status.success());
    assert_eq!(
        (read(trial.entry()).as_str(), read(trial.icon()).as_str()),
        (own, "my icon")
    );
    assert!(!trial.app().exists());
}

#[test]
fn an_icon_of_the_user_stays_beside_our_entry() {
    let trial = Trial::new("icon");
    trial.put(&trial.icon(), "my icon");
    trial.install("one");
    trial.install("two");
    assert!(trial.entry().is_file());
    assert!(trial.run(&trial.script(), &["--remove"]).status.success());
    assert_eq!(read(trial.icon()), "my icon");
    assert!(!trial.entry().exists());
}

#[test]
fn an_entry_that_the_user_changed_is_named_and_stays() {
    let trial = Trial::new("changed");
    trial.install("one");
    let changed = read(trial.entry()).replace("Exec=", "Exec=env ORK_STATE=/x ");
    fs::write(trial.entry(), &changed).unwrap();
    trial.install("two");
    let output = trial.run(&trial.script(), &["--remove"]);
    for path in [trial.entry(), trial.icon()] {
        assert!(
            said(&output).contains(&format!("left    {}", path.display())),
            "{output:?}"
        );
    }
    assert_eq!(read(trial.entry()), changed);
}

#[test]
fn nothing_is_written_through_a_link() {
    let trial = Trial::new("links");
    let targets = ["entry", "icon"].map(|n| trial.home().join(n));
    for (link, target) in [trial.entry(), trial.icon()].iter().zip(&targets) {
        trial.put(target, "not yours");
        fs::create_dir_all(link.parent().unwrap()).unwrap();
        symlink(target, link).unwrap();
    }
    trial.install("one");
    assert!(targets.iter().all(|t| read(t) == "not yours"));

    drop(trial);

    let trial = Trial::new("own links");
    trial.install("one");
    let target = trial.home().join("moved");
    for link in [trial.entry(), trial.icon()] {
        fs::copy(&link, &target).unwrap();
        fs::remove_file(&link).unwrap();
        symlink(&target, &link).unwrap();
        let before = read(&target);
        assert!(
            trial
                .install("two")
                .contains(&format!("kept    {}", link.display()))
        );
        assert!(link.is_symlink());
        assert_eq!(read(&target), before);
        fs::remove_file(&link).unwrap();
    }
}

#[test]
fn a_changed_entry_or_icon_with_the_same_exec_line_stays() {
    let trial = Trial::new("details");
    trial.install("one");
    let changed = read(trial.entry()).replace("Name=ork", "Name=mine") + "X-Mine=1\n";
    for (path, text) in [(trial.icon(), "my icon"), (trial.entry(), changed.as_str())] {
        fs::write(&path, text).unwrap();
        let output = trial.install("two");
        assert!(
            output.contains(&format!("kept    {}", path.display())),
            "{output}"
        );
        assert_eq!(read(&path), text);
    }
    let output = said(&trial.run(&trial.script(), &["--remove"]));
    for path in [trial.entry(), trial.icon()] {
        assert!(
            output.contains(&format!("left    {}", path.display())),
            "{output}"
        );
    }
    assert_eq!(read(trial.entry()), changed);
    assert_eq!(read(trial.icon()), "my icon");
}

#[test]
fn an_unchanged_entry_and_icon_of_an_older_version_are_replaced() {
    let trial = Trial::new("older");
    trial.install("one");
    for name in ["orkestra.desktop", "orkestra.svg"] {
        let path = trial.0.join("archive").join(name);
        let newer = read(&path) + "\n";
        fs::write(path, newer + "newer\n").unwrap();
    }
    trial.install("two");
    assert!(read(trial.entry()).ends_with("newer\n"));
    assert!(read(trial.icon()).ends_with("newer\n"));
    assert!(trial.run(&trial.script(), &["--remove"]).status.success());
    assert_eq!(trial.all(), [""; 0]);
}

#[test]
fn a_file_of_the_user_in_the_folder_of_the_app_stops_it() {
    let trial = Trial::new("inside");
    trial.install("one");
    for name in ["notes.txt", "orkestra.svg"] {
        let path = trial.app().join(name);
        let ours = fs::read(&path).ok();
        fs::write(&path, "mine").unwrap();
        let before = trial.all();
        for args in [&[][..], &["--remove"]] {
            let output = trial.run(&trial.script(), args);
            assert!(
                !output.status.success() && said(&output).contains(name),
                "{output:?}"
            );
            assert_eq!(
                (read(&path).as_str(), trial.all()),
                ("mine", before.clone())
            );
        }
        match ours {
            Some(bytes) => fs::write(&path, bytes).unwrap(),
            None => fs::remove_file(&path).unwrap(),
        }
    }
    trial.install("two");
}

#[test]
fn only_folders_that_it_made_are_removed() {
    let trial = Trial::new("folders");
    let share = trial.home().join(".local/share");
    let own = [
        trial.home().join(".local/lib"),
        share.join("applications"),
        share.join("icons/hicolor"),
    ];
    for folder in &own {
        fs::create_dir_all(folder).unwrap();
    }
    let before = trial.all();
    trial.install("one");
    trial.install("two");
    assert!(trial.run(&trial.script(), &["--remove"]).status.success());
    assert_eq!(trial.all(), before);
    fs::create_dir(trial.app()).unwrap();
    assert!(!trial.run(&trial.script(), &["--remove"]).status.success());
    assert!(trial.app().is_dir());
}

#[test]
fn a_mark_cannot_name_other_files() {
    let trial = Trial::new("mark");
    trial.install("one");
    let precious = trial.home().join("precious");
    trial.put(&precious.join("file"), "");
    let mark = trial.app().join(".made-by-orkestra-install");
    let sum = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855";
    let more = format!(
        "entry {0}/file\nicon {0}/file\nentry {sum}\nmade ../../../precious\n",
        precious.display()
    );
    fs::write(&mark, read(&mark) + &more).unwrap();
    assert!(trial.run(&trial.script(), &["--remove"]).status.success());
    assert!(precious.join("file").is_file());
}

/// Killed without a chance to clean up, before each of its steps in turn.
#[test]
fn an_update_that_is_killed_can_be_done_again() {
    for (signal, name) in [("KILL", "killed"), ("TERM", "ended")] {
        let trial = Trial::new(name);
        let old = format!("{}/install", trial.beside(".old").display());
        let mut steps = 0;
        loop {
            steps += 1;
            trial.install("one");
            fs::write(trial.0.join("archive/orkestra-desktop"), "two").unwrap();
            let output = trial.stopped(&[], signal, steps);
            if output.status.success() && said(&output).contains("installed ") {
                let count = read(trial.0.join("steps/count")).lines().count();
                if count < steps {
                    break;
                }
            }
            let app = trial.app().join("orkestra-desktop");
            if app.exists() {
                assert!(["one", "two"].contains(&read(&app).as_str()));
                assert!(trial.app().join("install").is_file());
            } else {
                assert_eq!(signal, "KILL", "step {steps}: {output:?}");
                assert!(said(&output).contains(&old), "step {steps}: {output:?}");
                let back = trial.run(Path::new(&old), &[]);
                assert!(back.status.success(), "step {steps}: {back:?}");
                assert_eq!(read(&app), "one");
            }
            trial.install("two");
            assert_eq!(read(&app), "two", "step {steps}");
            assert!(!trial.app().with_file_name(NEW).exists() && !trial.beside(".old").exists());
            assert!(trial.run(&trial.script(), &["--remove"]).status.success());
            assert_eq!(trial.all(), [""; 0], "step {steps}");
        }
        assert!(steps > 12, "only {steps} steps");
    }
}

#[test]
fn a_first_install_or_a_removal_that_is_killed_can_be_done_again() {
    let trial = Trial::new("first");
    let mut bare = 0;
    for (args, prepare) in [(&[][..], false), (&["--remove"][..], true)] {
        for step in 1.. {
            if prepare {
                trial.install("one");
            }
            let output = trial.stopped(args, "KILL", step);
            let count = read(trial.0.join("steps/count")).lines().count();
            assert!(trial.run(&trial.script(), &["--remove"]).status.success());
            let mut left = trial.all();
            if left == ["/.local/lib"] {
                fs::remove_dir(trial.home().join(".local/lib")).unwrap();
                bare += 1;
                left.clear();
            }
            assert_eq!(left, [""; 0], "{args:?} step {step}: {output:?}");
            if count < step {
                assert!(step > 5);
                break;
            }
        }
    }
    assert!(bare <= 3, "{bare} times an empty folder stayed");
}

/// The program that the next test installs under the name of the app: this file itself, since the
/// programs of a system may be one file that looks at its name.
#[test]
#[ignore = "only started by the next test"]
fn an_open_window() {
    std::thread::sleep(std::time::Duration::from_secs(60));
}

#[test]
fn an_open_window_goes_on_during_an_update() {
    let trial = Trial::new("open");
    let archive = trial.0.join("archive/orkestra-desktop");
    fs::remove_file(&archive).unwrap();
    fs::copy(std::env::current_exe().unwrap(), &archive).unwrap();
    assert!(trial.run(&trial.script(), &[]).status.success());
    let mut window = Command::new(trial.app().join("orkestra-desktop"));
    let mut window = window
        .args(["--exact", "an_open_window", "--ignored"])
        .stdout(Stdio::null())
        .spawn()
        .unwrap();
    fs::remove_file(&archive).unwrap();
    std::thread::sleep(std::time::Duration::from_millis(300));
    trial.install("two");
    std::thread::sleep(std::time::Duration::from_millis(300));
    let goes_on = window.try_wait().unwrap().is_none();
    window.kill().unwrap();
    window.wait().unwrap();
    assert!(goes_on);
    assert_eq!(read(trial.app().join("orkestra-desktop")), "two");
}

#[test]
fn an_exported_cdpath_changes_nothing() {
    let trial = Trial::new("cdpath");
    let mut command = trial.command(Path::new("archive/install"), &[]);
    let output = command
        .current_dir(&trial.0)
        .env("CDPATH", format!("{}:.", trial.0.display()))
        .output()
        .unwrap();
    assert!(output.status.success(), "{output:?}");
    assert_eq!(read(trial.app().join("orkestra-desktop")), "one");
}

#[test]
fn a_data_folder_that_moved_leaves_nothing_behind() {
    let trial = Trial::new("moved");
    let other = trial.home().join("data");
    let installed = |data: Option<&Path>, args: &[&str]| {
        let mut command = trial.command(&trial.script(), args);
        if let Some(data) = data {
            command.env("XDG_DATA_HOME", data);
        }
        assert!(command.output().unwrap().status.success());
    };
    installed(Some(&other), &[]);
    assert!(other.join("applications/orkestra.desktop").is_file());
    installed(None, &[]);
    assert!(!other.join("applications").exists() && trial.entry().is_file());
    installed(Some(&other), &["--remove"]);
    fs::remove_dir(&other).unwrap();
    assert_eq!(trial.all(), [""; 0]);
}

fn window(args: &[&str], display: Option<&str>) -> (Option<i32>, String) {
    let mut command = Command::new(env!("CARGO_BIN_EXE_orkestra-desktop"));
    for name in ["WAYLAND_DISPLAY", "WAYLAND_SOCKET", "DISPLAY"] {
        command.env_remove(name);
    }
    if let Some(display) = display {
        command.env("DISPLAY", display);
    }
    let output = command.args(args).output().unwrap();
    (output.status.code(), said(&output))
}

#[test]
fn a_dead_display_gives_a_sentence_and_help_needs_none() {
    let _alone = alone();
    let (code, text) = window(&[], Some(":7654"));
    assert_eq!(code, Some(1), "{text}");
    assert!(
        text.starts_with("orkestra-desktop needs a display: "),
        "{text}"
    );
    assert_eq!(text.lines().count(), 1, "{text}");
    for (arg, word) in [
        ("--help", "ORK_PROGRAM"),
        ("--version", "orkestra-desktop "),
    ] {
        let (code, text) = window(&[arg], None);
        assert_eq!(code, Some(0));
        assert!(text.contains(word), "{text}");
    }
}
