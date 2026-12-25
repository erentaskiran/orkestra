use gpui_kit::prelude::*;
use gpui_kit::{AnyElement, Context, Div, FontWeight, div, px};

use crate::desk::Desk;
use crate::format;
use crate::model::{Group, Kind, Work};
use crate::theme::{BASE, READ, TITLE, figure, mono, strong, text};

impl Desk {
    /// The day as a whole. Shown when no work is selected.
    pub fn overview(&self, cx: &mut Context<Self>) -> Div {
        let p = self.pal();
        let now = self.now();
        let done: Vec<&Work> = self
            .day
            .works
            .iter()
            .filter(|w| w.group() == Group::Finished)
            .collect();
        let you = self.count(Group::You);
        let title = match (you, self.count(Group::Running)) {
            (0, 0) => "All quiet".to_string(),
            (0, _) => "Nothing needs you".to_string(),
            (1, _) => "1 waits for you".to_string(),
            (n, _) => format!("{n} wait for you"),
        };
        let last = done.iter().map(|w| w.end(now)).fold(0., f64::max);
        let asked: Vec<f64> = done
            .iter()
            .flat_map(|w| &w.spans)
            .filter(|s| s.kind == Kind::You)
            .map(|s| s.length(now))
            .collect();
        let mean = asked.iter().sum::<f64>() / asked.len().max(1) as f64;
        let story = format!(
            "The last merge was {} ago, at {}. ork asked you {} today and waited {} for an answer on average.",
            format::span(now - last),
            format::clock(last),
            format::count(asked.len(), "time", "times"),
            format::span(mean),
        );
        let rows: Vec<AnyElement> = done.iter().map(|w| self.done_row(w, cx)).collect();
        div()
            .max_w(px(860.))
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
                    .max_w(px(600.))
                    .pt_1()
                    .pb_6()
                    .text_color(p.ink2)
                    .child(story),
            )
            .children(rows)
    }

    /// What came out: the title and the first sentence of the result.
    fn done_row(&self, work: &Work, cx: &mut Context<Self>) -> AnyElement {
        let p = self.pal();
        let id = work.id;
        let added: u32 = work.files.iter().map(|f| f.added).sum();
        let removed: u32 = work.files.iter().map(|f| f.removed).sum();
        div()
            .id(("done", id as usize))
            .flex()
            .mx(px(-12.))
            .px_3()
            .py(px(8.))
            .hover(|s| s.bg(p.hover))
            .child(
                figure(BASE)
                    .w(px(56.))
                    .text_color(p.ink3)
                    .child(format::clock(work.end(self.now()))),
            )
            .child(
                div()
                    .flex_1()
                    .min_w_0()
                    .child(strong(BASE).child(work.title))
                    .child(div().max_w(px(600.)).text_color(p.ink2).child(work.result)),
            )
            .child(
                figure(BASE)
                    .w(px(112.))
                    .text_right()
                    .text_color(p.ink2)
                    .child(format!("+{added} −{removed}")),
            )
            .child(
                mono(12.)
                    .w(px(64.))
                    .flex_none()
                    .text_right()
                    .text_color(p.ink2)
                    .child(format!("#{}", work.pull.unwrap_or_default())),
            )
            .on_click(cx.listener(move |desk, _, window, cx| desk.select(Some(id), window, cx)))
            .into_any_element()
    }
}
