//! The score: one row for each work, one time axis for all. Geometry and input; painting is in
//! `score_paint`.

use gpui_kit::prelude::*;
use gpui_kit::{
    Context, Div, MouseButton, MouseMoveEvent, PinchEvent, Pixels, ScrollDelta, ScrollEvent,
    Window, canvas, div, px,
};

use crate::bar::on_page;
use crate::desk::Desk;
use crate::format;
use crate::model::{Kind, State, Time, Work};
use crate::score_paint::{self, Row, Sheet};
use crate::theme::{BAR_H, LIST_W, SMALL, STATUS_H, figure, mono, text};

pub const AXIS_H: f32 = 26.;
/// Room right of the present, so that the line of now does not stick to the edge.
const AHEAD: f32 = 24.;
const MIN_ROW: f32 = 16.;
const MAX_ROW: f32 = 26.;

/// The usual view of a day shows its work from the first on, but no less and no more than this.
/// A wait of a day would else press the work of minutes into nothing.
const LEAST_SEEN: Time = 2. * 3600.;
const MOST_SEEN: Time = 6. * 3600.;

/// The part of time that the axis shows. Without one it is the usual part and follows the clock.
#[derive(Clone, Copy, Debug)]
pub struct View {
    pub from: Time,
    pub per_second: f64,
}

#[derive(Clone, Copy)]
pub struct Geometry {
    pub top: f32,
    pub height: f32,
    pub width: f32,
    pub row: f32,
    pub offset: f32,
    pub view: View,
}

impl Geometry {
    pub fn x(&self, at: Time) -> f32 {
        ((at - self.view.from) * self.view.per_second) as f32
    }

    pub fn time(&self, x: f32) -> Time {
        self.view.from + x as f64 / self.view.per_second
    }

    /// The rows that can be seen, the first and the one after the last.
    pub fn seen(&self, rows: usize) -> (usize, usize) {
        let first = (self.offset / self.row) as usize;
        let last = first + ((self.height - AXIS_H) / self.row) as usize + 2;
        (first.min(rows), last.min(rows))
    }
}

/// The height of the rows that do not fit below the axis.
fn hidden_rows(rows: usize, row: f32, height: f32) -> f32 {
    (rows as f32 * row + 8. - (height - AXIS_H)).max(0.)
}

impl Desk {
    pub fn geometry(&self, rows: usize, window: &Window) -> Geometry {
        let size = crate::bar::room(window).size;
        let (w, h) = (f32::from(size.width), f32::from(size.height));
        let most = h - BAR_H - STATUS_H - 160.;
        let wanted = self
            .score_height
            .unwrap_or((h * if h < 720. { 0.3 } else { 0.36 }).min(440.));
        let mut height = wanted.clamp(AXIS_H + 3. * MIN_ROW, most.max(120.));
        let row = ((height - AXIS_H - 8.) / rows.max(1) as f32)
            .clamp(MIN_ROW, MAX_ROW)
            .floor();
        if self.score_height.is_none() {
            height = height.min(AXIS_H + 8. + rows.max(4) as f32 * row);
        }
        let width = (w - LIST_W).max(100.);
        Geometry {
            top: h - STATUS_H - height,
            height,
            width,
            row,
            offset: self.score_offset.clamp(0., hidden_rows(rows, row, height)),
            view: self.view.unwrap_or_else(|| self.usual(width)),
        }
    }

    /// All that there is, or the last hours of a day with much in it.
    fn usual(&self, width: f32) -> View {
        let now = self.now();
        let all = self.feed.works.iter();
        let from = if self.days > 1 {
            let start = all.map(|w| w.created).fold(now, f64::min);
            start.max(format::midnight(now, self.days as i32 - 1))
        } else {
            usual_start(all, now, format::midnight(now, 0))
        };
        view(from - (now - from) * 0.01, now, width)
    }

    /// As far back as anything goes.
    fn widest(&self, width: f32) -> View {
        let now = self.now();
        let start = self
            .feed
            .works
            .iter()
            .map(|w| w.created)
            .filter(|&at| at > 0.)
            .fold(now, f64::min);
        let usual = self.usual(width);
        let all = view(start - (now - start) * 0.01, now, width);
        if all.per_second < usual.per_second {
            all
        } else {
            usual
        }
    }

    pub fn usual_view(&mut self, cx: &mut Context<Self>) {
        self.view = None;
        cx.notify();
    }

