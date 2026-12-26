//! The way from nothing to the first work: which step is next, what runs, and what came of it.
//! Decides only; starts nothing. What is true is always what ork says, read again after each action.

use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::path::PathBuf;
use std::time::{Duration, Instant};

use crate::machine::{Known, Machine, Standing, Step, is_newer};
use crate::making::{Making, Next, Wish, same_folder};
use crate::ork::{Call, Output, Trouble};
use crate::secret::Secret;
use crate::wire::setup as wire;

/// A second click this soon after a question is the end of a double click, not a yes.
pub const NO_YES_BEFORE: Duration = Duration::from_millis(600);

/// `ork setup` asks GitHub, so it does not run often by itself: while its page is open or something
/// looks wrong, and else.
const OPEN: Duration = Duration::from_secs(60);
const QUIET: Duration = Duration::from_secs(300);
const BACK_IN_WINDOW: Duration = Duration::from_secs(300);
const AFTER_TROUBLE: Duration = Duration::from_secs(15);

/// More lines than the sandbox check has.
const MOST_LINES: usize = 200;

/// What ork cannot know and the window keeps for each state of ork.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Memory {
    /// The setup was open when the window was closed.
    pub open: bool,
    /// ork was seen to be set up once.
    pub was_set_up: bool,
    pub no_github: bool,
    /// The needs of the system without which the user went on, by the names that ork gives them.
    pub skipped: Vec<String>,
    /// The last job that this window made.
    pub job: Option<String>,
}

#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
pub enum Task {
    Install,
    Update,
    Token,
    Login,
    Repo,
    First,
    TurnOn,
    TurnOff,
}

impl Task {
    /// Whether it ends with the window. The others must not stop half way.
    pub fn ends_with_window(self) -> bool {
        matches!(self, Task::Token | Task::Login | Task::Repo)
    }

    fn step(self) -> Option<Step> {
        match self {
            Task::Install | Task::Update => None,
            Task::Token => Some(Step::Token),
            Task::Login => Some(Step::Git),
            Task::Repo => Some(Step::Repo),
            Task::First => Some(Step::Work),
            Task::TurnOn | Task::TurnOff => Some(Step::Runner),
        }
    }
}

pub struct Doing {
    pub task: Task,
    pub since: Instant,
    /// What ork has said until now.
    pub lines: Vec<String>,
    /// The one-time code for GitHub.
    pub code: Option<String>,
    pub stopping: bool,
    making: Option<Making>,
    /// Follows when the one that runs has done it.
    then: Option<Then>,
}

/// The steps of a new work after ork has said which numbers its job has.
#[derive(Debug, PartialEq)]
enum Then {
    Add {
        job: String,
        change: String,
        proof: String,
    },
    Start(Call),
}

impl Doing {
    /// Whether the code of a repository runs now.
    pub fn is_testing(&self) -> bool {
        self.making.as_ref().is_some_and(Making::is_testing)
    }
}

#[derive(Clone, Debug, PartialEq)]
pub struct Outcome {
    pub good: bool,
    pub text: &'static str,
    /// The words of ork, as it said them.
    pub ork: String,
    /// A rule of ork said no.
    pub refused: bool,
}

impl Outcome {
    /// Whether another ork is in the way, and only the user can say to go on beside it.
    pub fn is_other_ork(&self) -> bool {
        self.refused && wire::offers_anyway(&self.ork)
    }
}

/// What the window does after a command has ended.
pub enum After {
    Run(Call),
    /// Nothing more. True when the text in the field for the token has no use any more.
    Over(bool),
}

