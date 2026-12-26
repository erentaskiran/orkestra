//! The window: it gives the hand of the user what he presses, and draws what comes of it.
mod bar;
mod ork;
mod show;
mod stage;
#[cfg(test)]
mod tests;

use std::cell::RefCell;
use std::collections::BTreeMap;
use std::path::Path;
use std::sync::Arc;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use gpui_kit::component::input::{Input, InputEvent, InputState, Textarea, TextareaState};
use gpui_kit::component::{Size, Theme, ThemeMode};
use gpui_kit::prelude::*;
use gpui_kit::{
    App, ClickEvent, Context, Entity, FocusHandle, Focusable, KeyDownEvent, KeystrokeEvent,
    MouseButton, MouseDownEvent, MouseMoveEvent, MouseUpEvent, ScrollEvent, StyleRefinement,
    Subscription, Window, canvas, div, px,
};

use super::ask::AskId;
use super::axis::{Axis, Fold};
use super::band::Band;
use super::caps::{Click, Places};
use super::client::{self, Client, Wire};
use super::far::Far;
use super::feed::{Feed, Folder, News};
use super::frame;
use super::hand::{Can, Effect, Field, Give, Hand, Order, Pick, Ready, TWICE, World};
use super::keys::{Do, Key, Mode};
use super::look::*;
use super::model::{Model, Time, Work};
use super::motion::Spring;
use super::new_work::{self, FIRST_NEW, Project};
use super::outbox::Reply;
use super::paint::{self, Moment, PICTURE};
use super::pen::{Masks, Pen, Type, wrap};
use super::places::Rows;
use super::question::{FieldPlace, Question};
use super::river::River;
use super::say;
use super::source::NEVER;
use super::space::View;
use super::start;
use super::strokes;
use super::trouble::{self, Trouble};
use super::watch::Missing;
use crate::keep::{Keeper, Kept};
use crate::machine::Step;
use crate::model::Day;
use crate::wire::Waiting;
use crate::{format, ork as program};
use ork::Setup;

/// How often the folder is looked at.
const LOOK: Duration = Duration::from_millis(250);
/// A frame that was wanted for so long and is not drawn: nobody sees the window.
const UNSEEN: f64 = 1.;
/// So often the works that are over since long are looked for.
const CLEANS: f64 = 120.;
/// Between two frames on a machine without a graphics card.
const SLOW_FRAME: Duration = Duration::from_millis(33);
const FAST_ZOOM: f64 = 1.6;
/// So many notches of the wheel, each within these seconds after the one before, leave now.
const NOTCHES: f32 = 3.;
const TURN: f64 = 0.5;
/// A jump in time has arrived when so many seconds are left.
const ARRIVED: f32 = 0.05;
/// Now goes on in steps of a second, or a little more when the window is busy.
const BEATS: f64 = 2.5;
/// The field for his own words grows to so many lines.
const LINES_OF_FIELD: usize = 5;

struct Tools {
    masks: Masks,
    far: Far,
    places: Places,
}

/// What the mouse button went down on, and all that decides what a click there does.
#[derive(PartialEq)]
struct Pressed {
    click: Click,
    part: Option<start::Does>,
    mode: Mode,
    pick: Option<Pick>,
    asked: Option<AskId>,
}

pub struct Strings {
    focus: FocusHandle,
    model: Model,
    fold: Fold,
    /// How far a work had come when ork was asked last for what it has kept of it.
    kept: BTreeMap<u32, (bool, usize)>,
    /// None shows recorded works: nothing is sent, and now is their last event.
    wire: Option<Wire>,
    trouble: Vec<String>,
    /// ork answers, and has no work yet.
    no_work_yet: bool,
    old_ork: bool,
    /// What ork said last, and what stops the works by that.
    day_of_ork: Option<Arc<Day>>,
    stops: Vec<Trouble>,
    setup: Setup,
    projects: Vec<Project>,
    keeper: Keeper,
    /// Why nobody sees what the agents do.
    missing: Option<Missing>,
    loaded: bool,
    can: Can,

    hand: Hand,
    /// What the hand has under it, from the last frame.
    pick: Option<Pick>,
    asked: Option<AskId>,
    questions_now: Vec<AskId>,
    /// None follows the system.
    dark: Option<bool>,
    /// The fields for his own words and for what he looks for.
    words: Entity<TextareaState>,
    finder: Entity<InputState>,
    field_place: Option<FieldPlace>,
    /// How many lines the field for new work has.
    lines_of_new: usize,
    _listens: Vec<Subscription>,

