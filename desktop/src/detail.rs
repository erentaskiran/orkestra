use gpui_kit::prelude::*;
use gpui_kit::{
    App, ClickEvent, Context, Div, ElementId, FontWeight, Hsla, Role, SharedString, Stateful,
    Window, div, px,
};
use std::time::{Duration, Instant};

use crate::desk::Desk;
use crate::format;
use crate::lack::Room;
use crate::list::now_words;
use crate::model::{Group, Kind, State, Time, Work};
use crate::theme::{BAR_H, BASE, LIST_W, Palette, READ, SMALL, TITLE, figure, mono, strong, text};

pub const MAIN_W: f32 = 720.;
const SIDE_W: f32 = 232.;
const SIDE_MOST: f32 = 480.;
/// From this length on a wait may well hold time in which nothing ran.
pub const LONG_WAIT: Time = 1800.;
const REQUEST_LETTERS: usize = 700;

impl Desk {
    pub fn detail(&self, window: &mut Window, cx: &mut Context<Self>) -> impl IntoElement + use<> {
        let page = div()
            .id("detail")
            .flex_1()
            .min_h_0()
            .overflow_y_scroll()
            .track_scroll(&self.detail_scroll)
            .px_8()
            .pb_8();
        let work = self.work().cloned();
        let footer = work.as_ref().and_then(|w| self.action_bar(w, window, cx));
        let page = match work {
            None => page.child(self.overview(cx)),
            Some(work) => page.child(self.work_page(&work, window, cx)),
        };
        div()
            .flex_1()
            .min_w_0()
            .h_full()
            .flex()
            .flex_col()
            .child(self.day_line(cx))
            .child(page)
            .children(footer)
    }

    fn work_page(&self, work: &Work, window: &mut Window, cx: &mut Context<Self>) -> Div {
        let p = self.pal();
        let now = self.now();
        let room = f32::from(crate::bar::room(window).size.width) - LIST_W - 64. - 48.;
        let side = (room - MAIN_W).clamp(SIDE_W, SIDE_MOST);
        let wide = side >= 340.;
        div()
            .flex()
            .gap(px(48.))
            .child(
                div()
                    .flex_1()
                    .min_w_0()
                    .max_w(px(MAIN_W))
                    .child(headline(work, now, &p))
                    .child(match work.group() {
                        Group::You => self.ask(work),
                        _ => self.standing(work, now, cx),
                    })
                    .children(self.unsent(work, cx))
                    .child(self.history(work, now))
                    .children((!wide).then(|| self.texts(work, wide, cx))),
            )
            .child(
                div()
                    .w(px(side))
                    .flex_none()
                    .child(self.facts(work, now, cx))
                    .children(wide.then(|| self.texts(work, wide, cx))),
            )
    }

    /// The whole state in one line. When ork does not answer, this is the place that says so.
    fn day_line(&self, cx: &mut Context<Self>) -> Div {
        let p = self.pal();
        let line = div()
            .h(px(BAR_H))
            .flex_none()
            .px_8()
            .flex()
            .items_center()
            .gap_1()
            .whitespace_nowrap()
            .text_color(p.ink2);
        if let Some(trouble) = &self.feed.trouble {
            let old = format::span(self.feed.age(Instant::now()).as_secs_f64());
            let words = trouble.detail().map_or(trouble.what_to_do(), Into::into);
            return line
                .child(
                    strong(BASE)
                        .text_color(p.ink)
                        .child(format!("{}. What you see is {old} old.", trouble.title())),
                )
                .child(div().min_w_0().flex_1().truncate().child(words))
                .child(
                    quiet_button("read-again", "Look again", &p)
                        .on_click(cx.listener(|desk, _, window, cx| desk.look_again(window, cx))),
                );
        }
        // Those that the first words tell of are not told of twice.
        let mut told = self.short_of_room();
        told.retain(|w| w.group() == Group::Running && self.count(Group::You) == 0);
        let first = match self.count(Group::You) {
            0 if self.nothing_starts() => div().text_color(p.ink).child("ork starts nothing now."),
            0 => match told.as_slice() {
                [] => div().child("Nothing needs you."),
                [one] => {
                    let words = one.held.as_ref().map(|h| h.brief().to_lowercase());
                    let words = format!("1 {}.", words.unwrap_or_default());
                    div().text_color(p.ink).child(words)
                }
                more => {
                    let words = format!("{} wait for room to run.", more.len());
                    div().text_color(p.ink).child(words)
                }
            },
            1 => div().text_color(p.you).child("1 waits for you."),
            n => div().text_color(p.you).child(format!("{n} wait for you.")),
        };
        let running = self.count(Group::Running) - told.len();
        let mut rest = match (running, self.count(Group::Queued)) {
            (0, 0) => "Nothing is running.".to_string(),
            (0, q) => format!("Nothing is running, {q} queued."),
            (n, 0) => format!("{n} running."),
            (n, q) => format!("{n} running, {q} queued."),
        };
        match self.count_today(State::Done) {
            0 => {}
            n => rest += &format!(" {n} done today."),
        }
        line.child(first).child(div().child(rest))
    }

