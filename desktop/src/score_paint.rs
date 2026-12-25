use gpui_kit::{
    App, Bounds, ContentMask, Hsla, Pixels, SharedString, TextAlign, TextRun, Window, fill, font,
    point, px, size,
};

use crate::format;
use crate::model::{Kind, Minute, Span};
use crate::score::{AXIS_H, Geometry};
use crate::theme::{Palette, SMALL, TEXT};

pub struct Row {
    pub spans: Vec<Span>,
    pub open: bool,
    pub glow: Option<f32>,
}

struct Pen<'a> {
    left: f32,
    top: f32,
    g: &'a Geometry,
    p: &'a Palette,
    window: &'a mut Window,
    cx: &'a mut App,
}

pub fn paint(
    bounds: Bounds<Pixels>,
    g: &Geometry,
    rows: &[Row],
    now: Minute,
    p: &Palette,
    window: &mut Window,
    cx: &mut App,
) {
    window.with_content_mask(Some(ContentMask { bounds }), |window| {
        let mut pen = Pen {
            left: f32::from(bounds.origin.x),
            top: f32::from(bounds.origin.y),
            g,
            p,
            window,
            cx,
        };
        pen.axis(now, rows.len());
        pen.now_line(now);
        let mut below_axis = bounds;
        below_axis.origin.y += px(AXIS_H);
        below_axis.size.height -= px(AXIS_H);
        pen.window
            .with_content_mask(Some(ContentMask { bounds: below_axis }), |window| {
                let mut pen = Pen {
                    left: pen.left,
                    top: pen.top,
                    g,
                    p,
                    window,
                    cx: pen.cx,
                };
                for (i, row) in rows.iter().enumerate() {
                    pen.row(AXIS_H + i as f32 * g.row - g.offset, row, now);
                }
            });
    });
}

