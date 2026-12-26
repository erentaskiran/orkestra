//! The way from nothing to the first work, and the page of ork itself: what it says and offers. Draws
//! nothing and starts nothing.
use std::path::Path;

use super::folders::Folder;
use crate::VERSION;
use crate::format;
use crate::guide::{Guide, Outcome, Task};
use crate::lack::{Lack, Room, gb};
use crate::machine::{Budget, Machine, Need, Repo, Runner, Standing, Step};
use crate::model::{Day, Least, State};
use crate::ork::{self, Origin, Trouble, in_terminal, is_installed_by_us};
use crate::wire::setup as wire;

/// One of the lines that he can write on.
#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Debug)]
pub enum Line {
    Token,
    Folder,
    Suite,
    Prepare,
    Change,
    Proof,
}

impl Line {
    pub const OF_REPO: [Self; 3] = [Self::Folder, Self::Suite, Self::Prepare];
    pub const OF_WORK: [Self; 2] = [Self::Change, Self::Proof];

    pub fn name(self) -> &'static str {
        match self {
            Self::Token => "Paste the token here",
            Self::Folder => "Folder of a git repository",
            Self::Suite => "Command that runs the tests",
            Self::Prepare => "Command that prepares a fresh copy, if one is needed",
            Self::Change => "What ork should change",
            Self::Proof => "Command that succeeds only when it is done",
        }
    }

    pub fn hint(self) -> &'static str {
        match self {
            Self::Token => "",
            Self::Folder => "~/code/myapp",
            Self::Suite => "npm test",
            Self::Prepare => "npm ci",
            Self::Change => "The list of books can be sorted by author",
            Self::Proof => "npm test -- sort",
        }
    }
}

/// What Enter does with a part of a page.
#[derive(Clone, PartialEq, Debug)]
pub enum Does {
    Copy(String),
    Write(Line),
    Look,
    GoOnWithoutTheRest,
    GoOnWithoutGitHub,
    TryToken,
    LogIn,
    OpenGitHub,
    /// One of the folders that were found.
    Folder(usize),
    AnotherFolder,
    ChooseFolder,
    MakeRepo,
    GiveFirst,
    TurnRunner(bool),
    Install,
    Update,
    AskBeside(Task),
    GoBeside,
    NotBeside,
    CloseNotice(Task),
    /// Opens a step again.
    Open(Step),
    LeaveStep,
    Theme,
    Find,
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Kind {
    Says,
    Small,
    Strong,
    /// Something that is wrong.
    Red,
    /// Lines for a terminal. This window never runs them.
    Code,
    /// The words of ork, as it said them.
    Quote,
    /// A code that has to be read from here and typed elsewhere.
    Large,
    /// Something to choose.
    Row,
    /// The same for a path or a command.
    RowOfCode,
}

#[derive(Clone, PartialEq, Debug)]
pub struct Part {
    pub kind: Kind,
    pub words: String,
    pub beside: String,
    pub does: Option<Does>,
}

#[derive(Clone, PartialEq, Debug, Default)]
pub struct Page {
    pub title: String,
    pub parts: Vec<Part>,
    /// What Enter does, beside its key, when nothing special is under the hand.
    pub enter: &'static str,
    /// The command can be stopped with Esc.
    pub stops: bool,
}

impl Page {
    pub fn new(title: impl Into<String>) -> Self {
        Self {
            title: title.into(),
            enter: "do it",
            ..Self::default()
        }
    }

    fn enter(self, enter: &'static str) -> Self {
        Self { enter, ..self }
    }

    fn add(mut self, kind: Kind, words: impl Into<String>) -> Self {
        let words = words.into();
        if !words.trim().is_empty() {
            self.parts.push(Part {
                kind,
                words,
                beside: String::new(),
                does: None,
            });
        }
        self
    }

    pub fn says(self, words: impl Into<String>) -> Self {
        self.add(Kind::Says, words)
    }

    pub fn small(self, words: impl Into<String>) -> Self {
        self.add(Kind::Small, words)
    }

    /// `columns` stand beside it, with tabs between them.
    pub fn step(self, words: impl Into<String>, columns: String) -> Self {
        let mut page = self.small(words);
        if let Some(part) = page.parts.last_mut() {
            part.beside = columns;
        }
        page
    }

    pub fn strong(self, words: impl Into<String>) -> Self {
        self.add(Kind::Strong, words)
    }

    fn red(self, words: impl Into<String>) -> Self {
        self.add(Kind::Red, words)
    }

    pub fn quote(self, words: impl Into<String>) -> Self {
        self.add(Kind::Quote, words)
    }

    fn part(mut self, kind: Kind, words: impl Into<String>, beside: &str, does: Does) -> Self {
        self.parts.push(Part {
            kind,
            words: words.into(),
            beside: beside.into(),
            does: Some(does),
        });
        self
    }

    pub fn row(self, words: impl Into<String>, beside: &str, does: Does) -> Self {
        self.part(Kind::Row, words, beside, does)
    }

    fn line(self, line: Line) -> Self {
        self.part(Kind::Row, line.name(), "", Does::Write(line))
    }

    /// Lines for a terminal, which Enter copies.
    fn code(self, lines: &str, scene: &Scene) -> Self {
        let beside = match scene.copied == Some(lines) {
            true => "copied",
            false => "Enter copies it",
        };
        match lines.trim().is_empty() {
            true => self,
            false => self.part(Kind::Code, lines, beside, Does::Copy(lines.into())),
        }
    }

    fn if_some<T>(self, given: Option<T>, add: impl FnOnce(Self, T) -> Self) -> Self {
        match given {
            Some(given) => add(self, given),
            None => self,
        }
    }