    /// What a work that needs nobody does now.
    fn standing(&self, work: &Work, now: Time, cx: &mut Context<Self>) -> Div {
        let p = self.pal();
        let step = work.step.as_ref();
        let doing = match (work.state, work.last()) {
            (State::Paused, Some(span)) if step.is_some() => span.title(),
            _ => now_words(work),
        };
        let words = match (work.state, step) {
            (State::Done | State::Cancelled, _) => return div(),
            (_, Some(step)) => match &step.model {
                Some(model) => format!("{doing}: {} with {model}", step.role),
                None => format!("{doing}: {}", step.role),
            },
            _ => doing,
        };
        let since = step.map_or(work.at_it(now), |s| now - s.since);
        let looked = work.held.as_ref().filter(|h| h.is_last_look);
        let why = match looked {
            Some(held) => Some(held.words(now)),
            None => work.last().and_then(|s| s.why.clone()),
        };
        let why = why.filter(|_| work.state != State::Paused);
        div()
            .pb_6()
            .child(
                div()
                    .flex()
                    .items_baseline()
                    .gap_3()
                    .child(text(READ + 2.).line_height(px(26.)).child(words))
                    .child(
                        figure(BASE)
                            .text_color(p.ink2)
                            .child(format::ticking(since)),
                    ),
            )
            .children(why.map(|w| div().text_color(p.ink2).child(w)))
            .children(
                work.is_starved(now)
                    .then(|| self.starved(work, cx))
                    .flatten(),
            )
    }

    /// What to do about a wait that may last for ever on a small machine.
    fn starved(&self, work: &Work, cx: &mut Context<Self>) -> Option<Div> {
        let held = work.held.as_ref()?;
        let runner = self.feed.day.as_ref().is_some_and(|d| d.health.runner);
        let page = div().child(
            div()
                .pt_3()
                .line_height(px(20.))
                .child(held.way_out(runner, work.state == State::Queued)),
        );
        let Some(lack) = held.lack() else {
            return Some(page);
        };
        let ork = crate::ork::called();
        let words = |s: &'static str| div().pt_3().line_height(px(20.)).child(s);
        let clean = (lack.room == Room::Disk)
            .then(|| self.command("ork-clean", &format!("{ork} clean"), cx));
        let lower = lack.lower().map(|args| {
            let less = "Or let ork begin with less. Then the machine can get slow, and a step can fail when it needs more:";
            div()
                .child(words(less))
                .child(self.command("lower-limit", &format!("{ork} {args}"), cx))
        });
        let small = lower.is_none().then(|| {
            words("If this happens often, the machine is too small for ork as it is set now.")
        });
        Some(page.children(clean).children(lower).children(small))
    }

    /// Everything that happened, the newest first.
    fn history(&self, work: &Work, now: Time) -> Div {
        let p = self.pal();
        let detail = self.feed.detail.as_ref().filter(|d| d.id == work.id);
        let today = work.created >= format::midnight(now, 0);
        let when_w = if today { 56. } else { 120. };
        let lines = work.told_spans(now).rev().map(|span| {
            let error = span
                .failed
                .then(|| detail.and_then(|d| d.error_in(span)))
                .flatten();
            let words = match (span.failed, error) {
                (true, Some(error)) => format::cut(error, 400).0,
                (true, None) => "Ended red".into(),
                _ => span.why.clone().unwrap_or_default(),
            };
            let name = match span.kind.is_stage() {
                true => p.ink,
                false => p.ink2,
            };
            div()
                .flex()
                .py(px(4.))
                .child(
                    figure(12.)
                        .w(px(when_w))
                        .text_color(p.ink3)
                        .child(format::moment(span.start, now)),
                )
                .child(
                    div()
                        .w(px(96.))
                        .flex_none()
                        .text_color(name)
                        .child(span.title()),
                )
                .child(
                    div()
                        .flex_1()
                        .min_w_0()
                        .line_clamp(if span.failed { 6 } else { 2 })
                        .text_ellipsis()
                        .text_color(if span.failed { p.fail } else { p.ink2 })
                        .child(words),
                )
                .child(
                    figure(12.)
                        .w(px(60.))
                        .text_right()
                        .text_color(p.ink3)
                        .child(format::money_or_blank(span.usd)),
                )
                .child(
                    figure(12.)
                        .w(px(84.))
                        .text_right()
                        .text_color(p.ink2)
                        .child(format::span(span.length(work.end(now)))),
                )
        });
        div()
            .pt_4()
            .pb_4()
            .border_t_1()
            .border_color(p.line)
            .children(lines)
    }