impl Pen<'_> {
    fn rect(&mut self, x: f32, y: f32, w: f32, h: f32, color: Hsla) {
        let origin = point(px(self.left + x), px(self.top + y));
        self.window
            .paint_quad(fill(Bounds::new(origin, size(px(w), px(h))), color));
    }

    /// Sets `words` with their middle line at `y` and returns their width. Paints nothing when
    /// they are wider than `room`.
    fn words(
        &mut self,
        words: String,
        x: f32,
        y: f32,
        room: f32,
        family: &'static str,
        color: Hsla,
    ) -> f32 {
        let run = TextRun {
            len: words.len(),
            font: font(family),
            color,
            background_color: None,
            underline: None,
            strikethrough: None,
        };
        let line = self.window.text_system().shape_line(
            SharedString::from(words),
            px(SMALL),
            &[run],
            None,
        );
        let width = f32::from(line.width());
        if width <= room {
            let origin = point(px(self.left + x), px(self.top + y - 7.));
            line.paint(origin, px(14.), TextAlign::Left, None, self.window, self.cx)
                .ok();
        }
        width
    }

    fn axis(&mut self, now: Minute, rows: usize) {
        let per_minute = self.g.view.per_minute;
        let steps = [1, 2, 5, 10, 15, 30, 60, 120];
        let step = steps
            .into_iter()
            .find(|&s| s as f32 * per_minute >= 72.)
            .unwrap_or(240);
        let bottom = (AXIS_H + rows as f32 * self.g.row).min(self.g.height);
        let mut at = (self.g.view.from as i64 / step) * step;
        while (at as f64) < now && self.g.x(at as f64) < self.g.width {
            let x = self.g.x(at as f64).round();
            self.rect(x, AXIS_H - 6., 1., bottom - AXIS_H + 6., self.p.line);
            let near_now = self.g.x(now) - x < 84.;
            if x > 0. && !near_now {
                self.words(
                    format::clock(at as f64),
                    x + 5.,
                    AXIS_H / 2.,
                    60.,
                    TEXT,
                    self.p.ink3,
                );
            }
            at += step;
        }
    }

    fn now_line(&mut self, now: Minute) {
        let x = self.g.x(now).round();
        if x > self.g.width {
            return;
        }
        self.rect(x, 5., 1., self.g.height - 5., self.p.ink);
        self.words(
            format::clock(now),
            x - 36.,
            AXIS_H / 2.,
            60.,
            TEXT,
            self.p.ink,
        );
    }

    fn row(&mut self, top: f32, row: &Row, now: Minute) {
        let gap = if self.g.row >= 20. { 3. } else { 2. };
        let (y, h) = (top + gap, self.g.row - 2. * gap);
        for span in &row.spans {
            let x0 = self.g.x(span.start);
            let x1 = self.g.x(span.until(now));
            if x1 < 0. || x0 > self.g.width {
                continue;
            }
            match span.kind {
                Kind::You => self.your_gap(x0, x1, y, h, span, now),
                Kind::Ci | Kind::Slot => self.wait(x0, x1, y, h, span.failed),
                Kind::Merge => {}
                Kind::Check => self.check(x0, x1, y, h),
                _ => self.stage(x0, x1, y, h, span),
            }
        }
        let Some(last) = row.spans.last() else { return };
        let end = self.g.x(last.until(now));
        if last.kind == Kind::Merge && !row.open {
            self.final_bar(end, y, h);
        }
        if let Some(strength) = row.glow {
            let from = self.g.x(row.spans[0].start);
            self.rect(from, y, end - from, h, self.p.you.opacity(strength * 0.6));
        }
    }

    fn stage(&mut self, x0: f32, x1: f32, y: f32, h: f32, span: &Span) {
        let w = (x1 - x0 - 1.).max(1.5);
        self.rect(x0, y, w, h, self.p.stage(span.kind));
        let name = match span.round {
            1 => span.kind.name().to_string(),
            n => format!("{} {n}", span.kind.name()),
        };
        let seen = x0.max(0.);
        let color = self.p.on_stage(span.kind);
        self.words(name, seen + 5., y + h / 2., x1 - seen - 10., TEXT, color);
    }

    /// Tests are machine work: lower than the blocks in which an agent thinks.
    fn check(&mut self, x0: f32, x1: f32, y: f32, h: f32) {
        let low = (h * 0.45).round();
        self.rect(
            x0,
            y + h - low,
            (x1 - x0 - 1.).max(1.5),
            low,
            self.p.stage(Kind::Check),
        );
    }

    /// Time that waits for the user: solid while it still waits, an outline once answered.
    fn your_gap(&mut self, x0: f32, x1: f32, y: f32, h: f32, span: &Span, now: Minute) {
        let you = self.p.you;
        let w = (x1 - x0 - 1.).max(2.);
        let waits = span.end.is_none();
        if waits {
            self.rect(x0, y, w, h, you);
        } else {
            self.rect(x0, y, w, 1., you);
            self.rect(x0, y + h - 1., w, 1., you);
            self.rect(x0, y, 1., h, you);
            self.rect(x0 + w - 1., y, 1., h, you);
        }
        let color = if waits { self.p.on_you } else { you };
        let seen = x0.max(0.);
        let long = format!("You, {}", format::span(span.length(now)));
        let room = x1 - seen - 10.;
        if self.words(long, seen + 6., y + h / 2., room, TEXT, color) > room {
            self.words("You".into(), seen + 6., y + h / 2., room, TEXT, color);
        }
    }

    fn wait(&mut self, x0: f32, x1: f32, y: f32, h: f32, failed: bool) {
        let middle = (y + h / 2.).floor();
        self.rect(x0, middle, x1 - x0 - 1., 1., self.p.ink3);
        if failed {
            self.rect(x1 - 4., y, 3., h, self.p.fail);
        }
    }

    /// The double bar that ends a piece of music. Here it says: merged.
    fn final_bar(&mut self, x: f32, y: f32, h: f32) {
        self.rect(x - 5., y, 1., h, self.p.ink2);
        self.rect(x - 2.5, y, 3., h, self.p.ink2);
    }
}
