use gpui_kit::prelude::*;
use gpui_kit::{Div, div, px};

use crate::desk::Desk;
use crate::format;
use crate::model::{Day, Group};
use crate::theme::{LIST_W, STATUS_H, mono, text};

impl Desk {
    pub fn status(&self) -> Div {
        let p = self.pal();
        let bar = div()
            .h(px(STATUS_H))
            .flex_none()
            .flex()
            .items_center()
            .pr_4()
            .bg(p.side)
            .border_t_1()
            .border_color(p.line)
            .text_color(p.ink2);
        let commands = text(12.).text_color(p.ink3).child("Commands Ctrl+K");
        let Some(day) = &self.feed.day else {
            return bar.child(div().flex_1()).child(commands);
        };
        let running = self.count(Group::Running);
        let runner = match (day.health.runner, day.parallel) {
            (false, _) => "Runner is off, nothing goes on".to_string(),
            (true, _) if running == 0 => "Runner is on, nothing to do".into(),
            (true, Some(all)) => format!("Runner is on, {running} of {all} places taken"),
            (true, None) => format!("Runner is on, {running} at work"),
        };
        let spent = format::money(day.today_usd);
        let spent = match day.daily_usd {
            Some(limit) => format!("{spent} of {} spent today", format::money(limit)),
            None => format!("{spent} spent today"),
        };
        let runner_color = if day.health.runner { p.ink2 } else { p.you };
        bar.child(
            text(12.)
                .w(px(LIST_W))
                .flex_none()
                .pl_4()
                .text_color(runner_color)
                .child(runner),
        )
        .child(
            text(12.)
                .flex_1()
                .min_w_0()
                .truncate()
                .pl_8()
                .child([vec![spent], warnings(day)].concat().join(".  ")),
        )
        .child(commands)
        .child(
            mono(12.)
                .pl_6()
                .text_color(p.ink3)
                .child(format!("ork {}", day.version)),
        )
    }
}

/// What is wrong with ork itself, or keeps it from starting work.
fn warnings(day: &Day) -> Vec<String> {
    let health = &day.health;
    let mut all = vec![];
    if health.drain {
        all.push("No queued work starts, because ork is draining".into());
    }
    if !health.failed_checks.is_empty() {
        let names = health.failed_checks.join(", ");
        all.push(format!("The safety check of ork fails: {names}"));
    }
    if health.notify_fails {
        all.push("Notifications do not go out".into());
    }
    all
}
