//! What the user has chosen, prepared, typed and done, and what each key makes of it. It draws
//! nothing and sends nothing: it says what has to be sent, once the time to take it back is over.
mod acts;
mod asks;
mod brakes;
mod command;
mod ended;
mod fields;
mod going;
mod mode;
mod queue;

use std::collections::{BTreeMap, BTreeSet};

pub use acts::{Done, Give, Order, Ready, Step, Way};
pub use asks::Lost;
pub use ended::ways;

use super::ask::AskId;
use super::brake::{Brake, Held, Holds, Notch};
use super::find::{Found, Hit};
use super::keys::{Do, Key, Mode};
use super::look::HOLD;
use super::model::{Act, Model, Piece, Time, Work};
use super::new_work::Project;
use super::space::View;
use super::start::Line;
use super::trouble::{Sort, Trouble};
use crate::format::sentence;
use crate::keep::Kept;
use acts::{Acts, Command, On, What};

/// What can be sent to ork, and what only the recorded works can show.
#[derive(Clone, Copy, PartialEq, Debug)]
pub struct Can {
    /// End a step that runs and keep the work.
    pub stop_now: bool,
    /// Stop all works at once, after their step or now.
    pub pause_all: bool,
    /// Start a work that has ended from its beginning.
    pub again: bool,
    /// Open an issue from a sentence, and start a work on it.
    pub sentence: bool,
    /// End a command and let its agent go on.
    pub end_command: bool,
    /// End a work only while it still waits for its start.
    pub only_queued: bool,
}

