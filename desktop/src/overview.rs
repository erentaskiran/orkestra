use gpui_kit::prelude::*;
use gpui_kit::{AnyElement, Context, Div, FontWeight, div, px};

use crate::desk::Desk;
use crate::detail::quiet_button;
use crate::format;
use crate::lack::Cause;
use crate::model::{Group, Kind, State, Work};
use crate::ork::Trouble;
use crate::theme::{BASE, READ, TITLE, figure, mono, strong, text};

/// More than anyone reads here. The list and the score have them all.
const MOST: usize = 60;

impl Desk {
    /// The day as a whole. Shown when no work is selected.
    pub fn overview(&self, cx: &mut Context<Self>) -> Div {
        let p = self.pal();
        let title = self.title();
        let ended: Vec<&Work> = self
            .feed
            .works
            .iter()
            .filter(|w| w.group() == Group::Finished)
            .collect();
        let rows: Vec<AnyElement> = ended
            .iter()
            .take(MOST)
            .map(|w| self.done_row(w, cx))
            .collect();
        let rest = ended.len().saturating_sub(MOST);
        let days = match self.days {
            1 => "Show the last 7 days",
            _ if self.feed.is_reading_past() => "Reading the last 7 days…",
            _ => "Show only today",
        };
        div()
            .max_w(px(980.))
            .pt_2()
            .child(
                text(TITLE)
                    .line_height(px(28.))
                    .font_weight(FontWeight::SEMIBOLD)
                    .child(title),
            )
            .child(
                text(READ)
                    .line_height(px(24.))
                    .max_w(px(640.))
                    .pt_1()
                    .pb_2()
                    .text_color(p.ink2)
                    .child(self.story()),
            )
            .child(
                quiet_button("days", days, &p)
                    .w(px(180.))
                    .ml(px(-8.))
                    .mb_3()
                    .on_click(cx.listener(|desk, _, window, cx| desk.switch_days(window, cx))),
            )
            .children(self.past_trouble().map(|words| {
                let words = div().pb_3().text_color(p.ink).child(words);
                words.max_w(px(640.))
            }))
            .children(rows)
            .children((rest > 0).then(|| {
                div()
                    .pt_3()
                    .text_color(p.ink2)
                    .child(format!("{rest} more are in the list."))
            }))
    }

    /// The day in a few words.
    pub fn title(&self) -> String {
        let held = self.short_of_room();
        let held = held.first().and_then(|w| w.held.as_ref());
        let runner = self.feed.day.as_ref().is_some_and(|d| d.health.runner);
        match (self.count(Group::You), self.count(Group::Running)) {
            _ if self.feed.works.is_empty() => "No work now".into(),
            (0, _) if self.nothing_starts() => "ork starts nothing now".into(),
            (0, _) if held.is_some() && !runner => "Work waits, and the runner is off".into(),
            (0, _) if held.is_some_and(|h| matches!(h.cause, Cause::Other(_))) => {
                "Work waits, and ork gives a reason".into()
            }
            (0, _) if held.is_some() => "Work waits for room on this machine".into(),
            (0, 0) if self.held().is_none() => "All quiet".into(),
            (0, _) => "Nothing needs you".into(),
            (1, _) => "1 waits for you".into(),
            (n, _) => format!("{n} wait for you"),
        }
    }

    /// Why there are not as many days as the user wants to see.
    pub fn past_trouble(&self) -> Option<String> {
        let trouble = self.feed.past_trouble.as_ref()?;
        let what = match self.feed.has_past {
            true => "The last 7 days could not be read again, so they may be old",
            false => "The last 7 days could not be read, so this is only today",
        };
        let why = trouble.detail().unwrap_or(trouble.title());
        Some(format!("{what}: {why}"))
    }

    pub fn story(&self) -> String {
        let now = self.now();
        let today = format::midnight(now, 0);
        let Some(day) = &self.feed.day else {
            return String::new();
        };
        let mut story = vec![];
        if let Some(held) = self.held().filter(|h| h.cause != Cause::Turn) {
            story.push(held.words(now));
        }
        let known = |w: &&Work| !matches!(w.held.as_ref().map(|h| &h.cause), Some(Cause::Other(_)));
        if self.short_of_room().iter().any(known) {
            story.push("Choose the waiting work to see what you can do.".into());
        }
        let done = day.works.iter().filter(|w| w.state == State::Done);
        match done.map(|w| w.end(now)).reduce(f64::max) {
            Some(last) => story.push(format!(
                "The last work was done {} ago, at {}.",
                format::span(now - last),
                format::clock(last)
            )),
            None => story.push("Nothing was finished today.".into()),
        }
        let stops = day.works.iter().flat_map(|w| &w.spans);
        let stops = stops.filter(|s| s.kind == Kind::You && s.start >= today);
        match stops.count() {
            0 => {}
            n => story.push(format!(
                "ork stopped for you {} today.",
                format::count(n, "time", "times")
            )),
        }
        let before = day.spend.iter().rev().nth(1).copied().unwrap_or(0.);
        let all: f64 = day.spend.iter().sum();
        if all > 0. {
            story.push(format!(
                "It spent {} today, {} yesterday and {} in the last {} days.",
                format::money(day.today_usd),
                format::money(before),
                format::money(all),
                day.spend.len()
            ));
        }
        if self.feed.works.is_empty() {
            story.push(format!(
                "To start work, run {} issue <number> in the folder of a repository.",
                crate::ork::called()
            ));
        }
        story.join(" ")
    }

