//! What the user has chosen, prepared, typed and done, and what each key makes of it. It draws
//! nothing and sends nothing: it says what has to be sent, once the time to take it back is over.
use std::collections::{BTreeMap, BTreeSet};

use super::brake::{Brake, Held, Holds, Notch};
use super::find::{Found, Hit, search};
use super::keys::{Do, Key, Mode, does};
use super::look::{DAY, HOLD, REPLAY, STEPS_OF_MONEY};
use super::model::{Act, Model, Piece, Time, Work};
use super::more::{Ask, AskId, Told};
use super::new_work::{self, FIRST_NEW, New, Project};
use super::space::View;
use super::start::Line;
use super::trouble::{Sort, Trouble};
use super::weeks::day_beside;
use super::{change, clock, say};
use crate::wire::Waiting;

/// What can be sent to ork, and what only the recorded works can show.
#[derive(Clone, Copy, PartialEq, Debug)]
pub struct Can {
    /// End a step that runs and keep the work.
    pub stop_now: bool,
    /// Stop all works at once, after their step or now.
    pub pause_all: bool,
    /// Go on with the branch of a work that has ended.
    pub go_on: bool,
    /// Name that branch.
    pub branch: bool,
    /// Start a work that has ended from its beginning.
    pub again: bool,
    /// Open an issue from a sentence, and start a work on it.
    pub sentence: bool,
    /// End a command and let its agent go on.
    pub end_command: bool,
    /// What Enter can repair.
    pub repairs: &'static [Sort],
}

impl Can {
    pub const fn all_or_nothing(all: bool) -> Self {
        Self {
            stop_now: all,
            pause_all: all,
            go_on: all,
            branch: all,
            again: all,
            sentence: all,
            end_command: all,
            repairs: if all { &Sort::ALL } else { &[] },
        }
    }
}

/// What the machine sees of the window.
pub struct World<'a> {
    pub model: &'a Model,
    /// The newest time that is known.
    pub end: Time,
    /// Seconds on the clock of the window.
    pub clock: f64,
    /// The works that can be chosen in this view, in their order.
    pub rows: &'a [u32],
    /// Where new work can begin.
    pub projects: &'a [Project],
    /// How many lines of a whole change have room.
    pub page: usize,
    pub can: Can,
}

impl<'a> World<'a> {
    pub fn work(&self, id: u32) -> Option<&'a Work> {
        self.model.find(id)
    }
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Pick {
    Ask(AskId),
    Work(u32),
}

/// What can come into sight without him.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum Paper {
    Trouble(Sort),
    Ask(AskId),
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Ready {
    Yes,
    YesForAll,
    /// So many steps of money.
    Steps(u32),
    /// One of the answers to choose from.
    Choice(usize),
    No,
}

#[derive(Clone, PartialEq, Debug)]
pub enum Give {
    Ready(Ready),
    Words(String),
}

/// An answer that was given here. It is shown at once and sent when nobody takes it back.
#[derive(Clone, PartialEq, Debug)]
pub struct Given {
    pub ask: AskId,
    pub give: Give,
    /// On the clock of the window.
    pub at: f64,
    pub sent: bool,
}

#[derive(Clone, PartialEq, Debug)]
pub enum Order {
    /// All answers of a work go out together, because the first one lets it go on.
    Answer(u32, Vec<(AskId, Give)>),
    HoldAll(Option<Notch>),
    Hold(u32, Option<Notch>),
    End(u32),
    Way(u32, Way),
    /// Where an issue of this job would stand, and who could read it.
    WhereTo(String),
    New(New),
    /// Which command the agent of a work waits for.
    AskCommand(u32),
    /// That command, by the start that ork named.
    EndCommand(u32, String),
    Repair(Sort),
}

/// A command that is to end.
#[derive(Clone, PartialEq, Debug)]
struct Command {
    /// When its call began.
    start: Time,
    /// ork is asked which command it is.
    asked: bool,
    waiting: Option<Waiting>,
}

/// What the window has to do beside drawing.
#[derive(Clone, PartialEq, Debug)]
pub enum Effect {
    Send(Order),
    /// Move the code of the opened work by so many lines.
    Lines(i32),
    /// Put a line of a work into the middle.
    Line(u32, u32),
    /// Give the text field to the user, with these words in it.
    Write(String),
    /// On the pages of the start and of ork itself, which the window has.
    Part(Do),
}

/// What can become of a work that has ended.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Way {
    GoOn,
    Again,
    Branch,
    Close,
}

#[derive(Clone, PartialEq, Debug)]
pub enum Field {
    Words(AskId),
    New {
        text: String,
        project: usize,
        wrong: Option<String>,
    },
    /// A line on a page of the start or of ork itself.
    Line(Line),
    Find {
        text: String,
        place: usize,
        found: Found,
    },
    Time {
        digits: String,
        /// So many days before today.
        back: i32,
        wrong: Option<String>,
    },
}

#[derive(Clone, PartialEq, Debug)]
enum Undo {
    Answer(AskId),
    Holds(Box<Holds>),
    Way(u32),
    Command(u32),
    New(u32),
    Queue(u32),
}

#[derive(Clone, PartialEq, Debug)]
struct Deed {
    what: String,
    at: f64,
    undo: Undo,
}

/// What the page of the start or of ork itself does now.
#[derive(Clone, Copy, PartialEq, Eq, Debug, Default)]
pub enum Page {
    /// The first start: he chooses what comes next.
    #[default]
    First,
    /// A command that he can stop runs.
    Runs,
    /// ork can begin.
    Ready,
    /// He has opened it himself, and can close it.
    Opened,
}

/// The works of the time while he was away become their pictures.
#[derive(Clone, Copy, PartialEq, Debug)]
pub struct Film {
    /// On the clock of the window.
    pub begin: f64,
    /// The time on the line when he left.
    pub left: Time,
}

impl Film {
    /// How far the picture at this place among `many` is, the oldest first: 0 still a string, 1 done.
    pub fn picture(&self, clock: f64, place: usize, many: usize) -> f32 {
        let begin = 0.15 + place as f64 / many.max(1) as f64 * 2.7;
        ((clock - self.begin - begin) / 0.95).clamp(0., 1.) as f32
    }

    /// The time on the line, which runs from when he left to `now`.
    pub fn time(&self, clock: f64, now: Time) -> Time {
        let part = ((clock - self.begin) / 3.).clamp(0., 1.);
        self.left + (now - self.left) * part
    }
}

#[derive(Clone, PartialEq, Debug)]
pub struct Hand {
    pub view: View,
    came_from: View,
    pub page: Page,
    pub film: Option<Film>,
    chosen: Option<Pick>,
    /// The question whose paper is open. It stays when another one comes.
    open: Option<AskId>,
    /// The time on the line. It follows the newest event until someone moves it.
    pub at: Time,
    pub follows: bool,
    /// So many seconds of the past go by in one.
    pub speed: f64,
    ready: BTreeMap<AskId, Ready>,
    /// What the user has written for a question and not sent.
    words: BTreeMap<AskId, String>,
    given: Vec<Given>,
    ready_way: BTreeMap<u32, usize>,
    ways: BTreeMap<u32, (Way, f64, bool)>,
    /// The commands that are to end, by their work. Then those that he has ended, with the clock of
    /// that and whether ork knows it.
    ready_command: BTreeMap<u32, Command>,
    commands: BTreeMap<u32, (Command, f64, bool)>,
    /// The work that is to go out of the queue, and those that went, with the clock of that and whether
    /// ork knows it.
    ready_out: Option<u32>,
    outs: BTreeMap<u32, (f64, bool)>,
    /// What he has given to ork as new work, until the snapshot shows it.
    news: Vec<New>,
    given_new: u32,
    /// The project of the last new work.
    last_project: Option<String>,
    /// The other works that met the same are shown.
    pub others: bool,
    piece: usize,
    pub lifted: bool,
    /// The first line in sight of the whole change.
    pub top_line: usize,
    pub brake: Option<Brake>,
    pub holds: Holds,
    deeds: Vec<Deed>,
    pub field: Option<Field>,
    pub sheet: bool,
    said: Option<(String, f64)>,
    seen: BTreeSet<u32>,
    /// When something was done last, on the clock of the window.
    committed: f64,
    /// The paper in sight, and since when, on the clock of the window. Where he went by himself it
    /// counts as read.
    paper: Option<(Paper, f64)>,
    /// What was found, and the time to which that led. It is shown as long as that stands on the line.
    hit: Option<(Hit, Time)>,
    ready_repair: bool,
    /// What keeps the works from going on, until it is repaired, and a second such thing.
    pub trouble: Option<Trouble>,
    pub second: Option<Trouble>,
    /// The day that is chosen in the two weeks, counted back from today.
    pub day_back: usize,
}

