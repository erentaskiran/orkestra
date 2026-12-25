use gpui_kit::component::input::{Input, InputEvent, InputState, MoveDown, MoveUp};
use gpui_kit::prelude::*;
use gpui_kit::{Context, Div, Entity, Window, div, px};

use crate::desk::Desk;
use crate::model::Group;
use crate::theme::{BAR_H, BASE, READ, mono, text};

#[derive(Clone, Copy, PartialEq)]
enum Command {
    NextQuestion,
    Today,
    WholeDay,
    Theme,
    State,
    NotInStudy,
}

const COMMANDS: [(&str, &str, Command); 11] = [
    ("Go to what waits for you", "", Command::NextQuestion),
    ("Show the day as a whole", "esc", Command::Today),
    ("Show the whole day in the score", "0", Command::WholeDay),
    ("Switch between dark and light", "t", Command::Theme),
    (
        "Switch between busy and all quiet (study)",
        "s",
        Command::State,
    ),
    (
        "Stop the runner after the current work",
        "",
        Command::NotInStudy,
    ),
    ("Change the daily limit", "", Command::NotInStudy),
    ("Change the number of slots", "", Command::NotInStudy),
    ("Choose models for each stage", "", Command::NotInStudy),
    ("Repositories", "", Command::NotInStudy),
    ("Open the log folder", "", Command::NotInStudy),
];

impl Desk {
    pub fn toggle_palette(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        self.palette_open = !self.palette_open;
        self.palette_at = 0;
        if self.palette_open {
            self.command.update(cx, |c, cx| {
                c.set_value("", window, cx);
                c.focus(window, cx);
            });
        } else {
            self.focus.focus(window, cx);
        }
        cx.notify();
    }

    fn matching(&self, cx: &Context<Self>) -> Vec<(&'static str, &'static str, Command)> {
        let typed = self.command.read(cx).value().to_lowercase();
        let fits = |name: &str| {
            typed
                .split_whitespace()
                .all(|w| name.to_lowercase().contains(w))
        };
        COMMANDS.into_iter().filter(|c| fits(c.0)).collect()
    }

    pub fn on_command(
        &mut self,
        _: &Entity<InputState>,
        event: &InputEvent,
        window: &mut Window,
        cx: &mut Context<Self>,
    ) {
        match event {
            InputEvent::Change => self.palette_at = 0,
            InputEvent::PressEnter { .. } => self.run(self.palette_at, window, cx),
            _ => {}
        }
        cx.notify();
    }

    fn move_in_palette(&mut self, by: isize, cx: &mut Context<Self>) {
        let last = self.matching(cx).len().saturating_sub(1);
        self.palette_at = self.palette_at.saturating_add_signed(by).min(last);
        cx.stop_propagation();
        cx.notify();
    }

    fn run(&mut self, at: usize, window: &mut Window, cx: &mut Context<Self>) {
        let Some(&(_, _, command)) = self.matching(cx).get(at) else {
            return;
        };
        self.toggle_palette(window, cx);
        match command {
            Command::NextQuestion => {
                let next = self
                    .day
                    .works
                    .iter()
                    .find(|w| w.group() == Group::You)
                    .map(|w| w.id);
                self.select(next, window, cx);
            }
            Command::Today => self.select(None, window, cx),
            Command::WholeDay => self.whole_day(cx),
            Command::Theme => self.switch_theme(cx),
            Command::State => self.load(!self.quiet, window, cx),
            Command::NotInStudy => {}
        }
    }

    pub fn palette(&self, cx: &mut Context<Self>) -> Div {
        let p = self.pal();
        let found = self.matching(cx);
        let none = found.is_empty().then(|| {
            text(BASE)
                .px_4()
                .py_2()
                .text_color(p.ink2)
                .child("No such command")
        });
        let rows: Vec<_> = found
            .into_iter()
            .enumerate()
            .map(|(i, (name, key, command))| {
                let color = if command == Command::NotInStudy {
                    p.ink2
                } else {
                    p.ink
                };
                div()
                    .id(("command", i))
                    .h(px(30.))
                    .px_4()
                    .flex()
                    .items_center()
                    .text_color(color)
                    .when(i == self.palette_at, |d| d.bg(p.selected))
                    .when(i != self.palette_at, |d| d.hover(|s| s.bg(p.hover)))
                    .child(div().flex_1().child(name))
                    .child(mono(BASE).text_color(p.ink2).child(key))
                    .on_click(cx.listener(move |desk, _, window, cx| desk.run(i, window, cx)))
            })
            .collect();
        div()
            .absolute()
            .inset_0()
            .flex()
            .justify_center()
            .items_start()
            .child(
                div()
                    .id("palette-away")
                    .absolute()
                    .inset_0()
                    .occlude()
                    .on_click(cx.listener(|desk, _, window, cx| desk.toggle_palette(window, cx))),
            )
            .child(
                div()
                    .id("palette")
                    .occlude()
                    .mt(px(BAR_H + 40.))
                    .w(px(520.))
                    .bg(p.ground)
                    .border_1()
                    .border_color(p.ink3)
                    .shadow_lg()
                    .pb_1()
                    .capture_action(
                        cx.listener(|desk, _: &MoveUp, _, cx| desk.move_in_palette(-1, cx)),
                    )
                    .capture_action(
                        cx.listener(|desk, _: &MoveDown, _, cx| desk.move_in_palette(1, cx)),
                    )
                    .child(
                        div().h(px(44.)).px(px(8.)).flex().items_center().child(
                            Input::new(&self.command)
                                .appearance(false)
                                .text_size(px(READ)),
                        ),
                    )
                    .children(rows)
                    .children(none),
            )
    }
}