impl Can {
    pub const fn all_or_nothing(all: bool) -> Self {
        Self {
            stop_now: all,
            pause_all: all,
            again: all,
            sentence: all,
            end_command: all,
            only_queued: all,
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

/// What the window has to do beside drawing.
#[derive(Clone, PartialEq, Debug)]
pub enum Effect {
    Send(Order),
    Repair(Sort),
    /// Move the code of the opened work by so many lines.
    Lines(i32),
    /// Put a line of a work into the middle.
    Line(u32, u32),
    /// Give the text field to the user, with these words in it.
    Write(String),
    /// On the pages of the start and of ork itself, which the window has.
    Part(Do),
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
    Act(On),
    Holds(Box<Holds>),
}

#[derive(Clone, PartialEq, Debug)]
struct Deed {
    what: String,
    at: f64,
    undo: Undo,
}

/// A sentence of the window beside the time.
#[derive(Clone, PartialEq, Debug)]
struct Said {
    words: String,
    at: f64,
    /// Something went wrong, so it stands until he presses a key.
    stands: bool,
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
    /// All that he has prepared or done and that goes out after its time.
    acts: Acts,
    /// The stops go out at once.
    pub holds: Holds,
    pub brake: Option<Brake>,
    /// What can be taken back, the newest last.
    deeds: Vec<Deed>,
    /// What the user has written for a question and not given.
    words: BTreeMap<AskId, String>,
    lost: BTreeMap<AskId, Lost>,
    /// New work that ork did not take, and what he has typed for one and not given, with its project.
    refused_new: Vec<super::new_work::New>,
    typed_new: Option<(String, String)>,
    given_new: u32,
    /// The project of the last new work.
    last_project: Option<String>,
    piece: usize,
    pub lifted: bool,
    /// The first line in sight of the whole change.
    pub top_line: usize,
    pub field: Option<Field>,
    pub sheet: bool,
    said: Option<Said>,
    seen: BTreeSet<u32>,
    /// When something was done last, on the clock of the window.
    committed: f64,
    /// From then on ork knows better than this window what is held back.
    knows_better: f64,
    /// When a typed time has led somewhere.
    arrived: f64,
    /// The paper in sight, and since when, on the clock of the window. Where he went by himself it
    /// counts as read.
    paper: Option<(Paper, f64)>,
    /// What was found, and the time to which that led. It is shown as long as that stands on the line.
    hit: Option<(Hit, Time)>,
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
/// So many seconds the way back takes.
pub const FILM: f64 = 4.;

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
            acts: Acts::default(),
            holds: Holds::default(),
            brake: None,
            deeds: Vec::new(),
            words: BTreeMap::new(),
            lost: BTreeMap::new(),
            refused_new: Vec::new(),
            typed_new: None,
            given_new: 0,
            last_project: None,
            piece: 0,
            lifted: false,
            top_line: 0,
            field: None,
            sheet: false,
            said: None,
            seen: BTreeSet::new(),
            committed: f64::NEG_INFINITY,
            knows_better: f64::NEG_INFINITY,
            arrived: f64::NEG_INFINITY,
            paper: None,
            hit: None,
            trouble: None,
            second: None,
            day_back: 0,
        }
    }
}

// What stands.
impl Hand {
    /// Keeps the open question open when another one comes before it, and lets go of what is gone.
    pub fn settle(&mut self, world: &World) {
        if let Some(open) = self.open_ask(world) {
            self.open = Some(open.id);
        }
        self.leave_what_is_over(world);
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

    /// So many seconds until he can have read the paper that came. What he has prepared he has read.
    pub fn unread(&self, clock: f64) -> Option<f64> {
        let (paper, since) = self.paper?;
        let prepared = match paper {
            Paper::Trouble(_) => false,
            Paper::Ask(id) => self.acts.ready(On::Ask(id)).is_some() && self.lost(id).is_none(),
        };
        let left = since + UNREAD - clock;
        (!prepared && left > 0.).then_some(left)
    }

    /// The trouble, where its paper lies: not while he is in something else or has something ready.
    pub fn trouble_here(&self) -> Option<&Trouble> {
        let mut prepared = self.acts.all_ready();
        let ready = prepared.any(|on| matches!(on, On::Ask(_) | On::Command(_)));
        let busy = self.field.is_some() || self.brake.is_some() || ready;
        let here = self.view == View::All && self.follows && !busy;
        self.trouble.as_ref().filter(|_| here)
    }

    /// Since when all works stand still, because something is to be repaired.
    pub fn all_stand(&self) -> Option<&Trouble> {
        let stops = |t: &&Trouble| self.follows && !t.sort.lets_work();
        self.trouble.as_ref().filter(stops)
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
        let said = self.said.as_ref()?;
        (said.stands || clock - said.at < SAID).then_some(&said.words)
    }

    /// Seconds until something of it changes by itself.
    pub fn next_change(&self, clock: f64) -> Option<f64> {
        let deed = self.undoes(clock).map(|(_, left)| left.fract().max(0.05));
        let goes = |said: &&Said| !said.stands && clock - said.at < SAID;
        let said = self.said.as_ref().filter(goes).map(|_| 0.5);
        let waits = self.acts.waits() || self.new_works().next().is_some();
        let due = waits.then_some(1.);
        [deed, said, due, self.unread(clock)]
            .into_iter()
            .flatten()
            .reduce(f64::min)
    }

    pub fn say(&mut self, world: &World, words: impl Into<String>) {
        self.tell(words.into(), world, false);
    }

    /// What went wrong. It stands until he presses a key.
    pub fn warn(&mut self, words: &str, world: &World) {
        self.said = None;
        self.tell(sentence(words), world, true);
    }

    /// Nothing smaller takes the place of a warning.
    fn tell(&mut self, words: String, world: &World, stands: bool) {
        if !self.said.as_ref().is_some_and(|said| said.stands) {
            let at = world.clock;
            self.said = Some(Said { words, at, stands });
        }
    }
}

// What outlives the window.
impl Hand {
    /// Takes up what was written and not sent, and the works that he has put away.
    pub fn remember(&mut self, kept: &Kept) {
        self.words.clone_from(&kept.words);
        for work in &kept.closed {
            self.acts.know(On::Ended(*work), What::Way(Way::Close));
        }
        self.take_up_new(&kept.new);
    }
}

// What he does to ork.
impl Hand {
    /// What Enter, x and → act on, if there is anything.
    fn at_stake(&self, world: &World) -> Option<On> {
        if let Some(work) = self.failed_page(world) {
            return Some(On::Ended(work.id));
        }
        if let Some(ask) = self.asked(world) {
            return Some(On::Ask(ask.id));
        }
        if let Some(id) = self.queued_at_hand(world) {
            return Some(On::Queued(id));
        }
        let (work, _) = self.silent_at_hand(world)?;
        Some(On::Command(work.id))
    }

    fn unready(&mut self, world: &World) {
        let Some(on) = self.at_stake(world) else {
            return;
        };
        if let On::Ask(ask) = on {
            self.lost.remove(&ask);
        }
        // Of several answers only the last one goes back.
        if let Some(What::Answer(Give::Picks(mut picks, _))) = self.acts.unprepare(on)
            && picks.pop().is_some()
            && !picks.is_empty()
        {
            self.acts
                .prepare(on, What::Answer(Give::Picks(picks, None)));
        }
    }

