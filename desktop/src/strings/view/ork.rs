//! ork itself in the window: asks `ork setup`, carries out what `guide` decides, and keeps the page that
//! shows it with the lines on it.
use std::path::PathBuf;
use std::time::{Duration, Instant};

use gpui_kit::component::input::{Input, InputContentType, InputEvent, InputState};
use gpui_kit::prelude::*;
use gpui_kit::{
    App, ClipboardItem, Context, Entity, PathPromptOptions, Subscription, Window, div, px,
};

use super::super::folders::{self, Folder};
use super::super::hand::Page as Stands;
use super::super::start::{self, Does, Line, Page, Scene};
use super::super::start_page::{self, Area, Drawn};
use super::super::trouble::Sort;
use super::*;
use crate::guide::{After, Guide, Memory, NO_YES_BEFORE, Task};
use crate::machine::{Machine, Step};
use crate::making::Wish;
use crate::model::Detail;
use crate::ork::{self, Call, Live, Trouble};
use crate::secret::{Secret, guard_memory};
use crate::wire;

/// How soon a new line of ork is seen.
const LISTEN: Duration = Duration::from_millis(60);
/// So long the page says that something was copied.
const COPIED: Duration = Duration::from_secs(2);

pub(super) struct Setup {
    pub guide: Guide,
    pub home: PathBuf,
    /// The ork that is in use, and the systemd unit that starts the other one.
    pub found: Option<PathBuf>,
    other_unit: Option<String>,
    pub origin: Option<ork::Origin>,
    pub(super) live: Option<Live>,
    /// Only there while its step is open.
    token: Option<(Entity<InputState>, Subscription)>,
    repo: [Entity<InputState>; 3],
    pub(super) work: [Entity<InputState>; 2],
    folders: Vec<Folder>,
    pub own_folder: bool,
    no_chooser: bool,
    copied: Option<(String, Instant)>,
    /// He asked for the page about ork, not for the next step.
    itself: bool,
    /// What ork tells about one work, when he asked for that.
    detail: Option<(u32, Option<Detail>)>,
    /// The step that was open when the lines were last put in order, and since when he can read it.
    wide: Option<Step>,
    pub(super) wide_since: Instant,
    /// Which of the things to choose is under the hand.
    item: usize,
    scrolled: f32,
    pub drawn: Drawn,
}

impl Setup {
    pub fn new(memory: Memory, window: &mut Window, cx: &mut Context<Strings>) -> Self {
        let program = std::env::current_exe().ok();
        let package = program.and_then(|p| ork::in_package(&p));
        let mut field =
            |line: Line| cx.new(|cx| InputState::new(window, cx).placeholder(line.hint()));
        Self {
            guide: Guide::new(memory, package),
            home: home(),
            found: None,
            other_unit: None,
            origin: None,
            live: None,
            token: None,
            repo: Line::OF_REPO.map(&mut field),
            work: Line::OF_WORK.map(&mut field),
            folders: Vec::new(),
            own_folder: false,
            no_chooser: false,
            copied: None,
            itself: false,
            detail: None,
            wide: None,
            wide_since: Instant::now(),
            item: 0,
            scrolled: 0.,
            drawn: Drawn::default(),
        }
    }

