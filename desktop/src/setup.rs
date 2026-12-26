//! Carries out what `guide` decides: starts the commands, hands on what they say, and keeps the
//! fields of the open step.

use gpui_kit::component::input::{InputEvent, InputState};
use gpui_kit::prelude::*;
use gpui_kit::{Context, Entity, PathPromptOptions, ScrollHandle, Subscription, Window};
use std::path::PathBuf;
use std::time::{Duration, Instant};

use crate::act::NO_YES_BEFORE;
use crate::desk::Desk;
use crate::guide::{After, Guide, Memory, Task};
use crate::machine::{Machine, Step};
use crate::making::Wish;
use crate::ork::{self, Call, Live, News, Trouble};
use crate::secret::{Secret, guard_memory};
use crate::wire::setup as wire;

/// How soon a new line of ork is seen.
const LISTEN: Duration = Duration::from_millis(60);

pub struct Setup {
    pub guide: Guide,
    pub home: PathBuf,
    /// The ork that is in use.
    pub found: Option<PathBuf>,
    /// The systemd unit that starts the other ork, when its file says so.
    pub other_unit: Option<String>,
    live: Option<Live>,
    /// Only there while its step is open.
    pub token: Option<Entity<InputState>>,
    token_events: Option<Subscription>,
    pub folder: Entity<InputState>,
    pub suite: Entity<InputState>,
    pub prepare: Entity<InputState>,
    /// The step that was wide when the fields were last put in order.
    wide: Option<Step>,
    /// Since when the user can read what the open step says.
    wide_since: Instant,
    pub no_chooser: bool,
    pub scroll: ScrollHandle,
}

impl Setup {
    pub fn new(memory: Memory, window: &mut Window, cx: &mut Context<Desk>) -> Self {
        let program = std::env::current_exe().ok();
        let package = program.and_then(|p| ork::in_package(&p));
        let mut field =
            |hint: &'static str| cx.new(|cx| InputState::new(window, cx).placeholder(hint));
        Self {
            guide: Guide::new(memory, package),
            home: home(),
            found: None,
            other_unit: None,
            live: None,
            token: None,
            token_events: None,
            folder: field("~/code/myapp"),
            suite: field("npm test"),
            prepare: field("npm ci"),
            wide: None,
            wide_since: Instant::now(),
            no_chooser: false,
            scroll: ScrollHandle::new(),
        }
    }

    pub fn subscribe(&self, window: &Window, cx: &mut Context<Desk>) -> Vec<Subscription> {
        let fields = [&self.folder, &self.suite, &self.prepare];
        let watch = |f| cx.subscribe_in(f, window, Desk::on_repo_field);
        fields.map(watch).into()
    }

    /// The program ends. A command that nobody can follow any more ends too, but not one that must
    /// not stop half way.
    pub fn end_with_window(&mut self) {
        let ends = self.guide.doing.as_ref().map(|d| d.task.ends_with_window());
        if let Some(live) = self.live.take().filter(|_| ends == Some(true)) {
            live.stop_now();
        }
    }
}

/// What one look at this machine gives.
struct Look {
    found: Option<PathBuf>,
    other_unit: Option<String>,
    answer: Result<Machine, Trouble>,
}

/// Runs on a thread of its own.
fn look() -> Look {
    let program = match ork::here() {
        Ok(program) => program,
        Err(trouble) => {
            return Look {
                found: None,
                other_unit: None,
                answer: Err(trouble),
            };
        }
    };
    let text = ork::read_with(&program, &wire::setup_call(), ork::SETUP_LIMIT);
    let answer = text.and_then(|t| wire::machine(&t));
    let other = answer.as_ref().ok().and_then(|m| m.runner.other.as_ref());
    Look {
        found: Some(program),
        other_unit: other.and_then(|o| ork::unit_that_starts(o, &home())),
        answer,
    }
}

fn home() -> PathBuf {
    ork::env("HOME").unwrap_or_default().into()
}

/// Its place in the list, under the head.
fn row_of(step: Step) -> usize {
    1 + Step::ALL.iter().position(|&s| s == step).unwrap_or(0)
}

impl Desk {
    /// Whether ork has work, or had some in the last days.
    pub fn has_work(&self) -> bool {
        let day = self.feed.day.as_ref();
        day.is_some_and(|d| !d.works.is_empty() || d.spend.iter().any(|&usd| usd > 0.))
    }

    /// Starts `ork setup` when it is due.
    pub fn pump_setup(&mut self, visible: bool, window: &mut Window, cx: &mut Context<Self>) {
        if !self.setup.guide.is_due(visible, Instant::now()) {
            return;
        }
        let answer = cx.background_executor().spawn(async { look() });
        cx.spawn_in(window, async move |desk, cx| {
            let look = answer.await;
            desk.update_in(cx, |desk, window, cx| {
                desk.setup.found = look.found;
                desk.setup.other_unit = look.other_unit;
                if desk.setup.guide.got(look.answer, Instant::now()) {
                    let call = desk.setup.guide.install();
                    desk.launch(call, window, cx);
                }
                desk.settle_setup(window, cx);
            })
            .ok();
        })
        .detach();
    }

