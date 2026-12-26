//! Finds the `ork` program and runs it. Nothing else in this window starts a program, and nothing
//! at all opens a file of ork.

use rustix::process::{
    Pid, Signal, WaitId, WaitIdOptions, kill_process_group, setpriority_process, waitid,
};
use std::ffi::OsString;
use std::fs::{self, File, OpenOptions};
use std::io::{self, BufRead, BufReader, Read, Write};
use std::os::unix::fs::{FileExt, OpenOptionsExt};
use std::os::unix::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicU32, Ordering};
use std::sync::mpsc::TryRecvError;
use std::sync::{Arc, mpsc};
use std::thread;
use std::time::{Duration, Instant};

use crate::secret::Secret;

/// Names the program when it is not in one of the usual places.
pub const SETTING: &str = "ORK_PROGRAM";

/// More than ork itself waits for its busy database.
pub const READ_LIMIT: Duration = Duration::from_secs(15);

/// `ork setup` asks many programs, and gives each some seconds. ork needs at most two minutes.
pub const SETUP_LIMIT: Duration = Duration::from_secs(130);

/// How long a command has to clean up after the user ended it.
const TIME_TO_END: Duration = Duration::from_secs(2);

/// The niceness of a program that nobody waits for.
const LEAST: i32 = 19;

/// An answer above this is no answer of ork.
const MOST_BYTES: u64 = 64 << 20;

#[derive(Clone, Debug, PartialEq)]
pub struct Call {
    pub args: Vec<String>,
    pub stdin: Option<Secret>,
}

impl Call {
    pub fn new<S: Into<String>>(args: impl IntoIterator<Item = S>) -> Self {
        Self {
            args: args.into_iter().map(Into::into).collect(),
            stdin: None,
        }
    }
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
    NoPython,
    /// It did not end in this time.
    Slow(Duration),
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
            Trouble::NoPython => "Python is missing",
            Trouble::Slow(_) => "ork does not answer",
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
                format!("Run {} in a terminal and see what it says. It needs Python 3.10 or newer.", called())
            }
            Trouble::NoPython => "ork is written in Python and needs version 3.10 or newer. Install the package python3 with the package manager of your system.".into(),
            Trouble::Slow(limit) => format!(
                "It had {} seconds. The machine may be very busy. If this stays, run {} in a terminal.",
                limit.as_secs(),
                format_args!("{} {}", called(), if *limit == SETUP_LIMIT { "setup" } else { "loops" })
            ),
            Trouble::Ended => "The machine may be out of memory. The window tries again by itself.".into(),
            Trouble::OldOrk => "The window can show what ork does only after an update of ork. Your works go on without the window.".into(),
            Trouble::NewFormat => "Update this window. It does not know the format that ork writes now.".into(),
            Trouble::Broken(_) => {
                format!("Run {} snapshot in a terminal and see what it prints. A wrapper around ork must print nothing of its own.", called())
            }
            Trouble::NoWorkYet => format!("Give ork an issue: run {} issue <number> in the folder of a repository. It appears here by itself.", called()),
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

/// Below the home folder: every version that `ork install` made.
const INSTALLED: &str = ".local/share/orkestra-cli";

/// Whether the ork at this path is one that this app installed.
pub fn is_installed_by_us(path: &Path, home: &Path) -> bool {
    let real = |p: &Path| fs::canonicalize(p).unwrap_or(p.to_path_buf());
    home.is_absolute() && real(path).starts_with(real(&home.join(INSTALLED)))
}

/// How an ork came to this machine, which decides how it gets newer.
#[derive(Clone, PartialEq, Debug)]
pub enum Origin {
    /// `ork install` put it there.
    Package,
    /// Git did. With the unit of its runner, where a file names it.
    Checkout {
        top: PathBuf,
        unit: Option<String>,
    },
    Unknown,
}

