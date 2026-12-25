use gpui_kit::prelude::*;
use gpui_kit::{Div, Pixels, Point, div, px};

use crate::desk::Desk;
use crate::format;
use crate::model::{Kind, Minute, Span, Work};
use crate::score::{AXIS_H, Geometry, TOTALS_W};
use crate::theme::{BASE, LIST_W, figure, text};

impl Desk {
    /// The block under the mouse.
    pub fn hovered<'a>(
        &self,
        works: &'a [Work],
        g: &Geometry,
    ) -> Option<(Point<Pixels>, &'a Work, &'a Span)> {
        let at = self
            .hover
            .filter(|_| !self.palette_open && !self.resizing)?;
        let y = f32::from(at.y) - g.top - AXIS_H;
        let x = f32::from(at.x) - LIST_W;
        if y < 0. || x < 0. || x > g.width {
            return None;
        }
        let work = works.get(((y + g.offset) / g.row) as usize)?;
        let time = g.time(x);
        let now = self.now();
        let span = work
            .spans
            .iter()
            .find(|s| s.start <= time && time < s.until(now))?;
        Some((at, work, span))
    }

    pub fn tip(
        &self,
        at: Point<Pixels>,
        work: &Work,
        span: &Span,
        now: Minute,
        g: &Geometry,
    ) -> Div {
        let p = self.pal();
        let again = span.kind.is_stage() && work.rounds(span.kind) > 1;
        let name = match again {
            true => format!("{}, {} round", span.kind.name(), format::nth(span.round)),
            false => span.kind.name().to_string(),
        };
        let cost = span.cost(now);
        let color = if span.failed {
            p.fail
        } else if span.kind == Kind::You {
            p.you
        } else {
            p.ink
        };
        let width = 252.;
        let x = (f32::from(at.x) + 12.).min(LIST_W + g.width + TOTALS_W - width - 8.);
        let y = f32::from(at.y) - g.top;
        div()
            .absolute()
            .left(px(x))
            .top(px(if y > 60. { y - 52. } else { y + 18. }))
            .w(px(width))
            .px_3()
            .py(px(5.))
            .bg(p.ground)
            .border_1()
            .border_color(p.ink3)
            .child(
                div()
                    .flex()
                    .items_baseline()
                    .justify_between()
                    .child(text(BASE).text_color(color).child(if span.failed {
                        "CI, ended red".into()
                    } else {
                        name
                    }))
                    .child(figure(12.).child(format::span(span.length(now)))),
            )
            .child(
                div()
                    .flex()
                    .justify_between()
                    .text_color(p.ink2)
                    .child(figure(12.).child(match span.end {
                        Some(end) => {
                            format!("{} to {}", format::clock(span.start), format::clock(end))
                        }
                        None => format!("since {}", format::clock(span.start)),
                    }))
                    .children((cost > 0.).then(|| figure(12.).child(format::money(cost)))),
            )
    }
}
