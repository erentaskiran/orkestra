//! What the window remembers when it is closed: the drafts and the theme. One file of its own, never
//! one of ork.

use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::{BTreeMap, BTreeSet};
use std::ffi::OsString;
use std::fs::{self, DirBuilder, OpenOptions};
use std::io::{self, Write as _};
use std::os::unix::fs::{DirBuilderExt, OpenOptionsExt};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, PoisonError};

use crate::guide::Memory;
use crate::strings::{AskId, Unsent};

type Words = BTreeMap<AskId, String>;

#[derive(Clone, Debug, PartialEq, Default)]
pub struct Kept {
    /// None follows the desktop.
    pub dark: Option<bool>,
    /// What was written for a question and is not at ork.
    pub words: Words,
    /// The same for new work.
    pub new: Vec<Unsent>,
    /// Works that ended without a merge, and that nobody wants to see any more.
    pub closed: BTreeSet<u32>,
    pub setup: Memory,
}

/// One entry of `drafts`. The windows before this one wrote more into it.
#[derive(Serialize, Deserialize)]
struct Draft {
    text: String,
}

/// New work of one window. While that window lives, it takes care of it itself.
#[derive(Serialize, Deserialize)]
struct Mine {
    /// Empty in the files of older windows.
    #[serde(default)]
    window: String,
    #[serde(flatten)]
    new: Unsent,
}

/// The window of a program as long as that runs. Another program can get the same number later, but it
/// has begun at another time.
fn window(program: u32) -> Option<String> {
    let stat = fs::read_to_string(format!("/proc/{program}/stat")).ok()?;
    // The name of the program may have any letters, but ends with the last bracket.
    let start = stat.rsplit(')').next()?.split_whitespace().nth(19)?;
    Some(format!("{program}-{start}"))
}

fn lives(name: &str) -> bool {
    let program = name.split('-').next().and_then(|n| n.parse().ok());
    program.and_then(window).is_some_and(|there| there == name)
}

/// Loops of two states of ork have the same numbers, so each state has entries of its own. They are
/// read one by one, so that an odd one costs no other.
#[derive(Serialize, Deserialize)]
struct File {
    /// Not `dark`: the windows before this one wrote that without being asked.
    #[serde(default)]
    colours: Option<String>,
    #[serde(default)]
    drafts: BTreeMap<String, Value>,
    #[serde(default)]
    new: BTreeMap<String, Value>,
    #[serde(default)]
    closed: BTreeMap<String, BTreeSet<u32>>,
    /// How far the setup of each state is.
    #[serde(default)]
    setup: BTreeMap<String, Value>,
}

pub struct Keeper {
    path: Option<PathBuf>,
    state: String,
    window: String,
    /// The windows whose new work this one has taken over.
    heir_of: Vec<String>,
    last: Kept,
    given: u64,
    written: Arc<Mutex<u64>>,
    failed: Arc<AtomicBool>,
}

/// One version of the file on its way to the disk.
pub struct Save {
    path: PathBuf,
    state: String,
    window: String,
    heir_of: Vec<String>,
    kept: Kept,
    number: u64,
    written: Arc<Mutex<u64>>,
    failed: Arc<AtomicBool>,
}

fn read(path: &Path) -> Option<File> {
    serde_json::from_slice(&fs::read(path).ok()?).ok()
}

/// "399" is the first question of L399, and "399/1" the second.
fn words_of(value: Value) -> Words {
    let Value::Object(entries) = value else {
        return Words::new();
    };
    let read = |(name, draft): (String, Value)| {
        let (work, number) = name.split_once('/').unwrap_or((&name, "0"));
        let (work, number) = (work.parse().ok()?, number.parse().ok()?);
        let draft: Draft = serde_json::from_value(draft).ok()?;
        Some((AskId { work, number }, draft.text))
    };
    entries.into_iter().filter_map(read).collect()
}