    bands: BTreeMap<u32, Band>,
    /// The edition of each merged work and how many lines it has.
    lines_of_merged: RefCell<BTreeMap<u32, (u64, usize)>>,
    /// The works that have a place of ork, or had it last.
    rows: Rows,
    river: River,
    questions: BTreeMap<AskId, Question>,
    /// Lines that an answer has let in and that no agent has written yet.
    lent: BTreeMap<AskId, u32>,
    /// A line that was found, until it is in the middle of its work.
    shows: Option<(u32, u32)>,
    /// The size of the window for which the papers know what they need.
    need_of: (f32, f32),
    /// The first row in sight of a long list, and the lines of a whole change that have room.
    first_row: usize,
    page: usize,
    /// The time on the line when the window lost the focus.
    left: Option<Time>,
    pointed: Option<u32>,
    /// When the wheel was turned last over the time, and how far without a pause.
    turned: (f64, f32),
    line: Spring,
    /// Logarithms of the seconds in sight and of those that run evenly.
    depth: Spring,
    bend: Spring,
    /// A depth that the user has chosen instead of the one of the view.
    zoomed: Option<f64>,
    /// How far the scale of time still is from where it goes to, in seconds, after a jump.
    behind: Spring,
    /// The time on the line in the last frame, on the drawn scale.
    drawn: f64,
    /// 1 while the day stands, one work has the window, its whole change is shown, the user looks for
    /// something, and when the one work is over.
    day: Spring,
    page_in: Spring,
    weeks: Spring,
    one: Spring,
    change: Spring,
    finds: Spring,
    finished: Spring,
    /// How far the teeth of the brake have come out.
    brakes: Spring,
    top_line: Spring,
    size: (f32, f32),
    /// Where the page begins in the window. Events and what is painted count from the window.
    corner: (f32, f32),
    /// The bar of the window is held, so the next move takes the window along.
    carries: bool,
    /// What the mouse button went down on, until it comes up.
    pressed: Option<Pressed>,
    /// The button went down on the river, so time follows the pointer.
    pulls: bool,
    axis: Option<Axis>,
    /// Lent to the pen while it draws.
    tools: Option<Tools>,
    begin: Instant,
    last_frame: f64,
    /// Since when a frame is wanted that was not drawn yet.
    wants_frame: Option<f64>,
    cleaned: f64,
    /// The last things are done.
    closed: bool,
    /// When a click has last prepared something.
    prepared: f64,
    /// Without a graphics card: the next frame is already on its way.
    waits: bool,
    /// At rest: the next second of an answer will be drawn.
    sleeps: bool,
    /// Time has jumped since the last frame, so nothing "just happened".
    jumped: bool,
    /// The same for single works, of which the events came only now.
    first_seen: Vec<u32>,
}

impl Strings {
    /// The recorded works of a folder, or without one those of ork as they are now.
    pub fn open(folder: Option<&Path>, window: &mut Window, cx: &mut Context<Self>) -> Self {
        let keeper = Keeper::open(program::env);
        if let Some(folder) = folder {
            return Self::new(Folder::new(folder), None, keeper, window, cx);
        }
        let (client, wire) = Client::open(program::here);
        Self::new(client, Some(wire), keeper, window, cx)
    }

    fn new(
        mut feed: impl Feed,
        wire: Option<Wire>,
        keeper: Keeper,
        window: &mut Window,
        cx: &mut Context<Self>,
    ) -> Self {
        let focus = cx.focus_handle();
        focus.focus(window, cx);
        cx.spawn_in(window, async move |this, cx| {
            let first = cx.background_spawn(async move {
                let mut model = Model::default();
                let mut news = feed.news();
                news.tell(&mut model);
                (feed, model, news)
            });
            let (mut feed, model, news) = first.await;
            let open = this.update_in(cx, |this, window, cx| this.load(model, news, window, cx));
            if open.is_err() {
                return;
            }
            loop {
                cx.background_executor().timer(LOOK).await;
                let look = cx.background_spawn(async move {
                    let news = feed.news();
                    (feed, news)
                });
                let (back, news) = look.await;
                feed = back;
                let took = this.update_in(cx, |this, window, cx| this.take(news, window, cx));
                if took.is_err() {
                    return;
                }
            }
        })
        .detach();
        #[cfg(feature = "measure")]
        super::measure::run(window, cx);
        let words = cx.new(|cx| TextareaState::new(window, cx).auto_grow(1, LINES_OF_FIELD));
        let finder = cx.new(|cx| InputState::new(window, cx));
        let this = cx.entity().downgrade();
        let listens = vec![
            cx.subscribe(&words, |this, field, event: &InputEvent, cx| {
                if let InputEvent::Change = event {
                    let text = field.read(cx).value().to_string();
                    this.write(&text, cx);
                }
            }),
            cx.subscribe(&finder, |this, field, event: &InputEvent, cx| {
                if let InputEvent::Change = event {
                    let text = field.read(cx).value().to_string();
                    this.write(&text, cx);
                }
            }),
            cx.observe_window_activation(window, |this, window, cx| {
                if !window.is_window_active() {
                    this.left = Some(this.end());
                    return;
                }
                this.setup.guide.came_back(Instant::now());
                this.pump_setup(window, cx);
                if let Some(left) = this.left.take() {
                    let slow = window.gpu_specs().is_some_and(|g| g.is_software_emulated);
                    let moves = !slow && !cx.reduce_motion();
                    this.come_back(left, moves, cx);
                }
            }),
            cx.on_app_quit(|this: &mut Self, _| {
                this.last_things();
                std::future::ready(())
            }),
            cx.observe_window_appearance(window, |this, window, cx| this.dress(window, cx)),
            // The keys that belong to the window and not to the field, before the field takes them.
            cx.intercept_keystrokes(move |event, window, cx| {
                let took = this.update(cx, |this, cx| this.over_field(event, window, cx));
                if took.unwrap_or(false) {
                    cx.stop_propagation();
                }
            }),
        ];
        let still = Spring::new(0.);
        let kept = keeper.kept().clone();
        let live = wire.is_some();
        let mut hand = Hand::default();
        if live {
            hand.remember(&kept);
        }
        let closing = cx.weak_entity();
        window.on_window_should_close(cx, move |_, cx| {
            closing.update(cx, |this, _| this.last_things()).ok();
            true
        });
        let mut this = Self {
            focus,
            model: Model::default(),
            fold: Fold::default(),
            // The recorded works show everything. What ork can do is known from its first news.
            can: Can::all_or_nothing(wire.is_none()),
            wire,
            kept: BTreeMap::new(),
            trouble: Vec::new(),
            no_work_yet: false,
            old_ork: false,
            day_of_ork: None,
            stops: Vec::new(),
            setup: Setup::new(kept.setup, window, cx),
            projects: Vec::new(),
            keeper,
            missing: None,
            loaded: false,
            hand,
            pick: None,
            asked: None,
            questions_now: Vec::new(),
            dark: kept.dark.filter(|_| live),
            words,
            finder,
            field_place: None,
            lines_of_new: 1,
            _listens: listens,
            bands: BTreeMap::new(),
            lines_of_merged: RefCell::default(),
            rows: Rows::default(),
            river: River::default(),
            questions: BTreeMap::new(),
            lent: BTreeMap::new(),
            shows: None,
            need_of: (0., 0.),
            first_row: 0,
            page: 1,
            left: None,
            pointed: None,
            turned: (0., 0.),
            line: still,
            depth: still,
            bend: still,
            zoomed: None,
            behind: still,
            drawn: 0.,
            day: still,
            page_in: still,
            weeks: still,
            one: still,
            change: still,
            finds: still,
            finished: still,
            brakes: still,
            top_line: still,
            size: (0., 0.),
            corner: (0., 0.),
            carries: false,
            pressed: None,
            pulls: false,
            axis: None,
            tools: Some(Tools {
                masks: Masks::new(),
                far: Far::new(),
                places: Places::default(),
            }),
            begin: Instant::now(),
            last_frame: 0.,
            wants_frame: None,
            cleaned: 0.,
            closed: false,
            prepared: f64::NEG_INFINITY,
            waits: false,
            sleeps: false,
            jumped: true,
            first_seen: Vec::new(),
        };
        this.dress(window, cx);
        this.pump_setup(window, cx);
        this
    }

