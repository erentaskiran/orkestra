use gpui_kit::prelude::*;
use gpui_kit::{Context, Div, FontWeight, Hsla, Window, div, px};

use crate::desk::Desk;
use crate::format;
use crate::model::{Group, Kind, Minute, Work};
use crate::theme::{BAR_H, BASE, Palette, READ, SMALL, TITLE, figure, mono, text};

pub const READ_W: f32 = 680.;
const FACTS_W: f32 = 232.;

impl Desk {
    pub fn detail(&self, window: &mut Window, cx: &mut Context<Self>) -> impl IntoElement + use<> {
        let p = self.pal();
        let now = self.now();
        let page = div()
            .id("detail")
            .flex_1()
            .min_h_0()
            .overflow_y_scroll()
            .track_scroll(&self.detail_scroll)
            .px_8()
            .pb_8();
        let footer = self
            .work()
            .is_some_and(|w| w.group() == Group::You)
            .then(|| self.send_bar(cx));
        let page = match self.work().cloned() {
            None => page.child(self.overview(cx)),
            Some(work) => page.child(
                div()
                    .flex()
                    .justify_between()
                    .gap(px(48.))
                    .child(
                        div()
                            .flex_1()
                            .min_w_0()
                            .max_w(px(READ_W))
                            .child(headline(&work, self.draft().at, now, &p))
                            .child(match work.group() {
                                Group::You => self.ask(&work, window, cx),
                                Group::Finished => finished(&work, &p),
                                _ => running(&work, now, &p),
                            })
                            .child(history(&work, now, &p)),
                    )
                    .child(facts(&work, now, &p)),
            ),
        };
        div()
            .flex_1()
            .min_w_0()
            .h_full()
            .flex()
            .flex_col()
            .child(self.day_line())
            .child(page)
            .children(footer)
    }

    /// The whole state in one sentence, in the title bar.
    fn day_line(&self) -> Div {
        let p = self.pal();
        let you = self.count(Group::You);
        let running = self.count(Group::Running);
        let line = div()
            .h(px(BAR_H))
            .flex_none()
            .px_8()
            .flex()
            .items_center()
            .text_color(p.ink2);
        let first = match you {
            0 => div().child("Nothing needs you."),
            1 => div().text_color(p.you).child("1 waits for you."),
            n => div().text_color(p.you).child(format!("{n} wait for you.")),
        };
        let rest = match running {
            0 => " Nothing is running.".to_string(),
            n => format!(" {n} running, {} queued.", self.count(Group::Queued)),
        };
        let merged = format!(" {} merged today.", self.count(Group::Finished));
        line.child(first)
            .child(div().ml_1().child(rest))
            .child(div().ml_1().child(merged))
    }
}

fn headline(work: &Work, question: usize, now: Minute, p: &Palette) -> Div {
    let last = work.last();
    let when = match work.group() {
        Group::You => {
            let since = format!("Waiting for you since {}", format::clock(last.start));
            match work.questions.len() {
                1 => since,
                n => format!("{since}, question {} of {n}", question + 1),
            }
        }
        Group::Running => format!("Running since {}", format::clock(work.start())),
        Group::Queued => format!("Queued since {}", format::clock(work.start())),
        Group::Finished => format!("Merged at {}", format::clock(work.end(now))),
    };
    let color = if work.group() == Group::You {
        p.you
    } else {
        p.ink2
    };
    div()
        .pt_2()
        .pb_4()
        .child(
            text(TITLE)
                .line_height(px(28.))
                .font_weight(FontWeight::SEMIBOLD)
                .child(work.title),
        )
        .child(div().pt_1().text_color(color).child(when))
}

fn running(work: &Work, now: Minute, p: &Palette) -> Div {
    let last = work.last();
    let what = match last.kind {
        Kind::Slot => "Next".to_string(),
        kind if last.round > 1 => format!("{}, {} round", kind.name(), format::nth(last.round)),
        kind => kind.name().to_string(),
    };
    div()
        .pb_6()
        .child(
            div()
                .flex()
                .items_baseline()
                .gap_3()
                .text_color(p.ink2)
                .child(what)
                .child(figure(BASE).child(format::ticking(last.length(now)))),
        )
        .child(text(READ + 2.).pt_1().line_height(px(26.)).child(work.now))
}

fn finished(work: &Work, p: &Palette) -> Div {
    let file = |f: &crate::model::FileChange| {
        let number = |n: u32, sign: &str| {
            let shown = if n == 0 {
                String::new()
            } else {
                format!("{sign}{n}")
            };
            mono(BASE)
                .w(px(52.))
                .flex_none()
                .text_right()
                .text_color(p.ink2)
                .child(shown)
        };
        div()
            .flex()
            .h(px(24.))
            .items_center()
            .child(mono(BASE).flex_1().min_w_0().truncate().child(f.path))
            .child(number(f.added, "+"))
            .child(number(f.removed, "−"))
    };
    div()
        .pb_6()
        .child(text(READ).line_height(px(24.)).child(work.result))
        .child(div().pt_5().children(work.files.iter().map(file)))
}

