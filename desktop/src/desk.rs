use gpui_kit::component::input::{InputEvent, InputState, TextareaState};
use gpui_kit::prelude::*;
use gpui_kit::{
    ClipboardItem, Context, Entity, FocusHandle, MouseButton, MouseMoveEvent, MouseUpEvent, Pixels,
    Point, ScrollHandle, Subscription, Window, div, px,
};
use std::time::{Duration, Instant};

use crate::act::{Act, Acts};
use crate::bar;
use crate::feed::{Answer, Feed, Read, Want};
use crate::keep::{Keeper, Kept};
use crate::lack::Held;
use crate::model::{Group, State, Time, Work};
use crate::ork::{self, Call, Trouble};
use crate::score::View;
use crate::setup::Setup;
use crate::theme::{self, BASE, Palette, TEXT};
use crate::wire;

/// How many days "the last days" are.
pub const DAYS: u32 = 7;

pub struct Desk {
    pub feed: Feed,
    pub acts: Acts,
    pub keeper: Keeper,
    pub days: u32,
    visible: bool,
    /// Set once the first answer has chosen what the window opens on.
    opened: bool,
    pub dark: bool,
    pub selected: Option<u32>,
    pub focus: FocusHandle,
    pub filter: Entity<InputState>,
    pub answer: Entity<TextareaState>,
    pub command: Entity<InputState>,
    pub palette_open: bool,
    pub palette_at: usize,
    pub score_height: Option<f32>,
    pub resizing: bool,
    /// The mouse went down on the bar of the window.
    pub moving: bool,
    /// How far the rows of the score are scrolled up, when they do not all fit.
    pub score_offset: f32,
    /// Set when the selection moved, so that the score brings its row into sight once.
    pub score_follows: bool,
    pub view: Option<View>,
    /// Where the mouse is on the page, while it is over the score.
    pub hover: Option<Point<Pixels>>,
    /// The work that just changed, for a short glow in the score.
    pub changed: Option<(u32, Instant)>,
    /// Whether the whole request of the chosen work is shown.
    pub whole_request: bool,
    pub copied: Option<(String, Instant)>,
    pub list_scroll: ScrollHandle,
    pub detail_scroll: ScrollHandle,
    pub setup: Setup,
    _subscriptions: Vec<Subscription>,
}

impl Desk {
    pub fn new(window: &mut Window, cx: &mut Context<Self>) -> Self {
        let filter = cx.new(|cx| InputState::new(window, cx).placeholder("Filter"));
        let command = cx.new(|cx| InputState::new(window, cx).placeholder("Type a command"));
        let answer = cx.new(|cx| TextareaState::new(window, cx).auto_grow(1, 6));
        let keeper = Keeper::open(crate::ork::env);
        let Kept {
            dark,
            drafts,
            setup,
        } = keeper.kept().clone();
        let setup = Setup::new(setup, window, cx);
        theme::dress_inputs(dark, cx);
        let desk = cx.weak_entity();
        let closing = desk.clone();
        window.on_window_should_close(cx, move |_, cx| {
            closing.update(cx, |desk, _| desk.last_things()).ok();
            true
        });
        let mut subscriptions = vec![
            cx.on_app_quit(|desk: &mut Self, _| {
                desk.last_things();
                std::future::ready(())
            }),
            cx.subscribe_in(&filter, window, Self::on_filter),
            cx.subscribe_in(&command, window, Self::on_command),
            cx.subscribe_in(&answer, window, Self::on_answer),
            window.observe_window_visibility(move |visibility, window, cx| {
                desk.update(cx, |desk, cx| {
                    desk.visible = visibility.is_visible();
                    desk.pump(window, cx);
                })
                .ok();
            }),
        ];
        subscriptions.extend(setup.subscribe(window, cx));
        subscriptions.push(cx.observe_window_activation(window, |desk, window, cx| {
            if window.is_window_active() {
                desk.setup.guide.came_back(Instant::now());
                desk.pump_setup(desk.visible, window, cx);
            }
        }));
        let focus = cx.focus_handle();
        focus.focus(window, cx);

        cx.spawn_in(window, async move |desk, cx| {
            let mut beat = 0u32;
            loop {
                cx.background_executor()
                    .timer(Duration::from_millis(250))
                    .await;
                beat = beat.wrapping_add(1);
                let tick = desk.update_in(cx, |desk, window, cx| {
                    desk.pump(window, cx);
                    desk.pump_setup(desk.visible, window, cx);
                    if beat.is_multiple_of(4) {
                        desk.keep(cx);
                        if desk.visible {
                            cx.notify();
                        }
                    }
                });
                if tick.is_err() {
                    break;
                }
            }
        })
        .detach();

        let mut desk = Self {
            feed: Feed::default(),
            acts: Acts::new(drafts),
            keeper,
            days: 1,
            visible: true,
            opened: false,
            dark,
            selected: None,
            focus,
            filter,
            answer,
            command,
            palette_open: false,
            palette_at: 0,
            score_height: None,
            resizing: false,
            moving: false,
            score_offset: 0.,
            score_follows: false,
            view: None,
            hover: None,
            changed: None,
            whole_request: false,
            copied: None,
            list_scroll: ScrollHandle::new(),
            detail_scroll: ScrollHandle::new(),
            setup,
            _subscriptions: subscriptions,
        };
        desk.pump(window, cx);
        desk.pump_setup(true, window, cx);
        desk
    }