    /// Gives the fields the colours and the type of this window.
    fn dress(&self, window: &Window, cx: &mut Context<Self>) {
        let dark = self.is_dark(window);
        let mode = match dark {
            true => ThemeMode::Dark,
            false => ThemeMode::Light,
        };
        Theme::change(mode, None, cx);
        let look = Look::of(dark);
        Theme::update(cx, |theme| {
            theme.font_family = VOICE.into();
            theme.colors.foreground = look.ink;
            theme.colors.muted_foreground = look.dim;
            theme.colors.background = look.ground;
            theme.colors.caret = look.ink;
            theme.colors.selection = look.ink.opacity(0.25);
            theme.colors.ring = look.dim;
            theme.colors.window_border = look.rule;
            theme.window_radius = px(10.);
        });
        cx.notify();
    }

    fn load(&mut self, model: Model, news: News, window: &mut Window, cx: &mut Context<Self>) {
        self.model = model;
        // A client has nothing to show until ork has answered.
        self.loaded = self.wire.is_none();
        self.jumped = true;
        self.learn(news);
        self.follow();
        self.settle_setup(window, cx);
        cx.notify();
    }

    fn take(&mut self, mut news: News, window: &mut Window, cx: &mut Context<Self>) {
        self.pump_setup(window, cx);
        // Not while a frame is drawn: a window that nobody sees draws none.
        self.send_what_is_due();
        self.keep(cx);
        self.look_as_often_as_seen();
        self.forget_old_works();
        let beat = self.wire.is_some() && self.has_moved_on();
        if news.is_empty() && !beat {
            return;
        }
        if news.again {
            // Their lines have other numbers now.
            self.bands.clear();
            self.river.forget();
            self.lent.clear();
            self.kept.clear();
        }
        self.jumped |= news.again || self.model.works.is_empty();
        self.first_seen.append(&mut news.first_seen(&self.model));
        news.tell(&mut self.model);
        self.learn(news);
        self.follow();
        self.read_opened();
        self.settle_setup(window, cx);
        self.wants_frame.get_or_insert(self.clock());
        cx.notify();
    }

    fn send_what_is_due(&mut self) {
        if self.hand.has_something_to_send() {
            let orders = self.with_hand(|hand, world| hand.due(world));
            self.send(orders);
        }
    }

    /// What waits to go out has to know the newest state, seen or not.
    fn look_as_often_as_seen(&self) {
        let waits = |since: f64| self.clock() - since > UNSEEN;
        let unseen = self.wants_frame.is_some_and(waits);
        if let Some(wire) = &self.wire {
            wire.is_unseen(unseen && !self.hand.has_something_to_send());
        }
    }

    fn forget_old_works(&mut self) {
        let now = self.clock();
        if self.wire.is_none() || now - self.cleaned < CLEANS {
            return;
        }
        self.cleaned = now;
        let end = self.end();
        let hand = &self.hand;
        let waits = |w: &Work| hand.waits_for_choice(w);
        self.model.forget_old(end, hand.opened(), waits);
        // The past of one that only has its facts is read again when it is opened.
        let here = |id: &u32| self.model.find(*id).is_some_and(|w| w.edition > 1);
        self.kept.retain(|id, _| here(id));
        self.lines_of_merged.get_mut().retain(|id, _| here(id));
    }

    /// The opened work is read as ork has kept it, once it is over or when no event shows its lines.
    fn read_opened(&mut self) {
        let Some(id) = self.hand.opened() else {
            return;
        };
        let (Some(wire), Some(work)) = (&self.wire, self.model.find(id)) else {
            return;
        };
        let over = work.facts.ended.is_some();
        let come = (over, work.facts.spans.len());
        if (over || work.lines.is_empty()) && self.kept.insert(id, come) != Some(come) {
            wire.open(id);
            if over && work.units.is_empty() {
                wire.replay(id);
            }
        }
    }