    /// The places of the parts that the hand can take.
    pub fn choices(&self) -> Vec<usize> {
        let does = |(place, part): (usize, &Part)| part.does.is_some().then_some(place);
        self.parts.iter().enumerate().filter_map(does).collect()
    }
}

/// All that decides about the words.
pub struct Scene<'a> {
    pub guide: &'a Guide,
    pub home: &'a Path,
    /// The ork that is in use.
    pub found: Option<&'a Path>,
    /// The systemd unit that starts the other ork, when its file says so.
    pub other_unit: Option<&'a str>,
    /// How that ork came to this machine.
    pub origin: Option<&'a Origin>,
    /// Why ork does not tell its work, or not what this machine has.
    pub trouble: Option<&'a Trouble>,
    /// What ork said last about its works.
    pub day: Option<&'a Day>,
    /// What the window should keep cannot be written.
    pub forgets: bool,
    pub has_work: bool,
    pub folders: &'a [Folder],
    /// He writes the folder and the commands himself.
    pub own_folder: bool,
    /// What he has written for the first work.
    pub first: [String; 2],
    pub copied: Option<&'a str>,
    /// This desktop gave no window to choose a folder.
    pub no_chooser: bool,
    /// Seconds that the running command has taken.
    pub took: f64,
    pub theme: &'static str,
    /// He asked for the page about ork, not for the next step.
    pub itself: bool,
}

impl Scene<'_> {
    fn is_open(&self, step: Step) -> bool {
        self.guide.standing(step, self.has_work) == Standing::Open
    }
}

/// How the ork in use is called in a terminal that is open already.
fn called(found: Option<&Path>) -> String {
    let name = |program| in_terminal(program, ork::env);
    found.map_or("ork".into(), name)
}

/// A sentence of ork itself, with commands that work in such a terminal. Never for words that can
/// have others in them, such as his own or what his tests print.
pub fn said_by_ork(words: &str, found: Option<&Path>) -> String {
    words.replace("`ork ", &format!("`{} ", called(found)))
}

/// The page of the step that is next, or of the one that he has opened.
pub fn page(scene: &Scene) -> Page {
    let guide = scene.guide;
    if guide.installs() || guide.outcome(Task::Install).is_some_and(|o| !o.good) {
        return install(scene);
    }
    let step = guide.wide(scene.has_work);
    let itself = scene.itself || scene.trouble == Some(&Trouble::OldOrk);
    let step = step.filter(|_| !itself || guide.chosen.is_some() || guide.doing.is_some());
    let (Some(machine), Some(step)) = (&guide.machine, step) else {
        return ork_itself(scene);
    };
    match step {
        Step::System => system(scene, machine),
        Step::Claude => claude(scene, machine),
        Step::Token => token(scene, machine),
        Step::Git => git(scene, machine),
        Step::Repo => repo(scene, machine),
        Step::Runner => runner(scene, machine),
        Step::Work => first_work(scene, machine),
    }
}

fn install(scene: &Scene) -> Page {
    let guide = scene.guide;
    let Some(outcome) = guide.outcome(Task::Install).filter(|o| !o.good) else {
        return Page::new("ork comes to this machine").says("It is copied into your home folder.");
    };
    let page = Page::new(outcome.text).quote(said_by_ork(&outcome.ork, scene.found));
    if !outcome.is_other_ork() {
        return page.row("Try again", "", Does::Install);
    }
    let (command, known) = wrapper(&outcome.ork);
    let how = "Is that ork yours? Then use it here too. This line lets the window find it, and every terminal after your next login";
    let how = match known {
        true => format!("{how}:"),
        false => format!("{how}. Put the path of your ork.py into it:"),
    };
    let page = page.says(how).code(&command, scene);
    if guide.asks_beside(Task::Install) {
        return page
            .red("Two orks would work on the same loops and can get in each other's way. The other one and its runner stay as they are.")
            .row("Yes, install a second ork", "", Does::GoBeside)
            .row("No", "", Does::NotBeside);
    }
    page.row("Look again", "", Does::Look).row(
        "Install a second ork all the same",
        "",
        Does::AskBeside(Task::Install),
    )
}

/// After commands for a terminal. The window looks by itself when it gets the focus.
fn look_again(page: Page, scene: &Scene) -> Page {
    let beside = match scene.guide.reading {
        Some(_) => "looks now",
        None => "it looks by itself when you come back to this window",
    };
    page.row("Look again", beside, Does::Look)
}

fn system(scene: &Scene, machine: &Machine) -> Page {
    let missing = machine.missing();
    let (title, first) = match missing.iter().all(|n| n.is_room()) {
        true => (
            "This machine is short of room",
            "The packages are there. But work waits when the machine is short of room, and it is now:",
        ),
        false => (
            "Something is missing here",
            "ork lets Claude work in a sandbox, so that it cannot touch the rest of your files. Linux has the tools for this, but not all are here:",
        ),
    };
    let mut page = Page::new(title).says(first);
    for need in &missing {
        let (name, detail) = need_words(need);
        page = page.strong(format!("{name}: {detail}"));
    }
    let fixes = fixes(&missing);
    if !fixes.is_empty() {
        page = page.says(how_to_run(&fixes));
    }
    for fix in &fixes {
        page = page.code(fix, scene);
    }
    let page = look_again(page, scene);
    match scene.is_open(Step::System) {
        true => page
            .row("Go on all the same", "", Does::GoOnWithoutTheRest)
            .small(all_the_same(machine.runner.check)),
        false => leave(page),
    }
}

/// Leaves a step that is done already and was only opened again.
fn leave(page: Page) -> Page {
    page.row("Leave it as it is", "", Does::LeaveStep)
}

fn claude(scene: &Scene, machine: &Machine) -> Page {
    let need = machine.need("claude");
    let fix = need.and_then(|n| n.fix.clone()).unwrap_or_default();
    let page = Page::new("Claude Code is not here yet")
        .says("Claude Code is the program of Anthropic that does the work for ork. You need a Claude subscription for it. Run this in a terminal; it installs it for you alone, without a password:")
        .code(&fix, scene);
    look_again(page, scene)
        .small("Is it there already? Then it is in a folder where ork does not look:")
        .quote(need.map_or("", |n| &n.text))
}