/// A wrapper does not say which ork it starts. Then it is taken for one that lies in a usual place.
pub fn origin(found: &Path, home: &Path) -> Origin {
    let script = |p: &Path| p.canonicalize().ok().filter(|p| p.ends_with("ork.py"));
    let of = |script: PathBuf| {
        if is_installed_by_us(&script, home) {
            return Some(Origin::Package);
        }
        let top = script.parent()?.parent()?;
        // A checkout can have both, and the unit names one of them.
        let scripts = ["cli/ork.py", "scripts/ork.py"].map(|s| top.join(s));
        let unit = |s: &PathBuf| unit_that_starts(&s.to_string_lossy(), home);
        top.join(".git").exists().then(|| Origin::Checkout {
            top: top.into(),
            unit: scripts.iter().find_map(unit),
        })
    };
    let origin = match script(found) {
        Some(script) => of(script),
        None => usual_places(home)
            .iter()
            .filter_map(|p| script(p))
            .find_map(of),
    };
    origin.unwrap_or(Origin::Unknown)
}

/// The ork that came in the package with this program, beside its real path.
pub fn in_package(program: &Path) -> Option<PathBuf> {
    let program = program.canonicalize().ok()?;
    let ork = program.parent()?.join("ork/cli/ork.py");
    ork.is_file().then_some(ork)
}