    /// `at` is on the page, and stays above the same time.
    pub fn zoom(&mut self, by: f32, at: Option<Pixels>, window: &Window, cx: &mut Context<Self>) {
        let g = self.geometry(1, window);
        let x = at.map_or(g.x(self.now()).min(g.width), |x| f32::from(x) - LIST_W);
        let held = g.time(x);
        let least = self.widest(g.width).per_second;
        let per_second = zoomed(g.view.per_second, by, least);
        self.view = Some(View {
            from: held - x as f64 / per_second,
            per_second,
        });
        self.keep_in_sight(g.width);
        cx.notify();
    }

    pub fn pan(&mut self, pixels: f32, window: &Window, cx: &mut Context<Self>) {
        let g = self.geometry(1, window);
        self.view = Some(View {
            from: g.time(pixels),
            ..g.view
        });
        self.keep_in_sight(g.width);
        cx.notify();
    }

    fn keep_in_sight(&mut self, width: f32) {
        let first = self.widest(width).from;
        let now = self.now();
        if let Some(view) = &mut self.view {
            let last = now - (width - AHEAD) as f64 / view.per_second;
            view.from = view.from.clamp(first.min(last), last);
        }
    }

    fn on_scroll(&mut self, e: &ScrollEvent, window: &mut Window, cx: &mut Context<Self>) {
        let (dx, dy) = match e.delta {
            ScrollDelta::Pixels(d) => (f32::from(d.x), f32::from(d.y)),
            ScrollDelta::Lines(d) => (d.x * 20., d.y * 20.),
        };
        if e.modifiers.control || e.modifiers.alt {
            self.zoom(
                (dy * 0.01).exp(),
                Some(on_page(e.position, window).x),
                window,
                cx,
            );
        } else {
            let rows = self.rows(cx).len();
            let g = self.geometry(rows, window);
            let sideways = dx.abs() > dy.abs();
            if !sideways && hidden_rows(rows, g.row, g.height) > 0. {
                self.score_offset = g.offset - dy;
                cx.notify();
            } else {
                self.pan(-(if sideways { dx } else { dy }), window, cx);
            }
        }
    }

    /// Scrolls the rows just far enough to see the selected one, after the selection moved.
    fn follow_selection(&mut self, window: &Window, cx: &Context<Self>) {
        let rows = self.rows(cx);
        let at = rows.iter().position(|w| Some(w.id) == self.selected);
        let g = self.geometry(rows.len(), window);
        let now = self.now();
        let past = at.map(|at| rows[at]).filter(|w| w.end(now) < g.view.from);
        let past = past.map(|w| (w.created, w.end(now)));
        self.score_offset = g.offset;
        if let (true, Some(at)) = (std::mem::take(&mut self.score_follows), at) {
            if let Some((start, end)) = past {
                self.view = view_of_past(start, end, g.view, self.usual(g.width), g.width);
            }
            let top = at as f32 * g.row;
            let room = g.height - AXIS_H - g.row - 8.;
            self.score_offset = scrolled(g.offset, top, room);
        }
    }

    pub fn score(
        &mut self,
        window: &mut Window,
        cx: &mut Context<Self>,
    ) -> impl IntoElement + use<> {
        let p = self.pal();
        self.follow_selection(window, cx);
        let now = self.now();
        let all = self.rows(cx);
        let g = self.geometry(all.len(), window);
        let (first, last) = g.seen(all.len());
        let works: Vec<Work> = all[first..last].iter().map(|w| (*w).clone()).collect();
        let count = all.len();
        let glow = self.glow(window);
        let rows: Vec<Row> = works
            .iter()
            .map(|w| Row {
                spans: w.spans.clone(),
                end: w.end(now),
                state: w.state,
                glow: glow
                    .filter(|&(id, _)| id == w.id)
                    .map(|(_, strength)| strength),
            })
            .collect();
        let lines: Vec<_> = works
            .iter()
            .enumerate()
            .map(|(i, w)| self.score_row(first + i, w, now, &g, cx))
            .collect();
        let tip = self
            .hovered(&works, first, &g)
            .map(|(at, work, span)| self.tip(at, work, span, now, &g));

        div()
            .relative()
            .flex_none()
            .h(px(g.height))
            .w_full()
            .bg(p.side)
            .border_t_1()
            .border_color(p.line)
            .on_scroll(cx.listener(Self::on_scroll))
            .on_pinch(cx.listener(|desk, e: &PinchEvent, window, cx| {
                let at = on_page(e.position, window).x;
                desk.zoom(1. + e.delta, Some(at), window, cx)
            }))
            .on_mouse_move(cx.listener(|desk, e: &MouseMoveEvent, window, cx| {
                desk.hover = Some(on_page(e.position, window));
                cx.notify();
            }))
            .child(self.legend())
            .child(
                div()
                    .id("score-rows")
                    .absolute()
                    .top(px(AXIS_H))
                    .left_0()
                    .right_0()
                    .bottom_0()
                    .overflow_hidden()
                    .on_hover(cx.listener(|desk, inside: &bool, _, cx| {
                        if !inside {
                            desk.hover = None;
                            cx.notify();
                        }
                    }))
                    .children(lines),
            )
            .child(
                canvas(
                    |_, _, _| (),
                    move |bounds, _, window, cx| {
                        let sheet = Sheet {
                            rows: &rows,
                            first,
                            count,
                            now,
                        };
                        score_paint::paint(bounds, &g, &sheet, &p, window, cx)
                    },
                )
                .absolute()
                .top_0()
                .left(px(LIST_W))
                .w(px(g.width))
                .h(px(g.height)),
            )
            .child(self.handle(cx))
            .children(tip)
    }