/// How long a sentence of the window stands, in seconds.
const SAID: f64 = 5.;
/// Seconds after something was done in which Enter does nothing more.
pub const TWICE: f64 = 0.4;
/// Seconds in which Enter was meant for what stood there before the paper came.
const UNREAD: f64 = 0.8;
/// Seconds until the snapshot of ork surely knows what was done here.
const JUST_SENT: f64 = 20.;
const LONG_AWAY: Time = 3600.;
/// So many seconds the way back takes.
pub const FILM: f64 = 4.;
/// Lines for one press of an arrow.
const LINES: i32 = 5;
const LINES_OF_CHANGE: usize = 3;
const AT_ORK: &str = "ork has it now. Wait until it stands in the queue.";

impl Default for Hand {
    fn default() -> Self {
        Self {
            view: View::All,
            came_from: View::All,
            page: Page::First,
            film: None,
            chosen: None,
            open: None,
            at: 0.,
            follows: true,
            speed: 0.,
            ready: BTreeMap::new(),
            words: BTreeMap::new(),
            given: Vec::new(),
            ready_way: BTreeMap::new(),
            ways: BTreeMap::new(),
            ready_command: BTreeMap::new(),
            commands: BTreeMap::new(),
            ready_out: None,
            outs: BTreeMap::new(),
            news: Vec::new(),
            given_new: 0,
            last_project: None,
            others: false,
            piece: 0,
            lifted: false,
            top_line: 0,
            brake: None,
            holds: Holds::default(),
            deeds: Vec::new(),
            field: None,
            sheet: false,
            said: None,
            seen: BTreeSet::new(),
            committed: f64::NEG_INFINITY,
            paper: None,
            hit: None,
            ready_repair: false,
            trouble: None,
            second: None,
            day_back: 0,
        }
    }
}

