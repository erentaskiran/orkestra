use gpui_kit::component::Sizable;
use gpui_kit::component::input::Input;
use gpui_kit::prelude::*;
use gpui_kit::{AnyElement, Context, Div, Window, div, px};

use crate::desk::Desk;
use crate::format;
use crate::model::{Group, Kind, Minute, Work};
use crate::theme::{BAR_H, BASE, LIST_W, Palette, SMALL, figure, mono, strong, text};

impl Desk {
    pub fn list(&self, window: &mut Window, cx: &mut Context<Self>) -> impl IntoElement + use<> {
        let p = self.pal();
        let now = self.now();
        let mut items: Vec<AnyElement> = vec![];
        let mut group = None;
        let rows = self.rows(cx);
        let shown = |g| rows.iter().filter(|w| w.group() == g).count();
        for work in &rows {
            if group != Some(work.group()) {
                group = Some(work.group());
                items.push(heading(work.group(), shown(work.group()), &p).into_any_element());
            }
            items.push(self.row(work, now, cx));
        }
        if items.is_empty() {
            let nothing = text(BASE).px_4().pt_3().text_color(p.ink2);
            items.push(
                nothing
                    .child("No work has this in its title.")
                    .into_any_element(),
            );
        }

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
                    .children(items),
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
            .pl(px(84.))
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

    fn row(&self, work: &Work, now: Minute, cx: &mut Context<Self>) -> AnyElement {
        let p = self.pal();
        let id = work.id;
        let chosen = self.selected == Some(id);
        let group = work.group();
        let title = strong(BASE).flex_1().min_w_0().truncate().child(work.title);
        let row = div()
            .id(("work", id as usize))
            .px_4()
            .py(px(5.))
            .when(chosen, |d| d.bg(p.selected))
            .when(!chosen, |d| d.hover(|s| s.bg(p.hover)))
            .on_click(cx.listener(move |desk, _, window, cx| {
                desk.focus.focus(window, cx);
                desk.select(Some(id), window, cx);
            }));

        if group == Group::Finished {
            let time = figure(12.)
                .text_color(p.ink3)
                .child(format::clock(work.end(now)));
            return row
                .flex()
                .items_baseline()
                .gap_3()
                .child(
                    title
                        .font_weight(gpui_kit::FontWeight::NORMAL)
                        .text_color(p.ink2),
                )
                .child(time)
                .into_any_element();
        }

        row.child(div().flex().child(title))
            .child(second_line(work, now, &p))
            .into_any_element()
    }

    /// Scrolls the list so that row `at` and its heading can be seen.
    pub fn reveal(&self, at: usize, cx: &Context<Self>) {
        let rows = self.rows(cx);
        let mut groups: Vec<Group> = rows.iter().take(at + 1).map(|w| w.group()).collect();
        groups.dedup();
        let item = if at == 0 { 0 } else { at + groups.len() };
        self.list_scroll.scroll_to_item(item);
    }
}

fn heading(group: Group, count: usize, p: &Palette) -> Div {
    let first = if group == Group::You { p.you } else { p.ink3 };
    div()
        .px_4()
        .pt_3()
        .pb_1()
        .flex()
        .justify_between()
        .text_color(first)
        .child(text(BASE).child(group.name()))
        .child(figure(12.).child(format!("{count}")))
}

fn second_line(work: &Work, now: Minute, p: &Palette) -> Div {
    let last = work.last();
    let wait = format::span(last.length(now));
    let words = div().flex_1().min_w_0().truncate();
    let line = div().flex().items_baseline().gap_3().text_color(p.ink2);
    match work.group() {
        Group::You => line
            .children(work.stopped_by_failure().then(|| {
                div()
                    .flex_none()
                    .mr(px(-9.))
                    .text_color(p.fail)
                    .child("Red check,")
            }))
            .child(words.text_color(p.you).child(if work.stopped_by_failure() {
                "needs a decision"
            } else {
                work.brief
            }))
            .child(figure(12.).text_color(p.you).child(wait)),
        Group::Running => line
            .child(words.child(format!(
                "{}: {}",
                stage_words(last.kind),
                lower_first(work.brief)
            )))
            .child(
                figure(12.)
                    .text_color(p.ink2)
                    .child(format::span(work.length(now))),
            ),
        _ => line
            .child(words.child(work.brief))
            .child(figure(12.).child(wait)),
    }
}

fn stage_words(kind: Kind) -> &'static str {
    match kind {
        Kind::Ci => "CI",
        _ => kind.name(),
    }
}

fn lower_first(s: &str) -> String {
    let mut chars = s.chars();
    chars
        .next()
        .map_or(String::new(), |c| c.to_lowercase().chain(chars).collect())
}