#[derive(Default)]
pub struct Guide {
    pub open: bool,
    /// Whether it opened by itself, and so closes by itself when all is done.
    by_itself: bool,
    /// Whether it is decided if the window opens on the setup.
    decided: bool,
    pub memory: Memory,
    pub machine: Option<Machine>,
    pub trouble: Option<Trouble>,
    /// The step that the user opened, instead of the first open one.
    pub chosen: Option<Step>,
    pub doing: Option<Doing>,
    outcomes: HashMap<Task, Outcome>,
    pub reading: Option<Instant>,
    read_at: Option<Instant>,
    at_once: bool,
    /// The ork in the package of this window.
    pub package: Option<PathBuf>,
    /// The installation or update for which the user is asked whether to go on beside another ork.
    asked_beside: Option<(Task, Instant)>,
    /// The user left a refused update, while the runner belonged to this other ork.
    left_update: Option<Option<String>>,
}

impl Guide {
    pub fn new(memory: Memory, package: Option<PathBuf>) -> Self {
        Self {
            memory,
            package,
            ..Self::default()
        }
    }

    pub fn known(&self, has_work: bool) -> Known {
        Known {
            no_github: self.memory.no_github,
            skips: self.lacking().all(|id| self.memory.skipped.contains(id)),
            has_work,
        }
    }

    /// Whether to start `ork setup` now. There is never a second one before `got` took the first.
    /// `points` says that something else looks wrong.
    pub fn is_due(&mut self, points: bool, now: Instant) -> bool {
        let busy = self.doing.as_ref().is_some_and(|d| d.task != Task::Login);
        if self.reading.is_some() || busy {
            return false;
        }
        let long = |time| {
            let ago = |at| now.saturating_duration_since(at) >= time;
            self.read_at.is_none_or(ago)
        };
        let again = match &self.trouble {
            Some(Trouble::OldOrk | Trouble::NewFormat) => false,
            Some(_) => long(AFTER_TROUBLE),
            None if self.open || points => long(OPEN),
            None => long(QUIET),
        };
        if !self.at_once && self.read_at.is_some() && !again {
            return false;
        }
        self.at_once = false;
        self.reading = Some(now);
        true
    }

    pub fn hurry(&mut self) {
        self.at_once = true;
    }

    /// The user is back, perhaps from a terminal in which something was installed.
    pub fn came_back(&mut self, now: Instant) {
        let ago = |at| now.saturating_duration_since(at) >= BACK_IN_WINDOW;
        if self.open || self.trouble.is_some() || self.read_at.is_none_or(ago) {
            self.at_once = true;
        }
    }

    /// Takes the answer of `ork setup`. Whether ork is to be installed now.
    pub fn got(&mut self, answer: Result<Machine, Trouble>, now: Instant) -> bool {
        self.reading = None;
        self.read_at = Some(now);
        match answer {
            Ok(machine) => {
                self.machine = Some(machine);
                self.trouble = None;
            }
            Err(trouble) => {
                if trouble == Trouble::Missing {
                    self.machine = None;
                }
                self.trouble = Some(trouble);
            }
        }
        let missing = self.trouble == Some(Trouble::Missing) && self.package.is_some();
        missing && self.doing.is_none() && self.outcome(Task::Install).is_none()
    }

    /// Whether ork is not there and this window can bring it.
    pub fn installs(&self) -> bool {
        let runs = self.is_doing(Task::Install).is_some();
        let missing = self.trouble == Some(Trouble::Missing) && self.package.is_some();
        runs || missing
    }

    /// Opens the screen by itself, once, when only something there helps.
    pub fn show_way_out(&mut self) {
        if !self.decided {
            (self.open, self.by_itself, self.decided) = (true, true, true);
        }
    }

    /// Opens or closes the screen by itself when the time has come. `answered` is whether ork was
    /// asked for its work. True when something has changed.
    pub fn settle(&mut self, answered: bool, has_work: bool) -> bool {
        let known = self.known(has_work);
        let before = (self.open, self.decided);
        if self.installs() {
            self.show_way_out();
        }
        if let Some(machine) = self.machine.as_ref().filter(|_| answered) {
            let set_up = machine.was_set_up(known);
            if !self.decided {
                self.decided = true;
                self.open = self.memory.open || !set_up && !self.memory.was_set_up;
                self.by_itself = self.open;
            }
            self.memory.was_set_up |= set_up;
            let done = machine.first_open(known).is_none();
            if self.open && self.by_itself && done && self.doing.is_none() {
                (self.open, self.by_itself) = (false, false);
            }
        }
        if self.decided {
            self.memory.open = self.open && self.by_itself;
        }
        before != (self.open, self.decided)
    }