// What stands.
impl Hand {
    /// The questions at the time on the line, in the order of their stack.
    pub fn asks<'a>(&self, world: &World<'a>) -> Vec<&'a Ask> {
        let all = world.model.works.iter().flat_map(|w| &w.facts.asks);
        let given = |ask: &Ask| self.follows && self.given.iter().any(|g| g.ask == ask.id);
        let ended = |ask: &Ask| self.holds.ended(ask.id.work, self.at);
        let mut asks: Vec<&Ask> = all
            .filter(|a| a.from <= self.at && self.at < a.until && !given(a) && !ended(a))
            .collect();
        let rank = |a: &Ask| (a.rank.unwrap_or(u32::MAX), a.from);
        asks.sort_by(|a, b| {
            let (a, b) = (rank(a), rank(b));
            a.0.cmp(&b.0).then(a.1.total_cmp(&b.1))
        });
        asks
    }

    pub fn open_ask<'a>(&self, world: &World<'a>) -> Option<&'a Ask> {
        let mut asks = self.asks(world);
        if let View::One(id) | View::Change(id) = self.view {
            asks.retain(|a| a.id.work == id);
        }
        let open = asks.iter().position(|a| Some(a.id) == self.open);
        asks.get(open.unwrap_or(0)).copied()
    }

    /// Keeps the open question open when another one comes before it, and lets go of what is gone.
    pub fn settle(&mut self, world: &World) {
        if let Some(open) = self.open_ask(world) {
            self.open = Some(open.id);
        }
        if let Some(Field::Words(id)) = self.field
            && !self.asks(world).iter().any(|a| a.id == id)
        {
            self.field = None;
            let words = format!(
                "L{} does not ask this any more. Your words are kept.",
                id.work
            );
            self.say(world, words);
        }
        self.deeds.retain(|d| world.clock - d.at < HOLD);
        self.film.take_if(|film| world.clock - film.begin >= FILM);
        self.leave_a_queue(world);
        self.see_paper(false, world);
        self.leave_a_brake_without_work(world);
        self.leave_a_command_that_ended(world);
    }

    /// `led` says that he went there himself. To a trouble nobody goes.
    pub fn see_paper(&mut self, led: bool, world: &World) {
        let trouble = self.trouble_here().map(|t| t.sort);
        if trouble.is_none() {
            self.ready_repair = false;
        }
        let paper = match (trouble, self.mode(world)) {
            (Some(sort), _) => Some(Paper::Trouble(sort)),
            (None, Mode::Sheet | Mode::Brake) => None,
            (None, _) if self.field.is_some() => None,
            _ => self.asked(world).map(|ask| Paper::Ask(ask.id)),
        };
        if self.paper.map(|(paper, _)| paper) == paper {
            return;
        }
        let read = led && trouble.is_none();
        let since = if read { f64::NEG_INFINITY } else { world.clock };
        self.paper = paper.map(|paper| (paper, since));
    }

    fn leave_a_command_that_ended(&mut self, world: &World) {
        let ended = |(work, command): (&u32, &Command)| {
            let work = world.work(*work)?;
            let runs = |act: &Act| act.start == command.start && act.end > self.at;
            (!work.acts.iter().any(runs)).then_some(work.id)
        };
        if !self.follows {
            return;
        }
        if let Some(work) = self.ready_command.iter().find_map(ended) {
            self.ready_command.remove(&work);
            self.say(world, "The command has ended by itself.");
        }
    }

    /// ork has shown what was new here, or began what was to go out of the queue.
    fn leave_a_queue(&mut self, world: &World) {
        self.news
            .retain(|new| !new.is_shown(world.model, world.clock));
        let began = |id| id < FIRST_NEW && !self.is_queued(id, world.model);
        if self.ready_out.is_some_and(began) {
            self.ready_out = None;
            self.say(world, "It has started.");
        }
    }

    /// It waits for its start, and this moment is the one that is shown.
    pub fn is_queued(&self, work: u32, model: &Model) -> bool {
        let waits = |w: &Work| w.facts.queued.is_some() && w.facts.ended.is_none();
        self.follows && !self.outs.contains_key(&work) && model.find(work).is_some_and(waits)
    }

    /// This new work was sent, and ork has not shown it yet.
    pub fn is_at_ork(&self, work: u32) -> bool {
        let sent = |n: &New| n.id == work && n.sent && n.wrong.is_none();
        self.news.iter().any(sent)
    }

    pub fn goes_out(&self, work: u32) -> bool {
        self.ready_out == Some(work)
    }

    /// What was given to ork here and is not in its snapshot yet.
    pub fn new_works(&self) -> &[New] {
        &self.news
    }

    fn queued_at_hand(&self, world: &World) -> Option<u32> {
        match (self.view, self.pick(world)) {
            (View::All, Some(Pick::Work(id))) => {
                Some(id).filter(|id| self.is_queued(*id, world.model))
            }
            _ => None,
        }
    }

    /// The work ended while he thought about its stop.
    fn leave_a_brake_without_work(&mut self, world: &World) {
        let one = self.brake.and_then(|b| b.one);
        let Some(work) = one.and_then(|id| world.work(id)) else {
            return;
        };
        let words = match (work.merged(self.at), self.failed(work)) {
            (true, _) => "It is merged.",
            (_, true) => "It has ended.",
            _ if self.asks(world).iter().any(|a| a.id.work == work.id) => {
                "It waits for your answer now."
            }
            _ => return,
        };
        self.brake = None;
        self.say(world, words);
    }

    /// The repair that cannot be taken back is prepared.
    pub fn repairs(&self) -> bool {
        self.ready_repair
    }

    /// So many seconds until he can have read the paper that came. What he has prepared he has read.
    pub fn unread(&self, clock: f64) -> Option<f64> {
        let (paper, since) = self.paper?;
        let ready = match paper {
            Paper::Trouble(_) => self.ready_repair,
            Paper::Ask(id) => self.ready.contains_key(&id),
        };
        let left = since + UNREAD - clock;
        (!ready && left > 0.).then_some(left)
    }

    /// What was found in this work, while the user looks at it.
    pub fn hit(&self, work: u32) -> Option<&Hit> {
        let (hit, at) = self.hit.as_ref()?;
        (hit.work == work && *at == self.at && self.view == View::One(work)).then_some(hit)
    }

    fn list(&self, world: &World) -> Vec<Pick> {
        let asks = self.asks(world).into_iter().map(|a| Pick::Ask(a.id));
        asks.chain(world.rows.iter().map(|id| Pick::Work(*id)))
            .collect()
    }

    /// What the user has under the hand. A question is there by itself.
    pub fn pick(&self, world: &World) -> Option<Pick> {
        if !matches!(self.view, View::All | View::Day) {
            return None;
        }
        let there = |pick: &Pick| self.list(world).contains(pick);
        let stops = self.trouble_here().is_some_and(|t| !t.sort.lets_work());
        let open = || self.open_ask(world).filter(|_| self.follows && !stops);
        let can_be = |pick: &Pick| !stops || matches!(pick, Pick::Work(_));
        self.chosen
            .filter(can_be)
            .filter(there)
            .or_else(|| open().map(|a| Pick::Ask(a.id)))
    }

    /// The question that the keys answer now.
    pub fn asked<'a>(&self, world: &World<'a>) -> Option<&'a Ask> {
        if !self.follows {
            return None;
        }
        match self.view {
            View::One(_) => self.open_ask(world),
            View::Change(_) | View::Weeks | View::Page => None,
            View::All | View::Day => match self.pick(world)? {
                Pick::Ask(id) => self.asks(world).into_iter().find(|a| a.id == id),
                Pick::Work(_) => None,
            },
        }
    }

    /// The work that the brake for one takes.
    fn at_hand(&self, world: &World) -> Option<u32> {
        match (self.view, self.pick(world)) {
            (View::One(id) | View::Change(id), _) => Some(id),
            (_, Some(Pick::Work(id))) => Some(id),
            (_, Some(Pick::Ask(id))) => Some(id.work),
            (_, None) => None,
        }
    }

    fn page<'a>(&self, world: &World<'a>) -> Option<&'a Work> {
        match self.view {
            View::One(id) => world.work(id),
            _ => None,
        }
    }

    /// It has ended without a merge, by itself or by the user.
    pub fn failed(&self, work: &Work) -> bool {
        work.failed(self.at) || !work.merged(self.at) && self.holds.ended(work.id, self.at)
    }

    /// The trouble, where its paper lies: not while he is in something else or has something ready.
    pub fn trouble_here(&self) -> Option<&Trouble> {
        let ready = !self.ready.is_empty() || !self.ready_command.is_empty();
        let busy = self.field.is_some() || self.brake.is_some() || ready;
        let here = self.view == View::All && self.follows && !busy;
        self.trouble.as_ref().filter(|_| here)
    }

    /// Its repair takes something away for good, and ork can do it.
    fn is_guarded(&self, world: &World) -> bool {
        let guarded = |t: &Trouble| t.sort.is_guarded() && world.can.repairs.contains(&t.sort);
        self.trouble_here().is_some_and(guarded)
    }

    /// Since when all works stand still, because something is to be repaired.
    pub fn all_stand(&self) -> Option<&Trouble> {
        let stops = |t: &&Trouble| self.follows && !t.sort.lets_work();
        self.trouble.as_ref().filter(stops)
    }

    pub fn mode(&self, world: &World) -> Mode {
        if self.film.is_some() {
            return Mode::ComingBack;
        }
        if self.sheet {
            return Mode::Sheet;
        }
        match self.field {
            Some(Field::New { .. }) => return Mode::TypesNew,
            Some(Field::Line(_)) => return Mode::TypesLine,
            Some(Field::Words(_)) => return Mode::TypesWords,
            Some(Field::Find { .. }) => return Mode::TypesFind,
            Some(Field::Time { .. }) => return Mode::TypesTime,
            None => {}
        }
        if self.view == View::Page {
            return match self.page {
                Page::First => Mode::First,
                Page::Runs => Mode::FirstRuns,
                Page::Ready => Mode::FirstReady,
                Page::Opened => Mode::Itself,
            };
        }
        if self.brake.is_some() {
            return Mode::Brake;
        }
        if let Some(trouble) = self.trouble_here() {
            match (trouble.sort.lets_work(), self.pick(world)) {
                (false, None) if self.ready_repair => return Mode::TroubleReady,
                (false, None) if self.is_guarded(world) => return Mode::TroubleGuarded,
                (false, None) => return Mode::Trouble,
                (false, Some(_)) => return Mode::TroubleChosen,
                (true, None) => return Mode::TroubleBeside,
                (true, Some(_)) => {}
            }
        }
        if let View::Change(id) = self.view {
            let stops = world.work(id).is_some_and(|w| self.can_stop(w, world));
            return if stops {
                Mode::Change
            } else {
                Mode::ChangeStill
            };
        }
        let page = self.page(world);
        if page.is_some_and(|w| w.merged(self.at)) {
            return if self.lifted {
                Mode::PieceOut
            } else {
                Mode::Merged
            };
        }
        let failed = page.filter(|w| self.failed(w));
        if let Some(work) = failed {
            return match self.ready_way.contains_key(&work.id) {
                true => Mode::EndedReady,
                false => Mode::Ended,
            };
        }
        let page = page.is_some();
        if !self.follows && !matches!(self.view, View::Day | View::Weeks) {
            return if page { Mode::PastPage } else { Mode::Past };
        }
        if let Some(ask) = self.asked(world) {
            return match (page, self.ready.contains_key(&ask.id)) {
                (false, false) => Mode::Question,
                (false, true) => Mode::QuestionReady,
                (true, false) => Mode::QuestionPage,
                (true, true) => Mode::QuestionPageReady,
            };
        }
        if let Some(id) = self.queued_at_hand(world) {
            return match self.goes_out(id) {
                false => Mode::Queued,
                true => Mode::QueuedReady,
            };
        }
        if let Some((work, act)) = self.silent_at_hand(world) {
            return match (page, self.ends(work.id, act)) {
                (false, false) => Mode::Silent,
                (false, true) => Mode::SilentReady,
                (true, false) => Mode::SilentPage,
                (true, true) => Mode::SilentPageReady,
            };
        }
        match self.view {
            View::One(_) => Mode::Work,
            View::Day => Mode::Day,
            View::Weeks => Mode::Weeks,
            _ => Mode::Rows,
        }
    }

    /// Whether the user can stop it now: it runs, and does not wait for him already.
    fn can_stop(&self, work: &Work, world: &World) -> bool {
        let over = work.merged(self.at) || self.failed(work);
        let asks = || self.asks(world).iter().any(|a| a.id.work == work.id);
        self.follows && !over && !asks()
    }

    /// Works that have ended without a merge, and that the user has not closed.
    pub fn ended_today<'a>(&self, model: &'a Model) -> Vec<&'a Work> {
        let mine = |w: &&Work| {
            let end = self.holds.ended_at(w.id).or(w.facts.ended);
            let late = end.is_some_and(|end| end > self.at - DAY);
            late && self.failed(w) && self.way(w.id) != Some(Way::Close)
        };
        model.works.iter().filter(mine).collect()
    }

    /// Those among them that ended by themselves and wait for what he chooses.
    pub fn undecided<'a>(&self, model: &'a Model) -> Vec<&'a Work> {
        let mut works = self.ended_today(model);
        works.retain(|w| self.way(w.id).is_none() && self.holds.ended_at(w.id).is_none());
        works
    }

    /// He has opened its page.
    pub fn has_seen(&self, work: u32) -> bool {
        self.seen.contains(&work)
    }

    /// The command of a work that has given no sign for long and that ork can end.
    pub fn silent<'a>(&self, work: &'a Work, can: Can) -> Option<&'a Act> {
        let here = self.follows && can.end_command;
        let stands = self.holds.stands_at(work, self.at).is_some();
        let act = say::silent(work, self.at).map(|(_, act)| act);
        act.filter(|act| here && !stands && !self.goes_without(work.id, act))
    }

    fn silent_at_hand<'a>(&self, world: &World<'a>) -> Option<(&'a Work, &'a Act)> {
        let id = match (self.view, self.pick(world)) {
            (View::One(id), _) | (View::All, Some(Pick::Work(id))) => id,
            _ => return None,
        };
        let work = world.work(id)?;
        Some((work, self.silent(work, world.can)?))
    }

    /// The end of this command is prepared.
    pub fn ends(&self, work: u32, act: &Act) -> bool {
        self.ready_command
            .get(&work)
            .is_some_and(|c| c.start == act.start)
    }

    /// The user has ended this command.
    pub fn goes_without(&self, work: u32, act: &Act) -> bool {
        self.commands
            .get(&work)
            .is_some_and(|c| c.0.start == act.start)
    }

    /// The command as ork found it, once it was asked. Until then what the agent typed.
    pub fn line_of<'a>(&'a self, work: u32, act: &'a Act) -> &'a str {
        let ready = self.ready_command.get(&work);
        let ready = ready.filter(|c| c.start == act.start);
        let line = ready.and_then(|c| Some(&*c.waiting.as_ref()?.line));
        line.and_then(|l| l.lines().next()).unwrap_or(&act.what)
    }

    /// ork has said which command it would end.
    pub fn waits(&mut self, work: u32, waiting: Waiting) {
        if let Some(command) = self.ready_command.get_mut(&work) {
            command.waiting = Some(waiting);
        }
    }

    /// Digits of a time are typed. They have no field of the window system.
    pub fn mode_of_time(&self) -> bool {
        matches!(self.field, Some(Field::Time { .. }))
    }

    pub fn ready(&self, ask: AskId) -> Option<Ready> {
        self.ready.get(&ask).copied()
    }

    pub fn words(&self, ask: AskId) -> &str {
        self.words.get(&ask).map_or("", String::as_str)
    }

    /// An answer that was just given, while its paper closes.
    pub fn given(&self, ask: AskId) -> Option<&Given> {
        self.given.iter().find(|g| g.ask == ask)
    }

    /// Another question of the same work is answered and waits for this one.
    pub fn waits_for_this(&self, ask: AskId) -> bool {
        self.given.iter().any(|g| g.ask.work == ask.work && !g.sent)
    }

    pub fn ready_way(&self, work: u32) -> Option<usize> {
        self.ready_way.get(&work).copied()
    }

    pub fn way(&self, work: u32) -> Option<Way> {
        self.ways.get(&work).map(|w| w.0)
    }

    /// What can be taken back, and for how many seconds.
    pub fn undoes(&self, clock: f64) -> Option<(&str, f64)> {
        let deed = self.deeds.last()?;
        let left = HOLD - (clock - deed.at);
        (left > 0.).then_some((&*deed.what, left))
    }

    /// When he did something last, on the clock of the window.
    pub fn has_done(&self) -> f64 {
        self.committed
    }

    pub fn said(&self, clock: f64) -> Option<&str> {
        let (words, at) = self.said.as_ref()?;
        (clock - at < SAID).then_some(words)
    }

    /// Seconds until something of it changes by itself.
    pub fn next_change(&self, clock: f64) -> Option<f64> {
        let deed = self.undoes(clock).map(|(_, left)| left.fract().max(0.05));
        let said = self.said(clock).map(|_| 0.5);
        let waits = self.given.iter().any(|g| !g.sent)
            || self.ways.values().any(|w| !w.2)
            || self.commands.values().any(|c| !c.2)
            || self.outs.values().any(|o| !o.1)
            || !self.news.is_empty();
        let due = waits.then_some(1.);
        [deed, said, due, self.unread(clock)]
            .into_iter()
            .flatten()
            .reduce(f64::min)
    }

    pub fn piece<'a>(&self, work: &'a Work) -> Option<&'a Piece> {
        work.in_order().get(self.piece).copied()
    }

    fn say(&mut self, world: &World, words: impl Into<String>) {
        self.said = Some((words.into(), world.clock));
    }
}