/// Everything that happened, the newest first.
fn history(work: &Work, now: Minute, p: &Palette) -> Div {
    let mut lines = vec![];
    for span in work.spans.iter().rev() {
        for (i, note) in span.notes.iter().enumerate().rev() {
            let heads = i + 1 == span.notes.len();
            let name = match (heads, span.kind) {
                (false, _) => String::new(),
                (_, Kind::You) => "You".into(),
                (_, Kind::Ci) => "CI".into(),
                (_, Kind::Slot) => "Queue".into(),
                (_, kind) if span.round > 1 => format!("{} {}", kind.name(), span.round),
                (_, kind) => kind.name().into(),
            };
            let bad = span.failed && heads;
            let took = if heads {
                format::span(span.length(now))
            } else {
                String::new()
            };
            lines.push(
                div()
                    .flex()
                    .py(px(3.))
                    .when(i == 0, |d| d.pb_3())
                    .child(
                        figure(12.)
                            .w(px(48.))
                            .text_color(p.ink3)
                            .child(format::clock(span.start + note.after)),
                    )
                    .child(div().w(px(72.)).flex_none().text_color(p.ink2).child(name))
                    .child(
                        div()
                            .flex_1()
                            .min_w_0()
                            .text_color(if bad { p.fail } else { p.ink })
                            .child(note.text),
                    )
                    .child(
                        figure(12.)
                            .w(px(80.))
                            .text_right()
                            .text_color(p.ink3)
                            .child(took),
                    ),
            );
        }
    }
    div()
        .pt_4()
        .border_t_1()
        .border_color(p.line)
        .children(lines)
}

fn facts(work: &Work, now: Minute, p: &Palette) -> Div {
    let line = |mark: Option<Hsla>, name: String, time: String, cost: String| {
        div()
            .flex()
            .h(px(22.))
            .items_center()
            .child(
                div()
                    .w(px(8.))
                    .h(px(8.))
                    .mr_2()
                    .flex_none()
                    .when_some(mark, |d, c| d.bg(c)),
            )
            .child(
                div()
                    .flex_1()
                    .min_w_0()
                    .truncate()
                    .text_color(p.ink2)
                    .child(name),
            )
            .child(figure(12.).w(px(64.)).text_right().child(time))
            .child(
                figure(12.)
                    .w(px(52.))
                    .text_right()
                    .text_color(p.ink2)
                    .child(cost),
            )
    };
    let stages = Kind::STAGES
        .into_iter()
        .filter(|&k| work.rounds(k) > 0)
        .map(|kind| {
            let name = match work.rounds(kind) {
                1 => kind.name().to_string(),
                n => format!("{}, {n} rounds", kind.name()),
            };
            let cost = work.cost_in(kind, now);
            line(
                Some(p.stage(kind)),
                name,
                format::span(work.time_in(kind, now)),
                format::money_or_blank(cost),
            )
        });
    let waits = [(Kind::You, "You"), (Kind::Ci, "CI"), (Kind::Slot, "Queue")];
    let waits = waits
        .into_iter()
        .filter(|&(k, _)| work.rounds(k) > 0)
        .map(|(kind, name)| {
            let mark = (kind == Kind::You).then_some(p.you);
            let name = format!(
                "Waited for {}",
                if name == "You" {
                    "you"
                } else if name == "CI" {
                    "CI"
                } else {
                    "a slot"
                }
            );
            line(
                mark,
                name,
                format::span(work.time_in(kind, now)),
                String::new(),
            )
        });
    let links = [("Issue", Some(work.id)), ("Pull request", work.pull)];
    let links = links
        .into_iter()
        .filter_map(|(name, n)| Some((name, n?)))
        .map(|(name, n)| {
            div()
                .flex()
                .h(px(22.))
                .items_center()
                .pl_4()
                .child(div().flex_1().text_color(p.ink2).child(name))
                .child(mono(SMALL).child(format!("#{n}")))
        });
    div()
        .w(px(FACTS_W))
        .flex_none()
        .pt(px(13.))
        .child(
            line(
                None,
                "Total".into(),
                format::span(work.length(now)),
                format::money_or_blank(work.cost(now)),
            )
            .text_color(p.ink),
        )
        .child(div().h(px(6.)))
        .children(stages)
        .children(waits)
        .child(div().h(px(14.)))
        .children(links)
}
