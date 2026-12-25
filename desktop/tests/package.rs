//! What the package promises, without building one: package/try.sh does that in fresh containers.

use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command, Output};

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

struct Trial(PathBuf);

impl Trial {
    fn new(name: &str) -> Self {
        let dir = std::env::temp_dir().join(format!("ork {name} {}", std::process::id()));
        fs::create_dir_all(dir.join("archive")).unwrap();
        fs::create_dir_all(dir.join("home")).unwrap();
        for file in ["install", "orkestra.desktop", "orkestra.svg"] {
            fs::copy(package().join(file), dir.join("archive").join(file)).unwrap();
        }
        fs::write(dir.join("archive/orkestra-desktop"), "one").unwrap();
        Self(dir)
    }

    fn home(&self) -> PathBuf {
        self.0.join("home")
    }

    fn run(&self, script: &Path, args: &[&str]) -> Output {
        Command::new(script)
            .args(args)
            .env("HOME", self.home())
            .env_remove("XDG_DATA_HOME")
            .env_remove("XDG_STATE_HOME")
            .env_remove("SUDO_USER")
            .output()
            .unwrap()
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
    fs::write(app.join("of the old version"), "").unwrap();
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
