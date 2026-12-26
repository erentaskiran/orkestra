use gpui_kit::prelude::*;
use gpui_kit::{Div, Pixels, Point, div, px};

use crate::desk::Desk;
use crate::detail::LONG_WAIT;
use crate::format;
use crate::model::{Kind, Span, Time, Work};
use crate::score::{AXIS_H, Geometry};
use crate::theme::{BASE, LIST_W, figure, strong, text};

const TIP_W: f32 = 320.;

impl Desk {
    /// The work under the mouse, and the block when it is over one. `works` begin at row `first`.
    pub fn hovered<'a>(
        &self,
        works: &'a [Work],
        first: usize,
        g: &Geometry,
    ) -> Option<(Point<Pixels>, &'a Work, Option<&'a Span>)> {
        let at = self
            .hover
            .filter(|_| !self.palette_open && !self.resizing)?;
        let y = f32::from(at.y) - g.top - AXIS_H;
        if y < 0. {
            return None;
        }
        let row = ((y + g.offset) / g.row) as usize;
        let work = works.get(row.checked_sub(first)?)?;
        let x = f32::from(at.x) - LIST_W;
        let (time, end) = (g.time(x), work.end(self.now()));
        let under = |s: &&Span| s.start <= time && time < s.until(end);
        let span = work.told_spans(self.now()).find(under).filter(|_| x >= 0.);
        Some((at, work, span))
    }

    pub fn tip(
        &self,
        at: Point<Pixels>,
        work: &Work,
        span: Option<&Span>,
        now: Time,
        g: &Geometry,
    ) -> Div {
        let p = self.pal();
        let right = LIST_W + g.width - TIP_W - 8.;
        let x = (f32::from(at.x) + 12.).min(right);
        let y = f32::from(at.y) - g.top;
        let tip = div()
            .debug_selector(|| "tip".into())
            .absolute()
            .left(px(x))
            .map(|d| match y > g.height / 2. {
                true => d.bottom(px(g.height - y + 10.)),
                false => d.top(px(y + 18.)),
            })
            .w(px(TIP_W))
            .px_3()
            .py(px(6.))
            .bg(p.ground)
            .border_1()
            .border_color(p.ink3)
            .child(
                strong(BASE)
                    .line_clamp(2)
                    .text_ellipsis()
                    .child(work.title.clone()),
            );
        let Some(span) = span else { return tip };
        let color = match span.kind {
            _ if span.failed => p.fail,
            Kind::You => p.you,
            _ => p.ink,
        };
        let name = match span.failed {
            true => format!("{}, ended red", span.title()),
            false => span.title(),
        };
        let length = span.length(work.end(now));
        let when = match span.end {
            Some(end) => format!(
                "{} to {}",
                format::moment(span.start, now),
                format::moment(end, now)
            ),
            None => format!("since {}", format::moment(span.start, now)),
        };
        let unsure = !span.kind.is_stage() && !matches!(span.kind, Kind::You | Kind::Paused);
        let unsure = unsure && length >= LONG_WAIT;
        let row = || div().flex().items_baseline().justify_between();
        tip.child(
            row()
                .pt_1()
                .child(text(BASE).text_color(color).child(name))
                .child(figure(12.).child(format::span(length))),
        )
        .child(
            row()
                .text_color(p.ink2)
                .child(figure(12.).child(when))
                .child(figure(12.).child(format::money_or_blank(span.usd))),
        )
        .children(span.why.clone().map(|why| {
            let why = text(12.)
                .text_color(p.ink2)
                .line_clamp(3)
                .text_ellipsis()
                .child(why);
            why.pt_1()
        }))
        .children(unsure.then(|| {
            text(12.)
                .text_color(p.ink3)
                .child("The runner may have been off for a part of it.")
        }))
    }
}