/// Where the guide of ork puts it, and the checkout that the links of its installer lead to.
fn usual_places(home: &Path) -> Vec<PathBuf> {
    let checkout = home.join(".local/share/orkestra-src");
    let mut places = vec![
        home.join(".local/bin/ork"),
        PathBuf::from("/usr/local/bin/ork"),
        // By its real path: a program that starts through this link would load a part of the next
        // version when an update moves the link while it runs.
        fs::canonicalize(home.join(INSTALLED).join("current"))
            .unwrap_or_default()
            .join("cli/ork.py"),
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
    let mut child = spawn(program, call, Stdio::piped(), Stdio::piped())?;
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
                return Err(Trouble::Slow(limit.unwrap_or_default()));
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

/// Whether Python has to run it.
fn is_script(program: &Path) -> bool {
    program.extension().is_some_and(|e| e == "py")
}

/// The environment. A test has an empty one, so that a window in a test never meets the ork, the home
/// or the kept file of the person who runs it.
pub fn env(name: &str) -> Option<OsString> {
    match cfg!(test) {
        true => None,
        false => std::env::var_os(name),
    }
}

/// The unit of a runner, among the user's own unit files, whose file starts this ork.py. The name
/// cannot be worked out: it has a tag for another state folder, which only the wrapper of that ork may
/// know. None without such a file, with more than one, and with a file that is not plain to read.
pub fn unit_that_starts(ork: &str, home: &Path) -> Option<String> {
    let folder = home.join(".config/systemd/user");
    let names = fs::read_dir(&folder).ok()?.flatten();
    let names = names.filter_map(|e| e.file_name().into_string().ok());
    let mut units = names.filter(|name| {
        let tag = name
            .strip_prefix("ork-")
            .and_then(|n| n.strip_suffix("loop-runner.service"));
        let plain = |c: char| c.is_ascii_lowercase() || c.is_ascii_digit();
        let tag = tag.and_then(|t| {
            if t.is_empty() {
                Some("")
            } else {
                t.strip_suffix('-').filter(|t| !t.is_empty())
            }
        });
        tag.is_some_and(|t| t.chars().all(plain)) && starts(&folder.join(name), ork, home)
    });
    units.next().filter(|_| units.next().is_none())
}

/// Whether the only ExecStart of this unit file runs this ork.py.
fn starts(unit: &Path, ork: &str, home: &Path) -> bool {
    let text = fs::read_to_string(unit).unwrap_or_default();
    let mut lines = text
        .lines()
        .filter_map(|l| l.split_once('='))
        .filter_map(|(name, line)| (name.trim() == "ExecStart").then_some(line));
    let (Some(line), None) = (lines.next(), lines.next()) else {
        return false;
    };
    // An addition of the user can start something else.
    let more = fs::read_dir(unit.with_added_extension("d"))
        .into_iter()
        .flatten()
        .flatten();
    if more.into_iter().any(|e| {
        fs::read_to_string(e.path())
            .unwrap_or_default()
            .contains("ExecStart")
    }) {
        return false;
    }
    let home = home.to_string_lossy();
    let word = |w: &str| w.replace("%h", &home).replace("$$", "$").replace("%%", "%");
    let odd = line.contains(['"', '\'', '\\']);
    let mut words = line.split_whitespace().map(word);
    let script = words.find(|w| w == "ork.py" || w.ends_with("/ork.py"));
    !odd && script.as_deref() == Some(ork)
}

/// A path as a shell reads it: from the home with ~, and quoted where a letter means something else.
pub fn path_in_terminal(path: &Path, home: &Path) -> String {
    let quoted = |path: &Path| {
        let path = path.display().to_string();
        let plain = |c: char| c.is_ascii_alphanumeric() || "/._-+@:,".contains(c);
        match path.chars().all(plain) {
            true => path,
            false => format!("'{}'", path.replace('\'', "'\\''")),
        }
    };
    match path.strip_prefix(home) {
        Ok(rest) if home.is_absolute() && home != Path::new("/") => format!("~/{}", quoted(rest)),
        _ => quoted(path),
    }
}

/// The ork of this window as a terminal calls it. The bare name would not do: `ork install` makes
/// ~/.local/bin, and no terminal has that on its PATH before the next login.
pub fn called() -> String {
    here().map_or("ork".into(), |program| in_terminal(&program, env))
}

/// How somebody calls this ork in a terminal.
pub fn in_terminal(program: &Path, env: impl Fn(&str) -> Option<OsString>) -> String {
    let path = env("PATH").unwrap_or_default();
    let first = std::env::split_paths(&path).map(|dir| dir.join("ork"));
    if first.into_iter().find(|p| p.is_file()).as_deref() == Some(program) {
        return "ork".into();
    }
    let home = env("HOME").map(PathBuf::from).unwrap_or_default();
    if program == home.join(".local/bin/ork") {
        return "~/.local/bin/ork".into();
    }
    let path = path_in_terminal(program, &home);
    match is_script(program) {
        true => format!("python3 {path}"),
        false => path,
    }
}

/// Starts ork in a process group of its own and gives it its stdin.
fn spawn(program: &Path, call: &Call, out: Stdio, err: Stdio) -> Result<Child, Trouble> {
    let mut command = match is_script(program) {
        true => {
            let mut python = Command::new("python3");
            python.arg(program);
            python
        }
        false => Command::new(program),
    };
    let mut child = command
        .args(&call.args)
        .stdin(match call.stdin {
            Some(_) => Stdio::piped(),
            None => Stdio::null(),
        })
        .stdout(out)
        .stderr(err)
        .process_group(0)
        .spawn()
        .map_err(|e| match e.kind() {
            io::ErrorKind::NotFound if is_script(program) => Trouble::NoPython,
            _ => Trouble::CannotStart(format!("{}: {e}", program.display())),
        })?;
    if let (Some(mut pipe), Some(text)) = (child.stdin.take(), call.stdin.clone()) {
        thread::spawn(move || pipe.write_all(text.as_bytes()));
    }
    Ok(child)
}

/// What a command that runs has to tell.
#[derive(Debug, PartialEq)]
pub enum News {
    /// The next whole line of its stdout.
    Line(String),
    End(Result<Output, Trouble>),
}

/// A command that runs while the window shows what it says.
///
/// It writes into two files without a name and not into pipes: a pipe breaks when the window is
/// closed, and `ork service on` would then stop between the check that was paid for and the start.
pub struct Live {
    news: mpsc::Receiver<News>,
    stop: Arc<AtomicBool>,
}

impl Live {
    /// `find` names the ork to start. It may look at the disk, so it does not run here.
    pub fn start(
        find: impl FnOnce() -> Result<PathBuf, Trouble> + Send + 'static,
        call: Call,
    ) -> Self {
        let (send, news) = mpsc::channel();
        let stop = Arc::new(AtomicBool::new(false));
        let stopped = stop.clone();
        thread::spawn(move || {
            let end = find().and_then(|program| follow(&program, &call, &stopped, &send));
            send.send(News::End(end))
        });
        Self { news, stop }
    }

    /// What it said since the last time.
    pub fn news(&self) -> Vec<News> {
        self.news.try_iter().collect()
    }

    /// Ends it with all that it started: first as Ctrl-C does, so that it can clean up.
    pub fn stop(&self) {
        self.stop.store(true, Ordering::Relaxed);
    }

    /// The same before the window goes, and waits until it is done.
    pub fn stop_now(&self) {
        self.stop();
        let until = Instant::now() + TIME_TO_END + Duration::from_secs(1);
        while let Ok(news) = self
            .news
            .recv_timeout(until.saturating_duration_since(Instant::now()))
        {
            if matches!(news, News::End(_)) {
                break;
            }
        }
    }
}

fn follow(
    program: &Path,
    call: &Call,
    stop: &AtomicBool,
    send: &mpsc::Sender<News>,
) -> Result<Output, Trouble> {
    let no_file = |e: io::Error| Trouble::CannotStart(format!("no file for its answer: {e}"));
    let (out, err) = (nameless().map_err(no_file)?, nameless().map_err(no_file)?);
    let into = |file: &File| file.try_clone().map(Stdio::from).map_err(no_file);
    let mut child = spawn(program, call, into(&out)?, into(&err)?)?;
    let hide = |text: String| match &call.stdin {
        Some(secret) => secret.hide_in(text),
        None => text,
    };
    let mut told = 0;
    let mut tell = || {
        let text = read_from(&out, told);
        let whole = text.iter().rposition(|&b| b == b'\n').map_or(0, |n| n + 1);
        told += whole as u64;
        for line in String::from_utf8_lossy(&text[..whole]).lines() {
            send.send(News::Line(hide(line.to_string()))).ok();
        }
    };
    let pid = Pid::from_child(&child);
    // The group keeps its number until the child is waited for, so a signal cannot reach another.
    let ended = || {
        let look = WaitIdOptions::EXITED | WaitIdOptions::NOHANG | WaitIdOptions::NOWAIT;
        !matches!(waitid(WaitId::Pid(pid), look), Ok(None))
    };
    let mut asked: Option<Instant> = None;
    while !ended() {
        tell();
        match asked {
            None if stop.load(Ordering::Relaxed) => {
                kill_process_group(pid, Signal::INT).ok();
                asked = Some(Instant::now());
            }
            Some(at) if at.elapsed() >= TIME_TO_END => {
                kill_process_group(pid, Signal::KILL).ok();
            }
            _ => {}
        }
        thread::sleep(Duration::from_millis(20));
    }
    if asked.is_some() {
        kill_process_group(pid, Signal::KILL).ok();
    }
    let status = child.wait().map_err(|_| Trouble::Ended)?;
    tell();
    let text = |file| hide(String::from_utf8_lossy(&read_from(file, 0)).into_owned());
    Ok(Output {
        code: status.code().filter(|_| asked.is_none()),
        stdout: text(&out),
        stderr: text(&err),
    })
}

/// So many lines wait for the window. Then the pipe fills, and ork waits.
const LINES_THAT_WAIT: usize = 4096;

/// It can write errors for days, and only its last words count.
const MOST_ERRORS: u64 = 1 << 20;

/// A command that never ends by itself and says one thing per line. Unlike `Live` it writes into a
/// pipe: it can run for days, and it has nothing to finish when the window goes.
pub struct Stream {
    lines: mpsc::Receiver<String>,
    child: Child,
    errors: File,
    /// The last line was given out.
    read: bool,
}

impl Stream {
    pub fn start(program: &Path, call: &Call) -> Result<Self, Trouble> {
        let no_file = |e: io::Error| Trouble::CannotStart(format!("no file for its errors: {e}"));
        let errors = nameless().map_err(no_file)?;
        let into = errors.try_clone().map_err(no_file)?;
        let mut child = spawn(program, call, Stdio::piped(), into.into())?;
        let (send, lines) = mpsc::sync_channel(LINES_THAT_WAIT);
        if let Some(out) = child.stdout.take() {
            thread::spawn(move || {
                let mut out = BufReader::new(out);
                let mut line = Vec::new();
                while let Ok(1..) = out.by_ref().take(MOST_BYTES).read_until(b'\n', &mut line) {
                    let whole = line.ends_with(b"\n");
                    let text = String::from_utf8_lossy(&line).trim_end().to_owned();
                    line.clear();
                    if !whole || send.send(text).is_err() {
                        return;
                    }
                }
            });
        }
        Ok(Self {
            lines,
            child,
            errors,
            read: false,
        })
    }

    /// Everything else on the machine comes before it.
    pub fn gives_way(&self) {
        setpriority_process(Some(Pid::from_child(&self.child)), LEAST).ok();
    }

    #[cfg(test)]
    pub fn niceness(&self) -> i32 {
        rustix::process::getpriority_process(Some(Pid::from_child(&self.child))).unwrap()
    }

    /// The lines since the last time, at most as many as can wait.
    pub fn lines(&mut self) -> Vec<String> {
        if self.errors.metadata().is_ok_and(|m| m.len() > MOST_ERRORS) {
            self.errors.set_len(0).ok();
        }
        let mut lines = Vec::new();
        while lines.len() < LINES_THAT_WAIT {
            match self.lines.try_recv() {
                Ok(line) => lines.push(line),
                Err(TryRecvError::Empty) => break,
                Err(TryRecvError::Disconnected) => {
                    self.read = true;
                    break;
                }
            }
        }
        lines
    }

    /// How it ended, once it has and `lines` gave the last one: its code and what it said on stderr.
    pub fn end(&mut self) -> Option<(Option<i32>, String)> {
        if !self.read {
            return None;
        }
        let status = self.child.try_wait().ok()??;
        let errors = String::from_utf8_lossy(&read_from(&self.errors, 0)).into_owned();
        Some((status.code(), errors))
    }
}

impl Drop for Stream {
    fn drop(&mut self) {
        if let Ok(None) = self.child.try_wait() {
            kill_process_group(Pid::from_child(&self.child), Signal::KILL).ok();
            self.child.wait().ok();
        }
    }
}

/// A file that has no name any more, so it goes when the last program closes it.
fn nameless() -> io::Result<File> {
    static NUMBER: AtomicU32 = AtomicU32::new(0);
    let number = NUMBER.fetch_add(1, Ordering::Relaxed);
    let name = format!(".orkestra-desktop-{}-{number}", std::process::id());
    let path = std::env::temp_dir().join(name);
    let file = OpenOptions::new()
        .read(true)
        .append(true)
        .create_new(true)
        .mode(0o600)
        .open(&path)?;
    fs::remove_file(&path)?;
    Ok(file)
}

fn read_from(file: &File, mut at: u64) -> Vec<u8> {
    let (mut all, mut part) = (vec![], [0; 8192]);
    while let Ok(n @ 1..) = file.read_at(&mut part, at) {
        all.extend_from_slice(&part[..n]);
        at += n as u64;
        if at >= MOST_BYTES {
            break;
        }
    }
    all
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

/// The ork that this window uses.
pub fn here() -> Result<PathBuf, Trouble> {
    find(env)
}

/// Finds ork, runs a reading command and gives its text.
pub fn read(call: &Call, limit: Duration) -> Result<String, Trouble> {
    read_with(&here()?, call, limit)
}

pub fn read_with(program: &Path, call: &Call, limit: Duration) -> Result<String, Trouble> {
    let out = run(program, call, Some(limit))?;
    match out.code {
        Some(0) => Ok(out.stdout),
        Some(code) => Err(crate::wire::trouble(code, &out.stderr)),
        None => Err(Trouble::Ended),
    }
}

#[cfg(test)]
pub mod tests {
    use super::*;
    use crate::wire;

    /// A folder with a program in it, gone at the end of the test. The program is a link to one file
    /// of the repository that runs the script beside the link: a program that was just written cannot
    /// be started while another test's new process still holds it open.
    pub struct Fake(pub PathBuf);

    impl Fake {
        pub fn new(name: &str, script: &str) -> Self {
            let dir =
                std::env::temp_dir().join(format!("ork-desktop-{}-{name}", std::process::id()));
            fs::create_dir_all(&dir).unwrap();
            let fake = Fake(dir);
            fs::write(fake.0.join("script"), format!("{script}\n")).unwrap();
            let program = concat!(env!("CARGO_MANIFEST_DIR"), "/tests/fake-ork.sh");
            std::os::unix::fs::symlink(program, fake.program()).unwrap();
            fake
        }

        pub fn program(&self) -> PathBuf {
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
    fn an_answer_without_an_end_is_cut() {
        let fake = Fake::new("ork-endless", "exec head -c 70000000 /dev/zero");
        let end = run(&fake.program(), &wire::day_call(1), None).unwrap();
        assert_eq!(end.stdout.len() as u64, MOST_BYTES);
        let live = start(&fake, wire::day_call(1));
        let end = all(&live).1.unwrap();
        assert!(end.stdout.len() as u64 <= MOST_BYTES + 8192);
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
        assert!(matches!(got, Err(Trouble::Slow(_))));
        assert!(started.elapsed() < Duration::from_secs(5));
    }

    #[test]
    fn a_unit_is_named_only_when_its_file_starts_that_ork() {
        let home = std::env::temp_dir().join(format!("ork-desktop-units-{}", std::process::id()));
        let folder = home.join(".config/systemd/user");
        fs::create_dir_all(&folder).unwrap();
        let unit = |name: &str, ork: &str| {
            let text = format!("[Service]\nExecStart=/usr/bin/python3 {ork} loop runner\n");
            fs::write(folder.join(name), text).unwrap();
        };
        let found = || unit_that_starts("/src/cli/ork.py", &home);
        assert_eq!(found(), None);
        // The unit of the window's own ork has the usual name, and the other one a tag.
        unit(
            "ork-loop-runner.service",
            "%h/.local/share/orkestra-cli/0.9.0/cli/ork.py",
        );
        assert_eq!(found(), None, "never the window's own");
        unit("ork-1a2b3c-loop-runner.service", "/src/cli/ork.py");
        assert_eq!(found().as_deref(), Some("ork-1a2b3c-loop-runner.service"));
        let two = "[Service]\nExecStart=python3 /src/cli/ork.py\nExecStart = other\n";
        fs::write(folder.join("ork-1a2b3c-loop-runner.service"), two).unwrap();
        assert_eq!(found(), None, "it starts two things");
        unit("ork-1a2b3c-loop-runner.service", "/src/cli/ork.py");
        let more = folder.join("ork-1a2b3c-loop-runner.service.d");
        fs::create_dir_all(&more).unwrap();
        fs::write(more.join("override.conf"), "[Service]\nExecStart=\n").unwrap();
        assert_eq!(found(), None, "it can start something else");
        fs::remove_dir_all(&more).unwrap();
        unit("ork-other-loop-runner.service", "\"/src/cli/ork.py\"");
        unit("ork-a;b-loop-runner.service", "/src/cli/ork.py");
        unit("ork--loop-runner.service", "/src/cli/ork.py");
        assert_eq!(found().as_deref(), Some("ork-1a2b3c-loop-runner.service"));
        unit("ork-loop-runner.service", "/src/cli/ork.py");
        assert_eq!(found(), None, "which of the two?");
        fs::remove_dir_all(&home).ok();
    }

    #[test]
    fn the_time_that_it_had_is_the_time_that_is_said() {
        let told = |limit| Trouble::Slow(limit).what_to_do();
        assert!(
            told(READ_LIMIT).starts_with("It had 15 seconds.")
                && told(READ_LIMIT).contains("ork loops")
        );
        assert!(
            told(SETUP_LIMIT).starts_with("It had 130 seconds.")
                && told(SETUP_LIMIT).contains("ork setup")
        );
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
        assert!(matches!(got, Err(Trouble::Slow(_))));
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

    fn start(fake: &Fake, call: Call) -> Live {
        let program = fake.program();
        Live::start(move || Ok(program), call)
    }

    /// Everything that a command says, up to its end.
    pub fn all(live: &Live) -> (Vec<String>, Result<Output, Trouble>) {
        let mut lines = vec![];
        loop {
            match live.news.recv_timeout(Duration::from_secs(20)).unwrap() {
                News::Line(line) => lines.push(line),
                News::End(end) => return (lines, end),
            }
        }
    }

    fn is_alive(pid: &str) -> bool {
        let stat = fs::read_to_string(format!("/proc/{}/stat", pid.trim()));
        stat.is_ok_and(|s| !s.contains(") Z "))
    }

    #[test]
    fn lines_come_while_it_runs() {
        let script = "echo one; printf tw; until [ -e \"$(dirname \"$0\")/go\" ]; do sleep 0.02; done; echo o; echo bad >&2; printf end; exit 1";
        let fake = Fake::new("live", script);
        let live = start(&fake, Call::new(["service", "on"]));
        let first = live.news.recv_timeout(Duration::from_secs(20)).unwrap();
        assert_eq!(first, News::Line("one".into()));
        assert_eq!(live.news(), []);
        fs::write(fake.0.join("go"), "").unwrap();
        let (lines, end) = all(&live);
        assert_eq!(lines, ["two"]);
        let end = end.unwrap();
        assert_eq!((end.code, end.stderr.as_str()), (Some(1), "bad\n"));
        assert_eq!(end.stdout, "one\ntwo\nend");
    }

    #[test]
    fn a_stop_ends_the_whole_group_and_lets_it_clean_up() {
        // A shell cannot trap a signal that was ignored when it began, as it is behind `&` in a script.
        let hears = "[ -n \"$HEARS\" ] || HEARS=1 exec env --default-signal=INT sh \"$0\" \"$@\"";
        let script = "cd \"$(dirname \"$0\")\"; trap 'echo x > cleaned; exit 130' INT; sleep 60 & echo $! > pid; echo up; wait";
        let fake = Fake::new("stop", &format!("{hears}\n{script}"));
        let live = start(&fake, Call::new(["gh-login"]));
        live.news.recv_timeout(Duration::from_secs(20)).unwrap();
        live.stop();
        let (_, end) = all(&live);
        assert_eq!(end.unwrap().code, None);
        assert!(fake.0.join("cleaned").exists());
        let pid = fs::read_to_string(fake.0.join("pid")).unwrap();
        let started = Instant::now();
        while is_alive(&pid) && started.elapsed() < Duration::from_secs(5) {
            thread::sleep(Duration::from_millis(10));
        }
        assert!(!is_alive(&pid));
    }

    #[test]
    fn one_that_does_not_want_to_end_is_killed() {
        let fake = Fake::new(
            "deaf-stop",
            "trap '' INT; echo up; while :; do sleep 0.1; done",
        );
        let live = start(&fake, Call::new(["gh-login"]));
        live.news.recv_timeout(Duration::from_secs(20)).unwrap();
        let started = Instant::now();
        live.stop_now();
        assert!(started.elapsed() < TIME_TO_END + Duration::from_secs(1));
    }

    #[test]
    fn it_goes_on_when_the_window_is_gone() {
        let script = "cd \"$(dirname \"$0\")\"; echo up; until [ -e go ]; do sleep 0.02; done; echo more; echo more >&2; echo x > done";
        let fake = Fake::new("alone", script);
        let live = start(&fake, Call::new(["service", "on"]));
        live.news.recv_timeout(Duration::from_secs(20)).unwrap();
        drop(live);
        fs::write(fake.0.join("go"), "").unwrap();
        let started = Instant::now();
        while !fake.0.join("done").exists() {
            assert!(started.elapsed() < Duration::from_secs(5), "it stopped");
            thread::sleep(Duration::from_millis(10));
        }
    }

    #[test]
    fn a_secret_that_comes_back_is_hidden() {
        let fake = Fake::new(
            "echo",
            "t=$(cat); echo \"got $t\"; echo \"bad $t\" >&2; exit 1",
        );
        let mut call = Call::new(["token"]);
        call.stdin = Some(Secret::new("made-up-token"));
        assert!(!format!("{call:?}").contains("made-up"));
        let (lines, end) = all(&start(&fake, call));
        assert_eq!(lines, ["got [hidden]"]);
        assert!(!format!("{end:?}").contains("made-up"));
    }

    #[test]
    fn the_ork_of_the_app_is_told_from_one_of_the_user() {
        let fake = Fake::new("ours", "");
        let versions = fake.0.join(INSTALLED);
        let ork = versions.join("0.9.0/cli/ork.py");
        fs::create_dir_all(ork.parent().unwrap()).unwrap();
        fs::write(&ork, "").unwrap();
        std::os::unix::fs::symlink("0.9.0", versions.join("current")).unwrap();
        let home = fake.0.clone();
        let env = |k: &str| (k == "HOME").then(|| home.clone().into());
        assert_eq!(find(env), Ok(ork.canonicalize().unwrap()));
        assert!(is_installed_by_us(&ork, &fake.0));
        assert!(!is_installed_by_us(&fake.program(), &fake.0));
        assert!(!is_installed_by_us(&ork, Path::new("")));
        let app = fake.0.join("package/orkestra-desktop");
        fs::create_dir_all(app.with_file_name("ork/cli")).unwrap();
        fs::write(&app, "").unwrap();
        assert_eq!(in_package(&app), None);
        fs::write(app.with_file_name("ork/cli/ork.py"), "").unwrap();
        assert!(in_package(&app).is_some());
    }

    #[test]
    fn the_way_an_ork_came_is_found() {
        let fake = Fake::new("origin", "");
        let home = fake.0.clone();
        let file = |path: &str, text: &str| {
            let path = home.join(path);
            fs::create_dir_all(path.parent().unwrap()).unwrap();
            fs::write(&path, text).unwrap();
            path.canonicalize().unwrap()
        };
        let wrapper = file(".local/bin/ork", "");
        assert_eq!(origin(&wrapper, &home), Origin::Unknown);
        let unpacked = file("orkestra-v0.8.1/scripts/ork.py", "");
        assert_eq!(origin(&unpacked, &home), Origin::Unknown);
        let ork = file(".local/share/orkestra-src/scripts/ork.py", "");
        file(".local/share/orkestra-src/.git/HEAD", "");
        let checkout = |unit: Option<&str>| Origin::Checkout {
            top: ork.parent().unwrap().parent().unwrap().into(),
            unit: unit.map(Into::into),
        };
        assert_eq!(origin(&ork, &home), checkout(None));
        let unit = format!(
            "[Service]\nExecStart=/usr/bin/python3 {} loop runner\n",
            ork.display()
        );
        file(".config/systemd/user/ork-loop-runner.service", &unit);
        let known = checkout(Some("ork-loop-runner.service"));
        assert_eq!(origin(&wrapper, &home), known);
        file(".local/share/orkestra-src/cli/ork.py", "");
        assert_eq!(origin(&wrapper, &home), known);
        file(".local/share/orkestra-cli/0.9.0/cli/ork.py", "");
        let versions = home.join(INSTALLED);
        std::os::unix::fs::symlink("0.9.0", versions.join("current")).unwrap();
        assert_eq!(origin(&wrapper, &home), Origin::Package);
        assert_eq!(origin(&ork, &home), known);
    }

    #[test]
    fn a_path_for_a_terminal_works_as_it_is_pasted() {
        let shown = |path: &str| path_in_terminal(Path::new(path), Path::new("/home/ada"));
        assert_eq!(shown("/home/ada/.local/bin/claude"), "~/.local/bin/claude");
        assert_eq!(shown("/usr/bin/claude"), "/usr/bin/claude");
        assert_eq!(shown("/home/ada/my apps/it's"), "~/'my apps/it'\\''s'");
        assert_eq!(shown("/home/adam/x"), "/home/adam/x");
        assert_eq!(path_in_terminal(Path::new("/a"), Path::new("")), "/a");
        let odd = "~/'a $(id) \"b\"'";
        assert_eq!(shown("/home/ada/a $(id) \"b\""), odd);
        let shell = Command::new("sh")
            .args(["-c", &format!("printf %s {odd}")])
            .env("HOME", "/home/ada")
            .output();
        let read = String::from_utf8(shell.unwrap().stdout).unwrap();
        assert_eq!(read, "/home/ada/a $(id) \"b\"");
    }

    #[test]
    fn a_terminal_line_uses_the_name_that_works_there() {
        let fake = Fake::new("name", "");
        let named = |path: &Path, program: &Path| {
            in_terminal(program, |k| match k {
                "PATH" => Some(path.into()),
                "HOME" => Some("/home/ada".into()),
                _ => None,
            })
        };
        let none = Path::new("/nowhere");
        assert_eq!(named(&fake.0, &fake.program()), "ork");
        let own = Path::new("/home/ada/.local/bin/ork");
        assert_eq!(named(none, own), "~/.local/bin/ork");
        assert_eq!(
            named(&fake.0, Path::new("/x y/ork.py")),
            "python3 '/x y/ork.py'"
        );
    }
}