    pub fn field(&self, line: Line) -> Option<&Entity<InputState>> {
        match line {
            Line::Token => self.token.as_ref().map(|(field, _)| field),
            line => {
                let repo = Line::OF_REPO.into_iter().zip(&self.repo);
                let mut all = repo.chain(Line::OF_WORK.into_iter().zip(&self.work));
                all.find(|(of, _)| *of == line).map(|(_, field)| field)
            }
        }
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
    origin: Option<ork::Origin>,
    answer: Result<Machine, Trouble>,
    folders: Vec<Folder>,
}

/// Runs on a thread of its own.
fn look() -> Look {
    let found = ork::here();
    let answer = found.clone().and_then(|program| {
        let text = ork::read_with(&program, &wire::setup::setup_call(), ork::SETUP_LIMIT)?;
        let mut machine = wire::setup::machine(&text)?;
        for need in &mut machine.needs {
            need.text = start::said_by_ork(&need.text, Some(&program));
        }
        Ok(machine)
    });
    let machine = answer.as_ref().ok();
    let other = machine.and_then(|m| m.runner.other.as_ref());
    let ready = machine
        .into_iter()
        .flat_map(|m| &m.repos)
        .filter(|r| r.ready);
    let ready: Vec<String> = ready.map(|r| r.folder.clone()).collect();
    Look {
        origin: found.as_ref().ok().map(|f| ork::origin(f, &home())),
        found: found.ok(),
        other_unit: other.and_then(|o| ork::unit_that_starts(o, &home())),
        folders: folders::find(&home(), &ready),
        answer,
    }
}

fn home() -> PathBuf {
    ork::env("HOME").unwrap_or_default().into()
}

impl Strings {
    /// Whether ork has work, or had some in the last days.
    fn has_work(&self) -> bool {
        let day = self.day_of_ork.as_ref();
        day.is_some_and(|d| !d.works.is_empty() || d.spend.iter().any(|&usd| usd > 0.))
    }

    pub(super) fn scene(&self, cx: &App) -> Scene<'_> {
        let setup = &self.setup;
        let copied = setup
            .copied
            .as_ref()
            .filter(|(_, at)| at.elapsed() < COPIED);
        let doing = setup.guide.doing.as_ref();
        Scene {
            guide: &setup.guide,
            home: &setup.home,
            found: setup.found.as_deref(),
            other_unit: setup.other_unit.as_deref(),
            origin: setup.origin.as_ref(),
            trouble: match self.old_ork {
                true => Some(&Trouble::OldOrk),
                false => setup.guide.trouble.as_ref(),
            },
            day: self.day_of_ork.as_deref(),
            forgets: self.keeper.fails(),
            has_work: self.has_work(),
            folders: &setup.folders,
            own_folder: setup.own_folder,
            first: setup
                .work
                .each_ref()
                .map(|f| f.read(cx).value().to_string()),
            copied: copied.map(|(text, _)| text.as_str()),
            no_chooser: setup.no_chooser,
            took: doing.map_or(0., |d| d.since.elapsed().as_secs_f64()),
            itself: setup.itself,
            theme: match self.dark {
                None => "as the desktop",
                Some(true) => "dark",
                Some(false) => "light",
            },
        }
    }

    fn page_now(&self, cx: &App) -> Page {
        match &self.setup.detail {
            Some((id, detail)) => {
                let copied = self.scene(cx).copied.map(ToOwned::to_owned);
                super::super::told::page(
                    self.model.find(*id),
                    self.work_of_day(*id),
                    detail.as_ref(),
                    copied.as_deref(),
                )
            }
            None => start::page(&self.scene(cx)),
        }
    }

    fn work_of_day(&self, id: u32) -> Option<&crate::model::Work> {
        self.day_of_ork.as_ref()?.works.iter().find(|w| w.id == id)
    }

    /// Starts `ork setup` when it is due.
    pub(super) fn pump_setup(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let points = self
            .day_of_ork
            .as_ref()
            .is_some_and(|d| trouble::points_at_one(d));
        if self.wire.is_none() || !self.setup.guide.is_due(points, Instant::now()) {
            return;
        }
        let answer = cx.background_executor().spawn(async { look() });
        cx.spawn_in(window, async move |this, cx| {
            let look = answer.await;
            this.update_in(cx, |this, window, cx| {
                this.setup.found = look.found;
                this.setup.other_unit = look.other_unit;
                this.setup.origin = look.origin;
                this.setup.folders = look.folders;
                if this.setup.guide.got(look.answer, Instant::now()) {
                    let call = this.setup.guide.install();
                    this.launch(call, window, cx);
                }
                this.look_for_trouble();
                this.settle_setup(window, cx);
                cx.notify();
            })
            .ok();
        })
        .detach();
    }

