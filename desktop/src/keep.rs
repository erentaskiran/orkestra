//! What the window remembers when it is closed: the drafts and the theme. One file of its own, never
//! one of ork.

use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::BTreeMap;
use std::ffi::OsString;
use std::fs::{self, DirBuilder, OpenOptions};
use std::io::{self, Write as _};
use std::os::unix::fs::{DirBuilderExt, OpenOptionsExt};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, PoisonError};

use crate::act::Draft;
use crate::guide::Memory;

type Drafts = BTreeMap<u32, Draft>;

#[derive(Clone, Debug, PartialEq)]
pub struct Kept {
    pub dark: bool,
    pub drafts: Drafts,
    pub setup: Memory,
}

/// Loops of two states of ork have the same numbers, so each state has drafts of its own. They are
/// read one by one, so that an odd one costs no other.
#[derive(Serialize, Deserialize)]
struct File {
    dark: bool,
    drafts: BTreeMap<String, Value>,
    /// How far the setup of each state is.
    #[serde(default)]
    setup: BTreeMap<String, Value>,
}

pub struct Keeper {
    path: Option<PathBuf>,
    state: String,
    last: Kept,
    given: u64,
    written: Arc<Mutex<u64>>,
    failed: Arc<AtomicBool>,
}

/// One version of the file on its way to the disk.
pub struct Save {
    path: PathBuf,
    state: String,
    kept: Kept,
    number: u64,
    written: Arc<Mutex<u64>>,
    failed: Arc<AtomicBool>,
}

fn read(path: &Path) -> Option<File> {
    serde_json::from_slice(&fs::read(path).ok()?).ok()
}

fn drafts_of(value: Value) -> Drafts {
    let Value::Object(entries) = value else {
        return Drafts::new();
    };
    let read = |(id, draft): (String, Value)| {
        Some((id.parse().ok()?, serde_json::from_value(draft).ok()?))
    };
    entries.into_iter().filter_map(read).collect()
}

fn place(env: &impl Fn(&str) -> Option<OsString>) -> Option<PathBuf> {
    let base = env("XDG_STATE_HOME").map(PathBuf::from);
    let base = base.filter(|p| p.is_absolute()).or_else(|| {
        let home = env("HOME").map(PathBuf::from);
        Some(home.filter(|p| p.is_absolute())?.join(".local/state"))
    });
    Some(base?.join("orkestra-desktop/window.json"))
}

impl Keeper {
    /// Reads what was kept. A file that is missing or broken is as good as an empty one.
    pub fn open(env: impl Fn(&str) -> Option<OsString>) -> Self {
        let path = place(&env);
        let state = env("ORK_STATE").unwrap_or_default();
        let state = state.to_string_lossy().into_owned();
        let mut file = path.as_deref().and_then(read);
        let setup = file.as_mut().and_then(|f| f.setup.remove(&state));
        let last = Kept {
            dark: file.as_ref().is_none_or(|f| f.dark),
            setup: setup
                .and_then(|s| serde_json::from_value(s).ok())
                .unwrap_or_default(),
            drafts: file
                .and_then(|mut f| f.drafts.remove(&state))
                .map(drafts_of)
                .unwrap_or_default(),
        };
        Self {
            failed: Arc::new(AtomicBool::new(path.is_none())),
            path,
            state,
            last,
            given: 0,
            written: Arc::default(),
        }
    }

    pub fn kept(&self) -> &Kept {
        &self.last
    }

    /// Whether the last try to write did not work.
    pub fn fails(&self) -> bool {
        self.failed.load(Ordering::Relaxed)
    }

    /// The save that is needed when something has changed.
    pub fn changed(&mut self, kept: Kept) -> Option<Save> {
        (kept != self.last).then(|| self.save(kept)).flatten()
    }

    /// The save before the end: also when the newest one failed or has not run yet, but not when
    /// nothing is new, because another window may have written since.
    pub fn last(&mut self, kept: Kept) -> Option<Save> {
        let written = *self.written.lock().unwrap_or_else(PoisonError::into_inner);
        (kept != self.last || written < self.given)
            .then(|| self.save(kept))
            .flatten()
    }