/// The ways out of a work that has ended.
pub fn ways(work: &Work, can: Can) -> Vec<Way> {
    let wrote = !work.lines.is_empty();
    let go_on = (wrote && can.go_on).then_some(Way::GoOn);
    let branch = (wrote && can.branch).then_some(Way::Branch);
    let again = can.again && work.facts.issue.is_some() && work.facts.job.is_some();
    let again = again.then_some(Way::Again);
    let all = [go_on, again, branch, Some(Way::Close)];
    all.into_iter().flatten().collect()
}

// What outlives the window.
impl Hand {
    /// Takes up what was written and not sent, and the works that he has closed.
    pub fn remember(&mut self, words: &BTreeMap<AskId, String>, closed: &BTreeSet<u32>) {
        self.words.clone_from(words);
        let close = |id: &u32| (*id, (Way::Close, f64::NEG_INFINITY, true));
        self.ways = closed.iter().map(close).collect();
    }

    pub fn all_words(&self) -> BTreeMap<AskId, String> {
        let mut words = self.words.clone();
        words.retain(|_, text| !text.trim().is_empty());
        words
    }

    /// Works that he has closed and that are not forgotten by ork yet.
    pub fn closed(&self, model: &Model) -> BTreeSet<u32> {
        let closed = self
            .ways
            .iter()
            .filter(|(_, way)| way.0 == Way::Close && way.2);
        let known = |id: &u32| model.works.is_empty() || model.find(*id).is_some();
        closed.map(|(id, _)| *id).filter(known).collect()
    }
}

// What the user does.
impl Hand {
    pub fn press(&mut self, key: Key, world: &World) -> Vec<Effect> {
        // Pressed twice by accident, it would go into the next thing.
        let again = world.clock - self.committed < TWICE;
        if key == Key::Enter && again && self.field.is_none() {
            return Vec::new();
        }
        let mode = self.mode(world);
        let paper = !matches!(mode, Mode::TroubleChosen) && self.field.is_none();
        if key == Key::Enter && paper && self.unread(world.clock).is_some() {
            return Vec::new();
        }
        let what = does(mode, key);
        let mut effects = Vec::new();
        if !matches!(what, Do::Nothing(_) | Do::Letter) {
            self.said = None;
        }
        self.act(what, key, world, &mut effects);
        if !matches!(what, Do::Commit | Do::Repair | Do::FieldEnter) {
            self.see_paper(true, world);
        }
        effects
    }

    /// A click ends the film too. Whether it also does what lies under it.
    pub fn end_film(&mut self, right_of_line: bool) -> bool {
        self.film.take().is_none() || right_of_line
    }