    fn handle(&self, cx: &mut Context<Self>) -> impl IntoElement + use<> {
        div()
            .id("score-edge")
            .absolute()
            .top(px(-4.))
            .left_0()
            .right_0()
            .h(px(8.))
            .cursor_row_resize()
            .on_mouse_down(
                MouseButton::Left,
                cx.listener(|desk, _, _, cx| {
                    desk.resizing = true;
                    cx.stop_propagation();
                }),
            )
    }

    fn legend(&self) -> Div {
        let p = self.pal();
        let stage = |kind: Kind| {
            div()
                .flex()
                .items_center()
                .gap_1()
                .child(match kind {
                    Kind::Merge | Kind::Check => div().w(px(8.)).h(px(5.)).bg(p.stage(kind)),
                    _ => div().w(px(8.)).h(px(10.)).bg(p.stage(kind)),
                })
                .child(text(SMALL).text_color(p.ink3).child(kind.name()))
        };
        div()
            .absolute()
            .top_0()
            .left_0()
            .h(px(AXIS_H))
            .pl_4()
            .flex()
            .items_center()
            .gap(px(10.))
            .children(Kind::STAGES.map(stage))
    }

    /// The list above has the titles. Here a row has its number, its time and its cost.
    fn score_row(
        &self,
        i: usize,
        work: &Work,
        now: Time,
        g: &Geometry,
        cx: &mut Context<Self>,
    ) -> impl IntoElement + use<> {
        let p = self.pal();
        let id = work.id;
        let chosen = self.selected == Some(id);
        let ink = if chosen { p.ink } else { p.ink2 };
        let cost = format::money_or_blank(work.usd);
        let number = match (work.issue, work.pull) {
            (Some(n), _) | (None, Some(n)) => format!("#{n}"),
            _ => String::new(),
        };
        let faded = work.state == State::Cancelled;
        div()
            .id(("score", id as usize))
            .debug_selector(|| format!("score-{id}"))
            .absolute()
            .top(px(i as f32 * g.row - g.offset))
            .left_0()
            .right_0()
            .h(px(g.row))
            .flex()
            .items_center()
            .text_color(ink)
            .when(chosen, |d| d.bg(p.selected))
            .when(!chosen, |d| d.hover(|s| s.bg(p.hover)))
            .child(
                div()
                    .w(px(LIST_W))
                    .flex_none()
                    .pl_4()
                    .pr_4()
                    .flex()
                    .items_center()
                    .child(
                        mono(12.)
                            .w(px(48.))
                            .when(faded, |d| d.line_through())
                            .child(format!("L{id}")),
                    )
                    .child(
                        mono(12.)
                            .flex_1()
                            .min_w_0()
                            .text_color(p.ink3)
                            .child(number),
                    )
                    .child(
                        figure(12.)
                            .w(px(76.))
                            .text_right()
                            .child(format::span(work.length(now))),
                    )
                    .child(figure(12.).w(px(60.)).text_right().child(cost)),
            )
            .on_click(cx.listener(move |desk, _, window, cx| {
                desk.focus.focus(window, cx);
                desk.select(Some(id), window, cx);
                let at = desk.rows(cx).iter().position(|w| w.id == id);
                desk.reveal(at.unwrap_or(0), window, cx);
            }))
    }

    /// How strongly the row that just changed still glows, 1 to 0 within a second.
    fn glow(&self, window: &Window) -> Option<(u32, f32)> {
        let (id, at) = self.changed?;
        let left = 1. - at.elapsed().as_secs_f32();
        (left > 0.).then(|| {
            window.request_animation_frame();
            (id, left)
        })
    }
}

