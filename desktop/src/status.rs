use gpui_kit::prelude::*;
use gpui_kit::{Div, div, px};

use crate::VERSION;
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
            let own = mono(12.).pl_6().text_color(p.ink3).child(versions(None));
            return bar.child(div().flex_1()).child(commands).child(own);
        };
        let running = self.count(Group::Running);
        let starved = self.short_of_room();
        let stuck = starved.iter().filter(|w| w.group() == Group::Running);
        let at_work = running - stuck.count();
        let queued = self.count(Group::Queued);
        let runner = runner_words(day, running, queued, (at_work, starved.len()));
        let spent = format::money(day.today_usd);
        let spent = match day.daily_usd {
            Some(limit) => format!("{spent} of {} spent today", format::money(limit)),
            None => format!("{spent} spent today"),
        };
        let mut notes = vec![spent];
        notes.extend(self.past_trouble());
        if self.keeper.fails() {
            notes.push("Your drafts and the theme cannot be kept on disk".into());
        }
        notes.extend(warnings(day));
        let version = versions(day.version.as_deref());
        // In the setup the open step is the one thing that needs somebody.
        let quiet = day.health.runner || self.setup.guide.open;
        let runner_color = if quiet { p.ink2 } else { p.you };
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
                .child(notes.join(".  ")),
        )
        .child(commands)
        .child(mono(12.).pl_6().text_color(p.ink3).child(version))
    }
}

/// One number while ork and the window are of the same release.
fn versions(ork: Option<&str>) -> String {
    match ork {
        Some(v) if v == VERSION => format!("ork {v}"),
        Some(v) => format!("window {VERSION}, ork {v}"),
        None => format!("window {VERSION}"),
    }
}

/// `running` counts also what waits for room to run. `starved` waits so for long, queued or not.
fn runner_words(
    day: &Day,
    running: usize,
    queued: usize,
    (at_work, starved): (usize, usize),
) -> String {
    match (day.health.runner, day.parallel) {
        (false, _) => "Runner is off, nothing goes on".into(),
        (true, _) if running + queued == 0 => "Runner is on, nothing to do".into(),
        (true, _) if at_work == 0 && starved == 1 => "Runner is on, 1 waits for room".into(),
        (true, _) if at_work == 0 && starved > 1 => {
            format!("Runner is on, {starved} wait for room")
        }
        (true, _) if running == 0 => format!("Runner is on, {queued} queued, none started"),
        (true, Some(all)) => format!("Runner is on, {running} of {all} places taken"),
        (true, None) => format!("Runner is on, {running} at work"),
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

#[cfg(test)]
mod tests {
    use super::*;
    use crate::wire::{self, tests::DAY};

    #[test]
    fn queued_work_is_not_nothing_to_do() {
        let mut day = wire::day(DAY).unwrap();
        assert_eq!(
            runner_words(&day, 0, 0, (0, 0)),
            "Runner is on, nothing to do"
        );
        let words = runner_words(&day, 0, 2, (0, 0));
        assert_eq!(words, "Runner is on, 2 queued, none started");
        let words = runner_words(&day, 1, 2, (1, 2));
        assert_eq!(words, "Runner is on, 1 of 3 places taken");
        let words = runner_words(&day, 1, 2, (0, 1));
        assert_eq!(words, "Runner is on, 1 waits for room");
        let words = runner_words(&day, 0, 2, (0, 2));
        assert_eq!(words, "Runner is on, 2 wait for room");
        day.health.runner = false;
        assert_eq!(
            runner_words(&day, 0, 2, (0, 2)),
            "Runner is off, nothing goes on"
        );
    }

    #[test]
    fn a_window_of_another_release_than_ork_shows_both_versions() {
        assert_eq!(versions(Some(VERSION)), format!("ork {VERSION}"));
        let both = versions(Some("0.0.1"));
        assert_eq!(both, format!("window {VERSION}, ork 0.0.1"));
        assert_eq!(versions(None), format!("window {VERSION}"));
    }
}
