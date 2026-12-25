//! Finds the `ork` program and runs it. Nothing else in this window starts a program, and nothing
//! at all opens a file of ork.

use rustix::process::{Pid, Signal, kill_process_group};
use std::ffi::OsString;
use std::io::{Read, Write};
use std::os::unix::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::mpsc;
use std::thread;
use std::time::{Duration, Instant};

/// Names the program when it is not in one of the usual places.
pub const SETTING: &str = "ORK_PROGRAM";

/// More than ork itself waits for its busy database.
pub const READ_LIMIT: Duration = Duration::from_secs(15);

/// An answer above this is no answer of ork.
const MOST_BYTES: u64 = 64 << 20;

#[derive(Clone, Debug, PartialEq)]
pub struct Call {
    pub args: Vec<String>,
    pub stdin: Option<String>,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Output {
    /// None when a signal ended the program.
    pub code: Option<i32>,
    pub stdout: String,
    pub stderr: String,
}

/// Why there is no answer.
#[derive(Clone, Debug, PartialEq)]
pub enum Trouble {
    Missing,
    /// `SETTING` names something that is no file.
    WrongSetting(PathBuf),
    CannotStart(String),
    Slow,
    Ended,
    OldOrk,
    NewFormat,
    Broken(String),
    NoWorkYet,
    /// What ork said itself.
    Said(String),
}

impl Trouble {
    pub fn title(&self) -> &'static str {
        match self {
            Trouble::Missing => "ork was not found",
            Trouble::WrongSetting(_) => "ork is not where the setting says",
            Trouble::CannotStart(_) => "ork does not start",
            Trouble::Slow => "ork does not answer",
            Trouble::Ended => "ork was stopped while it answered",
            Trouble::OldOrk => "This ork is too old for this window",
            Trouble::NewFormat => "This ork is too new for this window",
            Trouble::Broken(_) => "The answer of ork cannot be read",
            Trouble::NoWorkYet => "No work yet",
            Trouble::Said(_) => "ork cannot show its work",
        }
    }

    pub fn what_to_do(&self) -> String {
        match self {
            Trouble::Missing => format!(
                "Install ork, or start this window with {SETTING}=/path/to/ork.py if it is in a place of its own."
            ),
            Trouble::WrongSetting(path) => format!(
                "{SETTING} is {}, and there is no file. Correct it or take it away, then start this window again.",
                path.display()
            ),
            Trouble::CannotStart(_) => {
                "Run ork in a terminal and see what it says. It needs Python 3.10 or newer.".into()
            }
            Trouble::Slow => format!(
                "It had {} seconds. The machine may be very busy. If this stays, run ork loops in a terminal.",
                READ_LIMIT.as_secs()
            ),
            Trouble::Ended => "The machine may be out of memory. The window tries again by itself.".into(),
            Trouble::OldOrk => "Update ork. This window needs ork snapshot with the spans of each loop, and ork loop answer.".into(),
            Trouble::NewFormat => "Update this window. It does not know the format that ork writes now.".into(),
            Trouble::Broken(_) => {
                "Run ork snapshot in a terminal and see what it prints. A wrapper around ork must print nothing of its own.".into()
            }
            Trouble::NoWorkYet => "Give ork an issue: run ork issue <number> in the folder of a repository. It appears here by itself.".into(),
            Trouble::Said(_) => String::new(),
        }
    }

    /// The words of the machine, for someone who looks for the cause.
    pub fn detail(&self) -> Option<&str> {
        match self {
            Trouble::CannotStart(s) | Trouble::Broken(s) | Trouble::Said(s) if !s.is_empty() => {
                Some(s)
            }
            _ => None,
        }
    }
}

/// The program as the setting, PATH or the usual places have it.
pub fn find(env: impl Fn(&str) -> Option<OsString>) -> Result<PathBuf, Trouble> {
    if let Some(set) = env(SETTING).filter(|s| !s.is_empty()) {
        let path = PathBuf::from(set);
        return match path.is_file() {
            true => Ok(path),
            false => Err(Trouble::WrongSetting(path)),
        };
    }
    let on_path = env("PATH")
        .map(|p| std::env::split_paths(&p).collect::<Vec<_>>())
        .unwrap_or_default()
        .into_iter()
        .map(|dir| dir.join("ork"));
    let home = env("HOME").map(PathBuf::from).unwrap_or_default();
    on_path
        .chain(usual_places(&home))
        .find(|p| p.is_absolute() && p.is_file())
        .ok_or(Trouble::Missing)
}