fn token(scene: &Scene, machine: &Machine) -> Page {
    let guide = scene.guide;
    if guide.is_doing(Task::Token).is_some() {
        return stops(busy("Asks Claude for one short answer", scene));
    }
    let (title, first) = match (machine.token.refused, machine.token.set) {
        (true, _) => (
            "Claude is logged out",
            "Claude refuses the token that ork has, so work waits. A token is valid for a year; after that, or when you take it back, ork needs a new one. Run this in a terminal:",
        ),
        (_, true) => (
            "Another token",
            "ork has a token. To put another one in its place, run this in a terminal:",
        ),
        _ => (
            "Log in to Claude",
            "ork works while you are away, so it needs a token of your Claude subscription. Run this in a terminal. It opens your browser and then prints the token, once:",
        ),
    };
    let why = machine.token.text.clone().filter(|_| !machine.token.set);
    let page = Page::new(title)
        .says(first)
        .if_some(why, Page::quote)
        .code(&setup_token(machine, scene.home), scene)
        .line(Line::Token)
        .row("Try it and keep it", "", Does::TryToken);
    let page = came_of(page, scene, Task::Token);
    let page = if machine.token.set { leave(page) } else { page };
    page.small("ork asks Claude for one very short answer to see that the token works. Then it keeps it in a file that only you can read, and this window does not show it again. Your clipboard still has it: copy something else afterwards, and clear the history of the clipboard if your desktop keeps one.")
}

fn git(scene: &Scene, machine: &Machine) -> Page {
    let guide = scene.guide;
    if machine.no_identity() && machine.first_ready().is_none() {
        let fix = machine.need("identity").and_then(|n| n.fix.clone());
        let page = Page::new("Git does not know your name")
            .says("Every change that ork makes in git carries your name and mail, and git does not know them yet. Run these in a terminal, with your own:")
            .code(&fix.unwrap_or_default(), scene);
        return look_again(page, scene);
    }
    if let Some(doing) = guide.is_doing(Task::Login) {
        let Some(code) = &doing.code else {
            return stops(busy("Asks GitHub for a code", scene));
        };
        let page = Page::new("Enter this code on GitHub")
            .add(Kind::Large, code)
            .row("Copy it and open GitHub", "", Does::OpenGitHub)
            .small(format!(
                "The page is {}. This window goes on by itself when GitHub has your yes.",
                wire::DEVICE_PAGE
            ));
        return stops(page);
    }
    let gh = &machine.github;
    let page = Page::new("Log in to GitHub").says("With GitHub, ork hands in each change as a pull request in your name and merges it when its checks are green. Without GitHub, it merges on this machine, and you push when you want; for a repository on Gitea, it makes the pull request there.");
    let without = |page: Page| match !guide.memory.no_github && machine.first_ready().is_none() {
        true => page.row("Go on without GitHub", "", Does::GoOnWithoutGitHub),
        false => leave(page),
    };
    if !gh.gh {
        let page = page
            .says("For GitHub, ork needs its program gh, which is not installed:")
            .code(&gh.fix.clone().unwrap_or_default(), scene);
        return without(look_again(page, scene));
    }
    let page = came_of(page, scene, Task::Login);
    without(page.row("Log in to GitHub", "", Does::LogIn)).small("The login also changes ~/.gitconfig: git then uses it for every https address of github.com, in place of what is set there for that now. Addresses with ssh stay as they are.")
}

fn repo(scene: &Scene, machine: &Machine) -> Page {
    let guide = scene.guide;
    if let Some(doing) = guide.is_doing(Task::Repo) {
        return stops(match doing.is_testing() {
            true => busy("Runs the tests once", scene).says(
                "They run in a fresh copy. Then ork knows what works today. Nothing is changed.",
            ),
            false => busy("Tells ork about the folder", scene),
        });
    }
    let another = machine.first_ready().is_some();
    let title = match another {
        true => "Which other project?",
        false => "Which project first?",
    };
    let page = came_of(Page::new(title), scene, Task::Repo);
    let trust = "The tests run on this machine without a sandbox, as in a terminal. Choose a project whose code you trust.";
    if !scene.own_folder {
        let mut page = page;
        for (place, folder) in scene.folders.iter().enumerate() {
            let beside = folder.beside();
            page = page.part(
                Kind::RowOfCode,
                folder.name(scene.home),
                &beside,
                Does::Folder(place),
            );
        }
        let page = page.part(
            Kind::RowOfCode,
            "another folder",
            "type its path",
            Does::AnotherFolder,
        );
        let page = if another { leave(page) } else { page };
        let page = page
            .small("Then ork knows what works today. Nothing is changed.")
            .small(trust);
        return page.enter("run its tests once");
    }
    let page = page.says("ork accepts a change only when your tests pass. So it needs a repository with tests that pass today, and the command that runs them.");
    let page = Line::OF_REPO.into_iter().fold(page, Page::line);
    let page = match scene.no_chooser {
        true => page.small("This desktop gave no window to choose a folder. Write its path."),
        false => page.row("Look for the folder", "", Does::ChooseFolder),
    };
    let page = page.row("Run the tests once", "", Does::MakeRepo);
    leave(page)
        .small("ork works in fresh copies of the repository. What git does not track, such as node_modules or .venv, is missing there until the last command makes it.")
        .small(trust)
}

fn runner(scene: &Scene, machine: &Machine) -> Page {
    /// So many lines of a running command are in sight.
    const LINES: usize = 14;
    let guide = scene.guide;
    let runner = &machine.runner;
    if let Some(doing) = guide.is_doing(Task::TurnOn) {
        let from = doing.lines.len().saturating_sub(LINES);
        return busy("Turns the runner on", scene)
            .quote(doing.lines[from..].join("\n"))
            .small("This goes on also when you close the window.");
    }
    if guide.is_doing(Task::TurnOff).is_some() {
        return busy("Turns the runner off", scene);
    }
    if let Some(other) = &runner.other {
        let page = Page::new("Another ork works here")
            .says("The runner that is installed here belongs to it:")
            .quote(other)
            .says("Two runners must not work on the same loops, so this window does not touch it. Turn it on with that ork.")
            .says(leave_runner(scene.other_unit))
            .code(&scene.other_unit.map(remove_runner).unwrap_or_default(), scene);
        return look_again(page, scene);
    }
    if runner.on && !scene.is_open(Step::Runner) {
        let page = Page::new("The runner is on")
            .says("Off, it starts no new step. What runs goes on to its end, and all works wait until it is on again.");
        let page = came_of(page, scene, Task::TurnOff);
        return leave(page.row("Turn the runner off", "", Does::TurnRunner(false)));
    }
    let mut page = Page::new("Let ork work")
        .says("The runner is the part of ork that does the work, in the background.");
    for words in runner_words(machine, scene.day.and_then(|d| d.least)) {
        page = page.says(words);
    }
    if !runner.failed.is_empty() && guide.outcome(Task::TurnOn).is_none() {
        let names = runner.failed.join(", ");
        page = page.red(format!("The last test of the sandbox failed: {names}."));
    }
    let name = match runner.check {
        true => "Turn it on",
        false => "Test the sandbox and turn it on",
    };
    let page = came_of(page, scene, Task::TurnOn);
    let failed = guide.outcome(Task::TurnOn).filter(|o| !o.good);
    let page = match failed.is_some_and(|o| wire::asks_for_token(&o.ork)) {
        true => page.row("Give a new token", "", Does::Open(Step::Token)),
        false => page,
    };
    let page = page.row(name, "", Does::TurnRunner(true));
    page.small("Ctrl+K opens the page on which it can be turned off again.")
}

