use gpui_kit::component::Sizable;
use gpui_kit::component::input::Input;
use gpui_kit::prelude::*;
use gpui_kit::{AnyElement, Context, Div, FontWeight, Role, Window, div, point, px};

use crate::desk::Desk;
use crate::format;
use crate::model::{Group, State, Time, Work};
use crate::theme::{BAR_H, BASE, LIST_W, Palette, SMALL, figure, mono, strong, text};

const HEADING_H: f32 = 36.;
const OPEN_H: f32 = 46.;
const ENDED_H: f32 = 28.;

/// A line of the list. All have a fixed height, so that only those in sight are built.
enum Line<'a> {
    Heading(Group, usize),
    Row(&'a Work),
}

impl Line<'_> {
    fn height(&self) -> f32 {
        match self {
            Line::Heading(..) => HEADING_H,
            Line::Row(w) if w.group() == Group::Finished => ENDED_H,
            Line::Row(_) => OPEN_H,
        }
    }
}

fn lines<'a>(rows: &[&'a Work]) -> Vec<Line<'a>> {
    let mut lines = vec![];
    for group in Group::ALL {
        let same: Vec<&&Work> = rows.iter().filter(|w| w.group() == group).collect();
        if !same.is_empty() {
            lines.push(Line::Heading(group, same.len()));
            lines.extend(same.into_iter().map(|w| Line::Row(w)));
        }
    }
    lines
}

impl Desk {
    pub fn list(&self, window: &mut Window, cx: &mut Context<Self>) -> impl IntoElement + use<> {
        let p = self.pal();
        let now = self.now();
        let rows = self.rows(cx);
        let seen_from = -f32::from(self.list_scroll.offset().y);
        let seen_to = seen_from + f32::from(window.viewport_size().height);
        let (mut top, mut above, mut below) = (0f32, 0f32, 0f32);
        let mut items: Vec<AnyElement> = vec![];
        for line in lines(&rows) {
            let height = line.height();
            top += height;
            if top < seen_from {
                above += height;
            } else if top - height > seen_to {
                below += height;
            } else {
                items.push(match line {
                    Line::Heading(group, n) => self.heading(group, n).into_any_element(),
                    Line::Row(work) => self.row(work, now, cx),
                });
            }
        }
        let none = rows.is_empty().then(|| {
            text(BASE)
                .px_4()
                .pt_3()
                .text_color(p.ink2)
                .child("No work here has this in its title, repository or number.")
        });

        div()
            .w(px(LIST_W))
            .flex_none()
            .h_full()
            .flex()
            .flex_col()
            .bg(p.side)
            .border_r_1()
            .border_color(p.line)
            .child(self.filter_bar(window, cx))
            .child(
                div()
                    .id("list")
                    .flex_1()
                    .min_h_0()
                    .overflow_y_scroll()
                    .track_scroll(&self.list_scroll)
                    .pb_3()
                    .child(div().h(px(above)).flex_none())
                    .children(items)
                    .children(none)
                    .child(div().h(px(below)).flex_none()),
            )
    }

    fn filter_bar(&self, window: &Window, cx: &Context<Self>) -> Div {
        let p = self.pal();
        let filter = self.filter.read(cx);
        let idle =
            filter.value().is_empty() && !filter.presentation().focus_handle().is_focused(window);
        div()
            .h(px(BAR_H))
            .flex_none()
            .flex()
            .items_center()
            .pl(px(16.))
            .pr_4()
            .child(
                Input::new(&self.filter)
                    .small()
                    .appearance(false)
                    .flex_1()
                    .text_size(px(BASE)),
            )
            .children(idle.then(|| mono(SMALL).text_color(p.ink3).child("/")))
    }

    fn heading(&self, group: Group, count: usize) -> Div {
        let p = self.pal();
        let color = if group == Group::You { p.you } else { p.ink3 };
        let name = match group {
            Group::You => "Waiting for you",
            Group::Running => "Running",
            Group::Queued => "Queued",
            Group::Paused => "Paused by you",
            Group::Finished if self.days > 1 => "Finished, last 7 days",
            Group::Finished => "Finished today",
        };
        div()
            .h(px(HEADING_H))
            .flex_none()
            .px_4()
            .pb(px(5.))
            .flex()
            .items_end()
            .justify_between()
            .text_color(color)
            .child(text(BASE).child(name))
            .child(figure(12.).child(format!("{count}")))
    }