    /// Opens or closes the page of ork when it is time, and gives the open step its lines.
    pub(super) fn settle_setup(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        if self.wire.is_none() {
            return;
        }
        let answered = self.day_of_ork.is_some() || self.no_work_yet;
        let has_work = self.has_work();
        let was_open = self.setup.guide.open;
        if self.old_ork {
            self.setup.guide.show_way_out();
        }
        self.setup.guide.settle(answered, has_work);
        let open = self.setup.guide.open || self.setup.detail.is_some();
        if open && self.hand.view != View::Page {
            self.hand.view = View::Page;
            self.setup.item = 0;
            self.setup.scrolled = 0.;
        } else if !open && self.hand.view == View::Page {
            self.hand.view = View::All;
            self.hand.field = None;
            self.focus.focus(window, cx);
        }
        if was_open && !self.setup.guide.open {
            self.setup.itself = false;
        }
        let wide = self.setup.guide.wide(has_work);
        if wide != self.setup.wide {
            self.open_step(wide, window, cx);
        }
        self.hand.page = self.stands(cx);
        cx.notify();
    }

    fn open_step(&mut self, wide: Option<Step>, window: &mut Window, cx: &mut Context<Self>) {
        self.setup.wide = wide;
        self.setup.wide_since = Instant::now();
        self.setup.item = 0;
        self.setup.scrolled = 0.;
        self.setup.own_folder = false;
        guard_memory(wide == Some(Step::Token));
        self.setup.token = None;
        if let Some(Field::Line(_)) = self.hand.field {
            self.hand.field = None;
            self.focus.focus(window, cx);
        }
        match wide {
            Some(Step::Token) => self.new_token_field(window, cx),
            Some(Step::Repo) => self.take_up_repo(window, cx),
            Some(Step::Work) if self.can_begin() => self.press(Key::N, window, cx),
            Some(Step::Work) => self.do_it(Does::Write(Line::Change), window, cx),
            _ => {}
        }
    }

    /// The first work can be written here.
    fn can_begin(&self) -> bool {
        let machine = self.setup.guide.machine.as_ref();
        machine
            .and_then(Machine::first_ready)
            .is_some_and(|r| r.uses_github())
    }

    /// A folder is ready, but none that has issues: only the page of the first work can begin one.
    pub(super) fn lacks_issues(&self) -> bool {
        let machine = self.setup.guide.machine.as_ref();
        machine.is_some_and(|m| m.first_ready().is_some()) && !self.can_begin()
    }

    fn stands(&self, cx: &App) -> Stands {
        let guide = &self.setup.guide;
        let by_itself = guide.opened_by_itself() && self.setup.detail.is_none();
        match self.setup.wide {
            _ if self.page_now(cx).stops => Stands::Runs,
            _ if !by_itself || self.old_ork => Stands::Opened,
            Some(Step::Work) if self.can_begin() => Stands::Ready,
            _ => Stands::First,
        }
    }

    fn new_token_field(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let field = cx.new(|cx| InputState::new(window, cx).masked(true));
        let events = cx.subscribe(&field, |this, _, event, cx| {
            if let InputEvent::Change = event {
                // The step stays open under someone who writes, whatever the next look finds.
                this.setup.guide.chosen = Some(Step::Token);
                cx.notify();
            }
        });
        self.setup.token = Some((field, events));
    }

    /// Fills the lines with what an earlier try left in ork.
    fn take_up_repo(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let Some(machine) = &self.setup.guide.machine else {
            return;
        };
        let ours = self.setup.guide.memory.job.as_ref();
        let open = || machine.repos.iter().filter(|r| !r.ready);
        let repo = open().find(|r| Some(&r.job) == ours);
        let first = || open().next().filter(|_| machine.first_ready().is_none());
        if let Some(repo) = repo.or_else(first).cloned() {
            let wish = Wish {
                folder: repo.folder,
                suite: repo.suite,
                setup: repo.setup,
            };
            self.setup.own_folder = true;
            self.write_wish(wish, window, cx);
        }
    }