/// The next scale. Work that is only minutes old may already fill the width at more than the usual
/// limit of a second for each pixel, so the limit gives way to it.
fn zoomed(per_second: f64, by: f32, least: f64) -> f64 {
    (per_second * by as f64).max(least).min(least.max(1.))
}

/// The offset nearest to `offset` at which a row that begins at `top` is in a `room` of rows.
fn scrolled(offset: f32, top: f32, room: f32) -> f32 {
    offset.max(top - room.max(0.)).min(top).max(0.)
}

fn view(from: Time, now: Time, width: f32) -> View {
    let per_second = (width - AHEAD) as f64 / (now - from).max(60.);
    View { from, per_second }
}

/// Where to look for a work that ended before the shown part: the usual view when that has it, else
/// the same scale further back, or a smaller one when the work is longer.
fn view_of_past(start: Time, end: Time, shown: View, usual: View, width: f32) -> Option<View> {
    if end >= usual.from {
        return None;
    }
    let fits = width as f64 * 0.7 / (end - start).max(60.);
    let per_second = shown.per_second.min(fits);
    let left = width as f64 * 0.15 / per_second;
    Some(View {
        from: start - left,
        per_second,
    })
}

/// Where the usual view of a day begins: at its first stage of work, within bounds.
fn usual_start<'a>(works: impl Iterator<Item = &'a Work>, now: Time, midnight: Time) -> Time {
    let stages = works
        .flat_map(|w| &w.spans)
        .filter(|s| s.kind.is_stage() && s.until(now) >= midnight);
    let first = stages.map(|s| s.start.max(midnight)).fold(now, f64::min);
    first.clamp(now - MOST_SEEN, now - LEAST_SEEN)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::wire::{self, tests::DAY};

    #[test]
    fn a_long_wait_does_not_press_the_work_of_today_together() {
        let day = wire::day(DAY).unwrap();
        let old = day.works.iter().filter(|w| w.id == 377);
        let tomorrow = day.now + 86400.;
        let start = usual_start(old, tomorrow, tomorrow - 40_000.);
        assert_eq!(start, tomorrow - LEAST_SEEN);
    }

    #[test]
    fn a_full_day_shows_its_last_hours() {
        let day = wire::day(DAY).unwrap();
        let start = usual_start(day.works.iter(), day.now, day.now - 83_400.);
        assert_eq!(start, day.now - MOST_SEEN);
        assert_eq!(usual_start([].iter(), 9e8, 8.9e8), 9e8 - LEAST_SEEN);
    }

    #[test]
    fn a_work_of_the_past_comes_into_sight() {
        let usual = view(1_000_000. - LEAST_SEEN, 1_000_000., 1000.);
        let late = view_of_past(990_000., 999_000., usual, usual, 1000.);
        assert!(late.is_none(), "the usual view shows it");
        for (start, end) in [(900_000., 900_600.), (100_000., 900_000.)] {
            let v = view_of_past(start, end, usual, usual, 1000.).unwrap();
            let x = |at: f64| (at - v.from) * v.per_second;
            assert!(x(start) > 100. && x(end) < 900., "{start} to {end}");
        }
    }

    #[test]
    fn zoom_never_panics_and_keeps_its_limits() {
        for least in [1e-7, 0.05, 1., 1.0001, 15., 60.] {
            for by in [0., -1., 1. / 1.4, 1.4, f32::MAX, f32::INFINITY] {
                let next = zoomed(least, by, least);
                assert!(
                    next >= least && next <= least.max(1.),
                    "{least} {by}: {next}"
                );
            }
        }
        let young = view(1_000_000. - 60., 1_000_000., 1152.);
        assert!(young.per_second > 1., "the case that did panic");
    }

    #[test]
    fn a_row_comes_into_sight_in_any_room() {
        assert_eq!(scrolled(0., 160., 48.), 112.);
        assert_eq!(scrolled(300., 160., 48.), 160.);
        assert_eq!(scrolled(130., 160., 48.), 130.);
        assert_eq!(scrolled(0., 0., -10.), 0.);
    }

    #[test]
    fn only_rows_in_sight_are_drawn() {
        let g = Geometry {
            top: 0.,
            height: AXIS_H + 160.,
            width: 100.,
            row: 16.,
            offset: 1600.,
            view: view(0., 100., 100.),
        };
        assert_eq!(g.seen(400), (100, 112));
        assert_eq!(g.seen(3), (3, 3));
    }
}