    pub fn opened_by_itself(&self) -> bool {
        self.by_itself
    }

    /// The user opens the setup, perhaps at one step.
    pub fn show(&mut self, step: Option<Step>) {
        self.open = true;
        self.decided = true;
        self.chosen = step;
        self.at_once = true;
    }

    pub fn close(&mut self) {
        self.open = false;
        self.by_itself = false;
        self.decided = true;
        self.chosen = None;
        self.asked_beside = None;
    }

    /// The one step that is shown wide.
    pub fn wide(&self, has_work: bool) -> Option<Step> {
        if !self.open {
            return None;
        }
        let running = self.doing.as_ref().and_then(|d| d.task.step());
        let first = || self.machine.as_ref()?.first_open(self.known(has_work));
        running.or(self.chosen).or_else(first)
    }

    pub fn standing(&self, step: Step, has_work: bool) -> Standing {
        let known = self.known(has_work);
        let machine = self.machine.as_ref();
        machine.map_or(Standing::Open, |m| m.standing(step, known))
    }

    /// What the system lacks, apart from room, which comes and goes.
    fn lacking(&self) -> impl Iterator<Item = &String> {
        let missing = self.machine.iter().flat_map(Machine::missing);
        missing.filter(|n| !n.is_room()).map(|n| &n.id)
    }

    /// ork may ask for something that this machine cannot have, or that only this ork knows of. One
    /// that is missing later opens the step again.
    pub fn go_without_the_rest(&mut self) {
        self.memory.skipped = self.lacking().cloned().collect();
        self.chosen = None;
    }

    pub fn go_without_github(&mut self) {
        self.memory.no_github = true;
        self.chosen = None;
        self.outcomes.remove(&Task::Login);
    }