/// Works of GitHub are begun in the field for new work, which opens by itself on this page. Those
/// without it begin here, also the later ones.
fn first_work(scene: &Scene, machine: &Machine) -> Page {
    let Some(repo) = machine.first_ready() else {
        return ork_itself(scene);
    };
    let limit = match machine.budget.task {
        Some(usd) => format!(" It stops when this has cost {}.", format::limit(usd)),
        None => String::new(),
    };
    let then = format!("{}{limit}", what_ork_does(repo));
    let what = match scene.has_work {
        true => "What should ork do next?",
        false => "What should ork do first?",
    };
    let needs = [Step::System, Step::Claude, Step::Token, Step::Runner];
    let needs = needs.map(|step| (step, scene.guide.standing(step, scene.has_work)));
    let stops = needs.iter().filter(|(_, how)| *how == Standing::Open);
    let stops: Vec<String> = stops.map(|(step, _)| step.name().to_lowercase()).collect();
    let page = if !stops.is_empty() {
        Page::new(what).red(format!(
            "It does not start before this is done too: {}. Ctrl+K shows it.",
            stops.join(", ")
        ))
    } else if needs.iter().all(|(_, how)| *how == Standing::Done) {
        Page::new("All is ready.").says(format!("The tests pass. {what}"))
    } else {
        Page::new(what)
    };
    if repo.uses_github() {
        return page.small(then);
    }
    let guide = scene.guide;
    if guide.is_doing(Task::First).is_some() {
        return busy("Gives the work to ork", scene);
    }
    let page = Line::OF_WORK.into_iter().fold(page, Page::line);
    let page = page.row("Give it to ork", "", Does::GiveFirst);
    let page = came_of(page, scene, Task::First).small(then);
    let [change, proof] = &scene.first;
    if change.trim().is_empty() || proof.trim().is_empty() {
        return page;
    }
    let ork = called(scene.found);
    let (job, change, proof) = (&repo.job, change.trim(), proof.trim());
    page.small("Then this window runs these commands. N is the next free number of the project:")
        .quote(format!(
            "{ork} plan-show {job}\n{ork} task-add {job} N --title=\"{change}\" --accept=\"{proof}\"\n{ork} loop start {job} N"
        ))
}

/// Which ork this is, how each step stands, and what can be changed about it.
fn ork_itself(scene: &Scene) -> Page {
    let guide = scene.guide;
    let mut page = Page::new("ork itself");
    if scene.has_work {
        page = page.row("Find a work", "by its number or title", Does::Find);
    }
    page = match (&guide.machine, scene.trouble) {
        (_, Some(Trouble::OldOrk)) => {
            let page = page.red(format!("{}.", Trouble::OldOrk.title()));
            how_to_update(page, scene).row("Look again", "", Does::Look)
        }
        (_, Some(trouble)) => {
            let detail = trouble
                .detail()
                .map(ToString::to_string)
                .unwrap_or_default();
            page.red(format!("{}.", trouble.title()))
                .says(trouble.what_to_do())
                .quote(detail)
                .row("Look again", "", Does::Look)
        }
        (Some(machine), None) => page.says(whose(machine, scene.home)),
        (None, None) => page.says("Looks at this machine."),
    };
    page = notices(page, scene);
    if let Some(day) = scene.day {
        page = today(page, day, scene);
    }
    if scene.forgets {
        page = page.red("What you write and choose here cannot be kept on disk.");
    }
    if let Some(machine) = &guide.machine {
        for step in Step::ALL.into_iter().filter(|s| *s != Step::Work) {
            let does = match step {
                Step::Repo if machine.first_ready().is_some() => "add another",
                Step::Token if machine.token.set => "replace it",
                _ => "look at it",
            };
            let words = match scene.guide.standing(step, scene.has_work) {
                Standing::Open => format!("{}: not done yet.", step.name()),
                _ => format!("{}: {}", step.name(), done_words(step, machine)),
            };
            page = page.row(words, does, Does::Open(step));
        }
        page = page.small(limits(&machine.budget));
        let room = room_words(machine, scene.day.and_then(|d| d.least));
        page = page.if_some(room, Page::small);
    }
    page.row("Light or dark", scene.theme, Does::Theme)
}

/// What ork has spent today, what is wrong with it, and why it holds work back.
fn today(mut page: Page, day: &Day, scene: &Scene) -> Page {
    let spent = format::money(day.today_usd);
    page = page.small(match day.daily_usd {
        Some(limit) => format!("{spent} of {} spent today.", format::money(limit)),
        None => format!("{spent} spent today."),
    });
    let health = &day.health;
    if health.drain {
        page = page.red("No work from the queue starts, because ork is told to take nothing new.");
    }
    if !health.failed_checks.is_empty() {
        let names = health.failed_checks.join(", ");
        page = page.red(format!("The safety check of ork fails: {names}."));
    }
    if health.notify_fails {
        page = page.red("The notifications of ork do not go out.");
    }
    let held = day.works.iter().filter(|w| w.is_starved(day.now));
    let mut held = held.filter_map(|w| Some((w.held.as_ref()?, w.state == State::Queued)));
    let Some((held, queued)) = held.next() else {
        return page;
    };
    let way_out = held.way_out(health.runner, queued);
    page = page.red(held.words(day.now)).says(way_out);
    if held.lack().is_some_and(|l| l.room == Room::Disk) {
        page = page.code(&format!("{} clean", called(scene.found)), scene);
    }
    let lower = held.lack().and_then(Lack::lower);
    page.if_some(lower, |page, lower| {
        page.says("Or let ork begin with less:")
            .code(&format!("{} {lower}", called(scene.found)), scene)
    })
}