    /// Shows this day as if ork had just told it.
    #[cfg(test)]
    pub fn show_day(
        &mut self,
        day: crate::model::Day,
        window: &mut Window,
        cx: &mut Context<Self>,
    ) {
        self.feed = Feed::default();
        let want = Want {
            visible: true,
            days: 1,
            chosen: None,
        };
        self.feed.next(want, Instant::now());
        self.got(Ok(Answer::Day(Box::new(day))), window, cx);
    }

    /// Starts the next read when one is due.
    pub fn pump(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let want = Want {
            visible: self.visible,
            days: self.days,
            chosen: self.selected,
        };
        let Some(read) = self.feed.next(want, Instant::now()) else {
            return;
        };
        let answer = cx.background_executor().spawn(async move { ask(read) });
        cx.spawn_in(window, async move |desk, cx| {
            let answer = answer.await;
            desk.update_in(cx, |desk, window, cx| desk.got(answer, window, cx))
                .ok();
        })
        .detach();
    }

    fn got(
        &mut self,
        answer: Result<Answer, Trouble>,
        window: &mut Window,
        cx: &mut Context<Self>,
    ) {
        let now = Instant::now();
        let mut fewer = false;
        if let Ok(Answer::Detail(detail)) = &answer {
            fewer = self.acts.notes(detail.id, &detail.told, now);
        }
        let shown = self.feed.shown;
        self.feed.got(answer, now);
        self.acts.seen(self.feed.shown);
        if let Some(day) = self.feed.day.as_ref().filter(|_| self.feed.shown != shown) {
            fewer = self.acts.forget_ended(&day.works);
        }
        if fewer {
            self.show_draft(window, cx);
        }
        if !self.opened && self.feed.day.is_some() {
            self.opened = true;
            self.select_first(window, cx);
        }
        self.settle_setup(window, cx);
        self.pump(window, cx);
        cx.notify();
    }

    /// Opens on what needs the user. With nothing to do it opens on the day as a whole.
    fn select_first(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let first = self.feed.works.iter().find(|w| w.group() == Group::You);
        self.select(first.map(|w| w.id), window, cx);
    }

    /// Does `act` to the chosen work, once.
    pub fn act(&mut self, act: Act, window: &mut Window, cx: &mut Context<Self>) {
        let Some(work) = self.work().cloned() else {
            return;
        };
        if let Some(call) = self.acts.choose(&work, act, Instant::now()) {
            self.start(call, window, cx);
        }
        cx.notify();
    }

    /// The button that answers the question whether to cancel. Nothing else cancels.
    pub fn yes_cancel(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let work = self.work().cloned();
        let call = work.and_then(|w| self.acts.yes_cancel(&w, Instant::now()));
        if let Some(call) = call {
            self.start(call, window, cx);
        }
        cx.notify();
    }

    fn to_keep(&self) -> Kept {
        Kept {
            dark: self.dark,
            drafts: self.acts.drafts().clone(),
            setup: self.setup.guide.memory.clone(),
        }
    }

    /// Writes drafts and theme away from the window, when they changed.
    fn keep(&mut self, cx: &mut Context<Self>) {
        if let Some(save) = self.keeper.changed(self.to_keep()) {
            cx.background_executor()
                .spawn(async move { save.run() })
                .detach();
        }
    }

    pub fn last_things(&mut self) {
        self.keep_now();
        self.setup.end_with_window();
    }

