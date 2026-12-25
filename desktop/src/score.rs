//! The score: one row for each work, one time axis for all. Geometry and input; painting is in
//! `score_paint`.

use gpui_kit::prelude::*;
use gpui_kit::{
    Context, Div, MouseButton, MouseMoveEvent, PinchEvent, Pixels, ScrollDelta, ScrollEvent,
    Window, canvas, div, px,
};

use crate::desk::Desk;
use crate::format;
use crate::model::{Kind, Minute, Work};
use crate::score_paint::{self, Row};
use crate::theme::{BAR_H, LIST_W, SMALL, STATUS_H, figure, text};

pub const AXIS_H: f32 = 26.;
pub const TOTALS_W: f32 = 136.;
const MIN_ROW: f32 = 16.;
const MAX_ROW: f32 = 26.;

/// The part of the day that the axis shows. Without one the whole day fits and follows the clock.
#[derive(Clone, Copy)]
pub struct View {
    pub from: Minute,
    pub per_minute: f32,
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
    pub fn x(&self, at: Minute) -> f32 {
        ((at - self.view.from) * self.view.per_minute as f64) as f32
    }

    pub fn time(&self, x: f32) -> Minute {
        self.view.from + (x / self.view.per_minute) as f64
    }
}

/// The height of the rows that do not fit below the axis.
fn hidden_rows(rows: usize, row: f32, height: f32) -> f32 {
    (rows as f32 * row + 8. - (height - AXIS_H)).max(0.)
}

impl Desk {
    fn geometry(&self, rows: usize, window: &Window) -> Geometry {
        let size = window.viewport_size();
        let (w, h) = (f32::from(size.width), f32::from(size.height));
        let most = h - BAR_H - STATUS_H - 160.;
        let wanted = self.score_height.unwrap_or((h * 0.4).min(440.));
        let mut height = wanted.clamp(AXIS_H + 3. * MIN_ROW, most.max(120.));
        let row = ((height - AXIS_H - 8.) / rows.max(1) as f32)
            .clamp(MIN_ROW, MAX_ROW)
            .floor();
        if self.score_height.is_none() {
            height = height.min(AXIS_H + 8. + rows.max(6) as f32 * row);
        }
        let width = (w - LIST_W - TOTALS_W).max(100.);
        Geometry {
            top: h - STATUS_H - height,
            height,
            width,
            row,
            offset: self.score_offset.clamp(0., hidden_rows(rows, row, height)),
            view: self.view.unwrap_or_else(|| self.day_view(width)),
        }
    }

    fn day_view(&self, width: f32) -> View {
        let now = self.now();
        let from = self.day.works.iter().map(Work::start).fold(now, f64::min) - 6.;
        let per_minute = ((width - 28.) as f64 / (now - from)) as f32;
        View { from, per_minute }
    }

    pub fn whole_day(&mut self, cx: &mut Context<Self>) {
        self.view = None;
        cx.notify();
    }

    pub fn zoom(&mut self, by: f32, at: Option<Pixels>, window: &Window, cx: &mut Context<Self>) {
        let g = self.geometry(1, window);
        let x = at.map_or(g.x(self.now()).min(g.width), |x| f32::from(x) - LIST_W);
        let held = g.time(x);
        let least = self.day_view(g.width).per_minute;
        let per_minute = (g.view.per_minute * by).clamp(least, 60.);
        self.view = (per_minute > least).then(|| View {
            from: held - (x / per_minute) as f64,
            per_minute,
        });
        self.keep_in_day(g.width);
        cx.notify();
    }

    pub fn pan(&mut self, pixels: f32, window: &Window, cx: &mut Context<Self>) {
        let g = self.geometry(1, window);
        if self.view.is_some() {
            self.view = Some(View {
                from: g.time(pixels),
                ..g.view
            });
            self.keep_in_day(g.width);
        }
        cx.notify();
    }

    fn keep_in_day(&mut self, width: f32) {
        let day = self.day_view(width);
        let now = self.now();
        if let Some(view) = &mut self.view {
            let last = now - ((width - 28.) / view.per_minute) as f64;
            view.from = view.from.clamp(day.from, last.max(day.from));
        }
    }

    fn on_scroll(&mut self, e: &ScrollEvent, window: &mut Window, cx: &mut Context<Self>) {
        let (dx, dy) = match e.delta {
            ScrollDelta::Pixels(d) => (f32::from(d.x), f32::from(d.y)),
            ScrollDelta::Lines(d) => (d.x * 20., d.y * 20.),
        };
        if e.modifiers.platform || e.modifiers.alt {
            self.zoom((dy * 0.01).exp(), Some(e.position.x), window, cx);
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
        self.score_offset = g.offset;
        if let (true, Some(at)) = (std::mem::take(&mut self.score_follows), at) {
            let top = at as f32 * g.row;
            let room = g.height - AXIS_H - g.row - 8.;
            self.score_offset = g.offset.clamp((top - room).max(0.), top.max(0.));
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
        let works: Vec<Work> = self.rows(cx).into_iter().cloned().collect();
        let g = self.geometry(works.len(), window);
        let glow = self.glow(window);
        let rows: Vec<Row> = works
            .iter()
            .map(|w| Row {
                spans: w.spans.clone(),
                open: w.last().end.is_none(),
                glow: glow
                    .filter(|&(id, _)| id == w.id)
                    .map(|(_, strength)| strength),
            })
            .collect();
        let lines: Vec<_> = works
            .iter()
            .enumerate()
            .map(|(i, w)| self.score_row(i, w, now, &g, cx))
            .collect();
        let tip = self
            .hovered(&works, &g)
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
                desk.zoom(1. + e.delta, Some(e.position.x), window, cx)
            }))
            .on_mouse_move(cx.listener(|desk, e: &MouseMoveEvent, _, cx| {
                desk.hover = Some(e.position);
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
                        score_paint::paint(bounds, &g, &rows, now, &p, window, cx)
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
                    Kind::Merge => div().w(px(3.)).h(px(10.)).bg(p.ink2),
                    Kind::Check => div().w(px(8.)).h(px(5.)).bg(p.stage(kind)),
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

    fn score_row(
        &self,
        i: usize,
        work: &Work,
        now: Minute,
        g: &Geometry,
        cx: &mut Context<Self>,
    ) -> impl IntoElement + use<> {
        let p = self.pal();
        let id = work.id;
        let chosen = self.selected == Some(id);
        let ink = if chosen { p.ink } else { p.ink2 };
        let cost = format::money_or_blank(work.cost(now));
        div()
            .id(("score", id as usize))
            .absolute()
            .top(px(i as f32 * g.row - g.offset))
            .left_0()
            .right_0()
            .h(px(g.row))
            .flex()
            .items_center()
            .text_color(ink)
            .when(chosen, |d| d.bg(p.selected))
            .child(
                text(12.)
                    .w(px(LIST_W))
                    .flex_none()
                    .pl_4()
                    .pr_3()
                    .truncate()
                    .child(work.title),
            )
            .child(div().flex_1())
            .child(
                figure(12.)
                    .w(px(68.))
                    .text_right()
                    .child(format::span(work.length(now))),
            )
            .child(figure(12.).w(px(52.)).mr_4().text_right().child(cost))
            .on_click(cx.listener(move |desk, _, window, cx| {
                desk.focus.focus(window, cx);
                desk.select(Some(id), window, cx);
                let at = desk.rows(cx).iter().position(|w| w.id == id);
                desk.reveal(at.unwrap_or(0), cx);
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
