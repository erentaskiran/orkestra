use gpui_kit::component::input::InputState;
use gpui_kit::{Context, Entity, KeyDownEvent, Keystroke, Point, Window};
use std::time::Instant;

use crate::act::Act;
use crate::desk::{DAYS, Desk};
use crate::model::Group;

impl Desk {
    pub fn on_key(&mut self, event: &KeyDownEvent, window: &mut Window, cx: &mut Context<Self>) {
        let keys = &event.keystroke;
        if keys.modifiers.platform || keys.modifiers.control || keys.modifiers.alt {
            return;
        }
        if keys.key == "escape" {
            return self.escape(window, cx);
        }
        if self.setup.guide.open {
            return self.key_in_setup(keys, window, cx);
        }
        if !self.focus.is_focused(window) {
            return;
        }
        let typed = keys.key_char.as_deref().unwrap_or(&keys.key);
        match (keys.key.as_str(), typed) {
            ("down", _) | (_, "j") => self.step(1, window, cx),
            ("up", _) | (_, "k") => self.step(-1, window, cx),
            ("left", _) | (_, "h") => self.pan(-60., window, cx),
            ("right", _) | (_, "l") => self.pan(60., window, cx),
            ("enter", _) => self.write(window, cx),
            (_, "/") => self.filter.update(cx, |f, cx| f.focus(window, cx)),
            (_, "+" | "=") => self.zoom(1.4, None, window, cx),
            (_, "-") => self.zoom(1. / 1.4, None, window, cx),
            (_, "0") => self.usual_view(cx),
            (_, "d") => self.switch_days(window, cx),
            (_, "r") => self.look_again(window, cx),
            (_, "t") => self.switch_theme(cx),
            _ => return,
        }
        cx.stop_propagation();
    }

    /// The setup is written on and walked through with Tab, so it has few keys of its own.
    fn key_in_setup(&mut self, keys: &Keystroke, window: &mut Window, cx: &mut Context<Self>) {
        let setup = &self.setup;
        let fields = [&setup.folder, &setup.suite, &setup.prepare, &self.command];
        let fields = fields.into_iter().chain(&setup.token);
        let writes = |f: &Entity<InputState>| {
            let state = f.read(cx);
            state.presentation().focus_handle().is_focused(window)
        };
        if fields.into_iter().any(writes) {
            return;
        }
        match keys.key_char.as_deref().unwrap_or(&keys.key) {
            "r" => {
                self.setup.guide.hurry();
                self.look_again(window, cx);
            }
            "t" => self.switch_theme(cx),
            _ => return,
        }
        cx.stop_propagation();
    }

    /// Closes the topmost thing: commands, a question, a text field, the filter, then the selection.
    fn escape(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let typing = !self.focus.is_focused(window);
        let filtered = !self.filter.read(cx).value().is_empty();
        if self.palette_open {
            self.palette_open = false;
        } else if self.setup.guide.open {
            if !typing {
                self.close_setup(window, cx);
            }
        } else if self.selected.is_some_and(|id| self.acts.asks_to_cancel(id)) {
            self.acts.do_not_cancel();
        } else if filtered {
            self.filter.update(cx, |f, cx| f.set_value("", window, cx));
        } else if !typing {
            self.select(None, window, cx);
        }
        self.focus.focus(window, cx);
        cx.notify();
    }

    fn step(&mut self, by: isize, window: &mut Window, cx: &mut Context<Self>) {
        let ids: Vec<u32> = self.rows(cx).iter().map(|w| w.id).collect();
        let at = self
            .selected
            .and_then(|id| ids.iter().position(|&i| i == id));
        let next = match at {
            Some(at) => at
                .saturating_add_signed(by)
                .min(ids.len().saturating_sub(1)),
            None if by > 0 => 0,
            None => ids.len().saturating_sub(1),
        };
        self.select(ids.get(next).copied(), window, cx);
        self.reveal(next, window, cx);
    }

    pub fn select(&mut self, id: Option<u32>, window: &mut Window, cx: &mut Context<Self>) {
        if self.selected != id {
            self.detail_scroll.set_offset(Point::default());
            self.whole_request = false;
            self.acts.do_not_cancel();
        }
        self.selected = id;
        self.score_follows = true;
        self.show_draft(window, cx);
        self.pump(window, cx);
        cx.notify();
    }

    /// Enter on a work that waits: go to the field for the answer.
    fn write(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        if self.work().is_some_and(|w| w.group() == Group::You) {
            self.answer.update(cx, |a, cx| a.focus(window, cx));
        }
    }

    pub fn switch_days(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let days = if self.days == 1 { DAYS } else { 1 };
        self.show_days(days, window, cx);
    }

    pub fn switch_theme(&mut self, cx: &mut Context<Self>) {
        self.dark = !self.dark;
        crate::theme::dress_inputs(self.dark, cx);
        cx.notify();
    }

    /// Whether the outcome of an action, or one that runs, belongs under the chosen work now.
    pub fn is_busy_elsewhere(&self, id: u32) -> Option<(u32, Act)> {
        let running = self.acts.running.as_ref()?;
        let long = Instant::now()
            .saturating_duration_since(running.since)
            .as_secs()
            >= 1;
        (running.id != id && long).then_some((running.id, running.act))
    }
}
