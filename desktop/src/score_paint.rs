use gpui_kit::{
    App, Bounds, ContentMask, Hsla, Pixels, SharedString, TextAlign, TextRun, Window, fill, font,
    point, px, size,
};

use crate::format;
use crate::model::{Kind, Span, State, Time};
use crate::score::{AXIS_H, Geometry};
use crate::theme::{Palette, SMALL, TEXT};

pub struct Row {
    pub spans: Vec<Span>,
    pub end: Time,
    pub state: State,
    pub glow: Option<f32>,
}

/// The rows in sight; `first` is the place of the first of them among all `count`.
pub struct Sheet<'a> {
    pub rows: &'a [Row],
    pub first: usize,
    pub count: usize,
    pub now: Time,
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
    sheet: &Sheet,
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
        pen.axis(sheet.now, sheet.count);
        pen.now_line(sheet.now);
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
                for (i, row) in sheet.rows.iter().enumerate() {
                    let at = (sheet.first + i) as f32;
                    pen.row(AXIS_H + at * g.row - g.offset, row, sheet.now);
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

    fn axis(&mut self, now: Time, rows: usize) {
        const MINUTE: i64 = 60;
        const HOUR: i64 = 3600;
        let steps = [
            MINUTE,
            2 * MINUTE,
            5 * MINUTE,
            10 * MINUTE,
            15 * MINUTE,
            30 * MINUTE,
            HOUR,
            2 * HOUR,
            4 * HOUR,
            6 * HOUR,
            12 * HOUR,
            24 * HOUR,
            48 * HOUR,
        ];
        let step = steps
            .into_iter()
            .find(|&s| s as f64 * self.g.view.per_second >= 72.)
            .unwrap_or(7 * 24 * HOUR);
        let bottom = (AXIS_H + rows as f32 * self.g.row).min(self.g.height);
        let offset = format::offset(now);
        let from = self.g.view.from as i64 + offset;
        let mut at = (from.div_euclid(step) * step - offset) as Time;
        while at < now && self.g.x(at) < self.g.width {
            let x = self.g.x(at).round();
            if x >= 0. {
                self.rect(x, AXIS_H - 6., 1., bottom - AXIS_H + 6., self.p.line);
                let near_now = self.g.x(now) - x < 84.;
                if !near_now {
                    let color = self.p.ink3;
                    self.words(format::tick(at), x + 5., AXIS_H / 2., 60., TEXT, color);
                }
            }
            at += step as Time;
        }
    }

    fn now_line(&mut self, now: Time) {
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

    fn row(&mut self, top: f32, row: &Row, now: Time) {
        let gap = if self.g.row >= 20. { 3. } else { 2. };
        let (y, h) = (top + gap, self.g.row - 2. * gap);
        for span in &row.spans {
            let x0 = self.g.x(span.start);
            let x1 = self.g.x(span.until(row.end));
            if x1 < 0. || x0 > self.g.width {
                continue;
            }
            match span.kind {
                Kind::You => self.your_gap(x0, x1, y, h, span, now),
                Kind::Check | Kind::Merge => self.low(x0, x1, y, h, span.kind),
                kind if kind.is_stage() => self.stage(x0, x1, y, h, span),
                _ => self.wait(x0, x1, y, h),
            }
            if span.failed {
                self.rect((x1 - 3.).max(x0), y, 3., h, self.p.fail);
            }
        }
        let end = self.g.x(row.end);
        match row.state {
            State::Done => self.final_bar(end, y, h),
            State::Cancelled => self.rect(end, y, 1., h, self.p.ink3),
            _ => {}
        }
        if let (Some(strength), Some(first)) = (row.glow, row.spans.first()) {
            let from = self.g.x(first.start).max(0.);
            self.rect(from, y, end - from, h, self.p.you.opacity(strength * 0.6));
        }
    }

    fn stage(&mut self, x0: f32, x1: f32, y: f32, h: f32, span: &Span) {
        let w = (x1 - x0 - 1.).max(1.5);
        self.rect(x0, y, w, h, self.p.stage(span.kind));
        let seen = x0.max(0.);
        let color = self.p.on_stage(span.kind);
        let room = x1 - seen - 10.;
        self.words(span.title(), seen + 5., y + h / 2., room, TEXT, color);
    }

    /// Tests and the merge are machine work: lower than the blocks in which an agent thinks.
    fn low(&mut self, x0: f32, x1: f32, y: f32, h: f32, kind: Kind) {
        let low = (h * 0.45).round();
        let w = (x1 - x0 - 1.).max(1.5);
        self.rect(x0, y + h - low, w, low, self.p.stage(kind));
    }

    /// Time that waits for the user: solid while it still waits, an outline once answered.
    fn your_gap(&mut self, x0: f32, x1: f32, y: f32, h: f32, span: &Span, now: Time) {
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

    fn wait(&mut self, x0: f32, x1: f32, y: f32, h: f32) {
        let middle = (y + h / 2.).floor();
        self.rect(x0, middle, (x1 - x0 - 1.).max(1.), 1., self.p.ink3);
    }

    /// The double bar that ends a piece of music. Here it says: done.
    fn final_bar(&mut self, x: f32, y: f32, h: f32) {
        self.rect(x - 5., y, 1., h, self.p.ink2);
        self.rect(x - 2.5, y, 3., h, self.p.ink2);
    }
}