    /// Opens or closes the setup when it is time, and gives the open step its fields.
    pub fn settle_setup(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let answered = self.feed.day.is_some() || self.feed.trouble == Some(Trouble::NoWorkYet);
        let has_work = self.has_work();
        let was_open = self.setup.guide.open;
        self.setup.guide.settle(answered, has_work);
        if was_open && !self.setup.guide.open {
            self.focus.focus(window, cx);
        }
        let wide = self.setup.guide.wide(has_work);
        if wide == self.setup.wide {
            return;
        }
        self.setup.wide = wide;
        self.setup.wide_since = Instant::now();
        guard_memory(wide == Some(Step::Token));
        self.setup.token = None;
        self.setup.token_events = None;
        match wide {
            Some(Step::Token) => self.new_token_field(window, cx),
            Some(Step::Repo) => {
                self.take_up_repo(window, cx);
                self.setup.folder.update(cx, |f, cx| f.focus(window, cx));
            }
            Some(_) => self.focus.focus(window, cx),
            None => {}
        }
        if let Some(step) = wide {
            self.setup.scroll.scroll_to_item(row_of(step));
        }
        cx.notify();
    }

    fn new_token_field(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let field = cx.new(|cx| InputState::new(window, cx).masked(true));
        let events = cx.subscribe_in(&field, window, |desk, _, event, window, cx| {
            match event {
                InputEvent::PressEnter { .. } => desk.try_token(window, cx),
                // The step stays open under someone who writes, whatever the next look finds.
                InputEvent::Change => desk.setup.guide.chosen = Some(Step::Token),
                _ => {}
            }
            cx.notify();
        });
        field.update(cx, |f, cx| f.focus(window, cx));
        self.setup.token = Some(field);
        self.setup.token_events = Some(events);
    }

    /// Fills the fields with what an earlier try left in ork.
    fn take_up_repo(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let setup = &self.setup;
        let Some(machine) = &setup.guide.machine else {
            return;
        };
        let ours = setup.guide.memory.job.as_ref();
        let open = || machine.repos.iter().filter(|r| !r.ready);
        let repo = open().find(|r| Some(&r.job) == ours);
        let first = || open().next().filter(|_| machine.first_ready().is_none());
        let Some(repo) = repo.or_else(first).cloned() else {
            return;
        };
        if !setup.folder.read(cx).value().is_empty() {
            return;
        }
        let texts = [repo.folder, repo.suite, repo.setup];
        let fields = [&setup.folder, &setup.suite, &setup.prepare].map(Clone::clone);
        for (field, text) in fields.into_iter().zip(texts) {
            field.update(cx, |f, cx| f.set_value(text, window, cx));
        }
    }

    fn on_repo_field(
        &mut self,
        field: &Entity<InputState>,
        event: &InputEvent,
        window: &mut Window,
        cx: &mut Context<Self>,
    ) {
        if let InputEvent::Change = event {
            self.setup.guide.chosen = Some(Step::Repo);
        }
        if let InputEvent::PressEnter { .. } = event {
            let next = match field {
                f if *f == self.setup.folder => Some(self.setup.suite.clone()),
                f if *f == self.setup.suite => Some(self.setup.prepare.clone()),
                _ => None,
            };
            match next {
                Some(next) => next.update(cx, |f, cx| f.focus(window, cx)),
                None => self.make_repo(window, cx),
            }
        }
        cx.notify();
    }

    /// Runs a command and hands on what it says, until it ends.
    fn launch(&mut self, call: Option<Call>, window: &mut Window, cx: &mut Context<Self>) {
        let Some(call) = call else { return };
        let guide = &self.setup.guide;
        let from_package = matches!(
            guide.doing.as_ref().map(|d| d.task),
            Some(Task::Install | Task::Update)
        );
        let package = guide.package.clone().filter(|_| from_package);
        // The button that was pressed is gone now, and a key would find nobody.
        self.focus.focus(window, cx);
        self.setup.live = Some(Live::start(
            move || package.map_or_else(ork::here, Ok),
            call,
        ));
        cx.spawn_in(window, async move |desk, cx| {
            loop {
                cx.background_executor().timer(LISTEN).await;
                let more = desk.update_in(cx, |desk, window, cx| desk.listen(window, cx));
                if !more.unwrap_or(false) {
                    break;
                }
            }
        })
        .detach();
        cx.notify();
    }

    /// Whether the command still runs.
    fn listen(&mut self, window: &mut Window, cx: &mut Context<Self>) -> bool {
        let Some(live) = &self.setup.live else {
            return false;
        };
        for news in live.news() {
            cx.notify();
            match news {
                News::Line(line) => self.setup.guide.heard(line),
                News::End(end) => {
                    self.setup.live = None;
                    self.ended(end, window, cx);
                    return false;
                }
            }
        }
        true
    }

