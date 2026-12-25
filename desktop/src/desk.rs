use gpui_kit::component::input::{InputEvent, InputState, TextareaState};
use gpui_kit::prelude::*;
use gpui_kit::{
    Context, Entity, FocusHandle, MouseButton, MouseMoveEvent, MouseUpEvent, Pixels, Point,
    ScrollHandle, Subscription, Window, div, px,
};
use std::collections::HashMap;
use std::time::{Duration, Instant};

use crate::data::{self, Day};
use crate::model::{Group, Minute, Work};
use crate::score::View;
use crate::theme::{self, BASE, Palette, TEXT};

/// What the user has filled in for one work and not sent yet.
#[derive(Clone, Default)]
pub struct Draft {
    pub at: usize,
    pub picks: Vec<usize>,
    pub texts: Vec<String>,
}

pub struct Desk {
    pub day: Day,
    opened: Instant,
    pub dark: bool,
    pub quiet: bool,
    pub selected: Option<u32>,
    pub drafts: HashMap<u32, Draft>,
    pub focus: FocusHandle,
    pub filter: Entity<InputState>,
    pub answer: Entity<TextareaState>,
    pub command: Entity<InputState>,
    pub palette_open: bool,
    pub palette_at: usize,
    pub score_height: Option<f32>,
    pub resizing: bool,
    /// How far the rows of the score are scrolled up, when they do not all fit.
    pub score_offset: f32,
    /// Set when the selection moved, so that the score brings its row into sight once.
    pub score_follows: bool,
    pub view: Option<View>,
    pub hover: Option<Point<Pixels>>,
    /// The work that just changed, for a short glow in the score.
    pub changed: Option<(u32, Instant)>,
    pub list_scroll: ScrollHandle,
    pub detail_scroll: ScrollHandle,
    _subscriptions: Vec<Subscription>,
}

impl Desk {
    pub fn new(window: &mut Window, cx: &mut Context<Self>) -> Self {
        let filter = cx.new(|cx| InputState::new(window, cx).placeholder("Filter"));
        let command = cx.new(|cx| InputState::new(window, cx).placeholder("Type a command"));
        let answer = cx.new(|cx| {
            TextareaState::new(window, cx)
                .auto_grow(1, 5)
                .submit_on_enter(true)
        });
        let subscriptions = vec![
            cx.subscribe_in(&filter, window, Self::on_filter),
            cx.subscribe_in(&command, window, Self::on_command),
            cx.subscribe_in(&answer, window, Self::on_answer),
        ];
        let focus = cx.focus_handle();
        focus.focus(window, cx);

        cx.spawn(async move |desk, cx| {
            loop {
                cx.background_executor().timer(Duration::from_secs(1)).await;
                if desk.update(cx, |_, cx| cx.notify()).is_err() {
                    break;
                }
            }
        })
        .detach();

        let mut desk = Self {
            day: data::busy(),
            opened: Instant::now(),
            dark: true,
            quiet: false,
            selected: None,
            drafts: HashMap::new(),
            focus,
            filter,
            answer,
            command,
            palette_open: false,
            palette_at: 0,
            score_height: None,
            resizing: false,
            score_offset: 0.,
            score_follows: false,
            view: None,
            hover: None,
            changed: None,
            list_scroll: ScrollHandle::new(),
            detail_scroll: ScrollHandle::new(),
            _subscriptions: subscriptions,
        };
        desk.select_first(window, cx);
        desk
    }

    pub fn now(&self) -> Minute {
        self.day.now + self.opened.elapsed().as_secs_f64() / 60.
    }

    pub fn pal(&self) -> Palette {
        Palette::of(self.dark)
    }

    pub fn load(&mut self, quiet: bool, window: &mut Window, cx: &mut Context<Self>) {
        self.quiet = quiet;
        self.day = if quiet { data::quiet() } else { data::busy() };
        self.opened = Instant::now();
        self.drafts.clear();
        self.view = None;
        self.hover = None;
        self.selected = None;
        self.list_scroll.set_offset(Point::default());
        self.select_first(window, cx);
        cx.notify();
    }

    /// Opens on what needs the user. With nothing to do it opens on the day as a whole.
    fn select_first(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let first = self.day.works.iter().find(|w| w.group() == Group::You);
        self.select(first.map(|w| w.id), window, cx);
    }

    pub fn work(&self) -> Option<&Work> {
        let id = self.selected?;
        self.day.works.iter().find(|w| w.id == id)
    }

    /// The works in the order of the list, which is also the order of the score.
    pub fn rows(&self, cx: &gpui_kit::App) -> Vec<&Work> {
        let needle = self.filter.read(cx).value().trim().to_lowercase();
        let fits = |w: &&Work| {
            needle.is_empty()
                || w.title.to_lowercase().contains(&needle)
                || format!("#{}", w.id).contains(&needle)
        };
        let in_group = |g| self.day.works.iter().filter(move |w| w.group() == g);
        Group::ALL
            .into_iter()
            .flat_map(in_group)
            .filter(fits)
            .collect()
    }

    pub fn count(&self, group: Group) -> usize {
        self.day.works.iter().filter(|w| w.group() == group).count()
    }

    pub fn cost_today(&self) -> f64 {
        let now = self.now();
        self.day.works.iter().map(|w| w.cost(now)).sum()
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

    fn on_mouse_move(&mut self, e: &MouseMoveEvent, window: &mut Window, cx: &mut Context<Self>) {
        if self.resizing && e.dragging() {
            let bottom = f32::from(window.viewport_size().height) - theme::STATUS_H;
            self.score_height = Some(bottom - f32::from(e.position.y));
            cx.notify();
        }
    }
}

impl Render for Desk {
    fn render(&mut self, window: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        let p = self.pal();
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
            .on_mouse_up(
                MouseButton::Left,
                cx.listener(|desk, _: &MouseUpEvent, _, cx| {
                    desk.resizing = false;
                    cx.notify();
                }),
            )
            .relative()
            .size_full()
            .flex()
            .flex_col()
            .bg(p.ground)
            .text_color(p.ink)
            .font_family(TEXT)
            .font_features(theme::tabular())
            .text_size(px(BASE))
            .line_height(px(18.))
            .child(
                div()
                    .flex_1()
                    .min_h_0()
                    .flex()
                    .child(self.list(window, cx))
                    .child(self.detail(window, cx)),
            )
            .child(self.score(window, cx))
            .child(self.status())
            .children(self.palette_open.then(|| self.palette(cx)))
    }
}