    fn act(&mut self, what: Do, key: Key, world: &World, effects: &mut Vec<Effect>) {
        match what {
            Do::Nothing(_) => {}
            Do::Later(words) => self.say(world, words),
            Do::New => self.begin_new(world, effects),
            Do::ProjectUp => self.project_by(-1, world, effects),
            Do::ProjectDown => self.project_by(1, world, effects),
            Do::OutOfQueue => match self.queued_at_hand(world) {
                Some(id) if self.is_at_ork(id) => {
                    self.say(world, AT_ORK);
                }
                work => self.ready_out = work,
            },
            Do::PartUp | Do::PartDown | Do::PartEnter | Do::PartOut => {
                effects.push(Effect::Part(what));
            }
            Do::FilmOut => self.film = None,
            Do::FilmAct => {
                self.film = None;
                let mode = self.mode(world);
                self.act(does(mode, key), key, world, effects);
            }
            Do::Letter => {
                let letter = key.sign().chars().next().filter(|_| key.sign().len() == 1);
                if self.mode_of_time() {
                    self.letter(letter.unwrap_or(' '), world);
                }
            }
            Do::Undo => self.undo(world, effects),
            Do::Enter => self.enter(world),
            Do::Out => self.out(),
            Do::Now => {
                self.view = View::All;
                self.now(world);
            }
            Do::Up => self.move_by(-1, world, effects),
            Do::Down => self.move_by(1, world, effects),
            Do::LinesUp => self.lines(-1, world, effects),
            Do::LinesDown => self.lines(1, world, effects),
            Do::Page => self.scroll_change(world.page.saturating_sub(2) as isize, world),
            Do::NextFile => self.next_file(world),
            Do::Yes => self.yes(world),
            Do::YesForAll => self.yes_for_all(world),
            Do::No => self.no(world),
            Do::Choose => self.choose(key, world),
            Do::Unready => self.unready(world),
            Do::Commit => self.commit(world),
            Do::Words => {
                if let Some(ask) = self.asked(world) {
                    self.field = Some(Field::Words(ask.id));
                    self.others = false;
                    effects.push(Effect::Write(self.words(ask.id).to_owned()));
                }
            }
            Do::Others => match self.asked(world) {
                Some(ask) if !ask.told.met.is_empty() => self.others = !self.others,
                _ => self.say(world, "No other work met this."),
            },
            Do::WayUp => self.way_by(-1, world),
            Do::WayDown => self.way_by(1, world),
            Do::Lift => match self.page(world).is_some_and(|w| !w.pieces.is_empty()) {
                true => self.lifted = true,
                false => self.say(
                    world,
                    "ork has not tried yet what happens without each piece.",
                ),
            },
            Do::PutBack => self.lifted = false,
            Do::PieceUp => self.piece_by(-1, world, effects),
            Do::PieceDown => self.piece_by(1, world, effects),
            Do::Brake => {
                self.leave_change();
                self.brake = Some(Brake::open(None, &self.holds));
            }
            Do::BrakeOne => self.brake_one(world),
            Do::Weaker | Do::Stronger => {
                if let Some(brake) = &mut self.brake {
                    let by = if what == Do::Stronger { 1 } else { -1 };
                    brake.pull(by, &self.holds, world.can);
                }
            }
            Do::Notch => {
                if let (Some(brake), Key::Digit(digit)) = (&mut self.brake, key)
                    && let Some(notch) = brake.steps(&self.holds, world.can).get(digit - 1)
                {
                    brake.notch = *notch;
                }
            }
            Do::BrakeNow => self.brake_now(world, effects),
            Do::BrakeLeave => self.brake = None,
            Do::Find => {
                self.brake = None;
                self.field = Some(Field::Find {
                    text: String::new(),
                    place: 0,
                    found: Found::default(),
                });
                effects.push(Effect::Write(String::new()));
            }
            Do::Time => {
                self.brake = None;
                self.field = Some(Field::Time {
                    digits: String::new(),
                    back: 0,
                    wrong: None,
                });
            }
            // With a question under the hand the day has its keys, and d still leads on.
            Do::Day if self.view != View::Day => {
                self.brake = None;
                self.now(world);
                self.view = View::Day;
                self.chosen = None;
            }
            Do::Day | Do::Weeks => {
                self.view = View::Weeks;
                self.day_back = 0;
            }
            Do::Before | Do::After => self.next_event(what == Do::After, world),
            Do::Play => self.speed = if self.speed > 0. { 0. } else { REPLAY },
            Do::Repair => {
                let sort = self.trouble.as_ref().map(|t| t.sort);
                match sort.filter(|s| world.can.repairs.contains(s)) {
                    Some(sort) => {
                        self.trouble = self.second.take();
                        self.committed = world.clock;
                        self.say(world, sort.repairing());
                        effects.push(Effect::Send(Order::Repair(sort)));
                    }
                    None => self.say(
                        world,
                        "ork has no command for this. The paper says what helps.",
                    ),
                }
            }
            Do::Sheet => self.sheet = true,
            Do::SheetOut => self.sheet = false,
            Do::FieldOut => {
                self.field = None;
                if self.view == View::Page && self.page == Page::Ready {
                    self.say(world, "n opens it again.");
                }
            }
            Do::FieldEnter => self.field_enter(world, effects),
            Do::FoundUp => self.found_by(-1),
            Do::FoundDown => self.found_by(1),
            Do::DayBefore => self.day_by(1),
            Do::DayAfter => self.day_by(-1),
        }
    }

    pub fn go_to(&mut self, at: Time, world: &World) {
        let start = world.model.span().map_or(at, |s| s.0);
        self.at = at.clamp(start.min(world.end), world.end);
        self.follows = at >= world.end;
        self.speed = 0.;
    }

    fn now(&mut self, world: &World) {
        self.go_to(world.end, world);
    }

    pub fn open(&mut self, id: u32) {
        if matches!(self.view, View::All | View::Day) {
            self.came_from = self.view;
        }
        self.view = View::One(id);
        self.seen.insert(id);
        self.chosen = Some(Pick::Work(id));
        self.piece = 0;
        self.lifted = false;
        self.others = false;
    }

    /// The hand goes to a question or a work, by the mouse.
    pub fn take(&mut self, pick: Pick) {
        self.chosen = Some(pick);
        self.others = false;
        if let Pick::Ask(id) = pick {
            self.open = Some(id);
            match self.view {
                View::One(work) if work != id.work => self.view = View::All,
                _ => {}
            }
        }
    }

    fn enter(&mut self, world: &World) {
        if let View::One(id) = self.view {
            self.view = View::Change(id);
            self.top_line = 0;
            return;
        }
        let id = self.at_hand(world);
        let first = || world.rows.first().copied();
        match id.or_else(first) {
            Some(id) => self.open(id),
            None => self.say(world, "Nothing is here to go into."),
        }
    }

    fn out(&mut self) {
        if self.trouble.is_some() && self.view != View::All {
            // Out of everything, to where it can be repaired.
            self.view = View::All;
            self.chosen = None;
        }
        match self.view {
            View::Change(id) => self.view = View::One(id),
            View::One(_) => self.view = self.came_from,
            View::Weeks => self.view = View::Day,
            // The window closes its pages itself.
            View::Page => {}
            View::Day => {
                self.view = View::All;
                self.chosen = None;
            }
            View::All => self.chosen = None,
        }
        self.others = false;
    }

    /// The brake is drawn on the works, and the whole change covers them.
    fn leave_change(&mut self) {
        match self.view {
            View::Change(id) => self.view = View::One(id),
            View::Day | View::Weeks => self.view = View::All,
            _ => {}
        }
    }

    fn move_by(&mut self, by: i32, world: &World, effects: &mut Vec<Effect>) {
        if let View::One(_) = self.view {
            return self.lines(by, world, effects);
        }
        if self.view == View::Weeks {
            return self.other_day(by, world);
        }
        let list = self.list(world);
        let Some(last) = list.len().checked_sub(1) else {
            return;
        };
        let here = self.pick(world);
        let here = here.and_then(|p| list.iter().position(|q| *q == p));
        let next = match here {
            Some(place) => (place as i32 + by).clamp(0, last as i32) as usize,
            None if by > 0 => 0,
            None => last,
        };
        self.take(list[next]);
    }