/// Where the guide of ork puts it, and the checkout that the links of its installer lead to.
fn usual_places(home: &Path) -> Vec<PathBuf> {
    let checkout = home.join(".local/share/orkestra-src");
    let mut places = vec![
        home.join(".local/bin/ork"),
        PathBuf::from("/usr/local/bin/ork"),
        checkout.join("cli/ork.py"),
        checkout.join("scripts/ork.py"),
    ];
    if let Ok(skill) = home.join(".claude/skills/orkestra").canonicalize() {
        places.extend(skill.ancestors().nth(2).map(|top| top.join("cli/ork.py")));
        places.push(skill.join("scripts/ork.py"));
    }
    places
}

/// Runs one ork command to its end. Blocks, so call it away from the window. With a `limit` the
/// program is killed after it, with all that it started, because ork may run behind a wrapper; an action has none, because half an action is worse than a slow one.
pub fn run(program: &Path, call: &Call, limit: Option<Duration>) -> Result<Output, Trouble> {
    let mut command = match program.extension() {
        Some(e) if e == "py" => {
            let mut python = Command::new("python3");
            python.arg(program);
            python
        }
        _ => Command::new(program),
    };
    let mut child = command
        .args(&call.args)
        .stdin(match call.stdin {
            Some(_) => Stdio::piped(),
            None => Stdio::null(),
        })
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .process_group(0)
        .spawn()
        .map_err(|e| Trouble::CannotStart(format!("{}: {e}", program.display())))?;

    if let (Some(mut pipe), Some(text)) = (child.stdin.take(), call.stdin.clone()) {
        thread::spawn(move || pipe.write_all(text.as_bytes()));
    }
    let stdout = collect(child.stdout.take());
    let stderr = collect(child.stderr.take());

    let started = Instant::now();
    let status = loop {
        match child.try_wait() {
            Ok(Some(status)) => break status,
            Ok(None) if limit.is_some_and(|l| started.elapsed() >= l) => {
                if let Some(group) = Pid::from_raw(child.id() as i32) {
                    kill_process_group(group, Signal::KILL).ok();
                }
                child.kill().ok();
                child.wait().ok();
                return Err(Trouble::Slow);
            }
            Ok(None) => thread::sleep(Duration::from_millis(5)),
            Err(_) => return Err(Trouble::Ended),
        }
    };
    let text = |from: mpsc::Receiver<Vec<u8>>| {
        let bytes = from
            .recv_timeout(Duration::from_secs(2))
            .unwrap_or_default();
        String::from_utf8_lossy(&bytes).into_owned()
    };
    Ok(Output {
        code: status.code(),
        stdout: text(stdout),
        stderr: text(stderr),
    })
}

/// Reads a pipe to its end on a thread of its own, so that a full pipe cannot stop the program.
fn collect(pipe: Option<impl Read + Send + 'static>) -> mpsc::Receiver<Vec<u8>> {
    let (send, receive) = mpsc::channel();
    thread::spawn(move || {
        let mut bytes = vec![];
        if let Some(pipe) = pipe {
            pipe.take(MOST_BYTES).read_to_end(&mut bytes).ok();
        }
        send.send(bytes)
    });
    receive
}

/// Finds ork, runs a reading command and gives its text.
pub fn read(call: &Call, limit: Duration) -> Result<String, Trouble> {
    let program = find(|k| std::env::var_os(k))?;
    read_with(&program, call, limit)
}