    /// Whether the time that stands on the line is an old one: while works run each second counts.
    fn has_moved_on(&self) -> bool {
        let runs = self.model.works.iter().any(|w| w.runs(self.hand.at));
        let step = if runs { 1. } else { 60. };
        self.hand.follows && (self.end() / step).floor() > (self.hand.at / step).floor()
    }

    fn learn(&mut self, news: News) {
        if let Some(trouble) = news.trouble {
            self.loaded |= trouble.is_empty();
            self.no_work_yet = news.no_work_yet;
            self.old_ork = news.old_ork;
            self.trouble = trouble;
        }
        if let Some(missing) = news.missing {
            // Nothing is wrong with it, so he hears it once.
            if missing == Some(Missing::OldOrk) {
                let update = self.setup.guide.update(&self.setup.home);
                let how = update.map_or("", |_| " Ctrl+K updates it.");
                let words = format!("Live code needs a newer ork.{how}");
                self.with_hand(|hand, world| hand.say(world, words));
            }
            self.missing = missing.filter(|m| *m != Missing::OldOrk);
        }
        if let Some(can) = news.can {
            self.can = can;
        }
        if let Some(day) = news.day {
            self.day_of_ork = Some(day);
            self.look_for_trouble();
        }
        news.replies.into_iter().for_each(|reply| self.hear(reply));
    }

    fn hear(&mut self, reply: Reply) {
        match reply {
            Reply::Taken(order) => self.hand.taken(&order),
            Reply::Refused {
                order,
                why,
                reached,
            } => self.with_hand(|hand, world| hand.refused(&order, &why, reached, world)),
            Reply::Slow(order) => {
                let words = format!("ork still works on this: {}.", order.name());
                self.with_hand(|hand, world| hand.warn(&words, world));
            }
            Reply::StillRuns(words) => self.with_hand(|hand, world| hand.warn(&words, world)),
            Reply::Waits(work, waiting) => self.hand.waits(work, waiting),
            Reply::Began(id, work) => self.hand.began(id, work, self.clock()),
            Reply::Stands(job, stands) => {
                let mut projects = self.projects.iter_mut();
                if let Some(project) = projects.find(|p| p.job == job) {
                    project.stands = Some(stands);
                }
            }
        }
    }

    fn look_for_trouble(&mut self) {
        let Some(day) = &self.day_of_ork else {
            return;
        };
        let machine = self.setup.guide.machine.as_ref();
        self.stops = trouble::all(day, machine, &self.stops);
        let before = std::mem::take(&mut self.projects);
        self.projects = new_work::projects(day, machine, before);
        let (held, stops) = (client::held(day), self.stops.clone());
        self.with_hand(|hand, world| hand.learn(held, &stops, world));
    }

    fn to_keep(&self) -> Kept {
        Kept {
            dark: self.dark,
            words: self.hand.unsent_words(),
            new: self.hand.unsent_new(&self.projects),
            closed: self.hand.put_aside(|id| self.is_known(id)),
            setup: self.setup.guide.memory.clone(),
        }
    }

    /// Before ork has said which works there are, each may be one.
    fn is_known(&self, id: u32) -> bool {
        let over = &self.model.past.over;
        over.is_empty() || over.contains_key(&id) || self.model.find(id).is_some()
    }

    /// Writes to the disk what has changed, away from the window. Recorded works leave no trace.
    fn keep(&mut self, cx: &mut Context<Self>) {
        if self.wire.is_none() || self.closed {
            return;
        }
        if let Some(save) = self.keeper.changed(self.to_keep()) {
            cx.background_spawn(async move { save.run() }).detach();
        }
    }

    /// The window goes: what could still be taken back goes out now, and what ork does not take is
    /// written down for the next start.
    fn last_things(&mut self) {
        if self.wire.is_none() || std::mem::replace(&mut self.closed, true) {
            return;
        }
        let orders = self.with_hand(|hand, world| {
            let clock = world.clock + HOLD;
            hand.due(&World { clock, ..*world })
        });
        self.send(orders);
        // The wait for ork can be cut off from outside.
        self.keep_now();
        let replies = self.wire.as_mut().map(|wire| wire.outbox.close());
        for reply in replies.into_iter().flatten() {
            self.hear(reply);
        }
        self.keep_now();
        self.setup.end_with_window();
    }

    fn keep_now(&mut self) {
        if let Some(save) = self.keeper.last(self.to_keep()) {
            save.run();
        }
    }

    fn follow(&mut self) {
        let works = self.model.works.iter();
        let units = works.flat_map(|w| w.units.iter().map(move |u| (w, u)));
        let busy = units.map(|(work, unit)| {
            let end = if unit.end < NEVER {
                unit.end
            } else {
                work.last()
            };
            (unit.start, end)
        });
        let busy: Vec<(Time, Time)> = busy.collect();
        let last = busy.iter().map(|b| b.1).fold(Time::NEG_INFINITY, Time::max);
        let fold = Fold::new(busy.into_iter().chain(self.rests_since(last)));
        if self.fold != fold {
            // What was done last stays where it is.
            if last.is_finite() {
                self.drawn += fold.drawn(last) - self.fold.drawn(last);
            }
            self.fold = fold;
        }
        if self.hand.follows {
            self.hand.at = self.end();
        }
    }