    fn facts(&self, work: &Work, now: Time, cx: &mut Context<Self>) -> Div {
        let p = self.pal();
        let stages = Kind::STAGES
            .into_iter()
            .filter(|&k| work.rounds(k) > 0)
            .map(|kind| {
                let name = match work.rounds(kind) {
                    1 => kind.name().to_string(),
                    n => format!("{}, {n} rounds", kind.name()),
                };
                let time = format::span(work.time_in(kind, now));
                let cost = format::money_or_blank(work.cost_in(kind));
                fact(Some(p.stage(kind)), name, time, cost, &p)
            });
        let waits = Kind::WAITS
            .into_iter()
            .filter(|&k| work.time_in(k, now) >= 60.)
            .map(|kind| {
                let mark = (kind == Kind::You).then_some(p.you);
                let time = format::span(work.time_in(kind, now));
                let cost = format::money_or_blank(work.cost_in(kind));
                fact(mark, kind.name().into(), time, cost, &p)
            });
        let long = |s: &crate::model::Span| {
            !s.kind.is_stage()
                && !matches!(s.kind, Kind::You | Kind::Paused)
                && s.length(work.end(now)) >= LONG_WAIT
        };
        let doubt = work.spans.iter().any(long).then(|| {
            text(12.)
                .pl_4()
                .pt_1()
                .text_color(p.ink3)
                .child("A long wait can hold time in which the runner was off.")
        });
        let links = [
            ("Issue", work.issue, &work.issue_url),
            ("Pull request", work.pull, &work.pull_url),
        ];
        let links = links.into_iter().filter_map(|(name, n, url)| {
            let row = div()
                .id(name)
                .flex()
                .h(px(22.))
                .items_center()
                .pl_4()
                .child(div().flex_1().text_color(p.ink2).child(name));
            let number = mono(12.).child(format!("#{}", n?));
            Some(match url.clone() {
                None => row.child(number),
                Some(url) => {
                    let fresh = |(text, at): &(String, Instant)| {
                        *text == url && at.elapsed() < Duration::from_secs(2)
                    };
                    let copied = self.copied.as_ref().is_some_and(fresh);
                    row.hover(|s| s.bg(p.hover))
                        .cursor_pointer()
                        .child(text(SMALL).pr_2().text_color(p.ink3).child(if copied {
                            "link copied"
                        } else {
                            "copy link"
                        }))
                        .child(number)
                        .on_click(cx.listener(move |desk, _, _, cx| desk.copy(&url, cx)))
                }
            })
        });
        let links: Vec<_> = links.collect();
        div()
            .pt(px(13.))
            .max_w(px(320.))
            .child(
                fact(
                    None,
                    "Total".into(),
                    format::span(work.length(now)),
                    format::money_or_blank(work.usd),
                    &p,
                )
                .text_color(p.ink),
            )
            .child(div().h(px(6.)))
            .children(stages)
            .child(div().h(px(6.)))
            .children(waits)
            .children(doubt)
            .child(div().h(px(14.)))
            .child(
                div()
                    .flex()
                    .h(px(22.))
                    .items_center()
                    .pl_4()
                    .gap_3()
                    .child(
                        div()
                            .flex_1()
                            .min_w_0()
                            .truncate()
                            .text_color(p.ink2)
                            .child(work.repo.clone()),
                    )
                    .child(mono(12.).child(format!("L{}", work.id))),
            )
            .children(links)
    }

