use gpui_kit::component::input::{Input, InputEvent, InputState, MoveDown, MoveUp};
use gpui_kit::prelude::*;
use gpui_kit::{Context, Div, Entity, Window, div, px};

use crate::act::{Act, Acts};
use crate::desk::Desk;
use crate::machine::Step;
use crate::model::Group;
use crate::theme::{BAR_H, BASE, READ, mono, text};

#[derive(Clone, Copy, PartialEq)]
enum Command {
    NextStop,
    Today,
    Do(Act),
    Days,
    UsualView,
    LookAgain,
    Theme,
    Setup,
    NewToken,
    RunnerOn,
    RunnerOff,
}

const COMMANDS: [(&str, &str, Command); 14] = [
    ("Go to what waits for you", "", Command::NextStop),
    ("Show the day as a whole", "esc", Command::Today),
    ("Go on without a word", "", Command::Do(Act::Again)),
    ("Resume this work", "", Command::Do(Act::Resume)),
    ("Pause this work", "", Command::Do(Act::Pause)),
    ("Cancel this work…", "", Command::Do(Act::Cancel)),
    (
        "Switch between today and the last 7 days",
        "d",
        Command::Days,
    ),
    ("Show the usual part of the score", "0", Command::UsualView),
    ("Read ork again now", "r", Command::LookAgain),
    ("Switch between dark and light", "t", Command::Theme),
    ("Show the setup of ork", "", Command::Setup),
    ("Give ork another Claude token…", "", Command::NewToken),
    ("Turn the runner on…", "", Command::RunnerOn),
    ("Turn the runner off", "", Command::RunnerOff),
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

    /// The commands that can be used now and hold every typed word.
    fn matching(&self, cx: &Context<Self>) -> Vec<(&'static str, &'static str, Command)> {
        let typed = self.command.read(cx).value().to_lowercase();
        let fits = |name: &str| {
            typed
                .split_whitespace()
                .all(|w| name.to_lowercase().contains(w))
        };
        let guide = &self.setup.guide;
        let in_setup = guide.open;
        let known = guide.machine.is_some() && guide.doing.is_none();
        let on = guide.machine.as_ref().is_some_and(|m| m.runner.on);
        let usable = |command: Command| match command {
            Command::Do(act) if !in_setup => self.work().is_some_and(|w| Acts::is_offered(w, act)),
            Command::NextStop => !in_setup && self.count(Group::You) > 0,
            Command::Theme | Command::LookAgain => true,
            Command::Setup => !in_setup && !guide.installs(),
            Command::NewToken => known,
            Command::RunnerOn => known && !on,
            Command::RunnerOff => known && on,
            _ => !in_setup,
        };
        COMMANDS
            .into_iter()
            .filter(|c| fits(c.0) && usable(c.2))
            .collect()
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
            Command::NextStop => self.next_stop(window, cx),
            Command::Today => self.select(None, window, cx),
            Command::Do(act) => self.act(act, window, cx),
            Command::Days => self.switch_days(window, cx),
            Command::UsualView => self.usual_view(cx),
            Command::LookAgain => {
                self.setup.guide.hurry();
                self.look_again(window, cx);
            }
            Command::Theme => self.switch_theme(cx),
            Command::Setup => self.show_setup(None, window, cx),
            Command::NewToken => self.show_setup(Some(Step::Token), window, cx),
            Command::RunnerOn => self.show_setup(Some(Step::Runner), window, cx),
            Command::RunnerOff => self.turn_runner(false, window, cx),
        }
    }

    /// The stop after the chosen one, or the first.
    fn next_stop(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let stops = self.feed.works.iter().filter(|w| w.group() == Group::You);
        let stops: Vec<u32> = stops.map(|w| w.id).collect();
        let at = stops.iter().position(|&id| Some(id) == self.selected);
        let next = at.map_or(0, |at| (at + 1) % stops.len());
        self.select(stops.get(next).copied(), window, cx);
        let row = self
            .rows(cx)
            .iter()
            .position(|w| Some(w.id) == self.selected);
        self.reveal(row.unwrap_or(0), window, cx);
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
            .map(|(i, (name, key, _))| {
                div()
                    .id(("command", i))
                    .h(px(30.))
                    .px_4()
                    .flex()
                    .items_center()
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