    /// While nothing works, the hours since then fold as well: the end of the fold goes on in steps, so
    /// that the scale is not another one every second.
    fn rests_since(&self, last: Time) -> Option<(Time, Time)> {
        let open = |w: &Work| w.facts.ended.is_none() && w.units.iter().any(|u| u.end == NEVER);
        if self.wire.is_none() || !last.is_finite() || self.model.works.iter().any(open) {
            return None;
        }
        let end = last + ((self.end() - last) / IDLE).floor() * IDLE;
        (end > last).then_some((end, end))
    }

    fn clock(&self) -> f64 {
        self.begin.elapsed().as_secs_f64()
    }

    fn end(&self) -> Time {
        if self.wire.is_some() {
            let now = SystemTime::now().duration_since(UNIX_EPOCH);
            return now.map_or(0., |since| since.as_secs_f64());
        }
        self.model.span().map_or(0., |s| s.1)
    }

    /// The works that the arrows go through: the rows, or in the day what is over.
    fn choices(&self) -> Vec<u32> {
        let guests = self.guests();
        let ids = |keep: &dyn Fn(&super::space::Guest) -> bool| -> Vec<u32> {
            guests.iter().filter(|g| keep(g)).map(|g| g.id).collect()
        };
        if self.hand.view != View::Day {
            let asks = |id: &u32| guests.iter().any(|g| g.id == *id && g.asks);
            let rows = self.rows.works().iter().copied();
            return rows.filter(|id| !asks(id)).chain(self.queue()).collect();
        }
        let over = self.hand.ended(&self.model);
        let mut over: Vec<u32> = over.iter().map(|w| w.id).collect();
        let mut merged = ids(&|g| g.merged);
        merged.reverse();
        over.append(&mut merged);
        over
    }

    fn with_hand<R>(&mut self, act: impl FnOnce(&mut Hand, &World) -> R) -> R {
        let rows = self.choices();
        let world = World {
            model: &self.model,
            end: self.end(),
            clock: self.clock(),
            rows: &rows,
            projects: &self.projects,
            page: self.page,
            can: self.can,
        };
        let result = act(&mut self.hand, &world);
        self.pick = self.hand.pick(&world);
        self.asked = self.hand.asked(&world).map(|a| a.id);
        self.questions_now = self.hand.asks(&world).iter().map(|a| a.id).collect();
        result
    }

    fn send(&mut self, orders: Vec<Order>) {
        for order in orders {
            if let (None, Order::AskCommand(id)) = (&self.wire, &order) {
                self.answer_from_the_record(*id);
            }
            let sent = self
                .wire
                .as_ref()
                .map(|w| w.outbox.send(&order, &self.model, self.can));
            if let Some(Err(why)) = sent {
                self.with_hand(|hand, world| hand.refused(&order, &why, true, world));
            }
        }
    }

    /// Of recorded works there is no ork to ask.
    fn answer_from_the_record(&mut self, id: u32) {
        let work = self.model.find(id);
        if let Some((_, act)) = work.and_then(|w| say::silent(w, self.hand.at)) {
            let waiting = Waiting {
                started: String::new(),
                line: act.what.to_string(),
            };
            self.hand.waits(id, waiting);
        }
    }

    fn press(&mut self, key: Key, window: &mut Window, cx: &mut Context<Self>) {
        if key == Key::N && self.hand.view == View::All && self.lacks_issues() {
            return self.show_ork(Some(Step::Work), window, cx);
        }
        let (view, at) = (self.hand.view, self.hand.at);
        let leaves = key == Key::Escape && self.line_holds_nobody(cx);
        let effects = self.with_hand(|hand, world| hand.press(key, world));
        for effect in effects {
            match effect {
                Effect::Repair(sort) => self.repair(sort, window, cx),
                Effect::Send(order) => self.send(vec![order]),
                Effect::Lines(by) => {
                    if !self.scroll_question(by.signum() * 2)
                        && let View::One(id) = self.hand.view
                        && let Some(band) = self.bands.get_mut(&id)
                    {
                        band.scroll(by as f32);
                    }
                }
                Effect::Line(work, line) => self.shows = Some((work, line)),
                Effect::Write(words) => self.begin_field(words, window, cx),
                Effect::Part(what) => self.part(what, window, cx),
            }
        }
        if leaves {
            self.part(Do::PartOut, window, cx);
        }
        self.after(view, at);
        // What he has given is on the disk before it can get lost.
        self.keep(cx);
        if self.hand.field.is_none() || self.hand.mode_of_time() {
            self.focus.focus(window, cx);
        }
        cx.notify();
    }

    /// In the page of a work, while its question has more words than room.
    fn scroll_question(&mut self, by: i32) -> bool {
        let asked = self.asked.filter(|_| self.hand.opened().is_some());
        let question = asked.and_then(|id| self.questions.get_mut(&id));
        question.is_some_and(|question| question.scroll(by))
    }

    fn after(&mut self, view: View, at: Time) {
        if self.hand.view != view {
            self.zoomed = None;
            if let Some(id) = self.hand.opened() {
                self.model.bring_back(id);
            }
            self.read_opened();
        }
        self.jumped |= self.hand.at != at;
    }