/// What came of an action on ork itself, and a newer ork that this window brings.
fn notices(mut page: Page, scene: &Scene) -> Page {
    let guide = scene.guide;
    for (task, doing) in [
        (
            Task::Update,
            "Updates ork. Work that runs is not interrupted.",
        ),
        (
            Task::TurnOff,
            "Turns the runner off. Work that runs goes on to its end.",
        ),
    ] {
        if guide.is_doing(task).is_some() {
            return page.strong(doing);
        }
        let Some(outcome) = guide.outcome(task) else {
            continue;
        };
        if guide.asks_beside(task) {
            return page
                .strong(format!("Only the ork of this window changes to {VERSION}. The other ork and its runner stay as they are. Update?"))
                .row("Yes, update", "", Does::GoBeside)
                .row("No", "", Does::NotBeside);
        }
        page = page.strong(said_by_ork(&notice_words(outcome, task), scene.found));
        if outcome.is_other_ork() {
            page = page.row("Update all the same", "", Does::AskBeside(task));
        }
        page = page.row("I have read it", "", Does::CloseNotice(task));
    }
    if let (Some(new), Some(machine)) = (guide.update(scene.home), &guide.machine) {
        page = page
            .strong(update_words(new, machine))
            .row("Update ork", "", Does::Update);
    }
    page
}

fn stops(page: Page) -> Page {
    Page {
        stops: true,
        ..page
    }
}

fn busy(what: &str, scene: &Scene) -> Page {
    let stopping = scene.guide.doing.as_ref().is_some_and(|d| d.stopping);
    let time = match scene.took {
        _ if stopping => "It stops.".into(),
        ..2. => String::new(),
        took => format!("{} so far.", format::ticking(took)),
    };
    Page::new(what).says(time)
}

fn came_of(page: Page, scene: &Scene, task: Task) -> Page {
    let Some(outcome) = scene.guide.outcome(task) else {
        return page;
    };
    match outcome.good {
        true => page.strong(outcome.text),
        false => {
            let ork = match task {
                Task::Repo | Task::First => outcome.ork.clone(),
                _ => said_by_ork(&outcome.ork, scene.found),
            };
            page.red(outcome.text).quote(ork)
        }
    }
}

fn whose(machine: &Machine, home: &Path) -> String {
    let version = machine.version.as_deref().unwrap_or("without a version");
    let whose = match is_installed_by_us(machine.path.as_ref(), home) {
        true => "It came with this window.".to_owned(),
        false if machine.version.as_deref() == Some(VERSION) => {
            "It is yours, so this window does not change it.".into()
        }
        false => format!("It is yours, so this window ({VERSION}) does not change it."),
    };
    let path = super::folders::short(Path::new(&machine.path), home);
    format!("ork {version} in {path}. {whose}")
}

/// The way to a newer ork, as this one came.
fn how_to_update(page: Page, scene: &Scene) -> Page {
    let (Some(found), Some(origin)) = (scene.found, scene.origin) else {
        return page.says(Trouble::OldOrk.what_to_do());
    };
    let found = super::folders::short(found, scene.home);
    let page = page.says(format!(
        "{found} is older than this window, which has version {VERSION}. {}",
        Trouble::OldOrk.what_to_do()
    ));
    let brings = scene.guide.package.is_some();
    match origin {
        Origin::Checkout { top, unit } => update_by_git(page, top, unit.as_deref(), scene),
        // The page offers it further down.
        _ if scene.guide.update(scene.home).is_some() => page,
        Origin::Package if brings => page
            .says("It came with an older package, and this one brings a newer ork.")
            .row("Update ork", "", Does::Update),
        Origin::Unknown if brings => page
            .says(format!(
                "This package brings ork {VERSION}. It goes into your home folder, and the old one stays where it is. If the window still finds the old one after that, take {found} away: it comes first."
            ))
            .row(format!("Install ork {VERSION}"), "", Does::Update),
        _ => page.says("Update it the way you installed it."),
    }
}

fn update_by_git(page: Page, top: &Path, unit: Option<&str>, scene: &Scene) -> Page {
    let folder = ork::path_in_terminal(top, scene.home);
    let pull = format!("git -C {folder} pull");
    let page = match unit {
        Some(unit) => page
            .says("It came with git. These lines stop its runner, update it and start the runner again. When the runner is off and shall stay off, only the middle one is needed:")
            .code(
                &format!("systemctl --user stop {unit}\n{pull}\nsystemctl --user start {unit}"),
                scene,
            ),
        None => page
            .says("It came with git, so this line updates it. When its runner runs, stop it before and start it after:")
            .code(&pull, scene),
    };
    page.small(format!(
        "In {folder}, docs/setup.md has more about it, and CHANGELOG.md says what some versions need besides."
    ))
}

/// What follows the first work, for each place where finished work can go.
fn what_ork_does(repo: &Repo) -> &'static str {
    match repo.landing.as_deref() {
        Some("pr") => {
            "ork writes the change and its test, opens a pull request, and merges it when your tests and its checks pass. It asks you here when something is unclear."
        }
        Some("gitea") => {
            "ork writes the change, opens a pull request on Gitea, and merges it when your tests, that command and the checks there pass. It asks you here when something is unclear."
        }
        _ => {
            "ork writes the change, and merges it into your checkout when your tests and that command pass. It asks you here when something is unclear."
        }
    }
}

/// What to do with a runner of another ork that nobody needs. Only with a name for its unit can a
/// command follow: a wrong name would remove the runner of this ork.
fn leave_runner(unit: Option<&str>) -> &'static str {
    match unit {
        Some(_) => {
            "Or, if you do not need that one any more, this stops its runner and then removes it:"
        }
        None => {
            "Or, if you do not need that one any more, stop and disable its systemd service first, and delete its unit file only after that. The file is in ~/.config/systemd/user, its name ends with loop-runner.service, and its line ExecStart names the ork above. Look at that line first: another file there can belong to the ork of this window."
        }
    }
}