fn read_with(program: &Path, call: &Call, limit: Duration) -> Result<String, Trouble> {
    let out = run(program, call, Some(limit))?;
    match out.code {
        Some(0) => Ok(out.stdout),
        Some(code) => Err(crate::wire::trouble(code, &out.stderr)),
        None => Err(Trouble::Ended),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::wire;
    use std::fs;

    /// A folder with a program in it, gone at the end of the test. The program is a link to one file
    /// of the repository that runs the script beside the link: a program that was just written cannot
    /// be started while another test's new process still holds it open.
    struct Fake(PathBuf);

    impl Fake {
        fn new(name: &str, script: &str) -> Self {
            let dir =
                std::env::temp_dir().join(format!("ork-desktop-{}-{name}", std::process::id()));
            fs::create_dir_all(&dir).unwrap();
            let fake = Fake(dir);
            fs::write(fake.0.join("script"), format!("{script}\n")).unwrap();
            let program = concat!(env!("CARGO_MANIFEST_DIR"), "/tests/fake-ork.sh");
            std::os::unix::fs::symlink(program, fake.program()).unwrap();
            fake
        }

        fn program(&self) -> PathBuf {
            self.0.join("ork")
        }

        fn read(&self) -> Result<String, Trouble> {
            read_with(&self.program(), &wire::day_call(1), Duration::from_secs(5))
        }
    }

    impl Drop for Fake {
        fn drop(&mut self) {
            fs::remove_dir_all(&self.0).ok();
        }
    }

    fn fixture(name: &str) -> String {
        format!("{}/tests/fixtures/{name}", env!("CARGO_MANIFEST_DIR"))
    }

    #[test]
    fn a_good_answer_arrives_whole() {
        let fake = Fake::new(
            "good",
            &format!("[ \"$*\" = snapshot ] && cat '{}'", fixture("day.json")),
        );
        assert!(wire::day(&fake.read().unwrap()).is_ok());
    }

    #[test]
    fn more_than_a_pipe_holds_does_not_block() {
        let fake = Fake::new(
            "big",
            "head -c 3000000 /dev/zero | tr '\\0' x; head -c 300000 /dev/zero >&2",
        );
        assert_eq!(fake.read().unwrap().len(), 3_000_000);
    }

    #[test]
    fn a_failure_an_old_ork_and_a_kill_are_told_apart() {
        let fake = Fake::new(
            "fail",
            "echo half; echo 'ork.db cannot be read: disk I/O error' >&2; exit 1",
        );
        assert_eq!(
            fake.read(),
            Err(Trouble::Said(
                "ork.db cannot be read: disk I/O error".into()
            ))
        );
        let fake = Fake::new(
            "old",
            "echo \"ork: error: argument cmd: invalid choice: 'snapshot'\" >&2; exit 2",
        );
        assert_eq!(fake.read(), Err(Trouble::OldOrk));
        let fake = Fake::new("killed", "kill -9 $$");
        assert_eq!(fake.read(), Err(Trouble::Ended));
    }

    #[test]
    fn a_hanging_ork_is_ended() {
        let fake = Fake::new("hang", "echo '{'; exec sleep 60");
        let started = Instant::now();
        let got = read_with(
            &fake.program(),
            &wire::day_call(1),
            Duration::from_millis(200),
        );
        assert_eq!(got, Err(Trouble::Slow));
        assert!(started.elapsed() < Duration::from_secs(5));
    }

    #[test]
    fn what_a_wrapper_started_is_ended_too() {
        let fake = Fake::new(
            "wrapper",
            "sleep 60 & echo $! > \"$(dirname \"$0\")/pid\"; wait",
        );
        let got = read_with(
            &fake.program(),
            &wire::day_call(1),
            Duration::from_millis(400),
        );
        assert_eq!(got, Err(Trouble::Slow));
        let pid = fs::read_to_string(fake.0.join("pid")).unwrap();
        let stat = PathBuf::from(format!("/proc/{}/stat", pid.trim()));
        let lives = || fs::read_to_string(&stat).is_ok_and(|s| !s.contains(") Z "));
        let started = Instant::now();
        while lives() && started.elapsed() < Duration::from_secs(5) {
            thread::sleep(Duration::from_millis(10));
        }
        assert!(!lives(), "the real program still runs");
    }

    #[test]
    fn the_answer_goes_in_by_stdin_and_never_as_an_argument() {
        let fake = Fake::new("stdin", "echo \"$@\"; cat");
        let text = "--by L1\n\"q\" '$(id)' ü";
        let call = wire::answer_call(3, 9, text.into());
        let out = run(&fake.program(), &call, None).unwrap();
        assert_eq!(out.stdout, format!("loop answer L3 --since 9\n{text}"));
    }

    #[test]
    fn a_program_that_reads_no_stdin_is_no_problem() {
        let fake = Fake::new("deaf", "exit 3");
        let call = wire::answer_call(3, 9, "x".repeat(1 << 20));
        assert_eq!(run(&fake.program(), &call, None).unwrap().code, Some(3));
    }

    #[test]
    fn it_is_found_by_setting_then_path_then_place() {
        let fake = Fake::new("find", "");
        let home = fake.0.join("home");
        let place = home.join(".local/share/orkestra-src/cli/ork.py");
        fs::create_dir_all(place.parent().unwrap()).unwrap();
        fs::write(&place, "").unwrap();
        let env = |set: Option<&str>, path: &Path| {
            let (set, path, home) = (set.map(OsString::from), path.into(), home.clone().into());
            move |k: &str| match k {
                SETTING => set.clone(),
                "PATH" => Some(OsString::clone(&path)),
                "HOME" => Some(OsString::clone(&home)),
                _ => None,
            }
        };
        let none = Path::new("/nowhere");
        let set = fake.program();
        assert_eq!(find(env(set.to_str(), none)), Ok(fake.program()));
        assert_eq!(
            find(env(Some("/nowhere/x"), &fake.0)),
            Err(Trouble::WrongSetting("/nowhere/x".into()))
        );
        assert_eq!(find(env(None, &fake.0)), Ok(fake.program()));
        assert_eq!(find(env(Some(""), none)), Ok(place.clone()));
    }

    #[test]
    fn a_program_that_cannot_run_is_no_panic() {
        let fake = Fake::new("mode", "");
        let got = read_with(&fake.0.join("script"), &wire::day_call(1), READ_LIMIT);
        assert!(matches!(got, Err(Trouble::CannotStart(_))));
    }
}