    fn begin_field(&mut self, words: String, window: &mut Window, cx: &mut Context<Self>) {
        if let Some(Field::Find { .. }) = self.hand.field {
            self.finder.update(cx, |field, cx| {
                field.set_value(words, window, cx);
                field.focus(window, cx);
            });
        } else {
            let hint = match self.hand.field {
                Some(Field::New { .. }) => new_work::hint(self.can),
                _ => "Your answer, in your words",
            };
            self.words.update(cx, |field, cx| {
                field.set_placeholder(hint, window, cx);
                field.set_value(words, window, cx);
                field.focus(window, cx);
            });
        }
    }

    fn write(&mut self, words: &str, cx: &mut Context<Self>) {
        self.with_hand(|hand, world| hand.write(words, world));
        cx.notify();
    }

    fn writes(&self) -> bool {
        self.hand.field.is_some() && !self.hand.mode_of_time()
    }

    fn over_field(
        &mut self,
        event: &KeystrokeEvent,
        window: &mut Window,
        cx: &mut Context<Self>,
    ) -> bool {
        if !self.writes() || event.keystroke.modifiers.modified() {
            return false;
        }
        let key = match (event.keystroke.key.as_str(), &self.hand.field) {
            ("enter", _) => Key::Enter,
            ("escape", _) => Key::Escape,
            (_, Some(Field::Words(_))) => return false,
            ("up", _) => Key::Up,
            ("down", _) => Key::Down,
            _ => return false,
        };
        self.press(key, window, cx);
        true
    }

    fn key(&mut self, event: &KeyDownEvent, window: &mut Window, cx: &mut Context<Self>) {
        let stroke = &event.keystroke;
        let keys = stroke.modifiers;
        if keys.control && !keys.alt && !keys.platform {
            match stroke.key.as_str() {
                "k" => self.show_ork(None, window, cx),
                "t" => self.next_theme(window, cx),
                "i" => self.show_told(window, cx),
                "v" => {
                    let there = cx.read_from_clipboard().and_then(|item| item.text());
                    if let Some(text) = there {
                        self.type_into_page(text.trim(), window, cx);
                    }
                }
                _ => {}
            }
            return;
        }
        if self.writes()
            || keys.alt
            || keys.platform
            || !(self.loaded || self.hand.view == View::Page)
        {
            return;
        }
        let letter = stroke.key_char.as_deref();
        let writes = letter.filter(|l| !l.trim().is_empty() && !l.contains(char::is_control));
        if writes.is_some_and(|letter| self.type_into_page(letter, window, cx)) {
            return;
        }
        if self.hand.mode_of_time() {
            match (stroke.key.as_str(), letter.and_then(|l| l.chars().next())) {
                ("backspace", _) => self.hand.delete(),
                ("enter" | "escape" | "up" | "down", _) | (_, None) => {
                    if let Some(key) = Key::of(&stroke.key, letter, keys.shift) {
                        self.press(key, window, cx);
                    }
                }
                (_, Some(letter)) => {
                    let (view, at) = (self.hand.view, self.hand.at);
                    self.with_hand(|hand, world| hand.letter(letter, world));
                    self.after(view, at);
                }
            }
            return cx.notify();
        }
        match (letter, Key::of(&stroke.key, letter, keys.shift)) {
            (_, Some(key)) => self.press(key, window, cx),
            (Some("+" | "="), None) => self.zoom(FAST_ZOOM, cx),
            (Some("-"), None) => self.zoom(1. / FAST_ZOOM, cx),
            _ => {}
        }
    }

    /// One movement from eight hours to one edit.
    pub fn zoom(&mut self, factor: f64, cx: &mut Context<Self>) {
        let depth = self.zoomed.unwrap_or_else(|| self.sight().0);
        self.zoomed = Some((depth / factor).clamp(NEAREST, DEEPEST));
        cx.notify();
    }

    /// He was away from the time on the line that is `left`.
    pub(super) fn come_back(&mut self, left: Time, moves: bool, cx: &mut Context<Self>) {
        self.with_hand(|hand, world| hand.came_back(left, moves, world));
        // Everything but the wall stands there from the first frame.
        self.jumped |= self.hand.film.is_some();
        cx.notify();
    }

    fn pressed_at(&mut self, x: f32, y: f32, cx: &App) -> Option<Pressed> {
        let click = self.tools.as_ref().and_then(|t| t.places.at(x, y))?;
        let part = match click {
            Click::Part(place) => self.does_of(place, cx),
            _ => None,
        };
        let mode = self.with_hand(|hand, world| hand.mode(world));
        Some(Pressed {
            click,
            part,
            mode,
            pick: self.pick,
            asked: self.asked,
        })
    }

    fn mouse_down(&mut self, x: f32, y: f32, cx: &mut Context<Self>) {
        (self.pressed, self.pulls) = (None, false);
        // The second click of two would press what has just come under it.
        if self.clock() - self.prepared < TWICE {
            return;
        }
        let line = self.axis.map_or(0., |a| a.line);
        if !self.hand.end_film(x > line) {
            return cx.notify();
        }
        self.pressed = self.pressed_at(x, y, cx);
        if self.pressed.is_none() {
            self.pulls = true;
            let view = self.hand.view;
            self.pull(x, y);
            self.see_paper(view, cx);
        }
    }

    /// Only a button that comes up where it went down does something, and only what stood there.
    fn mouse_up(&mut self, x: f32, y: f32, window: &mut Window, cx: &mut Context<Self>) {
        self.pulls = false;
        let Some(pressed) = self.pressed.take() else {
            return;
        };
        if self.pressed_at(x, y, cx).as_ref() == Some(&pressed) {
            self.click(pressed.click, window, cx);
            self.keep_focus(window, cx);
        }
    }