/// Stops the runner before its file goes: without the file it would go on, and nothing could name it.
/// Not with `ork service off`, which older orks do not have.
fn remove_runner(unit: &str) -> String {
    format!(
        "systemctl --user disable --now {unit} && rm ~/.config/systemd/user/{unit} && systemctl --user daemon-reload"
    )
}

/// With the path of the claude that ork found. The bare name fails right after Claude Code was
/// installed: its folder is new, and terminals have it on their PATH only after the next login.
fn setup_token(machine: &Machine, home: &Path) -> String {
    let found = machine.need("claude").filter(|n| n.ok);
    let path = found
        .map(|n| Path::new(n.text.trim()))
        .filter(|p| p.is_absolute());
    let claude = path.map_or("claude".into(), |p| ork::path_in_terminal(p, home));
    format!("{claude} setup-token")
}

/// What is missing, for a person, and what ork says about it. A row that this window does not know
/// has only the name that ork gives it.
fn need_words(need: &Need) -> (&str, &str) {
    let name = match need.id.as_str() {
        "userns" => "The right to make a sandbox",
        "bwrap" => "bubblewrap",
        "systemd" => "systemd for your user",
        "memory" => "Free memory",
        "disk" => "Free disk space",
        other => other,
    };
    (name, &need.text)
}

/// What going on without a need means. ork tests the sandbox once, not each time the runner is turned on.
fn all_the_same(tested: bool) -> &'static str {
    match tested {
        true => {
            "Without these, work can fail. The sandbox has passed its test before, so ork does not test it again when the runner is turned on."
        }
        false => {
            "Without these, ork may not be able to work here. If you go on, the test of the sandbox before the runner starts shows more."
        }
    }
}

fn how_to_run(fixes: &[String]) -> &'static str {
    match fixes.iter().any(|f| f.contains("sudo ")) {
        true => "Run this in a terminal. It asks for your password:",
        false => "Run this in a terminal:",
    }
}

/// The commands for all that is missing, each once.
fn fixes(missing: &[&Need]) -> Vec<String> {
    let mut all: Vec<String> = vec![];
    for fix in missing.iter().filter_map(|n| n.fix.as_ref()) {
        if !all.contains(fix) {
            all.push(fix.clone());
        }
    }
    all
}

fn done_words(step: Step, machine: &Machine) -> String {
    match step {
        Step::System => match machine.missing().as_slice() {
            [] => "All there.".into(),
            missing if missing.iter().all(|n| n.is_room()) => {
                let texts: Vec<_> = missing.iter().map(|n| n.text.as_str()).collect();
                format!("The packages are there, but: {}", texts.join("; "))
            }
            missing => {
                let texts: Vec<_> = missing.iter().map(|n| n.text.as_str()).collect();
                let begin = match machine.works() {
                    true => "Work goes on here, but",
                    false => "You went on without all of it",
                };
                format!("{begin}: {}", texts.join("; "))
            }
        },
        Step::Claude => match machine.need("claude") {
            Some(need) if !need.ok => format!("The runner is on, but: {}", need.text),
            Some(need) => format!("Installed: {}", need.text),
            None => "Installed.".into(),
        },
        Step::Token => match machine.token.since {
            Some(since) => format!("There since {}.", format::date(since)),
            None => "The runner is on, but there is no token.".into(),
        },
        Step::Git => git_words(machine),
        Step::Repo => {
            let ready: Vec<_> = machine.repos.iter().filter(|r| r.ready).collect();
            let more = ready.len().saturating_sub(1);
            match ready.first() {
                Some(_) if more > 0 => format!("{} are ready.", format::count(more + 1, "repository", "repositories")),
                Some(repo) => format!("{} is ready: {}.", repo.job, repo.end()),
                None => String::new(),
            }
        }
        Step::Runner => match (&machine.runner.other, machine.runner.check) {
            (Some(other), _) => format!("On, started by another ork: {other}"),
            (None, true) => "On, also while you are logged out. ".into(),
            (None, false) => "On. Claude Code has changed, so ork tests its sandbox again before it starts new work.".into(),
        },
        Step::Work => "ork has work.".into(),
    }
}

fn git_words(machine: &Machine) -> String {
    let needs = machine.repos.iter().find(|r| r.ready && r.uses_github());
    let github = match (machine.github.login, needs) {
        (true, _) => "Logged in to GitHub.".to_string(),
        (false, Some(repo)) => {
            return format!(
                "{} needs GitHub, but gh is not logged in, or GitHub does not answer.",
                repo.job
            );
        }
        (false, None) => {
            let mut ready = machine.repos.iter().filter(|r| r.ready).peekable();
            match ready.peek().is_some() && !ready.any(|r| r.landing.as_deref() == Some("gitea")) {
                true => "Without GitHub: finished work is merged on this machine.".into(),
                false => "Without GitHub.".into(),
            }
        }
    };
    match machine.need("identity") {
        Some(need) if need.ok => format!("{}. {github}", need.text),
        Some(_) => format!("The name is set in the repository. {github}"),
        None => github,
    }
}

/// What the button of the runner costs and does, in the numbers of this ork.
fn runner_words(machine: &Machine, least: Option<Least>) -> Vec<String> {
    let Runner {
        check,
        check_rounds,
        check_round_usd,
        ..
    } = machine.runner;
    let test = match check {
        true => "The sandbox has passed its test already.".into(),
        false => format!(
            "First ork tests the sandbox with {check_rounds} short sessions of Claude Haiku. That takes a few minutes and costs at most {}. If the test fails, the runner stays off.",
            format::limit(check_rounds as f64 * check_round_usd)
        ),
    };
    let waits = match machine.queued {
        0 => "Nothing waits now, so nothing more is spent until you give it work.".into(),
        1 => "1 task waits now and starts at once.".into(),
        n => format!("{n} tasks wait now and start at once."),
    };
    let then = format!(
        "{} runner starts waiting work by itself, also while you are logged out, until you turn it off. {waits}",
        if check { "The" } else { "Then the" }
    );
    vec![test, then, limits(&machine.budget)]
        .into_iter()
        .chain(room_words(machine, least))
        .collect()
}

