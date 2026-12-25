use gpui_kit::prelude::*;
use gpui_kit::{Div, div, px};

use crate::data::{LIMIT, SLOTS};
use crate::desk::Desk;
use crate::format;
use crate::model::Group;
use crate::theme::{LIST_W, STATUS_H, mono, text};

impl Desk {
    pub fn status(&self) -> Div {
        let p = self.pal();
        let busy = self.count(Group::Running).min(SLOTS);
        let runner = match busy {
            0 => "Runner is on, nothing to do".to_string(),
            n => format!("Runner is on, {n} of {SLOTS} slots busy"),
        };
        let cost = self.cost_today();
        div()
            .h(px(STATUS_H))
            .flex_none()
            .flex()
            .items_center()
            .pr_4()
            .bg(p.side)
            .border_t_1()
            .border_color(p.line)
            .text_color(p.ink2)
            .child(text(12.).w(px(LIST_W)).pl_4().child(runner))
            .child(text(12.).flex_1().pl_8().child(format!(
                "{} of ${LIMIT:.0} spent today",
                format::money(cost)
            )))
            .child(text(12.).text_color(p.ink3).child("Commands Ctrl+K"))
            .child(mono(12.).pl_6().text_color(p.ink3).child("0.8.1"))
    }
}