    /// The newer version that this window brings along, when the ork in use is one that it installed.
    pub fn update(&self, home: &std::path::Path) -> Option<&'static str> {
        self.package.as_ref()?;
        let machine = self.machine.as_ref()?;
        if self.left_update.as_ref() == Some(&machine.runner.other) {
            return None;
        }
        let ours = crate::ork::is_installed_by_us(machine.path.as_ref(), home);
        let newer = is_newer(crate::VERSION, machine.version.as_deref()?);
        (ours && newer).then_some(crate::VERSION)
    }

    pub fn is_doing(&self, task: Task) -> Option<&Doing> {
        self.doing.as_ref().filter(|d| d.task == task)
    }

    pub fn outcome(&self, task: Task) -> Option<&Outcome> {
        self.outcomes.get(&task)
    }

    pub fn forget(&mut self, task: Task) {
        self.outcomes.remove(&task);
        self.asked_beside.take_if(|(t, _)| *t == task);
    }

    /// The user has read what came of a task. A refused update is not offered again before something
    /// about the runner changes or the window starts anew: it would only be refused again.
    pub fn close_notice(&mut self, task: Task) {
        let refused = self.outcome(task).is_some_and(|o| o.refused);
        if task == Task::Update && refused {
            self.left_update = self.machine.as_ref().map(|m| m.runner.other.clone());
        }
        self.forget(task);
    }

    fn begin(&mut self, task: Task, call: Call, making: Option<Making>) -> Option<Call> {
        if self.doing.is_some() {
            return None;
        }
        self.outcomes.remove(&task);
        self.asked_beside = None;
        self.doing = Some(Doing {
            task,
            since: Instant::now(),
            lines: vec![],
            code: None,
            stopping: false,
            making,
            then: None,
        });
        Some(call)
    }

    /// Gives ork a work where no issue can carry it: what to change, and the command that
    /// succeeds only when that is done.
    pub fn give_first(&mut self, change: &str, proof: &str) -> Option<Call> {
        let job = self.machine.as_ref()?.first_ready()?.job.clone();
        let text = match (change.trim(), proof.trim()) {
            ("", _) => "Say what ork should change.",
            (_, "") => "Name a command that succeeds only when it is done.",
            (change, proof) => {
                let call = self.begin(Task::First, wire::tasks_call(&job), None)?;
                self.doing.as_mut()?.then = Some(Then::Add {
                    job,
                    change: change.into(),
                    proof: proof.into(),
                });
                return Some(call);
            }
        };
        self.refuse(Task::First, text);
        None
    }

    /// Something is wrong before any command runs.
    fn refuse(&mut self, task: Task, text: &'static str) {
        let outcome = Outcome {
            good: false,
            text,
            ork: String::new(),
            refused: false,
        };
        self.outcomes.insert(task, outcome);
    }

    pub fn install(&mut self) -> Option<Call> {
        self.begin(Task::Install, wire::install_call(false), None)
    }

    /// Asks whether to go on beside another ork, when ork has just refused the task because of one.
    pub fn ask_beside(&mut self, task: Task, now: Instant) {
        let refused = self.outcome(task).is_some_and(Outcome::is_other_ork);
        self.asked_beside = refused.then_some((task, now));
    }

    pub fn asks_beside(&self, task: Task) -> bool {
        self.asked_beside.is_some_and(|(t, _)| t == task)
    }

    pub fn no_beside(&mut self) {
        self.asked_beside = None;
    }

    /// The yes to that question. Nothing else ever says `--anyway`.
    pub fn go_beside(&mut self, now: Instant) -> Option<Call> {
        let read = |at| now.saturating_duration_since(at) >= NO_YES_BEFORE;
        let (task, _) = self.asked_beside.take_if(|(_, at)| read(*at))?;
        self.begin(task, wire::install_call(true), None)
    }

    pub fn start_update(&mut self) -> Option<Call> {
        self.begin(Task::Update, wire::install_call(false), None)
    }

    pub fn try_token(&mut self, token: Secret) -> Option<Call> {
        if token.trim().is_empty() {
            return None;
        }
        self.begin(Task::Token, wire::token_call(token), None)
    }

    pub fn log_in(&mut self) -> Option<Call> {
        self.begin(Task::Login, wire::login_call(), None)
    }

    pub fn turn(&mut self, on: bool) -> Option<Call> {
        let task = if on { Task::TurnOn } else { Task::TurnOff };
        self.forget(Task::TurnOn);
        self.forget(Task::TurnOff);
        self.begin(task, wire::service_call(on), None)
    }

    /// `home` is the home folder of the user.
    pub fn make(&mut self, wish: &Wish, home: &std::path::Path) -> Option<Call> {
        let machine = self.machine.as_ref().filter(|_| self.doing.is_none())?;
        let checked = wish.check(home).and_then(|w| {
            let there = machine
                .repos
                .iter()
                .find(|r| r.ready && same_folder(&r.folder, &w.folder));
            match there {
                Some(_) => Err("ork can work in this folder already."),
                None => Ok(w),
            }
        });
        match checked {
            Ok(wish) => {
                let (making, call) = Making::begin(wish, machine, self.memory.job.as_deref());
                self.begin(Task::Repo, call, Some(making))
            }
            Err(text) => {
                self.refuse(Task::Repo, text);
                None
            }
        }
    }

    /// The user wants the running command to end.
    pub fn stop(&mut self) {
        if let Some(doing) = &mut self.doing {
            doing.stopping = true;
        }
    }

    pub fn heard(&mut self, line: String) {
        let Some(doing) = &mut self.doing else { return };
        if doing.task == Task::Login {
            doing.code = wire::login_code(&line).or(doing.code.take());
        } else if doing.lines.len() < MOST_LINES {
            doing.lines.push(line);
        }
    }

    /// Takes the end of a command.
    pub fn end(&mut self, mut got: Result<Output, Trouble>) -> After {
        let Some(mut doing) = self.doing.take() else {
            return After::Over(false);
        };
        let task = doing.task;
        if let (Some(making), Ok(out), false) = (&mut doing.making, &got, doing.stopping) {
            let next = making.next(out);
            if making.ours {
                self.memory.job = Some(making.job.clone());
            }
            if let Next::Run(call) = next {
                self.doing = Some(doing);
                return After::Run(call);
            }
        }
        let plan = got.as_ref().ok().filter(|out| out.code == Some(0));
        let plan = plan.map(|out| out.stdout.clone());
        match (plan, doing.then.take()) {
            (Some(_), Some(Then::Start(call))) => {
                self.doing = Some(doing);
                return After::Run(call);
            }
            (Some(plan), Some(Then::Add { job, change, proof })) => {
                if let Some(number) = wire::free_number(&plan, &job) {
                    let [add, start] = wire::work_calls(&job, number, &change, &proof);
                    doing.then = Some(Then::Start(start));
                    self.doing = Some(doing);
                    return After::Run(add);
                }
                let words = "It did not say which numbers are free, so nothing was added.";
                got = Err(Trouble::Broken(words.into()));
            }
            _ => {}
        }
        let testing = doing.is_testing();
        let (code, ork) = match got {
            Ok(out) => (out.code, wire::said(&out.stdout, &out.stderr)),
            Err(trouble) => {
                let words = format!("{}. {}", trouble.title(), trouble.what_to_do());
                let detail = trouble.detail().unwrap_or_default();
                (None, format!("{words}\n{detail}").trim().to_string())
            }
        };
        let good = code == Some(0);
        let text = match (task, code) {
            _ if doing.stopping => "Stopped.",
            (Task::Install, Some(0)) => "ork is installed.",
            (Task::Install, Some(3)) if wire::offers_anyway(&ork) => {
                "There is another ork on this machine"
            }
            (Task::Install, _) => "ork could not be installed",
            (Task::Update, Some(0)) => "ork is updated.",
            (Task::Update, _) => "The update did not work.",
            (Task::Token, Some(0)) => "Claude takes this token.",
            (Task::Token, Some(3)) => "This token cannot be used.",
            (Task::Token, _) if wire::says_token_is_written(&ork) => {
                "The token works and is written down, but ork could not finish. Try it once more, and ork does the rest."
            }
            (Task::Token, _) => {
                "The token is not kept yet. It still stands in the field, so you can try again."
            }
            (Task::Login, Some(0)) => "You are logged in to GitHub.",
            (Task::Login, _) => "The login to GitHub did not work.",
            (Task::Repo, Some(0)) => "The tests passed.",
            (Task::Repo, _) if testing => "ork cannot work here yet. This is what it found:",
            (Task::Repo, _) => "ork did not take this repository.",
            (Task::First, Some(0)) => "ork has the work.",
            (Task::First, _) => "ork did not take this work.",
            (Task::TurnOn, Some(0)) => "The runner is on.",
            (Task::TurnOn, _) => "The runner is not on.",
            (Task::TurnOff, Some(0)) => "ork has done this:",
            (Task::TurnOff, _) => "The runner could not be turned off.",
        };
        let ork = match doing.stopping {
            true => String::new(),
            false => ork,
        };
        let outcome = Outcome {
            good,
            text,
            ork,
            refused: code == Some(3),
        };
        self.outcomes.insert(task, outcome);
        if good && task.step() == self.chosen {
            self.chosen = None;
        }
        self.at_once = true;
        After::Over(task == Task::Token && (good || code == Some(3)))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::machine::tests::{done, new};

    fn out(code: i32, stderr: &str) -> Result<Output, Trouble> {
        Ok(Output {
            code: Some(code),
            stdout: String::new(),
            stderr: stderr.into(),
        })
    }

    fn after(start: Instant, s: u64) -> Instant {
        start + Duration::from_secs(s)
    }

    fn with(machine: Machine) -> Guide {
        let mut guide = Guide::default();
        guide.got(Ok(machine), Instant::now());
        guide
    }

    #[test]
    fn a_new_machine_opens_the_setup_and_one_that_works_does_not() {
        let mut guide = with(new());
        assert!(!guide.open);
        assert!(
            !guide.settle(false, false),
            "the work of ork is not read yet"
        );
        assert!(guide.settle(true, false) && guide.open && guide.memory.open);
        let mut guide = with(done());
        guide.settle(true, false);
        assert!(!guide.open && guide.memory.was_set_up);
        // The same without a repository that is ready, but with work: somebody uses ork.
        let mut guide = with(new());
        guide.settle(true, true);
        assert!(!guide.open);
    }

    #[test]
    fn a_setup_that_was_cut_off_is_open_again() {
        let mut machine = done();
        machine.runner.on = false;
        let mut guide = with(machine.clone());
        guide.settle(true, false);
        assert!(!guide.open, "the runner is off on purpose");
        let mut guide = with(machine);
        guide.memory.open = true;
        guide.settle(true, false);
        assert_eq!((guide.open, guide.wide(false)), (true, Some(Step::Runner)));
    }

    #[test]
    fn one_that_was_set_up_once_does_not_open_by_itself() {
        let mut machine = done();
        (machine.runner.on, machine.runner.check) = (false, false);
        let mut guide = with(machine);
        guide.memory.was_set_up = true;
        guide.settle(true, false);
        assert!(!guide.open);
    }

    #[test]
    fn it_closes_by_itself_only_when_it_opened_so_and_all_is_done() {
        let mut guide = with(new());
        guide.settle(true, false);
        guide.got(Ok(done()), Instant::now());
        guide.settle(true, false);
        assert_eq!((guide.open, guide.wide(false)), (true, Some(Step::Work)));
        assert!(guide.settle(true, true) && !guide.open && !guide.memory.open);
        guide.show(None);
        guide.settle(true, true);
        assert!(guide.open && !guide.memory.open);
        guide.close();
        guide.settle(true, true);
        assert!(!guide.open);
    }

    #[test]
    fn it_reads_seldom_by_itself_and_at_once_when_the_user_is_back() {
        let (mut guide, t) = (Guide::default(), Instant::now());
        assert!(guide.is_due(false, t), "the first read does not wait");
        assert!(!guide.is_due(true, after(t, 500)), "one runs already");
        guide.got(Ok(new()), t);
        assert!(!guide.is_due(false, after(t, 299)), "it is closed");
        assert!(!guide.is_due(true, after(t, 59)));
        assert!(guide.is_due(true, after(t, 61)), "something looks wrong");
        guide.got(Ok(new()), t);
        guide.show(None);
        guide.at_once = false;
        assert!(!guide.is_due(false, after(t, 59)));
        assert!(guide.is_due(false, after(t, 61)));
        guide.got(Ok(new()), after(t, 61));
        guide.came_back(after(t, 62));
        assert!(guide.is_due(false, after(t, 62)));
        guide.got(Ok(done()), after(t, 63));
        guide.close();
        guide.came_back(after(t, 70));
        assert!(
            !guide.is_due(false, after(t, 70)),
            "it asks GitHub each time"
        );
        assert!(guide.is_due(false, after(t, 400)));
    }

    #[test]
    fn an_ork_without_setup_is_not_asked_again_and_again() {
        let (mut guide, t) = (Guide::default(), Instant::now());
        guide.is_due(true, t);
        guide.got(Err(Trouble::OldOrk), t);
        assert!(!guide.is_due(true, after(t, 900)));
        assert!(!guide.settle(true, false) && !guide.open);
        guide.at_once = true;
        guide.is_due(true, t);
        guide.got(Err(Trouble::Slow(crate::ork::READ_LIMIT)), t);
        assert!(guide.is_due(true, after(t, 15)));
    }

    #[test]
    fn a_missing_ork_is_installed_once_when_the_window_has_one() {
        let t = Instant::now();
        let mut guide = Guide::default();
        assert!(!guide.got(Err(Trouble::Missing), t));
        let mut guide = Guide::new(Memory::default(), Some("/p/ork/cli/ork.py".into()));
        assert!(guide.got(Err(Trouble::Missing), t));
        assert!(guide.settle(false, false) && guide.open);
        assert_eq!(guide.install().unwrap().args, ["install"]);
        assert!(guide.install().is_none());
        assert!(guide.installs());
        guide.end(out(3, "REFUSED: another ork made /x/ork.db."));
        let outcome = guide.outcome(Task::Install).unwrap();
        assert!(outcome.refused && outcome.ork.starts_with("another ork"));
        assert!(!guide.got(Err(Trouble::Missing), t), "not by itself again");
        assert!(!guide.outcome(Task::Install).unwrap().is_other_ork());
        guide.ask_beside(Task::Install, t);
        let later = after(t, 5);
        assert!(guide.go_beside(later).is_none(), "--anyway would not help");
        assert!(!guide.got(Err(Trouble::WrongSetting("/x".into())), t));
    }

    #[test]
    fn a_token_leaves_the_field_when_it_is_kept_or_refused() {
        let text = |guide: &Guide| guide.outcome(Task::Token).unwrap().text;
        let mut guide = with(new());
        assert!(guide.try_token(Secret::new(" ")).is_none());
        for (code, gone) in [(0, true), (3, true), (1, false)] {
            assert!(guide.try_token(Secret::new("made-up")).is_some());
            assert!(guide.try_token(Secret::new("made-up")).is_none());
            assert!(matches!(guide.end(out(code, "x")), After::Over(g) if g == gone));
        }
        assert!(text(&guide).contains("try again"));
        guide.try_token(Secret::new("made-up"));
        guide.stop();
        let killed = Output {
            code: None,
            stdout: String::new(),
            stderr: "Traceback".into(),
        };
        assert!(matches!(guide.end(Ok(killed)), After::Over(false)));
        let outcome = guide.outcome(Task::Token).unwrap();
        assert_eq!((outcome.text, outcome.ork.as_str()), ("Stopped.", ""));
    }

    #[test]
    fn a_code_is_shown_as_soon_as_it_comes() {
        let mut guide = with(new());
        guide.open = true;
        guide.log_in();
        guide.heard("{\"code\":\"AB12-CD34\",\"url\":\"https://github.com/login/device\"}".into());
        guide.heard("something else".into());
        let doing = guide.is_doing(Task::Login).unwrap();
        assert_eq!(doing.code.as_deref(), Some("AB12-CD34"));
        assert_eq!(guide.wide(false), Some(Step::Git));
    }

    #[test]
    fn a_repository_goes_from_command_to_command() {
        let mut machine = new();
        machine.repos = done().repos;
        let home = std::env::temp_dir();
        let mut wish = Wish {
            folder: "~".into(),
            suite: String::new(),
            setup: String::new(),
        };
        let mut guide = with(machine);
        assert!(guide.make(&wish, &home).is_none());
        assert!(guide.outcome(Task::Repo).unwrap().text.contains("tests"));
        wish.suite = "true".into();
        assert_eq!(guide.make(&wish, &home).unwrap().args[0], "plan-new");
        assert!(guide.outcome(Task::Repo).is_none());
        let After::Run(call) = guide.end(out(0, "")) else {
            panic!("it stopped");
        };
        assert_eq!(call.args[0], "plan-set");
        assert!(guide.memory.job.is_some());
        assert!(!guide.is_doing(Task::Repo).unwrap().is_testing());
        guide.end(out(0, ""));
        guide.end(out(0, ""));
        assert!(guide.is_doing(Task::Repo).unwrap().is_testing());
        guide.end(out(1, "PREFLIGHT FAILED\n- the suite fails"));
        let outcome = guide.outcome(Task::Repo).unwrap();
        assert!(!outcome.good && outcome.ork.contains("the suite fails"));
    }

    #[test]
    fn the_first_work_is_added_and_then_started() {
        let mut guide = with(done());
        assert!(guide.give_first("A dark mode", " ").is_none());
        assert!(!guide.outcome(Task::First).unwrap().good);
        let job = guide.machine.as_ref().unwrap().first_ready().unwrap();
        let plan = format!(
            "# App  ({} \u{b7} open)\n## Tasks\n- T1 Old | sonnet\n",
            job.job
        );
        let (ask, start) = (
            format!("plan-show {} -n 0", job.job),
            format!("loop start {} 2", job.job),
        );
        let call = guide.give_first("--help", "npm test").unwrap();
        assert_eq!(call.args.join(" "), ask);
        let said = |stdout: &str| {
            Ok(Output {
                code: Some(0),
                stdout: stdout.into(),
                stderr: String::new(),
            })
        };
        let After::Run(call) = guide.end(said(&plan)) else {
            panic!("ork has only said which tasks there are");
        };
        assert_eq!(call.args[2], "2", "the first task stays as it is");
        assert!(
            call.args.contains(&"--title=--help".into()),
            "{:?}",
            call.args
        );
        let After::Run(call) = guide.end(out(0, "")) else {
            panic!("the work is only added");
        };
        assert_eq!(call.args.join(" "), start);
        assert!(matches!(guide.end(out(0, "")), After::Over(false)));
        assert!(guide.outcome(Task::First).unwrap().good);
        guide.give_first("A dark mode", "npm test");
        assert!(matches!(guide.end(out(1, "no")), After::Over(_)));
        assert_eq!(guide.outcome(Task::First).unwrap().ork, "no");
        guide.give_first("A dark mode", "npm test");
        assert!(matches!(guide.end(said("?")), After::Over(_)));
        assert!(
            !guide.outcome(Task::First).unwrap().good,
            "it guesses nothing"
        );
    }

    #[test]
    fn a_ready_folder_is_known_again_through_a_link() {
        let dir = std::env::temp_dir().join(format!("ork-desktop-link-{}", std::process::id()));
        let (real, link) = (dir.join("app"), dir.join("link"));
        std::fs::create_dir_all(&real).unwrap();
        std::os::unix::fs::symlink(&real, &link).unwrap();
        let mut machine = done();
        machine.repos[0].folder = real.to_string_lossy().into();
        let mut guide = with(machine);
        for folder in [&real, &link] {
            let wish = Wish {
                folder: folder.to_string_lossy().into(),
                suite: "true".into(),
                setup: String::new(),
            };
            assert!(guide.make(&wish, &dir).is_none(), "{folder:?}");
            let text = guide.outcome(Task::Repo).unwrap().text;
            assert_eq!(text, "ork can work in this folder already.");
        }
        std::fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn an_update_is_offered_only_for_an_ork_of_this_app() {
        let home = std::path::Path::new("/home/ada");
        let mut machine = done();
        machine.version = Some("0.0.1".into());
        let mut guide = with(machine);
        assert_eq!(guide.update(home), None, "this window brings none");
        guide.package = Some("/p".into());
        assert_eq!(guide.update(home), Some(crate::VERSION));
        guide.machine.as_mut().unwrap().path = "/home/ada/src/cli/ork.py".into();
        assert_eq!(guide.update(home), None);
        guide.machine.as_mut().unwrap().version = Some("99.0.0".into());
        assert_eq!(guide.update(home), None);
    }

    #[test]
    fn a_step_that_the_user_opened_closes_when_it_is_done() {
        let mut guide = with(done());
        guide.show(Some(Step::Token));
        assert_eq!(guide.wide(true), Some(Step::Token));
        guide.try_token(Secret::new("made-up"));
        guide.end(out(1, "no network"));
        assert_eq!(guide.wide(true), Some(Step::Token));
        guide.try_token(Secret::new("made-up"));
        guide.end(out(0, ""));
        assert_eq!(guide.wide(true), None);
    }
}