    /// After an hour or more he sees what became of it, when there is anything: the day, and the works
    /// that lead to it where things may move.
    pub fn came_back(&mut self, left: Time, moves: bool, world: &World) {
        let busy = self.view != View::All || self.field.is_some() || self.brake.is_some();
        let since = |at: Time| left < at && at <= world.end;
        let ended = |w: &Work| w.facts.ended.is_some_and(since);
        let asks = self.asks(world).iter().any(|a| since(a.from));
        if world.end - left >= LONG_AWAY && !busy && (asks || world.model.works.iter().any(ended)) {
            self.now(world);
            self.chosen = None;
            self.view = View::Day;
            let begin = world.clock;
            self.film = moves.then_some(Film { begin, left });
        }
    }

    /// Opens the field for new work, or the one that ork did not take, to be written again.
    fn begin_new(&mut self, world: &World, effects: &mut Vec<Effect>) {
        self.brake = None;
        if self.view != View::Page {
            self.view = View::All;
            self.chosen = None;
        }
        self.now(world);
        let refused = self.news.iter().position(|new| new.wrong.is_some());
        let refused = refused.map(|place| self.news.remove(place));
        let job = refused.as_ref().map(|new| &new.job);
        let job = job.or(self.last_project.as_ref());
        let project = world.projects.iter().position(|p| Some(&p.job) == job);
        let (text, wrong) = refused.map_or_else(Default::default, |new| (new.text, new.wrong));
        self.field = Some(Field::New {
            text: text.clone(),
            project: project.unwrap_or(0),
            wrong,
        });
        effects.push(Effect::Write(text));
        self.ask_where_to(world, effects);
    }

    fn ask_where_to(&self, world: &World, effects: &mut Vec<Effect>) {
        if let Some(Field::New { project, .. }) = &self.field
            && let Some(project) = world.projects.get(*project)
            && project.stands.is_none()
            && world.can.sentence
        {
            effects.push(Effect::Send(Order::WhereTo(project.job.clone())));
        }
    }

    fn project_by(&mut self, by: i32, world: &World, effects: &mut Vec<Effect>) {
        let many = world.projects.len() as i32;
        if many < 2 {
            return self.say(world, "ork knows only this project. Ctrl+K adds another.");
        }
        if let Some(Field::New { project, wrong, .. }) = &mut self.field {
            *project = (*project as i32 + by).rem_euclid(many) as usize;
            *wrong = None;
            self.last_project = Some(world.projects[*project].job.clone());
        }
        self.ask_where_to(world, effects);
    }

    fn give_new(&mut self, world: &World) {
        let Some(Field::New {
            text,
            project,
            wrong,
        }) = &mut self.field
        else {
            return;
        };
        let checked = new_work::check(text, world.projects.get(*project), world, &self.news);
        let (text, project) = match checked {
            Ok(checked) => checked,
            Err(why) => {
                *wrong = Some(why);
                return;
            }
        };
        self.field = None;
        self.given_new += 1;
        let id = FIRST_NEW + self.given_new;
        self.last_project = Some(project.job.clone());
        self.news.push(New {
            id,
            text,
            job: project.job.clone(),
            at: world.clock,
            sent: false,
            taken: None,
            wrong: None,
        });
        self.done(world, "the new work".into(), Undo::New(id));
    }

    /// ork has made a work of it.
    pub fn began(&mut self, id: u32, work: Option<u32>, clock: f64) {
        if let Some(new) = self.news.iter_mut().find(|new| new.id == id) {
            new.taken = Some((clock, work));
        }
    }

    /// Goes to the next day on which something was spent.
    fn other_day(&mut self, by: i32, world: &World) {
        let days = world.model.past.days(world.end);
        match day_beside(&days, self.day_back, by) {
            Some(back) => self.day_back = back,
            None if by > 0 => self.say(world, "This is today."),
            None => self.say(world, "ork knows nothing before this."),
        }
    }

    fn lines(&mut self, by: i32, world: &World, effects: &mut Vec<Effect>) {
        match self.view {
            View::Change(_) => self.scroll_change(by as isize * LINES_OF_CHANGE as isize, world),
            _ => effects.push(Effect::Lines(by * LINES)),
        }
    }

    pub fn scroll_change(&mut self, by: isize, world: &World) {
        let last = self.last_top(world);
        self.top_line = self.top_line.saturating_add_signed(by).min(last);
    }

    /// The first line in sight when the end of the change is.
    fn last_top(&self, world: &World) -> usize {
        let View::Change(id) = self.view else {
            return 0;
        };
        let rows = world.work(id).map_or(0, |w| change::rows(w, self.at).len());
        rows.saturating_sub(world.page.max(1))
    }

    fn next_file(&mut self, world: &World) {
        let View::Change(id) = self.view else {
            return;
        };
        let rows = world.work(id).map(|w| change::rows(w, self.at));
        let rows = rows.unwrap_or_default();
        let last = self.last_top(world);
        let next = rows
            .iter()
            .enumerate()
            .skip(self.top_line + 1)
            .find(|(_, r)| r.is_file())
            .map(|(place, _)| place.min(last));
        // After the last file comes the first one again.
        self.top_line = next.filter(|n| *n > self.top_line).unwrap_or(0);
    }

    fn yes(&mut self, world: &World) {
        if self.is_guarded(world) && self.pick(world).is_none() {
            self.ready_repair = true;
            return;
        }
        if self.failed_page(world).is_some() {
            return self.way_by(1, world);
        }
        if let Some((work, act)) = self.silent_at_hand(world) {
            let command = Command {
                start: act.start,
                asked: false,
                waiting: None,
            };
            self.ready_command.insert(work.id, command);
            return;
        }
        let Some(ask) = self.asked(world) else {
            return;
        };
        self.others = false;
        let before = self.ready(ask.id);
        let ready = match (&ask.told, before) {
            (Told { money: Some(_), .. }, Some(Ready::Steps(n))) => {
                Ready::Steps((n + 1).min(STEPS_OF_MONEY))
            }
            (Told { money: Some(_), .. }, _) => Ready::Steps(1),
            (told, Some(Ready::Choice(n))) if !told.choice.is_empty() => {
                Ready::Choice((n + 1) % told.choice.len())
            }
            (told, _) if !told.choice.is_empty() => Ready::Choice(0),
            (Told { file: Some(_), .. }, _) => Ready::Yes,
            (told, _) if told.can_go_on() => Ready::Yes,
            // Only words can answer it.
            _ => return self.say(world, "Only your own words can answer this. Press w."),
        };
        self.prepare(ask.id, ready, world);
    }

    fn prepare(&mut self, ask: AskId, ready: Ready, world: &World) {
        if self.ready.insert(ask, ready) == Some(ready) {
            self.say(world, "It is prepared. Enter does it.");
        }
        self.others = false;
    }

    fn yes_for_all(&mut self, world: &World) {
        match self.asked(world).filter(|a| a.told.all.is_some()) {
            Some(ask) => self.prepare(ask.id, Ready::YesForAll, world),
            None => self.say(world, "Only a file can be allowed for all works."),
        }
    }

    fn no(&mut self, world: &World) {
        if let Some(ask) = self.asked(world) {
            self.prepare(ask.id, Ready::No, world);
        }
    }

    fn choose(&mut self, key: Key, world: &World) {
        let Key::Digit(digit) = key else {
            return;
        };
        if let Some(work) = self.failed_page(world) {
            let many = ways(work, world.can).len();
            match digit <= many {
                true => {
                    let before = self.ready_way.insert(work.id, digit - 1);
                    if before == Some(digit - 1) {
                        self.say(world, "It is prepared. Enter does it.");
                    }
                }
                false => self.say(world, format!("There are only {many} ways.")),
            }
            return;
        }
        let Some(ask) = self.asked(world) else {
            return;
        };
        match ask.told.choice.len() {
            0 => self.say(world, "This question has no numbered answers."),
            many if digit > many => self.say(world, format!("There are only {many} answers.")),
            _ => self.prepare(ask.id, Ready::Choice(digit - 1), world),
        }
    }