    fn commit(&mut self, world: &World) {
        let Some((on, what)) = self
            .at_stake(world)
            .and_then(|on| Some((on, self.acts.ready(on)?.clone())))
        else {
            return;
        };
        match (on, what) {
            (On::Queued(id), _) => self.take_out(id, world),
            (On::Ask(_), What::Answer(Give::Picks(_, None))) => {
                self.say(world, "One more question is open. Choose its answer too.");
            }
            (On::Ask(_), What::Answer(give)) => {
                if let Some(ask) = self.asked(world) {
                    self.give(ask, give, world);
                }
            }
            (On::Ended(work), way) => {
                self.do_it(on, way, format!("what you chose for L{work}"), world);
            }
            (_, What::EndCommand(Command { waiting: None, .. })) => {
                self.say(world, "ork still looks which command this is.");
            }
            (_, command) => self.do_it(on, command, "the end of this command".into(), world),
        }
    }

    /// From now on it is shown as true. It goes out when nobody takes it back.
    fn do_it(&mut self, on: On, what: What, name: String, world: &World) {
        self.acts.hold(on, what, world.clock);
        self.done(world, name, Undo::Act(on));
    }

    fn done(&mut self, world: &World, what: String, undo: Undo) {
        self.committed = world.clock;
        self.knows_better = world.clock + JUST_SENT;
        self.deeds.push(Deed {
            what,
            at: world.clock,
            undo,
        });
    }

    fn undo(&mut self, world: &World, effects: &mut Vec<Effect>) {
        self.deeds.retain(|d| world.clock - d.at < HOLD);
        let on = match self.deeds.pop().map(|deed| deed.undo) {
            None => return,
            Some(Undo::Holds(before)) => return self.take_back_brake(*before, effects),
            Some(Undo::Act(on)) => on,
        };
        match (on, self.acts.undo(on)) {
            (On::Ask(ask), Some(What::Answer(give))) => self.take_back_answer(ask, give),
            (_, Some(What::New(new))) => {
                self.open_new(new.text, Some(new.job), None, world, effects);
            }
            (On::Command(_), Some(command)) => _ = self.acts.prepare(on, command),
            _ => {}
        }
    }

    pub fn has_something_to_send(&self) -> bool {
        !self.acts.is_empty()
    }

    /// What nobody can take back any more goes out.
    pub fn due(&mut self, world: &World) -> Vec<Order> {
        self.leave_a_queue(world);
        let mut orders = self.questions_about_commands();
        orders.extend(self.acts.due(world.clock));
        orders
    }

    /// ork has said yes.
    pub fn taken(&mut self, order: &Order) {
        if let Some(on) = order.on() {
            self.acts.take_in(on);
        }
    }

    /// ork did not do it, so it is not true. `reached` is whether ork ever got it.
    pub fn refused(&mut self, order: &Order, why: &str, reached: bool, world: &World) {
        let why = match reached {
            true => why.to_owned(),
            false => format!("{} did not reach ork. {why}", order.name()),
        };
        // What is held back is again what ork says.
        self.knows_better = world.clock;
        match order {
            Order::HoldAll(_) => self.holds.forget(None),
            Order::Hold(work, _) | Order::End(work) => {
                self.holds.forget(Some(*work));
                // Taking back another stop must not bring this one again.
                for deed in &mut self.deeds {
                    if let Undo::Holds(before) = &mut deed.undo {
                        before.forget(Some(*work));
                    }
                }
            }
            // Nobody knows what would be ended.
            Order::AskCommand(work) => _ = self.acts.unprepare(On::Command(*work)),
            _ => {}
        }
        let refused = order.on().map(|on| (on, self.acts.refuse(on)));
        match refused {
            Some((On::Ask(ask), Some(What::Answer(give)))) => {
                self.lose_answer(ask, give, &why, !reached);
            }
            Some((_, Some(What::New(mut new)))) => {
                new.wrong = Some(why);
                return self.refused_new.push(new);
            }
            _ => {}
        }
        self.warn(&why, world);
    }

    /// What ork holds back, as somebody may have told it elsewhere. What was done here in the last
    /// moments is newer than what ork says.
    pub fn learn(&mut self, all: Option<Held>, troubles: &[Trouble], world: &World) {
        if world.clock < self.knows_better {
            return;
        }
        self.trouble = troubles.first().cloned();
        self.second = troubles.get(1).cloned();
        self.holds.learn(all, world.model, self.at);
    }
}

#[cfg(test)]
mod tests;