/// What the machine has to have free. An ork that does not say its limits does not say either why a
/// queued work does not start, so then there are the numbers that ork begins with, and no promise.
fn room_words(machine: &Machine, least: Option<Least>) -> Option<String> {
    let rule = match least {
        None => Some("ork begins each step only while the machine has 6 GB of memory and 20 GB of disk free, unless you set that otherwise. Until then the work waits.".to_string()),
        Some(least) => {
            let part = |size: Option<f64>, of: &str| size.map(|s| format!("{} of {of}", gb(s)));
            let parts = [part(least.memory, "memory"), part(least.disk, "disk")];
            match parts.into_iter().flatten().collect::<Vec<_>>().join(" and ") {
                all if all.is_empty() => None,
                all => Some(format!("ork begins each step only while the machine has {all} free. Until then the work waits, and this window says so.")),
            }
        }
    };
    let short = machine.needs.iter().filter(|n| n.is_room() && !n.ok);
    let short: Vec<_> = short.map(|n| n.text.trim_end_matches('.')).collect();
    let now = (!short.is_empty()).then(|| format!("Now: {}.", short.join("; ")));
    let all: Vec<_> = rule.into_iter().chain(now).collect();
    (!all.is_empty()).then(|| all.join(" "))
}

fn limits(budget: &Budget) -> String {
    let part = |usd: Option<f64>, of: &str| match usd {
        Some(usd) => format!("{} for {of}", format::limit(usd)),
        None => format!("no limit for {of}"),
    };
    format!(
        "ork stops at these limits: {}, {}, {}. It counts at the prices of Anthropic's API; the work itself runs on your subscription.",
        part(budget.session, "one session"),
        part(budget.task, "one task"),
        part(budget.day, "a day")
    )
}

/// What came of an action on ork itself, in one line. Of an update that worked only the end counts.
fn notice_words(outcome: &Outcome, task: Task) -> String {
    // Some lines of ork end with a full stop and some do not.
    let mut lines = outcome.ork.lines().map(|l| l.trim().trim_end_matches('.'));
    let text = outcome.text.trim_end_matches(['.', ':']);
    match (outcome.good, task) {
        (true, Task::Update) => match lines.next_back() {
            Some(last) => format!("{text}. {last}."),
            None => format!("{text}."),
        },
        _ => match lines.collect::<Vec<_>>().join("; ") {
            said if said.is_empty() => format!("{text}."),
            said => format!("{text}: {said}."),
        },
    }
}

fn update_words(new: &str, machine: &Machine) -> String {
    let old = machine.version.as_deref().unwrap_or_default();
    let runner = match machine.runner.on && machine.runner.other.is_none() {
        true => " Steps that run go on to their end, and the runner starts again with the new one.",
        false => "",
    };
    format!("This window brings ork {new}; {old} is in use.{runner}")
}