    fn write_wish(&mut self, wish: Wish, window: &mut Window, cx: &mut Context<Self>) {
        for (field, text) in self
            .setup
            .repo
            .iter()
            .zip([wish.folder, wish.suite, wish.setup])
        {
            field.update(cx, |f, cx| f.set_value(text, window, cx));
        }
    }

    fn wish(&self, cx: &Context<Self>) -> Wish {
        let [folder, suite, setup] =
            [0, 1, 2].map(|i| self.setup.repo[i].read(cx).value().to_string());
        Wish {
            folder,
            suite,
            setup,
        }
    }

    /// Runs a command and hands on what it says, until it ends.
    fn launch(&mut self, call: Option<Call>, window: &mut Window, cx: &mut Context<Self>) {
        let Some(call) = call else {
            return;
        };
        let guide = &self.setup.guide;
        let task = guide.doing.as_ref().map(|d| d.task);
        let brings = matches!(task, Some(Task::Install | Task::Update));
        let package = guide.package.clone().filter(|_| brings);
        self.leave_line(window, cx);
        self.setup.live = Some(Live::start(
            move || package.map_or_else(ork::here, Ok),
            call,
        ));
        cx.spawn_in(window, async move |this, cx| {
            loop {
                cx.background_executor().timer(LISTEN).await;
                let more = this.update_in(cx, |this, window, cx| this.listen(window, cx));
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
        // The seconds go on.
        cx.notify();
        for news in live.news() {
            match news {
                ork::News::Line(line) => self.setup.guide.heard(line),
                ork::News::End(end) => {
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
        if self
            .setup
            .guide
            .outcome(Task::Repo)
            .is_some_and(|o| !o.good)
        {
            self.setup.own_folder = true;
        }
        if self
            .setup
            .guide
            .outcome(Task::First)
            .is_some_and(|o| o.good)
        {
            for field in &self.setup.work {
                field.update(cx, |field, cx| field.set_value("", window, cx));
            }
        }
        self.setup.item = 0;
        self.setup.scrolled = 0.;
        self.pump_setup(window, cx);
        self.settle_setup(window, cx);
        cx.notify();
    }

    /// Opens the page of ork, at one step or as a whole.
    pub(super) fn show_ork(
        &mut self,
        step: Option<Step>,
        window: &mut Window,
        cx: &mut Context<Self>,
    ) {
        if self.wire.is_none() {
            self.with_hand(|hand, world| hand.say(world, "Not in a recording."));
            return cx.notify();
        }
        for task in [Task::Token, Task::Login, Task::Repo, Task::First] {
            self.setup.guide.forget(task);
        }
        self.hand.field = None;
        self.hand.brake = None;
        self.setup.detail = None;
        self.setup.itself = step.is_none();
        self.setup.guide.show(step);
        (self.setup.item, self.setup.scrolled) = (0, 0.);
        // Before the step opens, which may give the focus to a field of its own.
        self.focus.focus(window, cx);
        self.settle_setup(window, cx);
        self.pump_setup(window, cx);
    }

    /// What ork was told about the opened work, and its steps.
    pub(super) fn show_told(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let (View::One(id) | View::Change(id), Some(_)) = (self.hand.view, &self.wire) else {
            return;
        };
        self.setup.detail = Some((id, None));
        self.settle_setup(window, cx);
        let answer = cx.background_executor().spawn(async move {
            wire::detail(&ork::read(&wire::detail_call(id), ork::READ_LIMIT)?)
        });
        cx.spawn(async move |this, cx| {
            let Ok(detail) = answer.await else {
                return;
            };
            this.update(cx, |this, cx| {
                if let Some((open, told)) = &mut this.setup.detail
                    && *open == id
                {
                    *told = Some(detail);
                    cx.notify();
                }
            })
            .ok();
        })
        .detach();
    }

    /// One step out of the page.
    fn leave_page(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        if let Some((id, _)) = self.setup.detail.take() {
            self.hand.open(id);
            return self.settle_setup(window, cx);
        }
        let guide = &mut self.setup.guide;
        if guide.doing.is_some() && self.hand.page == Stands::Runs {
            guide.stop();
            if let Some(live) = &self.setup.live {
                live.stop();
            }
        } else if self.hand.page == Stands::Ready {
            guide.chosen = Some(Step::Repo);
            self.settle_setup(window, cx);
        } else if self.setup.itself && guide.chosen.is_some() {
            guide.chosen = None;
            self.settle_setup(window, cx);
        } else {
            guide.close();
            self.settle_setup(window, cx);
        }
        (self.setup.item, self.setup.scrolled) = (0, 0.);
    }

    pub(super) fn part(&mut self, what: Do, window: &mut Window, cx: &mut Context<Self>) {
        if let Some(Field::Line(line)) = self.hand.field {
            self.leave_line(window, cx);
            if what == Do::PartEnter {
                return self.after_line(line, window, cx);
            }
        }
        let choices = self.page_now(cx).choices();
        let last = choices.len().saturating_sub(1);
        match what {
            Do::PartUp | Do::PartDown => {
                let here = self.setup.item.min(last);
                self.setup.item = match what {
                    Do::PartUp => here.saturating_sub(1),
                    _ => (here + 1).min(last),
                };
                // A line that is chosen takes letters at once.
                if let Some(does @ Does::Write(_)) = self.chosen_part(cx) {
                    self.do_it(does, window, cx);
                }
            }
            Do::PartOut => self.leave_page(window, cx),
            _ => {
                if let Some(place) = choices.get(self.setup.item.min(last)) {
                    self.do_part(*place, window, cx);
                }
            }
        }
        cx.notify();
    }

    fn chosen_part(&self, cx: &App) -> Option<Does> {
        let page = self.page_now(cx);
        let choices = page.choices();
        let item = self.setup.item.min(choices.len().saturating_sub(1));
        page.parts.get(*choices.get(item)?)?.does.clone()
    }

    /// Letters go into the line that is chosen, and with "another folder" into the one it opens.
    /// False where nothing takes them.
    pub(super) fn type_into_page(
        &mut self,
        letters: &str,
        window: &mut Window,
        cx: &mut Context<Self>,
    ) -> bool {
        let open = self.hand.view == View::Page && self.hand.field.is_none();
        let line = match self.chosen_part(cx).filter(|_| open) {
            Some(Does::Write(line)) => line,
            Some(Does::AnotherFolder) => Line::Folder,
            _ => return false,
        };
        self.setup.own_folder |= line == Line::Folder;
        self.do_it(Does::Write(line), window, cx);
        if let Some(field) = self.setup.field(line).cloned() {
            field.update(cx, |f, cx| f.insert(letters.to_owned(), window, cx));
        }
        true
    }

    /// The part of the page under the mouse.
    pub(super) fn click_part(&mut self, place: usize, window: &mut Window, cx: &mut Context<Self>) {
        // A click into the line that he writes leaves what he has marked in it.
        if let (Some(Does::Write(line)), Some(Field::Line(open))) =
            (self.does_of(place, cx), &self.hand.field)
            && line == *open
        {
            return;
        }
        self.leave_line(window, cx);
        let choices = self.page_now(cx).choices();
        if let Some(item) = choices.iter().position(|p| *p == place) {
            self.setup.item = item;
            self.do_part(place, window, cx);
        }
    }

    /// Esc in this line leaves the page too: nothing is in it, or its words are there again next time.
    pub(super) fn line_holds_nobody(&self, cx: &App) -> bool {
        let Some(Field::Line(line)) = self.hand.field else {
            return false;
        };
        let is_empty = |field: &Entity<InputState>| field.read(cx).value().is_empty();
        let empty = self.setup.field(line).is_none_or(is_empty);
        self.hand.page == Stands::Opened && (empty || Line::OF_WORK.contains(&line))
    }

    fn leave_line(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        if let Some(Field::Line(_)) = self.hand.field {
            self.hand.field = None;
        }
        self.focus.focus(window, cx);
    }

    /// Enter in a line goes to the next one, and after the last one does what they are for.
    fn after_line(&mut self, line: Line, window: &mut Window, cx: &mut Context<Self>) {
        match line {
            Line::Token => self.do_it(Does::TryToken, window, cx),
            Line::Folder => self.do_it(Does::Write(Line::Suite), window, cx),
            Line::Suite => self.do_it(Does::Write(Line::Prepare), window, cx),
            Line::Prepare => self.do_it(Does::MakeRepo, window, cx),
            Line::Change => self.do_it(Does::Write(Line::Proof), window, cx),
            Line::Proof => self.do_it(Does::GiveFirst, window, cx),
        }
    }

    fn do_part(&mut self, place: usize, window: &mut Window, cx: &mut Context<Self>) {
        if let Some(does) = self.does_of(place, cx) {
            self.do_it(does, window, cx);
        }
    }

    /// What this part of the page does.
    pub(super) fn does_of(&self, place: usize, cx: &App) -> Option<Does> {
        self.page_now(cx).parts.get(place)?.does.clone()
    }

    /// Whether a click now may still be the second half of the one that opened the step.
    fn is_step_new(&self) -> bool {
        self.setup.wide_since.elapsed() < NO_YES_BEFORE
    }

    pub(super) fn do_it(&mut self, does: Does, window: &mut Window, cx: &mut Context<Self>) {
        let now = Instant::now();
        let costs = matches!(
            does,
            Does::LogIn
                | Does::MakeRepo
                | Does::TurnRunner(true)
                | Does::Folder(_)
                | Does::GiveFirst
        );
        if costs && self.is_step_new() {
            return;
        }
        match does {
            Does::Copy(text) => self.copy(text, cx),
            Does::Write(line) => {
                let place = self
                    .page_now(cx)
                    .parts
                    .iter()
                    .position(|p| p.does == Some(Does::Write(line)));
                let item = self
                    .page_now(cx)
                    .choices()
                    .iter()
                    .position(|p| Some(*p) == place);
                self.setup.item = item.unwrap_or(self.setup.item);
                if let Some(field) = self.setup.field(line).cloned() {
                    self.hand.field = Some(Field::Line(line));
                    field.update(cx, |f, cx| f.focus(window, cx));
                }
            }
            Does::Look => {
                self.setup.guide.hurry();
                self.pump_setup(window, cx);
            }
            Does::GoOnWithoutTheRest => self.setup.guide.go_without_the_rest(),
            Does::GoOnWithoutGitHub => self.setup.guide.go_without_github(),
            Does::TryToken => {
                if let Some((field, _)) = &self.setup.token {
                    let token = Secret::new(field.read(cx).value().as_ref());
                    let call = self.setup.guide.try_token(token);
                    self.launch(call, window, cx);
                }
            }
            Does::LogIn => {
                let call = self.setup.guide.log_in();
                self.launch(call, window, cx);
            }
            Does::OpenGitHub => {
                let doing = self.setup.guide.is_doing(Task::Login);
                if let Some(code) = doing.and_then(|d| d.code.clone()) {
                    self.copy(code, cx);
                    cx.open_url(wire::setup::DEVICE_PAGE);
                }
            }
            Does::Folder(place) => match self.setup.folders.get(place).cloned() {
                Some(Folder {
                    wish: Some(wish), ..
                }) => {
                    self.write_wish(wish, window, cx);
                    self.make_repo(window, cx);
                }
                Some(folder) => {
                    let wish = Wish {
                        folder: folder.path.to_string_lossy().into_owned(),
                        ..Wish::default()
                    };
                    self.write_wish(wish, window, cx);
                    self.setup.own_folder = true;
                    self.do_it(Does::Write(Line::Suite), window, cx);
                }
                None => {}
            },
            Does::AnotherFolder => {
                self.setup.own_folder = true;
                self.do_it(Does::Write(Line::Folder), window, cx);
            }
            Does::ChooseFolder => self.choose_folder(window, cx),
            Does::MakeRepo => self.make_repo(window, cx),
            Does::GiveFirst => {
                let [change, proof] = self.scene(cx).first;
                let call = self.setup.guide.give_first(&change, &proof);
                self.launch(call, window, cx);
            }
            Does::TurnRunner(on) => {
                let call = self.setup.guide.turn(on);
                self.launch(call, window, cx);
            }
            Does::Install => {
                let call = self.setup.guide.install();
                self.launch(call, window, cx);
            }
            Does::Update => {
                let call = self.setup.guide.start_update();
                self.launch(call, window, cx);
            }
            Does::AskBeside(task) => self.setup.guide.ask_beside(task, now),
            Does::NotBeside => self.setup.guide.no_beside(),
            Does::GoBeside => {
                let call = self.setup.guide.go_beside(now);
                self.launch(call, window, cx);
            }
            Does::CloseNotice(task) => self.setup.guide.close_notice(task),
            Does::Open(step) => self.show_step(step, window, cx),
            Does::LeaveStep if self.setup.own_folder && !self.setup.folders.is_empty() => {
                self.setup.own_folder = false;
                self.setup.guide.forget(Task::Repo);
            }
            Does::LeaveStep => {
                self.setup.guide.chosen = None;
                self.setup.item = 0;
            }
            Does::Theme => self.next_theme(window, cx),
            Does::Find => {
                self.setup.guide.close();
                self.settle_setup(window, cx);
                return self.press(Key::F, window, cx);
            }
        }
        self.settle_setup(window, cx);
    }

    fn show_step(&mut self, step: Step, window: &mut Window, cx: &mut Context<Self>) {
        for task in [Task::Token, Task::Login, Task::Repo] {
            self.setup.guide.forget(task);
        }
        self.setup.guide.show(Some(step));
        self.pump_setup(window, cx);
    }

    /// As the desktop, then the other colours, then these.
    pub(super) fn next_theme(&mut self, window: &Window, cx: &mut Context<Self>) {
        self.dark = match self.dark {
            None => Some(!self.is_dark(window)),
            Some(dark) if dark == self.system_is_dark(window) => None,
            Some(dark) => Some(!dark),
        };
        self.dress(window, cx);
    }

    fn copy(&mut self, text: String, cx: &mut Context<Self>) {
        cx.write_to_clipboard(ClipboardItem::new_string(text.clone()));
        self.setup.copied = Some((text, Instant::now()));
        cx.spawn(async move |this, cx| {
            cx.background_executor().timer(COPIED).await;
            this.update(cx, |_, cx| cx.notify()).ok();
        })
        .detach();
    }

    fn make_repo(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let wish = self.wish(cx);
        let home = self.setup.home.clone();
        let call = self.setup.guide.make(&wish, &home);
        if call.is_none() {
            self.setup.own_folder = true;
        }
        self.launch(call, window, cx);
    }

    fn choose_folder(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let answer = cx.prompt_for_paths(PathPromptOptions {
            files: false,
            directories: true,
            multiple: false,
            prompt: Some("Use this folder".into()),
        });
        cx.spawn_in(window, async move |this, cx| {
            let answer = answer.await;
            this.update_in(cx, |this, window, cx| {
                match answer {
                    Ok(Ok(Some(paths))) => {
                        let path = paths.first().map(|p| p.to_string_lossy().into_owned());
                        let folder = this.setup.repo[0].clone();
                        folder.update(cx, |f, cx| {
                            f.set_value(path.unwrap_or_default(), window, cx)
                        });
                        this.do_it(Does::Write(Line::Suite), window, cx);
                    }
                    Ok(Ok(None)) => {}
                    _ => this.setup.no_chooser = true,
                }
                cx.notify();
            })
            .ok();
        })
        .detach();
    }

    /// What repairs a trouble of ork itself: at once where that costs nothing, else on its page.
    pub(super) fn repair(&mut self, sort: Sort, window: &mut Window, cx: &mut Context<Self>) {
        let runner = self.setup.guide.machine.as_ref().map(|m| &m.runner);
        match sort {
            Sort::Ork if runner.is_some_and(|r| r.check && r.other.is_none()) => {
                let call = self.setup.guide.turn(true);
                self.launch(call, window, cx);
            }
            Sort::Ork => self.show_ork(Some(Step::Runner), window, cx),
            Sort::Net => self.show_ork(Some(Step::Git), window, cx),
            Sort::Login => self.show_ork(Some(Step::Token), window, cx),
            Sort::Disk | Sort::Memory | Sort::Claude => {}
        }
    }

    /// Whether the next frame has to put something elsewhere.
    pub(super) fn draw_page(&mut self, pen: &mut Pen, plan: &super::super::space::Plan) -> bool {
        let page = self.page_now(pen.cx);
        let choices = page.choices();
        let chosen = choices.get(self.setup.item.min(choices.len().saturating_sub(1)));
        let k = pen.scale;
        let line = self.line.at;
        let area = Area {
            line,
            width: self.size.0,
            bottom: plan.bottom,
            scrolled: self.setup.scrolled,
        };
        let esc = match self.hand.page {
            Stands::Runs => Some("stop it"),
            Stands::Opened => Some("back"),
            Stands::First | Stands::Ready => None,
        };
        let esc = esc.filter(|_| !matches!(self.hand.field, Some(Field::New { .. })));
        let drawn = start_page::draw(pen, &page, chosen.copied(), area, esc);
        let room = plan.bottom - (TOP + 26.) * k;
        let most = (drawn.height - room).max(0.);
        // The chosen part stays in sight.
        let scrolled = self.setup.scrolled;
        let scrolled = scrolled.max(drawn.chosen.1 - room + 40. * k);
        let scrolled = match self.setup.item {
            0 => scrolled.min(drawn.chosen.0),
            _ => scrolled.min((drawn.chosen.0 - 40. * k).max(0.)),
        };
        let scrolled = if self.setup.item == 0 {
            0.
        } else {
            scrolled.clamp(0., most)
        };
        let scrolls = (scrolled - self.setup.scrolled).abs() > 0.5;
        if scrolls {
            self.setup.scrolled = scrolled;
        }
        let has_moved = scrolls || drawn.fields != self.setup.drawn.fields;
        self.setup.drawn = drawn;
        if self.setup.detail.is_none() && self.setup.guide.machine.is_some() {
            let (guide, has_work) = (&self.setup.guide, self.has_work());
            let standing = |step| guide.standing(step, has_work);
            start_page::steps(
                pen,
                line,
                plan.bottom,
                standing,
                self.setup
                    .wide
                    .filter(|_| !self.setup.itself || guide.chosen.is_some()),
            );
        }
        has_moved
    }

    /// The lines of the page, where the last frame has left room for them.
    pub(super) fn page_fields(&self) -> Vec<gpui_kit::Div> {
        if self.hand.view != View::Page || self.hand.sheet {
            return Vec::new();
        }
        let field = |(line, place): &(Line, FieldPlace)| {
            let size = px(place.size);
            let field = Input::new(self.setup.field(*line)?);
            let field = match line {
                Line::Token => field.content_type(InputContentType::Password),
                _ => field,
            };
            let input = field
                .aria_label(line.name())
                .appearance(false)
                .text_size(size)
                .line_height(size * 1.4)
                .h(size * 1.5)
                .px_0();
            let area = div().absolute().left(px(place.left)).top(px(place.top));
            let face = if *line == Line::Token { VOICE } else { CODE };
            Some(area.w(px(place.width)).font_family(face).child(input))
        };
        self.setup.drawn.fields.iter().filter_map(field).collect()
    }
}