    fn failed_page<'a>(&self, world: &World<'a>) -> Option<&'a Work> {
        self.page(world).filter(|w| self.failed(w))
    }

    fn way_by(&mut self, by: i32, world: &World) {
        let Some(work) = self.failed_page(world) else {
            return;
        };
        let many = ways(work, world.can).len() as i32;
        let next = match self.ready_way(work.id) {
            Some(place) => (place as i32 + by).rem_euclid(many),
            None if by > 0 => 0,
            None => many - 1,
        };
        self.ready_way.insert(work.id, next as usize);
    }

    fn unready(&mut self, world: &World) {
        if self.ready_out.is_some() {
            self.ready_out = None;
        } else if self.ready_repair {
            self.ready_repair = false;
        } else if let Some(work) = self.failed_page(world) {
            self.ready_way.remove(&work.id);
        } else if let Some(ask) = self.asked(world) {
            self.ready.remove(&ask.id);
        } else if let Some((work, _)) = self.silent_at_hand(world) {
            self.ready_command.remove(&work.id);
        }
    }

    fn commit(&mut self, world: &World) {
        if let Some(id) = self.ready_out.take() {
            return self.take_out(id, world);
        }
        if let Some(work) = self.failed_page(world) {
            let place = self.ready_way.remove(&work.id);
            if let Some(way) = place.and_then(|p| ways(work, world.can).get(p).copied()) {
                self.ways.insert(work.id, (way, world.clock, false));
                let what = format!("what you chose for L{}", work.id);
                self.done(world, what, Undo::Way(work.id));
            }
        } else if let Some(ask) = self.asked(world)
            && let Some(ready) = self.ready.remove(&ask.id)
        {
            self.give(ask, Give::Ready(ready), world);
        } else if let Some((work, _)) = self.silent_at_hand(world) {
            let seen = |c: &Command| c.waiting.is_some();
            if !self.ready_command.get(&work.id).is_some_and(seen) {
                return self.say(world, "ork still looks which command this is.");
            }
            let Some(command) = self.ready_command.remove(&work.id) else {
                return;
            };
            self.commands.insert(work.id, (command, world.clock, false));
            let undo = Undo::Command(work.id);
            self.done(world, "the end of this command".into(), undo);
        }
    }

    fn take_out(&mut self, id: u32, world: &World) {
        if self.is_at_ork(id) {
            return self.say(world, AT_ORK);
        }
        if let Some(place) = self.news.iter().position(|new| new.id == id) {
            self.news.remove(place);
            self.committed = world.clock;
            return self.deeds.retain(|deed| deed.undo != Undo::New(id));
        }
        self.outs.insert(id, (world.clock, false));
        self.chosen = None;
        self.done(world, format!("L{id} into the queue"), Undo::Queue(id));
    }

    fn give(&mut self, ask: &Ask, give: Give, world: &World) {
        let name = format!("L{}", ask.id.work);
        let what = match &give {
            Give::Words(_) => format!("your words to {name}"),
            Give::Ready(Ready::No) => format!("the no to {name}"),
            Give::Ready(_) if ask.told.file.as_ref().is_some_and(|f| f.rows.is_empty()) => {
                format!("the file for {name}")
            }
            Give::Ready(_) if ask.told.file.is_some() => format!("the line for {name}"),
            Give::Ready(Ready::Steps(_)) => format!("the money for {name}"),
            Give::Ready(_) => format!("the answer to {name}"),
        };
        self.given.retain(|g| g.ask != ask.id);
        self.given.push(Given {
            ask: ask.id,
            give,
            at: world.clock,
            sent: false,
        });
        self.open = None;
        if matches!(self.view, View::All | View::Day) {
            self.chosen = None;
        }
        self.done(world, what, Undo::Answer(ask.id));
    }

    fn done(&mut self, world: &World, what: String, undo: Undo) {
        self.committed = world.clock;
        self.deeds.push(Deed {
            what,
            at: world.clock,
            undo,
        });
    }

    fn undo(&mut self, world: &World, effects: &mut Vec<Effect>) {
        self.deeds.retain(|d| world.clock - d.at < HOLD);
        let Some(deed) = self.deeds.pop() else {
            return;
        };
        match deed.undo {
            Undo::Answer(id) => {
                let place = self.given.iter().position(|g| g.ask == id && !g.sent);
                let Some(given) = place.map(|p| self.given.remove(p)) else {
                    return;
                };
                match given.give {
                    Give::Ready(ready) => {
                        self.ready.insert(id, ready);
                    }
                    Give::Words(words) => {
                        self.words.insert(id, words);
                    }
                }
                self.open = Some(id);
                if self.view != View::One(id.work) {
                    self.view = View::All;
                    self.chosen = Some(Pick::Ask(id));
                }
            }
            Undo::Holds(before) => {
                let orders = before.orders_from(&self.holds);
                self.holds = *before;
                effects.extend(orders.into_iter().map(Effect::Send));
            }
            Undo::Way(work) => {
                self.ways.remove(&work);
            }
            Undo::Queue(work) => {
                self.outs.remove(&work);
            }
            Undo::New(id) => {
                let place = self.news.iter().position(|n| n.id == id && !n.sent);
                let Some(new) = place.map(|p| self.news.remove(p)) else {
                    return;
                };
                self.last_project = Some(new.job.clone());
                self.begin_new(world, effects);
                if let Some(Field::New { text, .. }) = &mut self.field {
                    text.clone_from(&new.text);
                }
                effects.retain(|e| !matches!(e, Effect::Write(_)));
                effects.push(Effect::Write(new.text));
            }
            Undo::Command(work) => {
                if let Some((command, ..)) = self.commands.remove(&work) {
                    self.ready_command.insert(work, command);
                }
            }
        }
    }

    /// What nobody can take back any more goes out.
    pub fn due(&mut self, world: &World) -> Vec<Order> {
        let late = |at: f64| world.clock - at >= HOLD;
        let mut orders = Vec::new();
        let open: Vec<u32> = self.asks(world).iter().map(|a| a.id.work).collect();
        let mut works: Vec<u32> = self.given.iter().map(|g| g.ask.work).collect();
        works.dedup();
        for work in works {
            let mine = |g: &&mut Given| g.ask.work == work && !g.sent;
            let late = self
                .given
                .iter()
                .filter(|g| g.ask.work == work && !g.sent)
                .all(|g| late(g.at));
            if !late || open.contains(&work) {
                continue;
            }
            let mut gives = Vec::new();
            for given in self.given.iter_mut().filter(mine) {
                given.sent = true;
                gives.push((given.ask, given.give.clone()));
            }
            if !gives.is_empty() {
                orders.push(Order::Answer(work, gives));
            }
        }
        for (work, (way, at, sent)) in &mut self.ways {
            if !*sent && late(*at) {
                *sent = true;
                orders.push(Order::Way(*work, *way));
            }
        }
        for (work, command) in &mut self.ready_command {
            if !std::mem::replace(&mut command.asked, true) {
                orders.push(Order::AskCommand(*work));
            }
        }
        for (work, (command, at, sent)) in &mut self.commands {
            if !*sent && late(*at) {
                *sent = true;
                let started = command.waiting.as_ref().map(|w| w.started.clone());
                orders.push(Order::EndCommand(*work, started.unwrap_or_default()));
            }
        }
        for (work, (at, sent)) in &mut self.outs {
            if !*sent && late(*at) {
                *sent = true;
                orders.push(Order::End(*work));
            }
        }
        for new in &mut self.news {
            if !new.sent && late(new.at) {
                new.sent = true;
                orders.push(Order::New(new.clone()));
            }
        }
        orders.extend(self.holds.due(world.clock));
        orders
    }

    /// ork did not take it: the question stands again, with the answer as it was.
    pub fn refused(&mut self, work: Option<u32>, why: &str, world: &World) {
        if let Some(new) = self.news.iter_mut().find(|new| Some(new.id) == work) {
            new.wrong = Some(why.to_owned());
            return;
        }
        self.holds.forget(work);
        self.say(world, why);
        let Some(work) = work else {
            return;
        };
        for given in std::mem::take(&mut self.given) {
            if given.ask.work != work {
                self.given.push(given);
                continue;
            }
            match given.give {
                Give::Ready(ready) => {
                    self.ready.insert(given.ask, ready);
                }
                Give::Words(words) => {
                    self.words.insert(given.ask, words);
                }
            }
        }
        self.ways.remove(&work);
        self.outs.remove(&work);
        self.commands.remove(&work);
        self.ready_command.remove(&work);
    }

    /// What ork holds back, as somebody may have told it elsewhere. What was done here in the last
    /// moments is newer than what ork says.
    pub fn learn(&mut self, all: Option<Held>, troubles: &[Trouble], world: &World) {
        if world.clock - self.committed < JUST_SENT {
            return;
        }
        self.trouble = troubles.first().cloned();
        self.second = troubles.get(1).cloned();
        self.holds.learn(all, world.model, self.at);
    }

    fn piece_by(&mut self, by: i32, world: &World, effects: &mut Vec<Effect>) {
        let many = self.page(world).map_or(0, |w| w.pieces.len()) as i32;
        match many {
            0 => effects.push(Effect::Lines(by * LINES)),
            _ => self.piece = (self.piece as i32 + by).rem_euclid(many) as usize,
        }
    }

    fn brake_one(&mut self, world: &World) {
        let id = self.at_hand(world);
        let Some(work) = id.and_then(|id| world.work(id)) else {
            return self.say(world, "Choose a work first, with ↑ ↓.");
        };
        self.now(world);
        if work.merged(self.at) {
            return self.say(world, "It is merged.");
        }
        if self.failed(work) {
            return self.say(world, "It has ended.");
        }
        if self.asks(world).iter().any(|a| a.id.work == work.id) {
            return self.say(world, "It already waits for your answer. x says no.");
        }
        self.leave_change();
        self.chosen = Some(Pick::Work(work.id));
        self.brake = Some(Brake::open(Some(work.id), &self.holds));
    }

    fn brake_now(&mut self, world: &World, effects: &mut Vec<Effect>) {
        let Some(brake) = self.brake.take() else {
            return;
        };
        let before = self.holds.clone();
        let what = self
            .holds
            .set(brake, world.can, self.at, world.clock, world.model);
        let orders = self.holds.orders_from(&before);
        effects.extend(orders.into_iter().map(Effect::Send));
        self.done(world, what, Undo::Holds(Box::new(before)));
    }

    fn next_event(&mut self, forward: bool, world: &World) {
        let all = world.model.works.iter().flat_map(Work::decisions);
        let next = match forward {
            true => all.filter(|t| *t > self.at + 1.).min_by(Time::total_cmp),
            false => all.filter(|t| *t < self.at - 1.).max_by(Time::total_cmp),
        };
        match next {
            Some(at) => self.go_to(at, world),
            None if forward => self.now(world),
            None => self.say(world, "ork knows nothing before this."),
        }
        if matches!(self.view, View::Day | View::Weeks) {
            self.view = View::All;
        }
    }

    fn found_by(&mut self, by: i32) {
        if let Some(Field::Find { place, found, .. }) = &mut self.field {
            let last = found.hits.len().saturating_sub(1) as i32;
            *place = (*place as i32 + by).clamp(0, last) as usize;
        }
    }

    pub fn point_at_found(&mut self, at: usize) {
        if let Some(Field::Find { place, .. }) = &mut self.field {
            *place = at;
        }
    }

    fn day_by(&mut self, by: i32) {
        if let Some(Field::Time { back, wrong, .. }) = &mut self.field {
            *back = (*back + by).max(0);
            *wrong = None;
        }
    }

    /// The text field has other words now.
    pub fn write(&mut self, words: &str, world: &World) {
        match &mut self.field {
            Some(Field::Words(id)) => {
                self.words.insert(*id, words.to_owned());
            }
            Some(Field::New { text, wrong, .. }) if text != words => {
                words.clone_into(text);
                *wrong = None;
            }
            Some(Field::Find { text, place, found }) if text != words => {
                *text = words.to_owned();
                *place = 0;
                *found = search(world.model, world.end, words);
            }
            _ => {}
        }
    }

    /// Any letter while a time is typed.
    pub fn letter(&mut self, letter: char, world: &World) {
        match letter.to_digit(10) {
            Some(digit) => self.digit(digit as u8, world),
            None => {
                if let Some(Field::Time { wrong, .. }) = &mut self.field {
                    *wrong = Some("Only digits, like 1942.".into());
                }
            }
        }
    }

    pub fn delete(&mut self) {
        if let Some(Field::Time { digits, wrong, .. }) = &mut self.field {
            digits.pop();
            *wrong = None;
        }
    }

    fn digit(&mut self, digit: u8, world: &World) {
        if let Some(Field::Time { digits, wrong, .. }) = &mut self.field {
            *wrong = None;
            digits.push(char::from(b'0' + digit));
            if digits.len() >= 4 {
                self.go_to_typed(world);
            }
        }
    }

    fn go_to_typed(&mut self, world: &World) {
        let Some(Field::Time {
            digits,
            back,
            wrong,
        }) = &mut self.field
        else {
            return;
        };
        let start = world.model.span().map_or(world.end, |s| s.0);
        match clock::typed(digits, *back, start, world.end, self.at) {
            Ok(typed) => {
                self.field = None;
                if matches!(
                    self.view,
                    View::One(_) | View::Change(_) | View::Day | View::Weeks
                ) {
                    self.view = View::All;
                }
                self.chosen = None;
                self.go_to(typed.at, world);
                if let Some(note) = typed.note {
                    self.say(world, note);
                }
            }
            Err(why) => {
                *wrong = Some(why);
                digits.clear();
            }
        }
    }

    fn field_enter(&mut self, world: &World, effects: &mut Vec<Effect>) {
        match &mut self.field {
            Some(Field::Words(id)) => {
                let id = *id;
                let words = self.words(id).trim().to_owned();
                if words.is_empty() {
                    return self.say(world, "Write something first, or close with Esc.");
                }
                let ask = self.asks(world).into_iter().find(|a| a.id == id);
                self.field = None;
                if let Some(ask) = ask {
                    self.words.remove(&id);
                    self.ready.remove(&id);
                    self.give(ask, Give::Words(words), world);
                }
            }
            Some(Field::Time { digits, wrong, .. }) => match digits.len() {
                4.. => self.go_to_typed(world),
                _ => *wrong = Some("Type four digits, like 1942.".into()),
            },
            Some(Field::Find { place, found, .. }) => {
                let Some(hit) = found.hits.get(*place).cloned() else {
                    return self.say(world, "Nothing found.");
                };
                self.field = None;
                self.view = View::All;
                self.open(hit.work);
                match hit.line {
                    Some(line) => {
                        self.go_to(hit.at + 1., world);
                        effects.push(Effect::Line(hit.work, line));
                    }
                    None if hit.is_title() => self.now(world),
                    None => self.go_to(hit.at + 1., world),
                }
                self.hit = Some((hit, self.at)).filter(|(hit, _)| !hit.is_title());
            }
            Some(Field::New { .. }) => self.give_new(world),
            Some(Field::Line(_)) => effects.push(Effect::Part(Do::PartEnter)),
            None => {}
        }
    }
}

#[cfg(test)]
#[path = "hand_tests.rs"]
mod tests;