    /// The same before the window goes, and waits for it.
    fn keep_now(&mut self) {
        if let Some(save) = self.keeper.last(self.to_keep()) {
            save.run();
        }
    }

    fn start(&mut self, call: Call, window: &mut Window, cx: &mut Context<Self>) {
        let save = self.keeper.changed(self.to_keep());
        let done = cx.background_executor().spawn(async move {
            if let Some(save) = save {
                save.run();
            }
            ork::run(&ork::here()?, &call, None)
        });
        cx.spawn_in(window, async move |desk, cx| {
            let done = done.await;
            desk.update_in(cx, |desk, window, cx| {
                let now = Instant::now();
                if let Some(id) = desk.acts.end(done, desk.feed.started, now) {
                    desk.changed = Some((id, now));
                }
                desk.show_draft(window, cx);
                desk.feed.hurry();
                desk.pump(window, cx);
                cx.notify();
            })
            .ok();
        })
        .detach();
    }

    pub fn now(&self) -> Time {
        self.feed.now(Instant::now())
    }

    pub fn pal(&self) -> Palette {
        Palette::of(self.dark)
    }

    pub fn show_days(&mut self, days: u32, window: &mut Window, cx: &mut Context<Self>) {
        self.days = days;
        self.view = None;
        if days == 1 {
            self.feed.forget_past();
        }
        self.pump(window, cx);
        cx.notify();
    }

    pub fn look_again(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        self.feed.hurry();
        self.pump(window, cx);
        cx.notify();
    }

    pub fn copy(&mut self, text: &str, cx: &mut Context<Self>) {
        cx.write_to_clipboard(ClipboardItem::new_string(text.to_string()));
        self.copied = Some((text.to_string(), Instant::now()));
        cx.notify();
    }

    pub fn work(&self) -> Option<&Work> {
        self.feed.work(self.selected?)
    }

    /// The works in the order of the list, which is also the order of the score.
    pub fn rows(&self, cx: &gpui_kit::App) -> Vec<&Work> {
        let needle = self.filter.read(cx).value().trim().to_lowercase();
        let works = &self.feed.works;
        Group::ALL
            .into_iter()
            .flat_map(|g| works.iter().filter(move |w| w.group() == g))
            .filter(|w| fits(w, &needle))
            .collect()
    }

    pub fn count(&self, group: Group) -> usize {
        let day = self.feed.day.iter().flat_map(|d| &d.works);
        day.filter(|w| w.group() == group).count()
    }

    /// Why the runner did not begin anything when it last looked, if a work waits for that.
    pub fn held(&self) -> Option<&Held> {
        let day = self.feed.day.iter().flat_map(|d| &d.works);
        let mut held = day.filter_map(|w| w.held.as_ref());
        held.find(|h| h.is_last_look)
    }

    /// The works that ork has held back for long, most often for memory or disk.
    pub fn short_of_room(&self) -> Vec<&Work> {
        let now = self.now();
        let day = self.feed.day.iter().flat_map(|d| &d.works);
        day.filter(|w| w.is_starved(now)).collect()
    }

    /// Whether only works in the queue are held back for long. What holds them back counts for every
    /// start, but each may wait for something else too.
    pub fn nothing_starts(&self) -> bool {
        let held = self.short_of_room();
        !held.is_empty() && held.iter().all(|w| w.group() == Group::Queued)
    }

    pub fn count_today(&self, state: State) -> usize {
        let day = self.feed.day.iter().flat_map(|d| &d.works);
        day.filter(|w| w.state == state).count()
    }

    fn on_filter(
        &mut self,
        _: &Entity<InputState>,
        event: &InputEvent,
        window: &mut Window,
        cx: &mut Context<Self>,
    ) {
        if let InputEvent::PressEnter { .. } = event {
            let first = self.rows(cx).first().map(|w| w.id);
            self.select(first, window, cx);
            self.focus.focus(window, cx);
        }
        cx.notify();
    }

    /// Puts the text of the chosen work into the field, when it holds another.
    pub fn show_draft(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let draft = self.selected.and_then(|id| self.acts.draft(id));
        let text = draft.map(|d| d.text.clone()).unwrap_or_default();
        if self.answer.read(cx).value().as_ref() != text {
            self.answer
                .update(cx, |a, cx| a.set_value(text, window, cx));
        }
    }