    /// The open field has the focus and else the page, whatever was pressed.
    fn keep_focus(&self, window: &mut Window, cx: &mut Context<Self>) {
        let field = match self.hand.field.as_ref().filter(|_| self.writes()) {
            Some(Field::Line(line)) => self.setup.field(*line).map(|f| f.focus_handle(cx)),
            Some(Field::Find { .. }) => Some(self.finder.focus_handle(cx)),
            Some(_) => Some(self.words.focus_handle(cx)),
            None => None,
        };
        let focus = field.unwrap_or_else(|| self.focus.clone());
        if !focus.contains_focused(window, cx) {
            focus.focus(window, cx);
        }
    }

    fn see_paper(&mut self, view: View, cx: &mut Context<Self>) {
        self.with_hand(|hand, world| hand.see_paper(true, world));
        self.after(view, self.hand.at);
        cx.notify();
    }

    fn click(&mut self, click: Click, window: &mut Window, cx: &mut Context<Self>) {
        let view = self.hand.view;
        match click {
            Click::Key(key) => {
                let state = |hand: &mut Hand, world: &World| (hand.mode(world), hand.has_done());
                let before = self.with_hand(state);
                self.press(key, window, cx);
                let after = self.with_hand(state);
                if before.1 != after.1 || before.0 != after.0 && after.0.is_prepared() {
                    self.prepared = self.clock();
                }
                return;
            }
            // A click into the page does not end what he writes.
            _ if self.hand.brake.is_some() => {}
            Click::Part(place) => return self.click_part(place, window, cx),
            Click::Retry => {
                if let Some(wire) = &self.wire {
                    wire.retry();
                }
            }
            Click::Ork => return self.show_ork(None, window, cx),
            Click::Open(id) => self.hand.open(id),
            Click::Pick(Pick::Work(id)) if self.pick == Some(Pick::Work(id)) => {
                self.hand.open(id);
            }
            Click::Pick(pick) => self.hand.take(pick),
            Click::DayBack(back) => self.hand.day_back = back,
            Click::Found(place) => {
                self.hand.point_at_found(place);
                return self.press(Key::Enter, window, cx);
            }
        }
        self.see_paper(view, cx);
    }

    /// Takes the time under the pointer to the line.
    fn pull(&mut self, x: f32, y: f32) {
        let k = super::space::scale(self.size.0, self.size.1);
        let mode = self.with_hand(|hand, world| hand.mode(world));
        let free = matches!(
            mode,
            Mode::Rows | Mode::Past | Mode::Question | Mode::QuestionReady
        );
        let over = y > (TOP - 34.) * k && y < self.size.1 - BOTTOM * k;
        if let Some(axis) = self.axis.filter(|a| x < a.line - 6. && free && over) {
            let at = self.fold.time(axis.drawn(x));
            self.with_hand(|hand, world| hand.go_to(at, world));
            self.jumped = true;
        }
    }

    fn on_page(&self, at: gpui_kit::Point<gpui_kit::Pixels>) -> (f32, f32) {
        (
            f32::from(at.x) - self.corner.0,
            f32::from(at.y) - self.corner.1,
        )
    }

    fn point(&mut self, event: &MouseMoveEvent, cx: &mut Context<Self>) {
        let (x, y) = self.on_page(event.position);
        // The desktop may keep for itself that the button came up.
        if event.pressed_button != Some(MouseButton::Left) {
            (self.pressed, self.pulls) = (None, false);
        }
        let place = self.tools.as_ref().and_then(|t| t.places.at(x, y));
        if self.pulls && place.is_none() {
            self.pull(x, y);
            return cx.notify();
        }
        let pointed = match place {
            Some(Click::Open(id)) => Some(id),
            _ => None,
        };
        if self.pointed != pointed {
            self.pointed = pointed;
            cx.notify();
        }
    }

    fn wheel(&mut self, event: &ScrollEvent, window: &mut Window, cx: &mut Context<Self>) {
        let notches = f32::from(event.delta.pixel_delta(px(20.)).y) / 60.;
        let line = self.axis.map_or(0., |a| a.line);
        let right = self.on_page(event.position).0 > line;
        if event.modifiers.control {
            return self.zoom((f64::from(notches) * 0.25).exp(), cx);
        }
        if self.hand.field.is_some()
            || self.hand.brake.is_some()
            || self.hand.sheet
            || self.hand.film.is_some()
        {
            return;
        }
        match self.hand.view {
            View::One(id) => {
                let by = (-notches * 3.).round() as i32;
                if !(right && self.scroll_question(by))
                    && let Some(band) = self.bands.get_mut(&id)
                {
                    band.scroll(-notches * 3.);
                }
            }
            View::Change(_) => {
                let by = (-notches * 3.).round() as isize;
                self.with_hand(|hand, world| hand.scroll_change(by, world));
            }
            View::All if right => {
                let rows = (notches.abs() * 3.).ceil() as usize;
                self.first_row = match notches > 0. {
                    true => self.first_row.saturating_sub(rows),
                    false => self.first_row + rows,
                };
                if let Some(Pick::Work(_)) = self.pick {
                    self.press(Key::Escape, window, cx);
                }
            }
            View::All => {
                // One notch by accident does not leave now, where a question may wait.
                let (now, shift) = (self.clock(), event.modifiers.shift);
                let before = if now - self.turned.0 < TURN {
                    self.turned.1
                } else {
                    0.
                };
                self.turned = (now, before + notches.abs());
                if self.hand.follows && !shift && self.turned.1 < NOTCHES {
                    return;
                }
                let at = self.hand.at + f64::from(notches) * WHEEL;
                self.with_hand(|hand, world| hand.go_to(at, world));
                self.jumped = true;
            }
            View::Day | View::Weeks | View::Page => {}
        }
        cx.notify();
    }