    fn done_row(&self, work: &Work, cx: &mut Context<Self>) -> AnyElement {
        let p = self.pal();
        let id = work.id;
        let now = self.now();
        let when_w = if self.days > 1 { 120. } else { 56. };
        let right = |w: f32, s: String| {
            figure(BASE)
                .w(px(w))
                .text_right()
                .text_color(p.ink2)
                .child(s)
        };
        let end = match (work.state, work.pull) {
            (State::Cancelled, _) => "cancelled".into(),
            (_, Some(n)) => format!("#{n}"),
            _ => String::new(),
        };
        let red = work.spans.iter().filter(|s| s.failed).count();
        let red = match red {
            0 => None,
            1 => Some("Went red once".to_string()),
            n => Some(format!("Went red {n} times")),
        };
        let red = red.map(|words| div().text_color(p.ink2).child(words));
        div()
            .id(("done", id as usize))
            .flex()
            .mx(px(-12.))
            .px_3()
            .py(px(7.))
            .hover(|s| s.bg(p.hover))
            .child(
                figure(BASE)
                    .w(px(when_w))
                    .text_color(p.ink3)
                    .child(format::moment(work.end(now), now)),
            )
            .child(
                div()
                    .flex_1()
                    .min_w_0()
                    .child(
                        strong(BASE)
                            .line_clamp(2)
                            .text_ellipsis()
                            .child(work.title.clone()),
                    )
                    .children(red),
            )
            .child(right(84., format::span(work.length(now))))
            .child(right(72., format::money_or_blank(work.usd)))
            .child(
                mono(12.)
                    .w(px(84.))
                    .flex_none()
                    .text_right()
                    .text_color(p.ink2)
                    .child(end),
            )
            .on_click(cx.listener(move |desk, _, window, cx| desk.select(Some(id), window, cx)))
            .into_any_element()
    }

    /// The whole window before the first answer of ork.
    pub fn nothing(&self, cx: &mut Context<Self>) -> Div {
        let p = self.pal();
        let page = div().flex_1().flex().flex_col().justify_center().px_8();
        if self.setup.guide.is_deciding() {
            let long = self
                .setup
                .guide
                .reading
                .map_or(0, |at| at.elapsed().as_secs());
            let words = match long {
                0..5 => "Looking at this machine…".to_string(),
                s => format!(
                    "Looking at this machine for {s} s now. A program answers slowly; ork waits up to 2 minutes."
                ),
            };
            return page.items_center().text_color(p.ink2).child(words);
        }
        let Some(trouble) = &self.feed.trouble else {
            return page.items_center().text_color(p.ink2).child("Reading ork…");
        };
        let can_set_up = *trouble == Trouble::NoWorkYet && self.setup.guide.machine.is_some();
        let detail = trouble.detail().map(|d| {
            let block = div().mt_4().pl_3().border_l_1().border_color(p.ink3);
            block.text_color(p.ink2).child(d.to_string())
        });
        page.items_center().child(
            div()
                .w(px(600.))
                .child(
                    text(TITLE)
                        .line_height(px(28.))
                        .font_weight(FontWeight::SEMIBOLD)
                        .child(trouble.title()),
                )
                .child(
                    text(READ)
                        .line_height(px(24.))
                        .pt_1()
                        .text_color(p.ink2)
                        .child(self.what_to_do(trouble)),
                )
                .children(detail)
                .child(
                    div()
                        .pt_5()
                        .flex()
                        .items_center()
                        .gap_3()
                        .children(can_set_up.then(|| {
                            crate::setup_page::main_button("set-up", "Set up ork", true, &p)
                                .on_click(cx.listener(|desk, _, window, cx| {
                                    desk.show_setup(None, window, cx)
                                }))
                        }))
                        .child(quiet_button("look", "Look again", &p).ml(px(-8.)).on_click(
                            cx.listener(|desk, _, window, cx| desk.look_again(window, cx)),
                        ))
                        .child(
                            div()
                                .text_color(p.ink3)
                                .child("This window looks again by itself."),
                        ),
                ),
        )
    }
}