    /// The request, and what the user said about it since.
    fn texts(&self, work: &Work, indent: bool, cx: &mut Context<Self>) -> Div {
        let p = self.pal();
        let head = |s: &'static str| div().pt_6().pb_1().text_color(p.ink3).child(s);
        let page = div()
            .when(indent, |d| d.pl_4())
            .max_w(px(MAIN_W))
            .text_color(p.ink2);
        let Some(detail) = self.feed.detail.as_ref().filter(|d| d.id == work.id) else {
            let why = self.feed.detail_trouble.as_ref();
            return page
                .children(why.map(|_| div().pt_6().child("The request could not be read.")));
        };
        let told = detail
            .told
            .iter()
            .rev()
            .map(|t| div().pb_2().child(t.clone()));
        let most = if self.whole_request {
            usize::MAX
        } else {
            REQUEST_LETTERS
        };
        let (request, more) = format::cut(detail.request.trim(), most);
        let more = more.then(|| {
            quiet_button("whole-request", "Show all of it", &p)
                .ml(px(-8.))
                .on_click(cx.listener(|desk, _, _, cx| {
                    desk.whole_request = true;
                    cx.notify();
                }))
        });
        page.when(!detail.told.is_empty(), |d| {
            d.child(head("What you told ork")).children(told)
        })
        .when(!request.is_empty(), |d| {
            d.child(head("The request")).child(request).children(more)
        })
    }
}

fn fact(mark: Option<Hsla>, name: String, time: String, cost: String, p: &Palette) -> Div {
    let square = div().w(px(8.)).h(px(8.)).mr_2().flex_none();
    div()
        .flex()
        .h(px(22.))
        .items_center()
        .child(square.when_some(mark, |d, c| d.bg(c)))
        .child(
            div()
                .flex_1()
                .min_w_0()
                .truncate()
                .text_color(p.ink2)
                .child(name),
        )
        .child(figure(12.).w(px(76.)).text_right().child(time))
        .child(
            figure(12.)
                .w(px(56.))
                .text_right()
                .text_color(p.ink2)
                .child(cost),
        )
}

/// A question, and in a row of its own below it, at the left, the yes and the no. No button that
/// asks one stands there, so that a double click on it cannot be the yes.
pub fn question(words: impl Into<SharedString>, yes: Stateful<Div>, no: Stateful<Div>) -> Div {
    let words = strong(BASE)
        .line_height(px(20.))
        .min_h(px(28.))
        .flex()
        .items_center()
        .child(div().min_w_0().child(words.into()));
    let row = div().flex().items_center().gap_2().child(yes).child(no);
    div().min_w_0().flex_1().child(words).child(row)
}

/// Lets only a single click through. The second one of a double click was meant for what stood there
/// before.
pub fn single(
    on_click: impl Fn(&ClickEvent, &mut Window, &mut App) + 'static,
) -> impl Fn(&ClickEvent, &mut Window, &mut App) + 'static {
    move |event, window, cx| {
        if event.click_count() == 1 {
            on_click(event, window, cx);
        }
    }
}

/// A button that does not call for attention.
pub fn quiet_button(
    id: impl Into<ElementId>,
    name: impl Into<SharedString>,
    p: &Palette,
) -> Stateful<Div> {
    let hover = p.selected;
    let name = name.into();
    let id = id.into();
    let selector = id.clone();
    div()
        .id(id)
        .debug_selector(move || selector.to_string())
        .role(Role::Button)
        .aria_label(name.clone())
        .h(px(28.))
        .px_2()
        .flex()
        .flex_none()
        .items_center()
        .rounded(px(3.))
        .text_color(p.ink)
        .cursor_pointer()
        .hover(move |s| s.bg(hover))
        .child(name)
}

fn headline(work: &Work, now: Time, p: &Palette) -> Div {
    let since = |from: Time| {
        format!(
            "{} ({})",
            format::moment(from, now),
            format::span(now - from)
        )
    };
    let when = match work.state {
        State::Parked => match work.rests_since() {
            Some(from) => format!("Waiting for you since {}", since(from)),
            None => "Waiting for you".into(),
        },
        State::Running | State::Waiting => format!("Started {}", since(work.created)),
        State::Queued => format!("Queued since {}", since(work.created)),
        State::Paused => match work.rests_since() {
            Some(from) => format!("Paused since {}", since(from)),
            None => "Paused, but the step that runs still ends".into(),
        },
        State::Done => format!("Done {}", format::moment(work.end(now), now)),
        State::Cancelled => format!("Cancelled {}", format::moment(work.end(now), now)),
    };
    let color = if work.group() == Group::You {
        p.you
    } else {
        p.ink2
    };
    let (size, height) = match work.title.chars().count() {
        0..=140 => (TITLE, 28.),
        _ => (READ + 2., 24.),
    };
    div()
        .pt_2()
        .pb_4()
        .child(
            text(size)
                .line_height(px(height))
                .font_weight(FontWeight::SEMIBOLD)
                .child(work.title.clone()),
        )
        .child(div().pt_1().text_color(color).child(when))
}