    /// The text field where the last frame has left room for it.
    fn field(&self) -> Option<gpui_kit::Div> {
        let place = self.field_place.filter(|_| self.writes())?;
        let area = div()
            .absolute()
            .left(px(place.left))
            .top(px(place.top))
            .w(px(place.width))
            .font_family(if place.size >= LARGE_FROM {
                LARGE_VOICE
            } else {
                VOICE
            });
        let size = px(place.size);
        Some(match &self.hand.field {
            Some(Field::Line(_)) => return None,
            Some(Field::Find { .. }) => area.child(
                Input::new(&self.finder)
                    .aria_label("Find")
                    .appearance(false)
                    .text_size(size)
                    .line_height(size * 1.4)
                    .h(size * 1.5)
                    .px_0(),
            ),
            field => area.child(
                Textarea::new(&self.words)
                    .aria_label(match field {
                        Some(Field::New { .. }) => "New work",
                        _ => "Your answer",
                    })
                    .appearance(false)
                    .text_size(size)
                    .line_height(size * 1.4)
                    // It keeps some room above and beside its first line for itself.
                    .mt(size * -0.3)
                    .ml(-Size::Medium.input_px())
                    .p_0()
                    .pb(size * 0.4),
            ),
        })
    }
}

#[cfg(feature = "measure")]
impl Strings {
    pub fn has_an_answer(&self) -> bool {
        self.loaded || !self.trouble.is_empty()
    }

    pub fn now(&self) -> Time {
        self.hand.at
    }

    pub fn go_to(&mut self, at: Time) {
        self.with_hand(|hand, world| hand.go_to(at, world));
        self.jumped = true;
    }

    /// The recorded works go on by themselves, so many times faster than they did.
    pub fn play(&mut self, speed: f64) {
        self.hand.speed = speed;
        self.hand.follows = false;
    }

    pub fn view(&mut self, view: View) {
        match view {
            View::One(id) => self.hand.open(id),
            view => self.hand.view = view,
        }
        self.zoomed = None;
    }

    pub fn zoom_to(&mut self, depth: f64) {
        self.zoomed = Some(depth);
    }

    pub fn color(&mut self, dark: bool, window: &Window, cx: &mut Context<Self>) {
        self.dark = Some(dark);
        self.dress(window, cx);
    }

    /// Where a key is drawn, so that the mouse can press it.
    pub fn place_of(&self, key: Key) -> Option<(f32, f32)> {
        self.tools.as_ref()?.places.of(key)
    }

    pub fn click_at(&mut self, at: (f32, f32), window: &mut Window, cx: &mut Context<Self>) {
        self.mouse_down(at.0, at.1, cx);
        self.mouse_up(at.0, at.1, window, cx);
    }

    /// The hand goes to the next work, and after the last one to the first.
    pub fn take_turns(&mut self) {
        let before = self.pick;
        self.with_hand(|hand, world| hand.press(Key::Down, world));
        if self.pick == before {
            let first = self.choices().first().copied();
            if let Some(id) = first {
                self.hand.take(Pick::Work(id));
            }
        }
    }
}

impl Render for Strings {
    fn render(&mut self, window: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        let frame = self.advance(window, cx);
        let this = cx.entity();
        let area = canvas(
            |_, _, _| (),
            move |_, (), window, cx| {
                this.update(cx, |this, cx| this.paint(&frame, window, cx));
            },
        );
        let whole = StyleRefinement::default().absolute().size_full();
        let river = self.river.view().map(|view| view.cached(whole));
        let bar = self.bar(window, cx);
        let above = bar.as_ref().map_or(0., |_| bar::HEIGHT);
        let page = div()
            .absolute()
            .top(px(above))
            .bottom_0()
            .left_0()
            .right_0()
            .track_focus(&self.focus)
            .on_key_down(cx.listener(|this, event, window, cx| this.key(event, window, cx)))
            .on_any_mouse_down(cx.listener(|this, _, window, _| {
                // Else the press gives the page the focus, and the desktop may keep the release.
                if this.writes() {
                    window.prevent_default();
                }
            }))
            .on_mouse_down(
                MouseButton::Left,
                cx.listener(|this, event: &MouseDownEvent, window, cx| {
                    // There the desktop makes the window wider.
                    if bar::is_on_edge(event.position, window) {
                        (this.pressed, this.pulls) = (None, false);
                        return;
                    }
                    let (x, y) = this.on_page(event.position);
                    this.mouse_down(x, y, cx);
                }),
            )
            // Another field takes it when the press begins there and does nothing.
            .capture_any_mouse_up(cx.listener(|this, _, window, cx| this.keep_focus(window, cx)))
            .on_mouse_up(
                MouseButton::Left,
                cx.listener(|this, event: &MouseUpEvent, window, cx| {
                    let (x, y) = this.on_page(event.position);
                    this.mouse_up(x, y, window, cx);
                }),
            )
            .on_mouse_move(cx.listener(|this, event, _, cx| this.point(event, cx)))
            .on_scroll(cx.listener(|this, event, window, cx| this.wheel(event, window, cx)))
            .children(river)
            .child(area.size_full().absolute())
            .children(self.field())
            .children(self.page_fields());
        div().size_full().relative().child(page).children(bar)
    }
}