    fn row(&self, work: &Work, now: Time, cx: &mut Context<Self>) -> AnyElement {
        let p = self.pal();
        let id = work.id;
        let chosen = self.selected == Some(id);
        let title = strong(BASE)
            .flex_1()
            .min_w_0()
            .truncate()
            .child(work.title.clone());
        let row = div()
            .id(("work", id as usize))
            .role(Role::Button)
            .aria_label(format!("{}. {}", work.title, now_words(work)))
            .flex_none()
            .px_4()
            .when(chosen, |d| d.bg(p.selected))
            .when(!chosen, |d| d.hover(|s| s.bg(p.hover)))
            .on_click(cx.listener(move |desk, _, window, cx| {
                desk.focus.focus(window, cx);
                desk.select(Some(id), window, cx);
            }));

        if work.group() == Group::Finished {
            let end = match work.state {
                State::Cancelled => "cancelled".to_string(),
                _ if self.days > 1 => format::moment(work.end(now), now),
                _ => format::clock(work.end(now)),
            };
            let end = figure(12.).text_color(p.ink3).child(end);
            return row
                .h(px(ENDED_H))
                .flex()
                .items_center()
                .gap_3()
                .child(title.font_weight(FontWeight::NORMAL).text_color(p.ink2))
                .child(end)
                .into_any_element();
        }

        row.h(px(OPEN_H))
            .py(px(5.))
            .child(div().flex().child(title))
            .child(second_line(work, now, &p))
            .into_any_element()
    }

    /// Scrolls the list just far enough to see row `at` and, for the first of a group, its heading.
    pub fn reveal(&self, at: usize, window: &Window, cx: &Context<Self>) {
        let rows = self.rows(cx);
        let Some(work) = rows.get(at) else { return };
        let (mut top, mut heading) = (0f32, 0f32);
        for line in lines(&rows) {
            match line {
                Line::Row(w) if w.id == work.id => {
                    let first = top - heading;
                    let bottom = top + line.height();
                    let score = self.geometry(rows.len(), window).height;
                    let room = f32::from(window.viewport_size().height)
                        - score
                        - BAR_H
                        - crate::theme::STATUS_H;
                    let offset = -f32::from(self.list_scroll.offset().y);
                    let offset = offset.max(bottom + 12. - room).min(first);
                    self.list_scroll
                        .set_offset(point(px(0.), px(-offset.max(0.))));
                    return;
                }
                Line::Heading(..) => heading = HEADING_H,
                Line::Row(_) => heading = 0.,
            }
            top += line.height();
        }
    }
}

fn second_line(work: &Work, now: Time, p: &Palette) -> Div {
    let words = div().flex_1().min_w_0().truncate();
    let line = div().flex().items_baseline().gap_3().text_color(p.ink2);
    let time = |t: Time| figure(12.).child(format::span(t));
    let what = now_words(work);
    match work.group() {
        Group::You => {
            let color = if work.stopped_red() { p.fail } else { p.you };
            line.child(words.text_color(color).child(what))
                .child(time(work.at_it(now)).text_color(p.you))
        }
        Group::Running => line.child(words.child(what)).child(time(work.length(now))),
        _ => line.child(words.child(what)).child(time(work.at_it(now))),
    }
}

/// Where a work stands, in a few words.
pub fn now_words(work: &Work) -> String {
    if let Some(stop) = &work.stop {
        return match stop.questions.len() {
            0 => stop.brief.clone(),
            n => format::count(n, "question", "questions"),
        };
    }
    if let Some(wait) = &work.wait {
        return wait.clone();
    }
    let last = work.last();
    match work.state {
        State::Queued => "Has not started".into(),
        State::Paused if work.step.is_some() => "Stops after this step".into(),
        State::Paused => "Goes on when you resume it".into(),
        State::Done => "Done".into(),
        State::Cancelled => "Cancelled".into(),
        _ => match last {
            Some(s) if s.kind.is_stage() => s.title(),
            Some(s) if s.kind == crate::model::Kind::Other => "Between two steps".into(),
            Some(s) => format!("Waits: {}", s.title()),
            None => "Running".into(),
        },
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::wire::{self, tests::DAY};

    #[test]
    fn a_pause_during_a_step_does_not_claim_that_the_work_stands() {
        let day = wire::day(DAY).unwrap();
        let work = |id| day.works.iter().find(|w| w.id == id).unwrap().clone();
        let mut runs = work(388);
        runs.state = State::Paused;
        assert_eq!(runs.rests_since(), None);
        assert_eq!(now_words(&runs), "Stops after this step");
        assert!(work(385).rests_since().is_some());
        assert_eq!(now_words(&work(385)), "Goes on when you resume it");
    }

    #[test]
    fn words_say_what_ork_knows_and_no_more() {
        let day = wire::day(DAY).unwrap();
        let words = |id| now_words(day.works.iter().find(|w| w.id == id).unwrap());
        assert_eq!(words(377), "3 questions");
        assert_eq!(words(380), "Red CI");
        assert_eq!(words(387), "Waits for its pull request");
        assert_eq!(words(388), "Plan");
    }
}