    fn on_answer(
        &mut self,
        answer: &Entity<TextareaState>,
        event: &InputEvent,
        window: &mut Window,
        cx: &mut Context<Self>,
    ) {
        match event {
            InputEvent::Change => {
                let text = answer.read(cx).value().to_string();
                if let Some(work) = self.selected.and_then(|id| self.feed.work(id)) {
                    self.acts.write(work, &text);
                }
            }
            InputEvent::PressEnter {
                secondary: true, ..
            } => self.act(Act::Answer, window, cx),
            _ => {}
        }
        cx.notify();
    }

    fn let_go(&mut self, cx: &mut Context<Self>) {
        (self.moving, self.resizing) = (false, false);
        cx.notify();
    }

    fn on_mouse_move(&mut self, e: &MouseMoveEvent, window: &mut Window, cx: &mut Context<Self>) {
        if !e.dragging() {
            // The desktop can keep the end of a drag for itself.
            (self.moving, self.resizing) = (false, false);
        }
        if self.resizing {
            let bottom = f32::from(bar::room(window).bottom()) - theme::STATUS_H;
            self.score_height = Some(bottom - f32::from(e.position.y));
            cx.notify();
        }
    }
}

/// Runs on a thread of its own.
fn ask(read: Read) -> Result<Answer, Trouble> {
    let day = |days| {
        let text = ork::read(&wire::day_call(days), ork::READ_LIMIT)?;
        Ok(Answer::Day(Box::new(wire::day(&text)?)))
    };
    match read {
        Read::Today => day(1),
        Read::Days(days) => day(days),
        Read::Work(id) => {
            let text = ork::read(&wire::detail_call(id), ork::READ_LIMIT)?;
            Ok(Answer::Detail(Box::new(wire::detail(&text)?)))
        }
    }
}

/// Whether a work matches the filter: its title, repository, L-number, or #issue or #pull.
fn fits(work: &Work, needle: &str) -> bool {
    let number = |n: Option<u32>| n.is_some_and(|n| format!("#{n}").contains(needle));
    needle.is_empty()
        || work.title.to_lowercase().contains(needle)
        || work.repo.to_lowercase().contains(needle)
        || format!("l{}", work.id).contains(needle)
        || number(work.issue)
        || number(work.pull)
}

impl Render for Desk {
    fn render(&mut self, window: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        let p = self.pal();
        let in_setup = self.setup.guide.open;
        let has_work = !self.feed.works.is_empty() && !in_setup;
        // Without work it may be that ork is not set up. The first look tells, in a moment.
        let unknown = self.setup.guide.is_deciding() && !self.has_work();
        let notice = self.notice(cx);
        let body = if in_setup {
            div()
                .flex_1()
                .min_h_0()
                .flex()
                .flex_col()
                .child(self.setup_page(window, cx))
        } else if self.feed.day.is_none() || unknown {
            div().flex_1().min_h_0().flex().child(self.nothing(cx))
        } else {
            div()
                .flex_1()
                .min_h_0()
                .flex()
                .children(has_work.then(|| self.list(window, cx)))
                .child(self.detail(window, cx))
        };
        let corners = bar::inner_corners(window, cx);
        let status = self.status().rounded_bl(corners[2]).rounded_br(corners[3]);
        div()
            .id("desk")
            .key_context("Desk")
            .track_focus(&self.focus)
            .on_action(
                cx.listener(|desk, _: &crate::Commands, window, cx| {
                    desk.toggle_palette(window, cx)
                }),
            )
            .on_key_down(cx.listener(Self::on_key))
            .on_mouse_move(cx.listener(Self::on_mouse_move))
            // Wherever it is let go, also on something that keeps the event, or outside the window.
            .capture_any_mouse_up(cx.listener(|desk, _: &MouseUpEvent, _, cx| desk.let_go(cx)))
            .on_mouse_up_out(
                MouseButton::Left,
                cx.listener(|desk, _: &MouseUpEvent, _, cx| desk.let_go(cx)),
            )
            .relative()
            .size_full()
            .flex()
            .flex_col()
            .bg(p.ground)
            .rounded_tl(corners[0])
            .rounded_tr(corners[1])
            .rounded_bl(corners[2])
            .rounded_br(corners[3])
            .text_color(p.ink)
            .font_family(TEXT)
            .font_features(theme::tabular())
            .text_size(px(BASE))
            .line_height(px(18.))
            .children(self.title_bar(window, cx))
            .children(notice)
            .child(body)
            .children(has_work.then(|| self.score(window, cx)))
            .child(status)
            .children(self.palette_open.then(|| self.palette(cx)))
    }
}