    fn save(&mut self, kept: Kept) -> Option<Save> {
        self.last = kept.clone();
        self.given += 1;
        Some(Save {
            path: self.path.clone()?,
            state: self.state.clone(),
            kept,
            number: self.given,
            written: self.written.clone(),
            failed: self.failed.clone(),
        })
    }
}

impl Save {
    /// Writes the file. Blocks. An older save that runs after a newer one does nothing.
    pub fn run(self) {
        let mut written = self.written.lock().unwrap_or_else(PoisonError::into_inner);
        if self.number > *written {
            let done = self.write();
            self.failed.store(done.is_err(), Ordering::Relaxed);
            if done.is_ok() {
                *written = self.number;
            }
        }
    }

    /// Into a new file first, which then takes the place of the old one in one step.
    fn write(&self) -> io::Result<()> {
        let folder = self.path.parent().ok_or(io::ErrorKind::InvalidInput)?;
        DirBuilder::new()
            .recursive(true)
            .mode(0o700)
            .create(folder)?;
        let there = read(&self.path).map(|f| (f.drafts, f.setup));
        let (mut drafts, mut setup) = there.unwrap_or_default();
        match self.kept.drafts.is_empty() {
            true => drafts.remove(&self.state),
            false => drafts.insert(self.state.clone(), serde_json::to_value(&self.kept.drafts)?),
        };
        setup.insert(self.state.clone(), serde_json::to_value(&self.kept.setup)?);
        let dark = self.kept.dark;
        let text = serde_json::to_vec(&File {
            dark,
            drafts,
            setup,
        })?;
        let new = self
            .path
            .with_extension(format!("{}.new", std::process::id()));
        fs::remove_file(&new).ok();
        let done = (|| {
            let mut file = OpenOptions::new()
                .write(true)
                .create_new(true)
                .mode(0o600)
                .open(&new)?;
            file.write_all(&text)?;
            file.sync_all()?;
            fs::rename(&new, &self.path)
        })();
        if done.is_err() {
            fs::remove_file(&new).ok();
        }
        done
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::PermissionsExt;

    struct Folder(PathBuf);

    impl Folder {
        fn new(name: &str) -> Self {
            let name = format!("ork-desktop-keep-{}-{name}", std::process::id());
            let folder = std::env::temp_dir().join(name);
            fs::create_dir_all(&folder).unwrap();
            Folder(folder)
        }

        fn open(&self, state: &str) -> Keeper {
            Keeper::open(|k| match k {
                "XDG_STATE_HOME" => Some(self.0.clone().into()),
                "ORK_STATE" => Some(state.into()),
                _ => None,
            })
        }

        fn file(&self) -> PathBuf {
            self.0.join("orkestra-desktop/window.json")
        }
    }

    impl Drop for Folder {
        fn drop(&mut self) {
            fs::remove_dir_all(&self.0).ok();
        }
    }

    fn kept(dark: bool, text: &str) -> Kept {
        let draft = Draft {
            text: text.into(),
            since: Some(5),
            ..Draft::default()
        };
        Kept {
            dark,
            drafts: [(377, draft)].into(),
            setup: Memory::default(),
        }
    }

    #[test]
    fn each_state_has_its_own_setup_and_a_file_of_an_older_window_is_read() {
        let folder = Folder::new("setup");
        let mut one = folder.open("/a");
        let mut new = kept(true, "x");
        new.setup.open = true;
        new.setup.job = Some("app".into());
        one.changed(new.clone()).unwrap().run();
        assert_eq!(folder.open("/a").kept(), &new);
        assert_eq!(folder.open("/b").kept().setup, Memory::default());
        fs::write(folder.file(), r#"{"dark":false,"drafts":{}}"#).unwrap();
        let old = folder.open("/a");
        assert_eq!(
            (old.kept().dark, &old.kept().setup),
            (false, &Memory::default())
        );
        fs::write(
            folder.file(),
            r#"{"dark":false,"drafts":{},"setup":{"/a":7}}"#,
        )
        .unwrap();
        assert_eq!(folder.open("/a").kept().setup, Memory::default());
    }

    #[test]
    fn drafts_and_theme_are_there_again() {
        let folder = Folder::new("again");
        let mut keeper = folder.open("/a");
        assert!(keeper.kept().dark && keeper.kept().drafts.is_empty());
        let save = keeper.changed(kept(false, "ü\n\"x\"")).unwrap();
        save.run();
        assert!(keeper.changed(kept(false, "ü\n\"x\"")).is_none());
        assert_eq!(folder.open("/a").kept(), &kept(false, "ü\n\"x\""));
        let mode = fs::metadata(folder.file()).unwrap().permissions().mode();
        assert_eq!(mode & 0o777, 0o600);
        let names = fs::read_dir(folder.file().parent().unwrap()).unwrap();
        assert_eq!(names.count(), 1, "no half file stays");
    }

    #[test]
    fn two_states_of_ork_do_not_share_drafts() {
        let folder = Folder::new("states");
        folder.open("/a").save(kept(true, "a")).unwrap().run();
        let mut other = folder.open("/b");
        assert!(other.kept().drafts.is_empty());
        other.save(kept(true, "b")).unwrap().run();
        assert_eq!(folder.open("/a").kept(), &kept(true, "a"));
    }

    #[test]
    fn a_broken_file_is_no_error() {
        let folder = Folder::new("broken");
        let mut keeper = folder.open("");
        keeper.save(kept(false, "x")).unwrap().run();
        for bad in ["", "{\"dark\":fal", "[1]", "\0\0"] {
            fs::write(folder.file(), bad).unwrap();
            let mut keeper = folder.open("");
            assert!(keeper.kept().dark && keeper.kept().drafts.is_empty());
            keeper.save(kept(false, "new")).unwrap().run();
            assert_eq!(folder.open("").kept(), &kept(false, "new"));
        }
    }

    #[test]
    fn an_odd_draft_costs_no_other() {
        let folder = Folder::new("odd");
        folder.open("/a").save(kept(true, "a")).unwrap().run();
        let text = fs::read_to_string(folder.file()).unwrap();
        let odd = text.replacen("{\"377\":", "{\"x\":1,\"5\":[],\"377\":", 1);
        assert_ne!(odd, text);
        fs::write(
            folder.file(),
            odd.replacen("\"drafts\":{", "\"drafts\":{\"/b\":7,", 1),
        )
        .unwrap();
        assert_eq!(folder.open("/a").kept(), &kept(true, "a"));
        folder.open("/b").save(kept(true, "b")).unwrap().run();
        assert_eq!(folder.open("/a").kept(), &kept(true, "a"));
    }

    #[test]
    fn closing_an_idle_window_writes_nothing() {
        let folder = Folder::new("idle");
        let (mut idle, mut busy) = (folder.open(""), folder.open(""));
        let nothing = idle.kept().clone();
        assert!(idle.last(nothing).is_none());
        let waits = busy.save(kept(true, "x"));
        busy.last(kept(true, "x"))
            .expect("the first save has not run")
            .run();
        drop(waits);
        assert!(busy.last(kept(true, "x")).is_none());
        assert_eq!(folder.open("").kept(), &kept(true, "x"));
    }

    #[test]
    fn an_older_save_does_not_win_and_a_failed_one_is_known() {
        let folder = Folder::new("order");
        let mut keeper = folder.open("");
        let old = keeper.save(kept(true, "old")).unwrap();
        keeper.save(kept(true, "new")).unwrap().run();
        old.run();
        assert_eq!(folder.open("").kept(), &kept(true, "new"));
        fs::remove_dir_all(folder.file().parent().unwrap()).unwrap();
        fs::write(folder.0.join("orkestra-desktop"), "in the way").unwrap();
        keeper.save(kept(true, "lost")).unwrap().run();
        assert!(keeper.fails());
    }

    #[test]
    fn the_place_follows_the_rules_of_xdg() {
        let at = |xdg: &str| {
            let xdg = OsString::from(xdg);
            place(&move |k: &str| match k {
                "XDG_STATE_HOME" => Some(xdg.clone()),
                _ => Some("/home/me".into()),
            })
        };
        let usual = "/home/me/.local/state/orkestra-desktop/window.json";
        assert_eq!(at(""), Some(usual.into()));
        assert_eq!(at("not/absolute"), Some(usual.into()));
        assert_eq!(at("/s"), Some("/s/orkestra-desktop/window.json".into()));
        assert_eq!(place(&|_: &str| None), None);
    }
}