fn as_drafts(words: &Words) -> serde_json::Result<Value> {
    let name = |id: &AskId| match id.number {
        0 => id.work.to_string(),
        number => format!("{}/{number}", id.work),
    };
    let draft = |(id, text): (&AskId, &String)| (name(id), Draft { text: text.clone() });
    serde_json::to_value(words.iter().map(draft).collect::<BTreeMap<_, _>>())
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
        let window = window(std::process::id()).unwrap_or_default();
        let new = file.as_mut().and_then(|f| f.new.remove(&state));
        let new: Vec<Mine> = new
            .and_then(|n| serde_json::from_value(n).ok())
            .unwrap_or_default();
        let orphans = new.into_iter();
        let orphans = orphans.filter(|m| m.window == window || !lives(&m.window));
        let (heir_of, new) = orphans.map(|m| (m.window, m.new)).unzip();
        let last = Kept {
            dark: file
                .as_ref()
                .and_then(|f| Some(f.colours.as_deref()? == "dark")),
            closed: file
                .as_mut()
                .and_then(|f| f.closed.remove(&state))
                .unwrap_or_default(),
            setup: setup
                .and_then(|s| serde_json::from_value(s).ok())
                .unwrap_or_default(),
            new,
            words: file
                .and_then(|mut f| f.drafts.remove(&state))
                .map(words_of)
                .unwrap_or_default(),
        };
        Self {
            failed: Arc::new(AtomicBool::new(path.is_none())),
            path,
            state,
            window,
            heir_of,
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
            window: self.window.clone(),
            heir_of: self.heir_of.clone(),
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
        let there = read(&self.path).map(|f| (f.drafts, f.new, f.closed, f.setup));
        let (mut drafts, mut new, mut closed, mut setup) = there.unwrap_or_default();
        match self.kept.words.is_empty() {
            true => drafts.remove(&self.state),
            false => drafts.insert(self.state.clone(), as_drafts(&self.kept.words)?),
        };
        let there = new.remove(&self.state);
        let mut all: Vec<Mine> = there
            .and_then(|n| serde_json::from_value(n).ok())
            .unwrap_or_default();
        all.retain(|m| m.window != self.window && !self.heir_of.contains(&m.window));
        all.extend(self.kept.new.iter().map(|new| Mine {
            window: self.window.clone(),
            new: new.clone(),
        }));
        if !all.is_empty() {
            new.insert(self.state.clone(), serde_json::to_value(all)?);
        }
        match self.kept.closed.is_empty() {
            true => closed.remove(&self.state),
            false => closed.insert(self.state.clone(), self.kept.closed.clone()),
        };
        setup.insert(self.state.clone(), serde_json::to_value(&self.kept.setup)?);
        let colours = self
            .kept
            .dark
            .map(|dark| if dark { "dark" } else { "light" });
        let text = serde_json::to_vec(&File {
            colours: colours.map(Into::into),
            drafts,
            new,
            closed,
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
    use crate::strings::Stage;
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
        let id = |work, number| AskId { work, number };
        Kept {
            dark: Some(dark),
            words: [(id(377, 0), text.into()), (id(377, 1), "two".into())].into(),
            new: vec![Unsent {
                text: "Make it fast".into(),
                job: "web".into(),
                stage: Stage::Given,
            }],
            closed: [7].into(),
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
        let old = r#"{"dark":true,"drafts":{"/a":{"399":{"text":"Yes.","since":5}}}}"#;
        fs::write(folder.file(), old).unwrap();
        let old = folder.open("/a");
        let words = [(
            AskId {
                work: 399,
                number: 0,
            },
            "Yes.".to_owned(),
        )]
        .into();
        let want = Kept {
            words,
            ..Kept::default()
        };
        assert_eq!(old.kept(), &want, "nobody chose its colours");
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
        assert_eq!(keeper.kept(), &Kept::default());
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
    fn new_work_of_a_window_that_lives_is_its_own() {
        let folder = Folder::new("windows");
        let mut other = std::process::Command::new("sleep")
            .arg("60")
            .spawn()
            .unwrap();
        let mut first = folder.open("/a");
        first.window = window(other.id()).unwrap();
        first.save(kept(true, "a")).unwrap().run();
        let mut second = folder.open("/a");
        assert!(second.kept().new.is_empty(), "the first one still sends it");
        let mut mine = kept(true, "a");
        mine.new[0].text = "Make it small".into();
        second.save(mine).unwrap().run();
        other.kill().unwrap();
        other.wait().unwrap();
        let third = folder.open("/a");
        let texts: Vec<&str> = third.kept().new.iter().map(|n| &*n.text).collect();
        assert_eq!(texts, ["Make it fast", "Make it small"], "nobody else does");
    }

    #[test]
    fn two_states_of_ork_do_not_share_drafts() {
        let folder = Folder::new("states");
        folder.open("/a").save(kept(true, "a")).unwrap().run();
        let mut other = folder.open("/b");
        assert!(other.kept().words.is_empty() && other.kept().closed.is_empty());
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
            assert_eq!(keeper.kept(), &Kept::default());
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