    fn ended(
        &mut self,
        end: Result<ork::Output, Trouble>,
        window: &mut Window,
        cx: &mut Context<Self>,
    ) {
        match self.setup.guide.end(end) {
            After::Run(call) => return self.launch(Some(call), window, cx),
            After::Over(true) if self.setup.token.is_some() => self.new_token_field(window, cx),
            After::Over(_) => {}
        }
        self.feed.hurry();
        self.pump(window, cx);
        self.settle_setup(window, cx);
        let field = match self.setup.wide {
            Some(Step::Token) => self.setup.token.clone(),
            Some(Step::Repo) => Some(self.setup.suite.clone()),
            _ => None,
        };
        // What came of it stands in the step, which can be longer than a small window.
        if let Some(step) = self.setup.wide {
            self.setup.scroll.scroll_to_top_of_item(row_of(step));
        }
        if let Some(field) = field {
            field.update(cx, |f, cx| f.focus(window, cx));
        }
        cx.notify();
    }

    /// Asks whether to go on beside another ork, or takes the question back.
    pub fn ask_beside(&mut self, task: Option<Task>, window: &mut Window, cx: &mut Context<Self>) {
        match task {
            Some(task) => self.setup.guide.ask_beside(task, Instant::now()),
            None => self.setup.guide.no_beside(),
        }
        self.focus.focus(window, cx);
        cx.notify();
    }

    pub fn stop_setup(&mut self, cx: &mut Context<Self>) {
        self.setup.guide.stop();
        if let Some(live) = &self.setup.live {
            live.stop();
        }
        cx.notify();
    }

    pub fn show_setup(&mut self, step: Option<Step>, window: &mut Window, cx: &mut Context<Self>) {
        self.setup.guide.show(step);
        self.setup.wide_since = Instant::now();
        self.focus.focus(window, cx);
        self.settle_setup(window, cx);
        cx.notify();
    }

    pub fn close_setup(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        self.setup.guide.close();
        self.settle_setup(window, cx);
        self.focus.focus(window, cx);
        cx.notify();
    }

    pub fn install(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let call = self.setup.guide.install();
        self.launch(call, window, cx);
    }

    pub fn go_beside(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let call = self.setup.guide.go_beside(Instant::now());
        self.launch(call, window, cx);
    }

    pub fn update_ork(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let call = self.setup.guide.start_update();
        self.launch(call, window, cx);
    }

    pub fn try_token(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let Some(field) = &self.setup.token else {
            return;
        };
        let token = Secret::new(field.read(cx).value().as_ref());
        let call = self.setup.guide.try_token(token);
        self.launch(call, window, cx);
    }

    /// Whether a click now may still be the second half of the one that opened the step.
    fn is_step_new(&self) -> bool {
        self.setup.wide_since.elapsed() < NO_YES_BEFORE
    }

    pub fn log_in(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        if self.is_step_new() {
            return;
        }
        let call = self.setup.guide.log_in();
        self.launch(call, window, cx);
    }

    /// Puts the code into the clipboard and opens the one page that this window ever opens.
    pub fn open_github(&mut self, cx: &mut Context<Self>) {
        let doing = self.setup.guide.is_doing(Task::Login);
        if let Some(code) = doing.and_then(|d| d.code.clone()) {
            self.copy(&code, cx);
            cx.open_url(wire::DEVICE_PAGE);
        }
    }

    pub fn go_without_the_rest(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        self.setup.guide.go_without_the_rest();
        self.settle_setup(window, cx);
        cx.notify();
    }

    pub fn go_without_github(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        self.setup.guide.go_without_github();
        self.settle_setup(window, cx);
        cx.notify();
    }

    pub fn wish(&self, cx: &Context<Self>) -> Wish {
        let text = |f: &Entity<InputState>| f.read(cx).value().to_string();
        Wish {
            folder: text(&self.setup.folder),
            suite: text(&self.setup.suite),
            setup: text(&self.setup.prepare),
        }
    }

    pub fn make_repo(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        if self.is_step_new() {
            return;
        }
        let wish = self.wish(cx);
        let home = self.setup.home.clone();
        let call = self.setup.guide.make(&wish, &home);
        self.launch(call, window, cx);
        cx.notify();
    }

    pub fn choose_folder(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let answer = cx.prompt_for_paths(PathPromptOptions {
            files: false,
            directories: true,
            multiple: false,
            prompt: Some("Use this folder".into()),
        });
        cx.spawn_in(window, async move |desk, cx| {
            let answer = answer.await;
            desk.update_in(cx, |desk, window, cx| {
                match answer {
                    Ok(Ok(Some(paths))) => {
                        let path = paths.first().map(|p| p.to_string_lossy().into_owned());
                        let text = path.unwrap_or_default();
                        let folder = desk.setup.folder.clone();
                        folder.update(cx, |f, cx| f.set_value(text, window, cx));
                        desk.setup.suite.update(cx, |f, cx| f.focus(window, cx));
                    }
                    Ok(Ok(None)) => {}
                    _ => desk.setup.no_chooser = true,
                }
                cx.notify();
            })
            .ok();
        })
        .detach();
    }

    pub fn turn_runner(&mut self, on: bool, window: &mut Window, cx: &mut Context<Self>) {
        if on && self.is_step_new() {
            return;
        }
        let call = self.setup.guide.turn(on);
        self.launch(call, window, cx);
    }
}