/// The line that makes `ork` a command, for the ork.py that ork named, and whether it named one.
fn wrapper(said: &str) -> (String, bool) {
    let trim = |w: &str| w.trim_end_matches(['.', ',', ';', ':']).to_string();
    let odd = |c: char| c.is_whitespace() || "'\"\\$`%".contains(c);
    let mut paths = said.split_whitespace().map(trim);
    let found = paths.find(|w| w.starts_with('/') && w.ends_with("ork.py") && !w.contains(odd));
    let path = found.clone().unwrap_or("/path/to/ork.py".into());
    let line = format!(
        "mkdir -p ~/.local/bin && printf '#!/bin/sh\\nexec python3 {path} \"$@\"\\n' > ~/.local/bin/ork && chmod +x ~/.local/bin/ork"
    );
    (line, found.is_some())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::machine::tests::{done, new};

    #[test]
    fn the_runner_says_what_it_costs_in_the_numbers_of_ork() {
        let mut machine = new();
        let text = |m: &Machine| runner_words(m, None).join(" ");
        let told = text(&machine);
        for part in [
            "10 short sessions",
            "at most $5.",
            "Nothing waits",
            "$5 for one session",
            "$20 for one task",
            "no limit for a day",
        ] {
            assert!(told.contains(part), "{part}: {told}");
        }
        machine.runner.check_rounds = 3;
        machine.budget.day = Some(12.5);
        machine.queued = 2;
        let told = text(&machine);
        assert!(told.contains("at most $1.50") && told.contains("$12.50 for a day"));
        assert!(told.contains("2 tasks wait now and start at once"));
        let told = text(&done());
        assert!(told.contains("passed its test already") && !told.contains("Haiku"));
    }

    #[test]
    fn one_command_for_all_packages_is_shown_once() {
        let mut machine = new();
        for id in ["git", "bwrap"] {
            let need = machine.needs.iter_mut().find(|n| n.id == id).unwrap();
            need.ok = false;
            need.fix = Some("sudo apt install git bubblewrap socat gh curl".into());
        }
        assert_eq!(fixes(&machine.missing()).len(), 1);
        assert_eq!(fixes(&new().missing()).len(), 2);
    }

    #[test]
    fn done_lines_say_the_mixed_states() {
        let mut m = done();
        assert!(done_words(Step::Runner, &m).starts_with("On, also"));
        m.runner.check = false;
        assert!(done_words(Step::Runner, &m).contains("Claude Code has changed"));
        assert!(done_words(Step::Git, &m).contains("Logged in"));
        m.github.login = false;
        assert!(done_words(Step::Git, &m).starts_with("myapp needs GitHub"));
        m.repos[0].landing = Some("local".into());
        m.needs.iter_mut().find(|n| n.id == "identity").unwrap().ok = false;
        let told = done_words(Step::Git, &m);
        assert!(told.starts_with("The name is set in the repository. Without GitHub"));
        assert!(done_words(Step::Token, &m).starts_with("There since "));
    }

    #[test]
    fn finished_work_of_a_gitea_job_is_not_said_to_be_merged_here() {
        let mut m = done();
        m.github.login = false;
        m.repos[0].landing = Some("local".into());
        assert!(what_ork_does(&m.repos[0]).contains("into your checkout"));
        assert!(done_words(Step::Git, &m).ends_with("finished work is merged on this machine."));
        m.repos[0].landing = Some("gitea".into());
        let told = what_ork_does(&m.repos[0]);
        assert!(told.contains("pull request on Gitea") && !told.contains("checkout"));
        assert!(done_words(Step::Git, &m).ends_with(" Without GitHub."));
        m.repos.clear();
        assert!(
            done_words(Step::Git, &m).ends_with(" Without GitHub."),
            "not known yet"
        );
    }

    #[test]
    fn the_token_command_has_the_path_that_ork_found() {
        let mut m = done();
        let home = Path::new("/home/ada");
        let mut at = |ok, text: &str| {
            let need = m.needs.iter_mut().find(|n| n.id == "claude").unwrap();
            (need.ok, need.text) = (ok, text.into());
            setup_token(&m, home)
        };
        assert_eq!(
            at(true, "/home/ada/.local/bin/claude"),
            "~/.local/bin/claude setup-token"
        );
        assert_eq!(
            at(true, "/opt/my claude/claude"),
            "'/opt/my claude/claude' setup-token"
        );
        assert_eq!(at(false, "claude is not on /x"), "claude setup-token");
    }

    #[test]
    fn a_row_that_the_window_does_not_know_has_its_name_text_and_command() {
        let row = |id: &str, text: &str, fix: Option<&str>| Need {
            id: id.into(),
            ok: false,
            text: text.into(),
            fix: fix.map(Into::into),
        };
        let curl = row("curl", "curl is not on PATH", Some("sudo apt install curl"));
        assert_eq!(need_words(&curl), ("curl", "curl is not on PATH"));
        let mut m = done();
        m.needs.push(curl);
        assert_eq!(m.missing().len(), 1);
        assert_eq!(fixes(&m.missing()), ["sudo apt install curl"]);
        assert!(done_words(Step::System, &m).contains("curl is not on PATH"));
        assert!(how_to_run(&fixes(&m.missing())).contains("password"));
        assert!(!how_to_run(&["ork clean".into()]).contains("password"));

        let mut m = done();
        m.needs
            .push(row("memory", "3.1 GB free, ork needs 6 GB", None));
        m.needs
            .push(row("disk", "9 GB free, ork needs 20 GB", None));
        let words = done_words(Step::System, &m);
        assert!(words.starts_with("The packages are there, but: 3.1 GB free"));
        let said = runner_words(&m, None).pop().unwrap();
        assert!(said.contains("6 GB of memory and 20 GB of disk"));
        assert!(said.ends_with("Now: 3.1 GB free, ork needs 6 GB; 9 GB free, ork needs 20 GB."));
        let rule = |least| room_words(&done(), least).unwrap();
        assert!(rule(None).ends_with("the work waits."));
        let least = |memory, disk| Some(Least { memory, disk });
        let said = rule(least(Some(3.5), Some(20.)));
        assert!(
            said.contains("3.5 GB of memory and 20 GB of disk free") && !said.contains("unless")
        );
        assert!(said.ends_with("this window says so."));
        assert!(rule(least(None, Some(20.))).contains("has 20 GB of disk free"));
        assert_eq!(room_words(&done(), least(None, None)), None);
        assert!(all_the_same(false).contains("the test of the sandbox"));
        assert!(all_the_same(true).contains("does not test it again"));
    }

    #[test]
    fn a_runner_is_stopped_before_its_file_goes_and_only_by_a_name_that_is_known() {
        let unit = "ork-1a2b3c-loop-runner.service";
        let line = remove_runner(unit);
        assert!(line.starts_with(&format!("systemctl --user disable --now {unit} && rm ")));
        assert_eq!(
            line.matches("loop-runner").count(),
            line.matches(unit).count()
        );
        assert!(leave_runner(Some(unit)).ends_with(':'));
        let told = leave_runner(None);
        assert!(told.contains("first") && !told.contains("rm ") && !told.contains("systemctl"));
    }

    #[test]
    fn the_wrapper_names_the_ork_that_was_found() {
        let said = "/home/ada/.config/systemd/user/ork-loop-runner.service starts another ork, /home/ada/src/cli/ork.py. To go on";
        let (line, known) = wrapper(said);
        assert!(known && line.contains("exec python3 /home/ada/src/cli/ork.py \"$@\""));
        let (line, known) =
            wrapper("another ork made /home/ada/x/ork.db; two orks must not work on one database.");
        assert!(!known && line.contains("/path/to/ork.py"));
        assert!(!wrapper("ork: /tmp/$(id)/ork.py").1);
    }

    #[test]
    fn a_notice_is_one_sentence_with_the_words_of_ork() {
        let outcome = |good, text, ork: &str| Outcome {
            good,
            text,
            ork: ork.into(),
            refused: false,
        };
        let done = outcome(
            true,
            "ork is updated.",
            "wrote /x\nork 0.9.1 is installed; the runner runs it",
        );
        assert_eq!(
            notice_words(&done, Task::Update),
            "ork is updated. ork 0.9.1 is installed; the runner runs it."
        );
        let bad = outcome(
            false,
            "The update did not work.",
            "The old version runs again. The reason stands in `journalctl`.",
        );
        let told = notice_words(&bad, Task::Update);
        assert_eq!(
            told,
            "The update did not work: The old version runs again. The reason stands in `journalctl`."
        );
        let off = outcome(
            true,
            "ork has done this:",
            "the runner is off\nrounds go on",
        );
        let told = notice_words(&off, Task::TurnOff);
        assert_eq!(told, "ork has done this: the runner is off; rounds go on.");
    }

    #[test]
    fn an_update_says_what_happens_to_running_work() {
        let mut machine = done();
        assert!(update_words("9.0.0", &machine).contains("go on to their end"));
        machine.runner.other = Some("/src/ork.py".into());
        assert!(
            !update_words("9.0.0", &machine).contains("starts again"),
            "not that runner"
        );
        machine.runner.on = false;
        assert!(update_words("9.0.0", &machine).ends_with("0.9.0 is in use."));
    }
}
